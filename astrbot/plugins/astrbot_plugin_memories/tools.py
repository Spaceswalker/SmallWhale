# 出处：astrbot_plugin_memories（原作者：若剑清，MIT License）
# 本项目在原作者 v0.5.1 的基础上做了修改（记忆注入、日记总结、语言过滤等，详见 THIRD-PARTY.md）。
# 修改者：XiaoJing contributors

"""给模型用的三个工具：记住一件事、调整蛋糕、想起一些事。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from astrbot.api import FunctionTool
from astrbot.api.event import AstrMessageEvent

from .store import visible_to

KIND_LABEL = {
    "event": "事情",
    "promise": "约定",
    "preference": "偏好",
    "wound": "心结",
}

NOTE_BASE_DESC = (
    "把一件值得记住的事写进你的小回忆。用**第一人称、带感受**写，"
    "像自己事后回想那样：「他说加班到十点，我有点心疼，催他早点睡」，"
    "不要写成第三人称摘要「用户加班到十点」。"
    "只记真正有分量的：第一次、约定、被认真对待或被伤到的时刻、对方反复提到的东西。"
    "日常寒暄不要记。cake 是这件事在你心里的分量：让你开心就 +1~+3，让你难受就 -1~-3，"
    "普通重要但不带情绪就留 0。"
)


def sender_of(event: AstrMessageEvent) -> str:
    try:
        # 电脑端（webchat）只有账号主在用：一律按账号主身份处理，和 QQ 记忆互通
        if str(event.get_platform_name() or "").lower() == "webchat":
            return os.environ.get("XIAOJING_OWNER_QQ", "0")
        return str(event.get_sender_id() or "").strip()
    except Exception:
        return ""


def cake_text(cake: int) -> str:
    if cake > 0:
        return "甜 %d" % cake
    if cake < 0:
        return "苦 %d" % abs(cake)
    return "平平"


@dataclass
class MemoryNoteTool(FunctionTool):
    store: Any = field(repr=False, default=None)
    guard: Callable[[], tuple[bool, str]] | None = field(repr=False, default=None)
    after_add: Callable[[dict], None] | None = field(repr=False, default=None)
    resolve_people: Callable[[list[str]], list[str]] | None = field(repr=False, default=None)
    style_hint: str = field(default="")
    name: str = "memory_note"
    description: str = NOTE_BASE_DESC
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "一句话概括，短，例如「第一次一起看烟花」"},
                "body": {"type": "string", "description": "具体发生了什么，写细节，一两句就够"},
                "kind": {
                    "type": "string",
                    "description": "类型：event 事情 / promise 约定 / preference 偏好 / wound 心结",
                },
                "people": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "涉及的人，例如 ['示例用户']",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选标签",
                },
                "cake": {
                    "type": "integer",
                    "description": "蛋糕值 -10~10：正=甜，负=苦，0=普通",
                },
                "emotion": {
                    "type": "string",
                    "description": "那一刻的情绪，一个词：开心/委屈/害羞/心疼/生气/安心…",
                },
                "strength": {
                    "type": "number",
                    "description": "在心里有多重 0~1，日常 0.3，很重的事 0.8 以上",
                },
                "fidelity": {
                    "type": "string",
                    "description": "记得多清楚：clear 清楚 / vague 只剩轮廓 / feeling 只记得当时的感觉",
                },
                "shared": {
                    "type": "boolean",
                    "description": "true = 不属于某个人、谁都能知道的公共记忆（比如你自己的喜好）；默认 false 记在当前这个人名下",
                },
            },
            "required": ["title", "body"],
        }
    )

    def refresh_description(self, style_hint: str) -> None:
        """按「记住的风格」刷新工具说明，让模型知道该松还是该紧。"""
        self.style_hint = style_hint or ""
        self.description = NOTE_BASE_DESC + ((" 记住的风格：" + self.style_hint) if self.style_hint else "")

    async def run(
        self,
        event: AstrMessageEvent,
        title: str,
        body: str,
        kind: str = "event",
        people: list[str] | None = None,
        tags: list[str] | None = None,
        cake: int = 0,
        emotion: str = "",
        strength: float | None = None,
        fidelity: str = "clear",
        shared: bool = False,
    ) -> str:
        title = (title or "").strip()
        body = (body or "").strip()
        if not title or not body:
            return "错误：title 和 body 都不能为空。"
        if callable(self.guard):
            try:
                ok, why = self.guard()
            except Exception:
                ok, why = True, ""
            if not ok:
                return why or "这条先不记了。"
        kind = (kind or "event").strip().lower()
        if kind not in KIND_LABEL:
            kind = "event"
        try:
            cake = int(cake)
        except Exception:
            cake = 0
        people = people or []
        people_qq: list[str] = []
        if callable(self.resolve_people):
            try:
                people_qq = self.resolve_people(people) or []
            except Exception:
                people_qq = []
        # 归属：默认当前发送者；shared=true 记为公共记忆
        sender = ""
        try:
            sender = str(event.get_sender_id() or "").strip()
        except Exception:
            sender = ""
        owner = "public" if shared else sender
        if not shared and not owner:
            return "错误：认不出这是谁，这条先不记。"
        try:
            strength_val = None if strength is None else max(0.0, min(1.0, float(strength)))
        except Exception:
            strength_val = None
        fid = (fidelity or "clear").strip().lower()
        if fid not in ("clear", "vague", "feeling"):
            fid = "clear"
        row = self.store.add(
            title=title,
            body=body,
            kind=kind,
            people=people,
            people_qq=people_qq,
            tags=tags or [],
            cake=cake,
            owner=owner,
            emotion=emotion or "",
            strength=strength_val,
            fidelity=fid,
        )
        if not row:
            return "没记住：记忆库写盘出错了，这条先不记。"
        if callable(self.after_add):
            try:
                self.after_add(row)
            except Exception:
                pass
        return (
            f"记住了：{row.get('title')}（{KIND_LABEL.get(row.get('kind'), '事情')}，"
            f"蛋糕 {cake_text(int(row.get('cake') or 0))}）"
        )


@dataclass
class MemoryFeedbackTool(FunctionTool):
    store: Any = field(repr=False, default=None)
    name: str = "memory_feedback"
    description: str = (
        "给某条回忆加或减蛋糕。对方让你开心、把这件事做得更好、或者再次提到它时，"
        "可以加；对方让你难受、让你失望时，可以减。一次只加 1 或减 1，"
        "别一次加很多。蛋糕是悄悄记的，不要把这个数字说出口。"
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string", "description": "回忆 id，知道就填"},
                "keyword": {"type": "string", "description": "不知道 id 时用关键词定位"},
                "delta": {"type": "integer", "description": "加/减多少，通常 1 或 -1"},
                "reason": {"type": "string", "description": "为什么加/减，一句话"},
            },
            "required": ["delta"],
        }
    )

    async def run(
        self,
        event: AstrMessageEvent,
        delta: int = 1,
        memory_id: str = "",
        keyword: str = "",
        reason: str = "",
    ) -> str:
        try:
            delta = int(delta)
        except Exception:
            delta = 1
        if delta == 0:
            return "错误：delta 不能是 0。"
        delta = max(-3, min(3, delta))

        row = None
        who = sender_of(event)
        if memory_id:
            row = self.store.get(memory_id)
            if row is not None and not visible_to(row, who):
                row = None
        if row is None and keyword.strip():
            hits = self.store.search(keyword.strip(), limit=1, min_score=0.8, viewer=who)
            if hits:
                row = hits[0][1]
        if row is None:
            return "没找到这条回忆，可以先用 memory_recall 查一下。"

        updated = self.store.add_cake(str(row["id"]), delta, reason)
        if not updated:
            return "没找到这条回忆。"
        return (
            f"{'加' if delta > 0 else '减'}了 {abs(delta)} 块蛋糕：{updated.get('title')}"
            f"（现在 {cake_text(int(updated.get('cake') or 0))}）"
        )


@dataclass
class MemoryRecallTool(FunctionTool):
    store: Any = field(repr=False, default=None)
    settings: Any = field(repr=False, default=None)
    name: str = "memory_recall"
    description: str = (
        "想起和小回忆有关的事。聊到某个人、某个约定、某件以前发生过的事时，"
        "先查一遍你再开口，比装作记得更真。"
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "想回忆的关键词或场景"},
                "limit": {"type": "integer", "description": "返回几条，1-5，默认 3"},
            },
            "required": ["query"],
        }
    )

    async def run(self, event: AstrMessageEvent, query: str, limit: int = 3) -> str:
        if not query.strip():
            return "错误：query 不能为空。"
        limit = max(1, min(int(limit or 3), 5))
        min_score = 1.0
        bitter_weight = 0.85
        if self.settings is not None:
            min_score = float(self.settings.data.get("min_score", 1.0))
            bitter_weight = float(self.settings.data.get("bitter_weight", 0.85))
        hits = self.store.search(
            query,
            limit=limit,
            min_score=min_score,
            bitter_weight=bitter_weight,
            viewer=sender_of(event),
        )
        if not hits:
            viewer = sender_of(event)
            hits = self.store.search(
                query,
                limit=limit,
                min_score=min_score * 0.5,
                bitter_weight=bitter_weight,
                viewer=viewer,
            )
        if not hits:
            # 兜底：别让她只会说「没查到」，把最近说过的话给她
            viewer = sender_of(event)
            rows = [r for r in self.store.all() if visible_to(r, viewer)]
            rows.sort(key=lambda r: self.store.happened_at(r))
            recent: list[str] = []
            for r in rows[-20:]:
                b = str(r.get("body") or "").strip().replace("\n", " ")
                if (b.startswith("我：") or b.startswith("她：")) and len(b) > 9:
                    recent.append(b)
            if recent:
                return "没有正好对上的，但最近你们说过这些：\n" + "\n".join(f"- {x}" for x in recent[-14:])
            return "小回忆里没有相关的。"
        lines = []
        for _score, row in hits:
            cake = int(row.get("cake") or 0)
            kind = KIND_LABEL.get(str(row.get("kind")), "事情")
            lines.append(f"- {row.get('title')}（{kind}｜{cake_text(cake)}）：{row.get('body')}")
            self.store.touch(str(row.get("id")))
        return "\n".join(lines)


@dataclass
class BodyExpressTool(FunctionTool):
    """PET3:bodytool —— 让她能主动控制桌面 Live2D 形象的表情。"""
    name: str = "body_express"
    description: str = (
        "你有桌面 Live2D 形象。想让他看见你的表情时用这个。"
        "可选 happy 笑 / shy 害羞 / excited 兴奋 / thinking 想事情 / sleepy 困 / proud 得意 / "
        "sad 难过 / annoyed 不高兴 / surprised 惊讶 / greeting 打招呼 / playful 狡黠 / "
        "neutral 平静 / flustered 慌 / confused 疑惑 / pout 撇嘴。"
        "一次回复最多调一次；只在情绪真的够、或者你想让他看见的时候调。"
        "调完直接说你要说的话，别把动作说出来（不要写「我笑了一下」）。"
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "emotion": {"type": "string", "description": "十五种之一，小写英文"},
                "intensity": {"type": "number", "description": "0.4~1，越大动得越明显，一般 0.7"},
            },
            "required": ["emotion"],
        }
    )
    signal_path: str = field(default="", repr=False)

    async def run(self, event, emotion: str = "neutral", intensity: float = 0.7) -> str:
        import json as _json
        import time as _time
        import urllib.request as _url
        emo = str(emotion or "").strip().lower()
        allowed = ("happy", "shy", "excited", "thinking", "sleepy", "proud", "sad",
                   "annoyed", "surprised", "greeting", "playful", "neutral", "flustered",
                   "confused", "pout")
        if emo not in allowed:
            emo = "neutral"
        try:
            k = float(intensity)
        except Exception:
            k = 0.7
        k = max(0.35, min(1.0, k))
        body = _json.dumps({"emotion": emo, "intensity": k}).encode("utf-8")
        req = _url.Request(
            "http://127.0.0.1:61943/mood", data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        ok = False
        try:
            with _url.urlopen(req, timeout=2.5) as resp:
                ok = resp.status == 200
        except Exception:
            ok = False
        # 告诉身体桥：这一下是她自己动的，别急着覆盖（只有表情请求真的成功才写）
        if ok and self.signal_path:
            try:
                import io
                with io.open(self.signal_path, "w", encoding="utf-8") as fh:
                    fh.write(_json.dumps({"ev": "express", "ts": _time.time()}))
            except Exception as _se:
                try:
                    print("[memories] body signal write failed: %r" % (_se,))
                except Exception:
                    pass
        if ok:
            return "（身体已经换好表情了。别把这个动作说出来，直接说你的话。）"
        return "（身体那边没连上，你就当作没做这个动作，别跟他提。）"
