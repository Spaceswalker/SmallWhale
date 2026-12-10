# -*- coding: utf-8 -*-
"""让聊天机器人"能动手查东西"：把明确指令转给本地 dsh-bridge，再把结果回出去。

阶段一（只读）：
  * 判定为"让她做事"→ 先回一句回执 → 轮询任务 → 用她的口气说结果
  * 判定为"要写/删/装/改"→ 不执行，只回一句"等你确认"
  * 其余全部放给正常聊天
显式命令：/dsh <要她做的事>  直接下单（跳过判定）
"""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import random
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


CAPABILITY = """【你现在真的能动手干活（重要）】
你接了一台本机助手，它能替你查这台电脑、读文件、改文件。所以：
- 查类（几点、文件在哪、几个文件、进程/端口、日志报错、目录结构）：直接说"我去看看"，然后就会真的去查；不要回答"我看不见你电脑""我只能待在这个窗口里"。
- 改类（新建、修改、移动、复制文件）：先说一句"我动手前会先备份，你点头？"；他明确同意后才做。
- 删类 / 卸载软件 / 装软件 / 改注册表 / 格式化：明确拒绝——"这个我不做，你自己动手更稳妥"。
- 他问"你能帮我做吗"：如实说能做什么、不能做什么，不要一律说不能。
"""

RECEIPTS = ["我去翻翻，稍等呀。", "好，我去看看。", "等我一下下，我瞄一眼就回来。", "嗯，我去查查。"]
CONFIRM = [
    "这条要动文件呀……我动手之前会先备份，你点个头？回一句「好」就行。",
    "要改东西的话我先备份再动。你说「好」我就去做，别的我就当没听见。",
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

def _remember(text: str, owner: str = "") -> bool:
    """把"她做了什么"塞进记忆插件（找不到就安静跳过）。"""
    try:
        from astrbot.core.star.star import star_map
        for md in star_map.values():
            inst = getattr(md, "star_cls", None)
            if inst is not None and hasattr(inst, "add_action"):
                inst.add_action(str(text)[:200], owner)
                return True
    except Exception as exc:
        try:
            logger.debug(f"[dsh-bridge] 写动作记忆失败: {exc}")
        except Exception:
            pass
    return False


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
                    text = (j.get("text") or "").strip()
                    await self._send(event, text or "我找了一圈，什么都没找到。")
                    if approved and text:
                        _remember(text, str(event.get_sender_id() or ""))
                    logger.info(f"[dsh-bridge] done {jid} {j.get('ms')}ms")
                    return
                if st in ("error", "cancelled"):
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
                        await self._send(event, "那个位置不在我能碰的范围里（只允许项目目录、Documents、桌面）。")
                    elif "write_intent" in err:
                        await self._send(event, "这条要动文件，我不能自己来，你说一声我再做。")
                    else:
                        await self._send(event, "我试了，没查到……工具那边报了个错。")
                    return
            await self._send(event, "太久了，我先不查了，等我下回再看。")
        finally:
            self._busy = False

    @filter.on_llm_request()
    async def gate(self, event: AstrMessageEvent, req):
        if not self.enabled or ROUTER is None:
            return
        try:
            sender = str(event.get_sender_id() or "")
        except Exception:
            sender = ""
        if self.master and sender and sender != self.master:
            return
        text = str(getattr(event, "message_str", "") or "").strip()
        if not text:
            return
        # PET3:capab 每轮都告诉她"自己能干活"，否则她会用"我看不见你电脑"糊弄过去
        try:
            req.system_prompt = (getattr(req, "system_prompt", "") or "") + "\n\n" + CAPABILITY
        except Exception:
            pass
        # PET3:confirm 上一轮她问过"要不要我做"，这一句如果是点头，就带 approved 去做
        _YES = ("好", "好的", "行", "可以", "嗯", "对", "执行", "做吧", "动手吧", "确认", "没问题", "去吧", "准")
        if text in _YES or (len(text) <= 4 and any(w in text for w in ("好", "可以", "行", "执行", "确认"))):
            _task = self._take_pending(sender)
            if _task:
                if self._busy:
                    await self._send(event, "我手上还有个活儿没干完，等我一下呀。")
                else:
                    asyncio.create_task(self._run_and_reply(event, _task, approved=True))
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

    @filter.command("dsh")
    async def cmd_dsh(self, event: AstrMessageEvent):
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
