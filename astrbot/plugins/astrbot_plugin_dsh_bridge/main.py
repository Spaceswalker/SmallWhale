# -*- coding: utf-8 -*-
"""让聊天机器人"能动手查东西/改东西"：把明确指令转给本地 dsh-bridge，再把结果回出去。

显式命令：/dsh <要她做的事>  直接下单（跳过判定）

PET3:hook-rework 2026-12-10
  * 原来只有 @filter.on_llm_request()，被 private_companion 的 on_waiting_llm_request
    (priority=100000) 抢在前面 → 判定根本没被调用（12-10 19:57 日志实证：无 route 行）。
  * 现在：消息级钩子（最先，priority=120000）负责判定与接管；on_llm_request 只负责
    往 system_prompt 追加"你其实能动手"的能力说明，保证她别再自称"只能待在窗口里"。
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import os
import random
import re
import sys
import time
import urllib.request

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star

BRIDGE_DIR = os.path.join(os.environ.get("XIAOJING_HOME", os.getcwd()), "dsh-bridge")
BRIDGE = "http://127.0.0.1:62950"

if BRIDGE_DIR not in sys.path:
    sys.path.insert(0, BRIDGE_DIR)
try:
    import router as ROUTER
except Exception as _e:  # 桥目录没装好也不许把插件拖死
    ROUTER = None
    logger.error(f"[dsh-bridge] 无法加载 router: {_e}")

_ROUTER_MTIME = [0.0]


def _route(text):
    """PET3:router-hotload router.py 改了就热重载，否则 AstrBot 会一直用旧规则。"""
    global ROUTER, _ROUTER_MTIME
    if ROUTER is None:
        return {"act": "chat", "task": "", "reason": "router_missing"}
    try:
        p = os.path.join(BRIDGE_DIR, "router.py")
        mt = os.path.getmtime(p)
        if mt != _ROUTER_MTIME[0]:
            importlib.reload(ROUTER)
            _ROUTER_MTIME[0] = mt
            logger.info(f"[dsh-bridge] router 热重载 mtime={mt}")
    except Exception as exc:
        logger.error(f"[dsh-bridge] router 热重载失败: {exc}")
    try:
        return ROUTER.route(text)
    except Exception as exc:
        logger.error(f"[dsh-bridge] route err {exc}")
        return {"act": "chat", "task": "", "reason": "route_error"}


CAPABILITY = """【你现在真的能动手干活（重要，别装不会）】
你接了一台本机助手，它就在这台电脑上，能替你查东西、也能替你改文件。所以：
- 查类（几点、文件在哪、几个文件、进程/端口、日志报错、目录结构）：直接说"我去看看"，然后就会真的去查；**不要**回答"我看不见你电脑""我只能待在这个窗口里"。
- 改类（新建、修改、移动、复制、改名）：先说一句"我动手前会先备份，你点头？"；他明确同意后才做。做完要如实说改了什么、备份在哪。
- 删类 / 卸载软件 / 装软件 / 改注册表 / 格式化：明确拒绝——"这个我不做，你自己动手更稳妥"。
- 他问"你能帮我做吗"：如实说能做什么、不能做什么，不要一律说不能。
"""

RECEIPTS = ["我去翻翻，稍等呀。", "好，我去看看。", "等我一下下，我瞄一眼就回来。", "嗯，我去查查。"]
CONFIRM = [
    "这条要动文件呀……我动手之前会先备份，你点个头？回一句「好」就行。",
    "要改东西的话我先备份再动。你说「好」我就去做，别的我就当没听见。",
]

_YES = ("好", "好的", "行", "可以", "嗯", "对", "执行", "做吧", "动手吧", "确认", "没问题", "去吧", "准")

# PET3:peekask —— 他问"你能看到我屏幕吗 / 我在干嘛"，就真去看一眼再如实说
_PEEK_ASK = re.compile(
    r"(看|瞄|瞅|瞧).{0,4}(屏幕|电脑|桌面)"
    r"|(我|你).{0,3}(在干嘛|在干什么|在忙什么|忙什么呢)"
    r"|看(得|的)到(我|我的)(屏幕|电脑|桌面)"
    r"|(你)?是不是在看我"
)
PEEK_CAP = """
【你也看得到他电脑上在忙什么（有限，但要老实，别装瞎）】
- 你看得到：他此刻前台窗口的名字/标题、键鼠多久没动。
- 你看不到：浏览器历史、聊天内容、文件内容、游戏里的画面；不联网、不上传。
- 他问「你能看到我屏幕吗」「我在干嘛」：就老实说能瞄一眼，别回答"我什么都看不见"。
- 他让你看，就看一眼再答；只说你看到的那个层面，不许编细节，也不许报进程名。"""

ASK_REPLIES = [
    "你是要我去动手吗？说清是哪个东西、要我做什么，我立刻去。",
    "这句我不太敢猜——你要我查什么、还是改哪个文件？说一句我就去。",
    "要我干活的话，把「哪个东西 + 做什么」给我，我这就去。",
]


def _http(method, path, payload=None, timeout=8):
    url = BRIDGE + path
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _peek_reply(info) -> str:
    """PET3:peekask —— 把"看到的"说成一句人话：说层面、不列证据、不编细节。"""
    info = info or {}
    kind = str(info.get("kind") or "")
    detail = str(info.get("detail") or "")
    if kind in ("gaming", "video", "browsing", "work", "social"):
        base = {
            "gaming": "你在玩游戏",
            "video": "你在看视频",
            "browsing": "你在刷网页",
            "work": "你在忙正事",
            "social": "你在跟人聊天",
        }[kind]
        extra = ""
        if kind == "gaming" and detail:
            extra = "（%s）" % detail.replace("游戏：", "好像是在玩 ")
        return "瞄了一眼……%s%s。我只看得见窗口名字，看不到里面的内容。" % (base, extra)
    if kind == "away":
        return "屏幕那边没什么动静，你好像离开电脑了呀。"
    if kind == "idle":
        return "瞄了一眼……你人在电脑前，但好像没在干什么。"
    return "我看了一眼，没看出你在忙什么。"


def _remember(text: str, owner: str = "") -> bool:
    """PET3:remember 把"她做了什么"写进记忆插件（kind=动作），失败安静跳过。"""
    body = str(text or "").strip()
    if not body:
        return False
    try:
        from astrbot.core.star.star import star_map
        for md in list(star_map.values()):
            inst = getattr(md, "star_cls", None)          # AstrBot 里这是实例
            if inst is None or inspect.isclass(inst):
                continue
            fn = getattr(inst, "add_action", None)
            if not callable(fn):
                continue
            ok = bool(fn(body[:280], owner))
            if ok:
                logger.info(f"[dsh-bridge] 已写入动作记忆: {body[:40]}")
            return ok
    except Exception as exc:
        try:
            logger.warning(f"[dsh-bridge] 写动作记忆失败: {exc}")
        except Exception:
            pass
    return False


class DshBridge(Star):
    def __init__(self, context: Context, config=None) -> None:
        super().__init__(context)
        self.master = os.environ.get("XIAOJING_OWNER_QQ", "")
        self.enabled = True
        self.max_wait = 240
        try:
            if config:
                self.master = str(config.get("master_qq") or self.master)
                self.enabled = bool(config.get("enabled", True))
                self.max_wait = int(config.get("max_wait_seconds") or 240)
        except Exception:
            pass
        self._busy = False
        self._pending = {}          # PET3:confirm 待确认的写任务 {sender: {task, ts}}
        self._pending_ttl = 300     # 5 分钟内有效
        logger.info(f"[dsh-bridge] ready master={self.master} enabled={self.enabled}")

    # ---------- 基础 ----------
    async def _send(self, event: AstrMessageEvent, text: str) -> None:
        try:
            await event.send(MessageChain().message(text))
            return
        except Exception:
            pass
        try:
            await self.context.send_message(event.unified_msg_origin, MessageChain().message(text))
        except Exception as exc:
            logger.error(f"[dsh-bridge] 发送失败: {exc}")

    def _take_pending(self, sender: str):
        """PET3:confirm 取出（并清掉）该用户待确认的任务；过期的不算。"""
        item = self._pending.pop(sender, None)
        if not item:
            return None
        if time.time() - item.get("ts", 0) > self._pending_ttl:
            return None
        return item.get("task")

    def _is_master(self, event: AstrMessageEvent) -> bool:
        try:
            sender = str(event.get_sender_id() or "")
        except Exception:
            sender = ""
        if self.master and sender and sender != self.master:
            return False
        return True

    # ---------- 干活 ----------
    async def _run_and_reply(self, event: AstrMessageEvent, task: str, approved: bool = False) -> None:
        self._busy = True
        try:
            await self._send(event, random.choice(RECEIPTS))
            try:
                r = await asyncio.to_thread(_http, "POST", "/run",
                                            {"text": task,
                                             "user_id": str(event.get_sender_id() or ""),
                                             "approved": bool(approved)})
            except Exception as exc:
                logger.error(f"[dsh-bridge] 下单失败: {exc}")
                await self._send(event, "我这边接不上手……工具好像没开。")
                return
            jid = (r or {}).get("job_id")
            if not jid:
                await self._send(event, "我没接住这个活儿，等会儿再试一次吧。")
                return
            waited = 0
            while waited < self.max_wait:
                await asyncio.sleep(2.5)
                waited += 2.5
                try:
                    j = await asyncio.to_thread(_http, "GET", f"/job/{jid}", None, 8)
                except Exception:
                    continue
                st = (j or {}).get("status")
                if st == "done":
                    text = str(j.get("result") if j.get("result") is not None else j.get("text") or "").strip()
                    await self._send(event, text or "我找了一圈，什么都没找到。")
                    # PET3:remember 不管是不是"确认过的写操作"，干完就记账，且带上"他要我做的事"
                    if text:
                        _remember(f"{task} → {text}", str(event.get_sender_id() or ""))
                    logger.info(f"[dsh-bridge] done {jid} {j.get('ms')}ms")
                    return
                if st in ("error", "cancelled"):
                    if st == "cancelled":
                        await self._send(event, "这条已经停下来了，这次不算查成呀。")
                        return
                    err = str(j.get("error") or "")
                    logger.warning(f"[dsh-bridge] {jid} {st}: {err}")
                    if "timeout" in err:
                        await self._send(event, "这个我查得有点久，先放下了，你要不换个问法？")
                    elif "danger_refused" in err:
                        await self._send(event, "这个我不做——删东西、装软件、改注册表这类，你自己来更稳妥。")
                    elif "plan_failed" in err:
                        await self._send(event, "我先看了眼要动哪些文件，没看明白，就没敢下手。")
                    elif "backup_failed" in err:
                        await self._send(event, "动手之前该先备份，可我没备成，所以先停了。")
                    elif "path_not_allowed" in err:
                        await self._send(event, "那个位置不在我能碰的范围里。")
                    elif "write_intent" in err:
                        await self._send(event, "这条要动文件，我不能自己来，你说一声我再做。")
                    else:
                        await self._send(event, "我试了，没查到……工具那边报了个错。")
                    return
            # 停止等待 != 已确认终止：先请求取消，再按桥端状态分开发消息
            try:
                c = await asyncio.to_thread(_http, "POST", f"/cancel/{jid}", {}, 8)
            except Exception:
                c = {}
            status = str((c or {}).get("status") or "")
            if status in ("done", "error", "cancelled"):
                try:
                    j = await asyncio.to_thread(_http, "GET", f"/job/{jid}", None, 8)
                except Exception:
                    j = {}
                st = str((j or {}).get("status") or status)
                if st == "done":
                    text = str(j.get("result") if j.get("result") is not None else j.get("text") or "").strip()
                    await self._send(event, text or "我找了一圈，什么都没找到。")
                    if text:
                        _remember(f"{task} → {text}", str(event.get_sender_id() or ""))
                    return
                status = st
            if status == "cancelled":
                await self._send(event, "太久了，我先不查了，这次不算查成——已经停下来了。")
            elif status == "cancelling":
                await self._send(event, "太久了，我先不等了，已经让它停下，还在确认中。")
            else:
                await self._send(event, "太久了，我先不查了，等我下回再看。")
        finally:
            self._busy = False

    # ---------- 判定（消息级，最先跑） ----------
    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE, priority=120000)
    async def intercept(self, event: AstrMessageEvent):
        """PET3:hook-rework 消息一到就判定：要动手的活儿先接管，普通聊天交回去。"""
        if not self.enabled or ROUTER is None:
            return
        if not self._is_master(event):
            return
        text = str(getattr(event, "message_str", "") or "").strip()
        if not text or text.startswith("/dsh"):
            return
        sender = str(event.get_sender_id() or "")

        # PET3:peekask —— "你能看到我屏幕吗 / 我在干嘛"：先真看一眼，再如实回
        if _PEEK_ASK.search(text):
            try:
                info = await asyncio.to_thread(_http, "GET", "/peek", None, 8)
            except Exception as exc:
                logger.debug(f"[dsh-bridge] peek 失败: {exc}")
                info = {}
            logger.info(f"[dsh-bridge] peek-ask kind={(info or {}).get('kind')}")
            await self._send(event, _peek_reply(info))
            event.stop_event()
            return

        # 上一轮问过"要不要我做"，这一句是点头 → 带 approved 去做
        if text in _YES or (len(text) <= 4 and any(w in text for w in _YES)):
            task = self._take_pending(sender)
            if task:
                if self._busy:
                    await self._send(event, "我手上还有个活儿没干完，等我一下呀。")
                else:
                    asyncio.create_task(self._run_and_reply(event, task, approved=True))
                event.stop_event()
                return
        else:
            self._pending.pop(sender, None)   # 说了别的，就当放弃那条待确认的活儿

        r = _route(text)
        act = r.get("act")
        logger.info(f"[dsh-bridge] route act={act} reason={r.get('reason')} text={text[:24]}")
        if act == "chat":
            return
        if act == "danger":
            await self._send(event, "这个我不做——删东西、卸软件、动注册表这类，你自己动手更稳妥，我不碰。")
            event.stop_event()
            return
        if act == "ask":
            await self._send(event, random.choice(ASK_REPLIES))
            event.stop_event()
            return
        if act == "confirm":
            self._pending[sender] = {"task": r.get("task") or text, "ts": time.time()}
            await self._send(event, random.choice(CONFIRM))
            event.stop_event()
            return
        if self._busy:
            await self._send(event, "我手上还有个活儿没干完，等我一下呀。")
            event.stop_event()
            return
        asyncio.create_task(self._run_and_reply(event, r.get("task") or text))
        event.stop_event()

    # ---------- 能力注入（每轮都告诉她"你能动手"） ----------
    @filter.on_llm_request(priority=120000)
    async def capability_hook(self, event: AstrMessageEvent, req):
        """PET3:capab 把能力说明塞进 system_prompt，避免她用"只能待在窗口里"糊弄。"""
        if not self.enabled or not self._is_master(event):
            return
        try:
            sp = getattr(req, "system_prompt", "") or ""
            if "你现在真的能动手干活" in sp:
                return
            req.system_prompt = sp + "\n\n" + CAPABILITY + "\n" + PEEK_CAP
        except Exception as exc:
            logger.debug(f"[dsh-bridge] 能力注入失败: {exc}")

    # ---------- 显式命令 ----------
    @filter.command("dsh")
    async def cmd_dsh(self, event: AstrMessageEvent):
        if not self._is_master(event):
            return
        text = str(getattr(event, "message_str", "") or "").strip()
        task = text.split(" ", 1)[1].strip() if " " in text else ""
        if not task:
            await self._send(event, "要我查什么？跟我说一句。")
            return
        if self._busy:
            await self._send(event, "手头还有个活儿，等我一下。")
            return
        asyncio.create_task(self._run_and_reply(event, task))
        event.stop_event()
