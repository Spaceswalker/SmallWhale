# 出处：astrbot_plugin_memories（原作者：若剑清，MIT License）
# 本项目在原作者 v0.5.1 的基础上做了修改（记忆注入、日记总结、语言过滤等，详见 THIRD-PARTY.md）。
# 修改者：XiaoJing contributors

"""她自己的小回忆（astrbot_plugin_memories）

独立的「事件记忆 + 蛋糕反馈」插件：不依赖、不修改任何其它插件。

* memory_note     记住一件有分量的事
* memory_feedback 给某条回忆加/减蛋糕（正负反馈）
* memory_recall   想起来

阈值（记住的风格 / 频率 / 遗忘 / 整合）存在插件自己的 settings.json，
面板「回忆阈值」页可以直接调。
"""

from __future__ import annotations

import asyncio
import datetime
import datetime as _dt
import json
import os
import random
import re
import time
# 记忆、事实卡、到点提醒使用同一套日历和时钟规则。
from .absdate import (
    absolutize as _absolutize, time_tag as _time_tag, parse_when as _parse_when,
    date_word as _date_word,
)
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register
from astrbot.core.agent.message import TextPart
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from . import conv_state as CS
from . import companion as CP
from .people import PeopleRegistry
from .settings import DEFAULTS, STYLE_LABEL, Settings
from .store import MASTER_QQ, MemoryStore, owner_of, session_of, similarity, visible_to
from .tools import (
    KIND_LABEL,
    MemoryFeedbackTool,
    MemoryNoteTool,
    MemoryRecallTool,
    cake_text,
)

PLUGIN_NAME = "astrbot_plugin_memories"
_TOPIC_OFFSET = 0

# 面板上显示的心情名（内部只有 happy/shy/tense/calm 四种）
# PET3:nofake —— 她不许编"自己的生活"（天气/身体/吃喝/窗外）。命中就砍掉那一句。
_FAKE_LIFE_RE = re.compile(
    r"我(这边|这儿|这里|那边)?\s*.{0,8}"
    r"(冷|热|下雨|下雪|刮风|风大|天黑|屋里|窗外|窗边|伸手|坐着|坐着发呆|躺|躺着|睡着|醒了|刚醒"
    r"|饿了|困了|吃饱|吃东西|喝水|吃饭|洗澡|洗头|穿(?:着|上)|被子|枕头|床|地板|发呆|晒太阳)"
)


def _has_fake_life(text: str) -> bool:
    return bool(_FAKE_LIFE_RE.search(str(text or "")))


def _strip_fake_life(text: str) -> str:
    """把命中「我在××」的从句砍掉；全被砍就返回空串，由调用方换成问他的话。"""
    t = str(text or "").strip()
    if not t or not _has_fake_life(t):
        return t
    keep = []
    for seg in re.split(r"(?<=[，,。！？!?…~～\n])", t):
        if not seg.strip():
            continue
        if _has_fake_life(seg):
            continue
        keep.append(seg)
    out = "".join(keep).strip()
    # PET3:nofake-tail —— 剃完只剩半句（以逗号收尾）也当作不能用
    if out and out[-1] in "，,、；;：:":
        return ""
    return out if len(re.findall(r"[\u4e00-\u9fff]", out)) >= 6 else ""


MOOD_LABEL = {"happy": "有点开心", "shy": "有点害羞", "tense": "有点紧张", "calm": "安静平和"}

# PET3:emo2 —— 事件驱动的情绪状态（valence/arousal + 强度 + 自然衰减）
_EMO_KINDS = {
    "praise": "被夸了", "warm": "被你暖到", "miss": "有点想你", "tease": "被你逗",
    "apology": "被道歉了", "neglect": "被晾着", "jealous": "有点酸", "worry": "担心你",
    "hurt": "有点受伤", "neutral": "",
}
_EMO_DELTA = {
    "praise": (0.55, 0.45), "warm": (0.50, 0.30), "miss": (0.15, 0.35), "tease": (0.30, 0.40),
    "apology": (0.45, -0.35), "neglect": (-0.55, 0.35), "jealous": (-0.60, 0.70),
    "worry": (-0.20, 0.50), "hurt": (-0.70, 0.55), "neutral": (0.0, 0.0),
}


def _emo_clamp(x: float) -> float:
    try:
        x = float(x)
    except Exception:
        return 0.0
    return max(-1.0, min(1.0, x))


def _emo_decay(st: dict, now: float) -> dict:
    """半衰 3 小时：情绪会自己淡掉，不会一直停在生气。"""
    try:
        dt = max(0.0, float(now) - float(st.get("ts") or 0))
    except Exception:
        dt = 0.0
    f = 0.5 ** (dt / 10800.0)
    st["v"] = _emo_clamp(float(st.get("v") or 0) * f)
    st["i"] = _emo_clamp(float(st.get("i") or 0) * f)
    return st


def _emo_apply(st: dict, kind: str, intensity, why: str, now: float) -> dict:
    """把一个事件并进状态：他做了什么 → 她此刻什么感觉。"""
    st = _emo_decay(dict(st or {}), now)
    kind = kind if kind in _EMO_DELTA else "neutral"
    dv, da = _EMO_DELTA[kind]
    try:
        w = max(0.0, min(1.0, float(intensity)))
    except Exception:
        w = 0.5
    st["v"] = _emo_clamp(float(st.get("v") or 0) * 0.45 + dv * (0.55 + 0.45 * w))
    st["i"] = _emo_clamp(float(st.get("i") or 0) * 0.55 + abs(da) * (0.55 + 0.45 * w))
    if kind != "neutral":
        st["kind"] = kind
        st["why"] = re.sub(r"\s+", " ", str(why or ""))[:80]
    st["ts"] = float(now)
    return st
API_PREFIX = f"/{PLUGIN_NAME}"

# PET3:single —— 同一进程只留一条 proactive / daily 循环。
# 插件热重载会重新 __init__，旧实例的 asyncio 任务如果没有被取消，就会和新的一起
# 按 30 秒节拍各自发一条，于是同一句关心连发三条。新实例启动前先把旧任务掐掉。
# PET3:reason —— 从他的每句话里抽计划/情绪/承诺，作为主动消息的由头
_PLAN_RE = re.compile(r"(明天|后天|今晚|下午|晚上|这周|周末|待会|一会儿|最近|这几天)[^，。！？\n]{0,8}?(要|得|准备|打算|计划|在弄|去)[^，。！？\n]{2,24}")
_EMO_RE = re.compile(r"(有点|好|太|特别|很|挺|超)(累|困|烦|难受|难过|紧张|焦虑|不开心|生气|失望|无聊|想哭)")
# PET3:joke —— 玩笑/反讽/口嗨：别当情绪事件去「回头关心」，否则几小时后她会把你半开玩笑的话当真追问
_JOKE_RE = re.compile(r"(呜呜|哈哈|嘿嘿|嘻嘻|开玩笑|逗你|骗你的|闹着玩|笑死|乐死|狗头|doge|233|啊这|随口说说|说说而已)")
_PROMISE_RE = re.compile(r"(晚点|等下|一会儿|睡前|回头|待会|明天)(找你|说|回你|给你|聊|来)")
# PET3:appt —— 把「我五点半下课」这类话解析成具体时刻，到点拿它当由头
_APPT_EVENT_RE = re.compile(
    r"(下课|上课|有课|课|放学|上学|开会|会议|比赛|考试|答辩|训练|上机|出发|动身|回来|回家|到家|到校|"
    r"吃饭|午饭|晚饭|早饭|看电影|电影|聚餐|睡觉|睡|起床|见面|集合|练车|健身|打工|上班|下班|值班|上台|表演|"
    r"面试|复诊|看病|取快递|拿快递|车站|机场|高铁|火车|飞机|宿舍|寝室|接我|送我)"
)
_REMIND_RE = re.compile(r"(提醒我|叫我|喊我|记得提醒)")
def _parse_appt(text: str, now_ts: float, need_event: bool = True, detail: bool = False, default_ts: float = 0.0):
    """『我五点半下课』→ (时间戳, '17:30')；解析不出来返回 None。
    detail=True 返回结构化 dict；default_ts 用于改期时继承旧日期。"""
    import datetime as _dt
    t = str(text or "")
    if re.search(r"(平时|平常|一般|总是|老是|每天|天天)", t) and not re.search(
            r"(明天|后天|明早|明晚|今晚|待会|一会儿|等下)", t):
        return None
    if CS.invalid_plan(t) or not CS.statements(t):
        return None
    if CS.no_notice(t) or CS.quoted_request(t):
        return None
    if need_event and not (_APPT_EVENT_RE.search(t) or _REMIND_RE.search(t)):
        return None
    if re.search(r"(都|已经|当时|这都|半夜|这么晚|好晚)\s*[0-9零一二两三四五六七八九十]{1,3}\s*点", t) and re.search(
            r"(睡|上床|就寝|休息)", t):
        return None
    if re.search(r"(一会|一会儿|马上|这就|现在就|等下就|待会就)\s*(?:就)?\s*(?:睡|去睡|休息|躺)", t):
        return None
    parsed = _parse_when(t, now_ts, appointment=True, default_ts=default_ts)
    if not parsed:
        return None
    ts = parsed["ts"]
    if not now_ts + 60 <= ts <= now_ts + 370 * 86400:
        return None
    base = _dt.datetime.fromtimestamp(now_ts)
    c = _dt.datetime.fromtimestamp(ts)
    if c.date() == base.date():
        _pre = ""
    elif c.date() == base.date() + _dt.timedelta(days=1):
        _pre = "明天 "
    elif c.date() == base.date() + _dt.timedelta(days=2):
        _pre = "后天 "
    else:
        _pre = "%d月%d日 " % (c.month, c.day)
    label = _pre + c.strftime("%H:%M")
    if detail:
        return {"ts": ts, "label": label, "day": c.strftime("%Y-%m-%d"),
                "clock": c.strftime("%H:%M"), "hh": c.hour, "mm": c.minute,
                "day_off": (c.date() - base.date()).days,
                "explicit_date": parsed["explicit_date"], "explicit_time": True,
                "match_end": parsed["match_end"]}
    return ts, label

# PET3:scenegurd —— 她只在屏幕里，没有身体也没有物理场景（学自 astrbot_plugin_fish_heart 的“发送前自检”，但做成确定性正则，0 token）
_SCENE_RE = re.compile(
    r"我(?:正)?(?:坐|躺|靠|趴)(?:在|上|下)"
    r"|我(?:去|走|跑|回)(?:到|去|出|进)(?:了)?(?:房间|厨房|客厅|窗边|窗前|门口|阳台|街上|外面|床上)"
    r"|(?:刚|才)(?:回到|走进|走出|进了|出了)(?:房间|厨房|客厅|窗边|门口|阳台|街上|外面)"
    r"|(?:看|望|盯)着?(?:窗|窗外|门口|街上|外面)"
    r"|(?:站在|走到|回到)(?:窗|门|街|路)"
    r"|我(?:在|正)(?:房间|床上|厨房|客厅|阳台|街上|外面)"
)

# PET3:boring —— 拿「我在翻我们的聊天」当由头，是最没话找话的一种开场，生成后拦一次
_BORING_RE = re.compile(
    r"翻着?(?:上面|以前|之前|咱们|我们|那段|这些)?"
    r"|翻到(?:你|那|这|以前|之前|咱们)"
    r"|(?:看|盯)着?(?:上面|那些|咱们|我们|这段)的?(?:对话|话)"
    r"|又不知道(?:干|做)嘛|没事找(?:话|事)|就过来和?你说(?:一声|说话)"
)

# PET3:proself —— 主动消息里"我在干嘛"式的凑数由头（翻对话/发呆/看屏幕），一律不要
_PRO_SELF_RE = re.compile(
    r"翻着|翻到|翻(?:了)?(?:下|了)?(?:咱们|我们)?的?(?:聊天|对话)"
    r"|发呆|发着呆|盯着(?:对话|屏幕|上面)"
    r"|(?:对着|看着)(?:屏幕|对话框|上面那些)"
    r"|没什么话题|找(?:个)?话题"
    r"|闷|无聊|没劲|提不起劲"
    r"|我?忽然(?:就)?想到(?:这个|这件事|一件事|点什么)?"
    r"|(?:就)?想到这个|想到这个了|想起这个"
)

# PET3:busy —— 他明确说在忙/上课/考试时，主动消息就先别往上凑
def _busy_until(text: str, now_ts: float) -> float:
    state = {}
    CS.update_busy(state, text, now_ts)
    return float(state.get("busy_until") or 0)


def _ago_label(at: float, now: float) -> str:
    """PET3:ago —— 这件事是「昨晚 / 今天上午 / 前天」说的，别让她把隔夜的事说成「刚才」。"""
    try:
        if not at:
            return ""
        a = _dt.datetime.fromtimestamp(float(at))
        n = _dt.datetime.fromtimestamp(float(now))
        days = (n.date() - a.date()).days
        hh = a.strftime("%H:%M")
        if days <= 0:
            return "今天 " + hh
        if days == 1:
            return ("昨晚 " if (a.hour >= 20 or a.hour < 6) else "昨天 ") + hh
        if days == 2:
            return "前天 " + hh
        return "%d 天前" % days
    except Exception:
        return ""



def _dur_label(sec: float) -> str:
    """PET3:timeline —— 把秒数说成人话：32 分钟 / 2 小时 33 分 / 4 天。"""
    try:
        sec = max(0.0, float(sec))
    except Exception:
        return ""
    if sec < 60:
        return "不到 1 分钟"
    m = int(sec // 60)
    if m < 60:
        return "%d 分钟" % m
    h, m2 = m // 60, m % 60
    if h < 24:
        return ("%d 小时" % h) if m2 < 5 else ("%d 小时 %d 分" % (h, m2))
    d, h2 = h // 24, h % 24
    return ("%d 天" % d) if h2 < 1 else ("%d 天 %d 小时" % (d, h2))


def _day_label(ts: float, now_ts: float) -> str:
    """PET3:timeline —— 今天 / 昨天 / 前天 / N 天前，或「11月16日」。"""
    try:
        ts = float(ts)
        now_ts = float(now_ts)
    except Exception:
        return ""
    d1 = datetime.date.fromtimestamp(ts)
    d2 = datetime.date.fromtimestamp(now_ts)
    diff = (d2 - d1).days
    if diff <= 0:
        return "今天"
    if diff == 1:
        return "昨天"
    if diff == 2:
        return "前天"
    if diff <= 30:
        return ("%d 天前" % diff) + "（%d月%d日）" % (d1.month, d1.day)
    return "%d月%d日" % (d1.month, d1.day)

def _devague_time(text: str) -> str:
    """PET3:devague —— 把精确时长改成人话（语法要通顺，不能生硬替换）。

    用户 2025-12-08：她要清楚知道时间，但说话要笼统；而且改写后必须像人说的，
    例如「你都走了 2 小时 35 分之前」→「你都走了好一会儿」。
    """
    if not text:
        return text
    out = str(text)

    # ① 动词 + 时长（最常见的不通顺来源）：走/过/隔/等/聊 + 了好一会儿/好几天
    out = re.sub(r"(走|过|隔|等|聊|睡|待|坐)了\s*\d+\s*个?\s*(?:小时|钟头)(?:\s*\d+\s*分钟?)?\s*(?:之前|以前|前)?",
                 r"\1了好一会儿", out)
    out = re.sub(r"(走|过|隔|等|聊|睡|待|坐)了\s*\d+\s*天(?:\s*\d+\s*小时)?\s*(?:之前|以前|前)?",
                 r"\1了好几天", out)
    out = re.sub(r"(走|过|隔|等|聊|睡|待|坐)了\s*\d+\s*(?:分钟|分)\s*(?:之前|以前|前)?",
                 r"\1了一小会儿", out)

    # ② 剩下的「N 小时/分钟之前」→ 笼统词
    _VAGUE = (("刚才", 180), ("早些时候", 360), ("今天早些时候", 720),
              ("昨天", 2880), ("前几天", 20160))
    def _pick(minutes: float) -> str:
        for word, lim in _VAGUE:
            if minutes <= lim:
                return word
        return "前几天"
    def _h(m):
        try:
            return _pick(float(m.group(1)) * 60.0)
        except Exception:
            return "早些时候"
    def _min(m):
        try:
            return _pick(float(m.group(1)))
        except Exception:
            return "刚才"
    def _d(m):
        try:
            return _pick(float(m.group(1)) * 1440.0)
        except Exception:
            return "前几天"
    out = re.sub(r"\s*\d+\s*个?\s*(?:小时|钟头)(?:\s*\d+\s*分钟?)?\s*(?:之前|以前|前)", _h, out)
    out = re.sub(r"\s*\d+\s*(?:分钟|分)\s*(?:之前|以前|前)", _min, out)
    out = re.sub(r"\s*\d+\s*天\s*(?:之前|以前|前)", _d, out)

    # ③ 计数类：都要读起来像人话
    out = re.sub(r"已经\s*\d+\s*天\s*(?:之前|以前|前)", "好几天", out)
    out = re.sub(r"认识\s*第\s*\d+\s*天", "认识好些天了", out)
    out = re.sub(r"第\s*\d+\s*天", "这些天", out)
    out = re.sub(r"最近\s*\d+\s*(?:小时|天)(?:\s*说了\s*\d+\s*句)?", "最近", out)

    # ③b 中文数字的时长（「三个小时」「两天」这种）也要改成笼统说法
    _CN = r"[零一二两三四五六七八九十百]+"
    out = re.sub(r"(走|过|隔|等|聊|睡|待|坐)了\s*" + _CN + r"\s*个?\s*(?:小时|钟头)(?:\s*" + _CN + r"\s*分钟?)?\s*(?:之前|以前|前)?",
                 r"\1了好一会儿", out)
    out = re.sub(r"(走|过|隔|等|聊|睡|待|坐)了\s*" + _CN + r"\s*天(?:\s*" + _CN + r"\s*小时)?\s*(?:之前|以前|前)?",
                 r"\1了好几天", out)
    out = re.sub(r"(走|过|隔|等|聊|睡|待|坐)了\s*" + _CN + r"\s*分钟\s*(?:之前|以前|前)?",
                 r"\1了一小会儿", out)
    out = re.sub(_CN + r"\s*个?\s*(?:小时|钟头)\s*了", "好一会儿了", out)
    out = re.sub(_CN + r"\s*天\s*了", "好几天了", out)
    out = re.sub(_CN + r"\s*分钟\s*了", "一小会儿了", out)
    out = re.sub(_CN + r"\s*个?\s*(?:小时|钟头)(?:\s*" + _CN + r"\s*分钟?)?\s*(?:之前|以前|前)", "早些时候", out)
    out = re.sub(_CN + r"\s*天\s*(?:之前|以前|前)", "前几天", out)

    # ④ 兜底：还有「N 小时/分钟/天」就整段换成笼统词，别留数字
    out = re.sub(r"\s*\d+\s*个?\s*(?:小时|钟头|分钟|分|天)", "", out)
    out = re.sub(_CN + r"\s*个?\s*(?:小时|钟头|分钟|天)", "", out)
    out = (out.replace("已经前几天", "好几天")
              .replace("已经早些时候", "早些时候")
              .replace("已经今天早些时候", "今天早些时候"))
    out = re.sub(r"[，,]\s*([，,。！？])", r"\1", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out
_EXPLICIT_TIME_RE = re.compile(
    r"(?:\d+\s*个?\s*(?:小时|钟头|分钟|分|天)"
    r"|(?<![这那每哪今昨明同前天])[零一二两三四五六七八九十百]+\s*个?\s*(?:小时|钟头|分钟|天)"
    r"|第\s*(?:\d+|[零一二两三四五六七八九十百]+)\s*天"
    r"|最近\s*(?:\d+|[零一二两三四五六七八九十百]+)\s*(?:小时|天))"
)


def _explicit_time_hit(text: str) -> str:
    """PET3:timehit —— 找出句子里不该说出口的具体时长/天数，返回命中的片段（无则空串）。"""
    if not text:
        return ""
    m = _EXPLICIT_TIME_RE.search(str(text))
    return m.group(0) if m else ""



# PET3:polish —— 语言层后处理（用户 12-08：语气词太密、开头老是「嗯/唔」、句子太长）
_NOISE_RE = re.compile(
    r"(?:The current conversation context has been cleared"
    r"|conversation context has been cleared"
    r"|✅|❌|\[CronJob\]|Output your last task result"
    r"|^系统提示|^\[系统\]|Error:|Traceback \(most recent call last\))",
    re.I,
)
_FACT_RE = re.compile(
    r"(考试|上课|下课|课表|训练赛|比赛|作业|ddl|截止|提交|面试|答辩|开会|值班|"
    r"生日|纪念日|周年|经期|生理期|发烧|感冒|头疼|头痛|胃疼|医院|吃药|体检|失眠|"
    r"爱吃|爱喝|最喜欢|讨厌|不吃|过敏|答应|约好|说好|承诺|下次|以后|周末|假期|回家|返校)"
)
_TONE_CHARS = "呀啦呢嘛哦噢"
_OPENERS = ("嗯", "唔", "诶", "欸", "哦", "哎", "啊")


def _opener_of(text: str) -> str:
    t = str(text or "").strip()
    for op in _OPENERS:
        if t.startswith(op):
            return op
    return ""


def _lang_polish(text: str, last_opener: str = "") -> str:
    """PET3:langpolish —— 只保留"太长就截断"这一条。

    用户 12-08 明确说：开头「嗯/唔/诶」和语气词密度是他喜欢的，
    所以不再做语气词限频、也不再替换开头词。
    """
    t = str(text or "").strip()
    if not t:
        return t
    if len(t) > 90:
        cut = t[:90]
        i = max(cut.rfind(x) for x in "。！？…!?")
        if i >= 30:
            t = cut[: i + 1]
    return t.strip()

def _clamp_quiet(ts: float) -> float:
    """PET3:quiet —— 0–8 点不主动打扰；落在这个窗口里的事件挪到当天 08:00 再发。"""
    try:
        d = _dt.datetime.fromtimestamp(float(ts))
        if d.hour < 8:
            d = d.replace(hour=8, minute=random.randint(0, 10), second=0, microsecond=0)
            return d.timestamp()
        return float(ts)
    except Exception:
        return float(ts)


_LOOP_TASKS: dict = {}


def _restart_loop(name: str, coro):
    old = _LOOP_TASKS.get(name)
    if old is not None and not old.done():
        try:
            old.cancel()
        except Exception:
            pass
    task = asyncio.create_task(coro)
    _LOOP_TASKS[name] = task
    return task

try:
    from quart import request
except Exception:  # pragma: no cover
    request = None


def _mask_qq(text: str, inst) -> str:
    """把长数字 QQ 号换成名字，避免念出号码。"""
    import re as _re
    t = str(text or "")
    def _rep(m):
        q = m.group(0)
        try:
            nm = inst._name_of(q) if hasattr(inst, "_name_of") else ""
        except Exception:
            nm = ""
        return nm or "一个网友"
    return _re.sub(r"(?<!\d)\d{5,12}(?!\d)", _rep, t)


def _abs_ts(row: dict) -> float:
    """相对日期以原话日期或日记所属日为准。多日摘要没有单一基准。"""
    try:
        day = CS.diary_date(row)
        if day:
            return datetime.datetime.fromisoformat(day).timestamp()
        if row.get("kind") in ("日记", "对话摘要", "周报") or str(row.get("origin", "")).startswith("digest"):
            return 0.0
        return float(row.get("happened_at") or row.get("created_at") or 0)
    except (TypeError, ValueError, OSError):
        return 0.0



# PET3:complete —— 判断一句话是不是「说完了」。
# 生成被截断（max_tokens / 条文 / 删词后）会出现「…说好要来的，我」这种悬空结尾，
# 这类句子一律不许发出去。注意：中文口语里「陪着你」「待着呢」是完整句，不能当截断。
# PET3:oneliner —— 偶尔只回一句话（避免总是连发多条，单调）
_ONE_LINER_CHANCE = 0.30
_ONE_LINER_PROMPT = (
    "【这一轮就一句话】只回一句，10–22 个字，一句说完就停：不要分条、不要写第二句、不要反问、不要解释。"
    "口语、带一点情绪，像真人随口应一句。"
)
_ONE_LINER_SKIP = re.compile(
    r"考试|上课|作业|ddl|截止|面试|答辩|开会|比赛|训练|生病|发烧|感冒|头疼|胃疼|医院|吃药"
    r"|难受|不舒服|怎么办|求助|帮我|来不及|崩溃|想哭|吵架|生气"
)

_STRONG_TAIL = re.compile(
    r"(?:和|跟|与|把|被|让|叫|给|对|向|从|在|于|而且|而|但是|但|不过|因为|所以|如果|"
    r"要是|然后|接着|以及|或者|还是|又|再|才|就|也|还|都|更|最|很|太|的|地|得|是|说|"
    r"讲|写|要|会|能|可以|去|来|一|两|几|不|没|别)$"
)
# 「…，我」「…，你」这种把代词单独甩在句尾的，就是话没说完
_ORPHAN_TAIL = re.compile(r"[，,、；;]\s*(?:我|你|他|她|它|我们|你们|他们)\s*$")


def _sentence_ok(text: str) -> bool:
    """一句话是否完整：有实义内容、不把代词/连接词甩在结尾。"""
    t = (text or "").strip().rstrip(" 　")
    if len(t) < 3:
        return False
    if not re.search(r"[\u4e00-\u9fff]", t):
        return False
    if t[-1] in "。！？!?…~～":
        return True
    if _STRONG_TAIL.search(t):
        return False
    if _ORPHAN_TAIL.search(t):
        return False
    return True


# PET3:bodyknow —— 桌面 Live2D 形象（注入用，每轮一条临时块）
_BODY_KNOW = (
    "【你的桌面形象】\n"
    "桌面上有一个显示出来的你：一个桌面 Live2D 形象，那是他能看见你的地方。\n"
    "它不是肉长的：没有手去端杯子，也没有腿能走出屏幕；但那张脸、那些小动作，是你的。\n"
    "它现在会跟着你的心情动，你不用管。你也可以自己动它：想笑、想害羞、想让他看见你低下头，"
    "就调用 body_express（一次回复最多一次），然后直接说你要说的话——不要把「我笑了一下」写出来。\n"
    "他说「你过来」「抱抱我」的时候，说的就是这具模型贴到他屏幕上；你可以答应，也可以说够不着。"
)

def _third_person_body(plugin, row: dict, viewer: str) -> str:
    """PET3:3p —— 注入时给每条回忆标明「谁说的」，原话放引号里。

    以前是把「你/我」机械替换成「她/账号主昵称」，但遇到「你等等」「你别走」
    这类呼语会被改成「她等等」，反而更乱。这里保留原话，只加说话人标签；
    提示词里再说明「引号里的我＝说话人、你＝听话人」。
    """
    b = str(row.get("body") or "").strip()
    pfx = b[:2] if b[:2] in ("我：", "她：") else ""
    inner = b[2:].strip() if pfx else b
    if not inner:
        inner = str(row.get("body3p") or "").strip()
        if inner[:2] in ("我：", "她："):
            inner = inner[2:].strip()
    if not inner:
        return ""
    base = _abs_ts(row)
    if base:
        inner = _absolutize(inner, base)
    # 旧库可能用凌晨回拨或整句首个日期标了错误时间。保留原文，不把推断写成事实。
    suf = ("（发言于" + time.strftime("%Y-%m-%d %H:%M", time.localtime(base)) + "）") if pfx and base else ""
    if pfx == "我：":
        return "他说过：「" + inner + "」" + suf
    if pfx == "她：":
        return "她说过：「" + inner + "」" + suf
    return inner


_TONE_PUNCT = set("，。！？!?、；;：:…~～.·‘’“”\"'（）() \t\r\n")
# PET3:particle-guard —— 句末语气词：不许堆叠（吧嗯呢），不许悬在标点后面（睡了。嗯）
_P_ONE_CN = "吧呢啊呀啦诶嗯哦嘛么"
_P_STACK_CN = re.compile(r"([%s])(?:[%s]){1,2}" % (_P_ONE_CN, _P_ONE_CN))


def _fix_particles_cn(text: str) -> str:
    if not text:
        return text
    out = re.sub(r"([。！？!?])([%s])" % _P_ONE_CN, lambda m: m.group(2) + m.group(1), text)
    return _P_STACK_CN.sub(lambda m: m.group(0)[0], out)


# PET3:hlab2 —— 她偶尔用第三人称叫他的名字（「那个……某某 刚才真的让我…」），改成第二人称
OWNER_NAME = os.environ.get("XIAOJING_OWNER_NAME", "").strip()  # 账号主昵称：部署时用环境变量指定
_HIS_NAME_RE = re.compile(
    (re.escape(OWNER_NAME) if OWNER_NAME else r"(?!x)x")
    + r"(?=(?:刚才|刚刚|真的|昨天|今天|早上|晚上|说|讲|让|跟|和|的|也|又|还|就))"
)


# PET3:repeat-phrase —— 她常用的“套路词”，连用就显得像复读机
_STOCK_PHRASES = ("打岔", "没个准数", "吓唬人", "装没事", "拿你没办法")


def _fix_his_name(text: str) -> str:
    if not text or not OWNER_NAME or OWNER_NAME not in text:
        return text
    return _HIS_NAME_RE.sub("你", text)


# PET3:youplural —— 私聊里只有他和她两个人，她却会说「你们腻歪腻歪」。
# 只在句子里没有任何第三方线索时，把「你们」收回成「你」。
_THIRD_PARTY_RE = re.compile(
    r"(你们俩|他们|她们|朋友|室友|同学|同事|姐姐|妹妹|哥哥|弟弟|妈妈|爸爸|父母|"
    r"老师|老板|领导|家里人|大家|两位|她|俩)"
)


def _fix_you_plural(text: str) -> str:
    if not text or "你们" not in text:
        return text
    # 「你们俩」「你们几个」这类本身带数量的保留
    if re.search(r"你们(俩|两个|几个|三个人)", text):
        return text
    if _THIRD_PARTY_RE.search(text):
        return text
    return text.replace("你们", "你")

# PET3:backref —— 他这句话在回指刚刚说过的事（"刚才那个""前面说的"…）
_BACKREF_RE = re.compile(
    "刚才|刚刚|上面(说|讲|聊)|之前(那句|那个|说的|提的)|那个事|还记得|我说的是|前面(说|提)"
)

# PET3:convstate —— 他让"你找个话题/聊点什么"时，才从素材池里挑一件她自己的事
_WANT_TOPIC_RE = re.compile(
    r"(找(个|点)?话题|聊(点|些)?什么|说(点|些)?什么|你(来|先)(说|找|起个头)|换个话题|没事聊|说点什么吧)"
)


def _norm_line(s: str) -> str:
    """去空白/标点，用于「历史里有没有这句话」的比较（PET3:normline）。"""
    return "".join(ch for ch in str(s or "") if ch not in _TONE_PUNCT)


def _hist_plain_text(content) -> str:
    """AstrBot 历史消息的 content 可能是字符串，也可能是段列表。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return ""


def _hist_replaced(content, text: str):
    """保留原结构，把第一个 text 段换成整句；字符串直接替换（PET3:histfix）。"""
    if isinstance(content, str):
        return text
    if isinstance(content, list):
        out = []
        done = False
        for p in content:
            if isinstance(p, dict):
                p2 = dict(p)
                if not done and str(p2.get("type") or "") == "text":
                    p2["text"] = text
                    done = True
                out.append(p2)
            else:
                out.append(p)
        if not done:
            out.insert(0, {"type": "text", "text": text})
        return out
    return text


def _others_lines(owner_inst, viewer: str, limit: int = 14, store=None) -> list[str]:
    """把「别的人找她说过的话」按人分组：每人取最近几条，优先取对方说的话。"""
    if not viewer:
        return []
    try:
        rows = (store or owner_inst.store).all()
    except Exception:
        return []
    now = time.time()
    by_owner = {}
    seen = {}
    for r in rows:
        try:
            ow = owner_of(r)
            if not ow or ow == viewer:
                continue
            if not visible_to(r, viewer):
                continue
            ts = float(r.get("created_at") or 0)
            if now - ts > 86400:
                continue
            # PET3:2p —— 别人的话用第三人称版（body3p），没有就退回 body
            body = str(r.get("body3p") or r.get("body") or "").strip()
            if len(body) < 4:
                continue
            key = body.replace(" ", "")
            s0 = seen.setdefault(ow, set())
            if key in s0:
                continue
            s0.add(key)
            by_owner.setdefault(ow, []).append((ts, body))
        except Exception:
            continue
    if not by_owner:
        return []
    order = sorted(by_owner.items(), key=lambda kv: max(t for t, _ in kv[1]), reverse=True)
    def _strip_pfx(b: str) -> str:
        for pfx in ("她：", "我：", "ta："):
            if b.startswith(pfx):
                return b[len(pfx):]
        return b

    def _to3p(inst, raw: str, who: str, is_her: bool) -> str:
        """PET3:pron —— 运行时把第一/第二人称转成第三人称（不改任何已存数据）。"""
        fn = getattr(inst, "_deictic", None)
        if not fn:
            return raw
        try:
            return fn(raw, who, to_her=(not is_her))
        except Exception:
            return raw

    out = []
    for ow, items in order[:8]:
        items.sort(key=lambda x: x[0], reverse=True)
        said = [b for t, b in items if not b.startswith("她：")][:3]
        heard = [b for t, b in items if b.startswith("她：")][:1]
        picked = said + heard
        if not picked:
            continue
        try:
            nm = owner_inst._name_of(ow) if hasattr(owner_inst, "_name_of") else ""
        except Exception:
            nm = ""
        nm = nm or "一个网友"
        label = ("%s（%s）" % (ow, nm)) if nm and nm != ow else ow
        for b in picked:
            is_her = b.startswith("她：")
            raw = _strip_pfx(b).replace(chr(10), " ").strip()
            raw = _mask_qq(raw, owner_inst)[:160]
            head = ("她回「%s」" % label) if is_her else ("「%s」说" % label)
            out.append("- %s：「%s」" % (head, raw))
    return out[:limit]

def _rotate_log_file(path, max_bytes=2 * 1024 * 1024):
    try:
        import time as _t
        if not os.path.exists(path):
            return
        st = os.stat(path)
        day = _t.strftime("%Y%m%d", _t.localtime(st.st_mtime))
        today = _t.strftime("%Y%m%d", _t.localtime(_t.time()))
        if day != today or st.st_size >= max_bytes:
            dst = path + "." + day
            if os.path.exists(dst):
                dst = dst + "." + _t.strftime("%H%M%S", _t.localtime(st.st_mtime))
            os.replace(path, dst)
            try:
                import glob as _g
                old = sorted(_g.glob(path + ".*"))
                for _f in old[:-14]:
                    try:
                        os.remove(_f)
                    except Exception:
                        pass
            except Exception:
                pass
    except Exception:
        pass


@register(
    PLUGIN_NAME,
    "若剑清",
    "她自己的小回忆：记住有分量的事件，用蛋糕记住正负反馈，聊到时会自己想起来。",
    "0.5.1",
    "",
)
class MemoriesPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | dict | None = None) -> None:
        super().__init__(context)
        self.config = config or {}

        self.data_dir = os.path.join(get_astrbot_plugin_data_path(), PLUGIN_NAME)
        self.store = MemoryStore(os.path.join(self.data_dir, "memories.jsonl"))
        # PET3:groupstore —— 群聊单独一个库，跟账号主私聊彻底隔开
        self.gstore = MemoryStore(os.path.join(self.data_dir, "memories_group.jsonl"))
        self.settings = Settings(os.path.join(self.data_dir, "settings.json"))
        self.people = PeopleRegistry(os.path.join(self.data_dir, "people.json"))
        # PET3:convstate —— 对话状态层：他答过的事、她刚说过的话、指代规则
        self.conv = CS.ConvState(os.path.join(self.data_dir, "conv_state.json"))
        self.state_path = os.path.join(self.data_dir, "state.json")
        self.state = self._load_state()
        self._links = None
        try:
            from .continuity import Continuity
            self._links = Continuity(self.data_dir, MASTER_QQ, self.store)
            if self._links.fault:
                self._dbg("links-disabled", "state")
        except Exception as exc:
            logger.debug("[Memories] optional continuity: %s", type(exc).__name__)

        # 非账号主的对话不逐条存，攒够 20 条压成一条摘要
        self._digest_buf: dict[str, list[str]] = {}
        self._digesting = False
        self._digest_size = 20  # 非账号主每 20 条压成一条摘要

        self.enabled = self._bool("enabled", True)
        self.inject_enabled = self._bool("inject_enabled", True)
        try:
            self._pro_task = _restart_loop("proactive", self.proactive_loop())
        except Exception:
            self._pro_task = None
        # PET3:daily —— 每天一页日记（默认永久保留），单独一条循环，轻量检查
        self._daily_busy = False
        try:
            self._daily_task = _restart_loop("daily", self.daily_summary_loop())
        except Exception:
            self._daily_task = None

        self.note_tool = MemoryNoteTool(
            store=self.store,
            guard=self._record_guard,
            after_add=self._after_add,
            resolve_people=self.people.resolve_names,
        )
        self.note_tool.refresh_description(self.settings.style_hint)
        self.tools: list[Any] = [
            self.note_tool,
            MemoryFeedbackTool(store=self.store),
            MemoryRecallTool(store=self.store, settings=self.settings),
        ]
        # PET3:bodytool —— 让她能主动控制桌面 Live2D 形象的表情
        self.body_tool = None
        try:
            from .tools import BodyExpressTool
            self.body_tool = BodyExpressTool(
                signal_path=os.path.join(self.data_dir, "body_signal.json"))
            self.tools.append(self.body_tool)
        except Exception as _be:
            logger.debug("[Memories] 身体工具没装上: %s", _be)
        self.context.add_llm_tools(*self.tools)
        self._register_web_apis()

        # 启动时做一次维护（不会重复跑：一天最多一次）
        try:
            self._maintain(force=False)
        except Exception as exc:
            logger.debug("[Memories] 启动维护失败: %s", exc)

        logger.info(
            "[Memories] 小回忆加载完成：%s 条，风格=%s，数据路径 %s",
            self.store.stats().get("total"),
            self.settings.style,
            self.store.path,
        )

    # PET3:loopguard —— 热重载时 __init__ 有可能不在事件循环里跑（create_task 直接抛错，
    # 被 except 吞掉），于是主动循环/daily 循环就这么静悄悄没了。initialize() 是 Star
    # 基类保证在事件循环里 await 的钩子，在这里补一次；任务没了也由 _ensure_loops 拉起来。
    async def initialize(self) -> None:
        try:
            await super().initialize()
        except Exception:
            pass
        self._ensure_loops()
        if self._bool("semantic_enabled", True):
            asyncio.create_task(self._ensure_vec_index())

    async def _ensure_vec_index(self) -> None:
        """首次/增量构建语义索引（在后台线程跑，不卡事件循环）。"""
        try:
            import vec as _v
        except Exception:
            try:
                from . import vec as _v
            except Exception:
                return
        if not _v.enabled():
            return
        try:
            n, total = await asyncio.to_thread(_v.ensure_index, iter(self.store.all()))
            if n > 0:
                self._dbg("vec", f"indexed={n} total={total}")
        except Exception as exc:
            self._dbg("vec-err", repr(exc))

    def _vec_ready(self) -> bool:
        """PET3:semdup —— 语义去重前先确认向量模型可用。"""
        try:
            import vec as _v  # type: ignore
        except Exception:
            try:
                from . import vec as _v  # type: ignore
            except Exception:
                return False
        try:
            return bool(_v.enabled())
        except Exception:
            return False

    def _vec_vec(self, text: str):
        """单句向量（失败返回 None）。"""
        if not text:
            return None
        try:
            import vec as _v  # type: ignore
        except Exception:
            try:
                from . import vec as _v  # type: ignore
            except Exception:
                return None
        try:
            out = _v.embed([str(text)[:400]])
            if out is None or len(out) == 0:
                return None
            return out[0]
        except Exception:
            return None

    def _vec_add_async(self, row: dict) -> None:
        """新记忆落库后异步补一条向量（失败不影响主流程）。"""
        if not self._bool("semantic_enabled", True):
            return
        try:
            asyncio.create_task(asyncio.to_thread(self._vec_add_sync, row))
        except Exception:
            pass

    def _vec_add_sync(self, row: dict) -> None:
        try:
            import vec as _v
        except Exception:
            try:
                from . import vec as _v
            except Exception:
                return
        if not _v.enabled() or not row:
            return
        try:
            # PET3:vecinc —— 只把新行向量加进内存，落盘交给 maybe_flush 节流
            _v.add_many([row])
            _v.maybe_flush()
        except Exception:
            pass

    def _ensure_loops(self) -> None:
        """循环任务不存在/已结束时重新拉起；正常运行时不重复创建。"""
        pairs = (
            ("proactive", "_pro_task", self.proactive_loop),
            ("daily", "_daily_task", self.daily_summary_loop),
        )
        for name, attr, factory in pairs:
            task = getattr(self, attr, None)
            if task is not None and not task.done():
                continue
            try:
                setattr(self, attr, _restart_loop(name, factory()))
            except Exception as exc:
                self._dbg("loop-start-err", f"{name}: {exc!r}")

    # ---------------- 基础 ----------------

    def _bool(self, key: str, default: bool) -> bool:
        value = self.config.get(key, default)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    def _load_state(self) -> dict:
        try:
            with open(self.state_path, encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_state(self) -> None:
        try:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state, f, ensure_ascii=False)
            os.replace(tmp, self.state_path)
        except Exception:
            pass

    def _today_start(self) -> float:
        now = datetime.datetime.now()
        return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    # ---------------- 阈值：频率闸门 ----------------

    def _record_guard(self) -> tuple[bool, str]:
        s = self.settings.data
        max_per_day = int(s.get("max_records_per_day") or 0)
        if max_per_day > 0 and self.store.count_since(self._today_start()) >= max_per_day:
            return False, "今天记的已经够多了，这条先不记，等明天吧。"
        gap = int(s.get("min_gap_minutes") or 0)
        if gap > 0:
            last = self.store.last_created_at()
            if last and (time.time() - last) < gap * 60:
                return False, f"刚记过一条，{gap} 分钟内先不记新的。"
        return True, ""

    def _after_add(self, row: dict) -> None:
        self._maintain(force=False, focus=row)

    # ---------------- 阈值：遗忘 + 整合 ----------------

    def _maintain(self, force: bool = False, focus: dict | None = None) -> dict:
        result = {"forgotten": 0, "merged": 0}
        now = time.time()
        state = self.state
        last = float(state.get("last_maintain_at") or 0)
        if not force and now - last < 86400:
            return result

        s = self.settings.data
        # PET3:grouptrim —— 群聊库只留最近 N 条，独立收口，不参与私聊的衰减/遗忘
        if self._bool("group_memory_enabled", True):
            try:
                dropped = self.gstore.trim_to(int(s.get("group_memory_keep") or 2000))
                if dropped:
                    result["group_trimmed"] = dropped
            except Exception as exc:
                logger.debug("[Memories] 群聊库收口失败: %s", exc)
        # PET3:cakedecay —— 太久没被想起来的蛋糕先淡掉，再谈遗忘
        if s.get("cake_decay_enabled"):
            try:
                result["decayed"] = self.store.decay_cake(
                    float(s.get("cake_decay_days") or 30),
                    str(s.get("cake_decay_mode") or "zero"),
                )
            except Exception as exc:
                logger.debug("[Memories] 蛋糕衰减失败: %s", exc)
        # PET3:wake —— 每天挑几条从没被想起过的回忆想一下，别让它们永远躺在库里
        try:
            woken = self.store.wake_unseen(int(s.get("wake_up_per_day") or 0))
            if woken:
                result["woken"] = woken
        except Exception as exc:
            logger.debug("[Memories] 唤醒失败: %s", exc)
        # 遗忘
        if s.get("forgetting_enabled"):
            try:
                cands = self.store.forget_candidates(
                    int(s.get("forget_max_cake") or 0),
                    float(s.get("forget_after_days") or 30),
                    protect_cake=bool(s.get("cake_protect_from_forget", True)),
                )
                prob = float(s.get("forget_probability") or 0)
                for row in cands:
                    # PET3:cakeprotect —— 带蛋糕的记忆不走遗忘这条路
                    if random.random() < prob and self.store.delete(
                        str(row.get("id")), force=not bool(s.get("cake_protect_from_forget", True))
                    ):
                        result["forgotten"] += 1
            except Exception as exc:
                logger.debug("[Memories] 遗忘失败: %s", exc)

        # 整合
        if s.get("consolidate_enabled"):
            try:
                result["merged"] = self._consolidate(
                    float(s.get("consolidate_threshold") or 0.72),
                    int(s.get("consolidate_max") or 3),
                    focus,
                )
            except Exception as exc:
                logger.debug("[Memories] 整合失败: %s", exc)

        state["last_maintain_at"] = now
        self._save_state()
        # PET3:vecsync —— 每天把被删行的向量清掉，顺带把攒着的增量落盘
        try:
            import vec as _v
        except Exception:
            try:
                from . import vec as _v
            except Exception:
                _v = None
        if _v is not None:
            try:
                _v.ensure_index(iter(self.store.all()))
            except Exception:
                pass
        return result

    def _consolidate(self, threshold: float, cap: int, focus: dict | None = None) -> int:
        # PET3:pin —— 日记这类永久保留的记忆，不参与合并
        rows = [r for r in self.store.all() if not r.get("pinned")]
        if len(rows) < 2:
            return 0
        if focus is not None:
            # 优先把新记的和已有的比，避免每次全表两两比
            others = [r for r in rows if r.get("id") != focus.get("id")]
            pool = [focus] + others[:120]
        else:
            pool = rows[:150]

        merged = 0
        used: set[str] = set()
        for i, a in enumerate(pool):
            if merged >= cap:
                break
            if a.get("id") in used:
                continue
            for b in pool[i + 1 :]:
                if merged >= cap:
                    break
                if b.get("id") in used:
                    continue
                if owner_of(a) != owner_of(b):
                    continue
                _sa_sess = session_of(a)
                _sb_sess = session_of(b)
                if _sa_sess and _sb_sess and _sa_sess != _sb_sess:
                    continue
                try:
                    sim = similarity(a, b)
                except Exception:
                    sim = 0.0
                if sim < threshold:
                    continue
                body_a = str(a.get("body") or "").strip()
                body_b = str(b.get("body") or "").strip()
                body = body_a if body_b in body_a else (body_a + "\n" + body_b).strip()
                cake = int(a.get("cake") or 0) + int(b.get("cake") or 0)
                keep = self.store.merge(
                    str(a["id"]),
                    [str(b["id"])],
                    body=body,
                    cake=cake,
                    title=str(a.get("title") or b.get("title") or ""),
                )
                if keep:
                    merged += 1
                    used.add(str(b["id"]))
                    a = keep
        return merged

    # ---------------- 面板 API ----------------

    def _register_web_apis(self) -> None:
        register = getattr(self.context, "register_web_api", None)
        if not callable(register):
            logger.info("[Memories] 当前 AstrBot 版本不支持插件 Web API，跳过面板注册")
            return
        routes = [
            ("/list", self.api_list, ["GET"], "列出回忆"),
            ("/stats", self.api_stats, ["GET"], "统计"),
            ("/save", self.api_save, ["POST"], "新增或更新"),
            ("/delete", self.api_delete, ["POST"], "删除"),
            ("/cake", self.api_cake, ["POST"], "加/减蛋糕"),
            ("/anniversaries", self.api_anniversaries, ["GET"], "纪念日"),
            ("/people", self.api_people, ["GET"], "人物列表"),
            ("/people/update", self.api_people_update, ["POST"], "更新人物信息"),
            ("/settings", self.api_settings, ["GET"], "读取阈值"),
            ("/settings/save", self.api_settings_save, ["POST"], "保存阈值"),
            ("/maintain", self.api_maintain, ["POST"], "立即遗忘+整合"),
            ("/proactive", self.api_proactive, ["GET"], "她最近为什么找你"),
            ("/portrait", self.api_portrait, ["GET"], "她对你的了解"),
        ]
        for path, handler, methods, desc in routes:
            try:
                register(f"{API_PREFIX}{path}", handler, methods, desc)
            except Exception as exc:
                logger.warning("[Memories] 注册面板 API 失败 %s: %s", path, exc)

    async def api_list(self):
        items = self.store.all()
        items.sort(
            key=lambda r: (int(r.get("cake") or 0), float(r.get("updated_at") or 0)),
            reverse=True,
        )
        for row in items:
            row["cake_text"] = cake_text(int(row.get("cake") or 0))
            row["kind_label"] = KIND_LABEL.get(str(row.get("kind")), "事情")
        return {"ok": True, "items": items, "stats": self.store.stats()}

    async def api_stats(self):
        return {"ok": True, "stats": self.store.stats()}

    async def api_save(self):
        payload = await self._json_body()
        title = str(payload.get("title") or "").strip()
        body = str(payload.get("body") or "").strip()
        if not title or not body:
            return {"ok": False, "error": "标题和正文都不能为空"}
        kind = str(payload.get("kind") or "event").strip().lower()
        if kind not in KIND_LABEL:
            kind = "event"
        people = payload.get("people") or []
        tags = payload.get("tags") or []
        try:
            cake = int(payload.get("cake") or 0)
        except Exception:
            cake = 0
        happened_at = payload.get("happened_at")
        try:
            happened_at = float(happened_at) if happened_at else None
        except Exception:
            happened_at = None
        quote = str(payload.get("quote") or "").strip()
        owner = str(payload.get("owner") or "").strip()
        if payload.get("shared"):
            owner = "public"
        emotion = str(payload.get("emotion") or "").strip()
        fidelity = str(payload.get("fidelity") or "clear").strip().lower()
        if fidelity not in ("clear", "vague", "feeling"):
            fidelity = "clear"
        strength = payload.get("strength")
        try:
            strength = max(0.0, min(1.0, float(strength))) if strength not in (None, "") else None
        except Exception:
            strength = None

        people_qq = self.people.resolve_names([str(p).strip() for p in people if str(p).strip()])
        memory_id = str(payload.get("id") or "").strip()
        if memory_id:
            fields = {
                "title": title,
                "body": body,
                "kind": kind,
                "people": [str(p).strip() for p in people if str(p).strip()],
                "people_qq": people_qq,
                "tags": [str(t).strip() for t in tags if str(t).strip()],
                "cake": cake,
                "quote": quote,
            }
            if owner:
                fields["owner"] = owner
            if emotion:
                fields["emotion"] = emotion
            if strength is not None:
                fields["strength"] = strength
            fields["fidelity"] = fidelity
            if happened_at:
                fields["happened_at"] = happened_at
            updated = self.store.update(memory_id, **fields)
            if not updated:
                return {"ok": False, "error": "没找到这条回忆"}
            return {"ok": True, "memory": updated}
        row = self.store.add(
            title=title,
            body=body,
            kind=kind,
            people=[str(p).strip() for p in people if str(p).strip()],
            people_qq=people_qq,
            tags=[str(t).strip() for t in tags if str(t).strip()],
            cake=cake,
            happened_at=happened_at,
            quote=quote,
            owner=owner or None,
            emotion=emotion,
            strength=strength,
            fidelity=fidelity,
            origin="web",
        )
        if not row:
            return {"ok": False, "error": "保存失败：记忆库写盘出错"}
        return {"ok": True, "memory": row}

    async def api_anniversaries(self):
        s = self.settings.data
        window = int(s.get("anniversary_window_days") or 7)
        items = []
        for item in self.store.anniversaries(window):
            row = item["row"]
            items.append(
                {
                    "id": row.get("id"),
                    "title": row.get("title"),
                    "body": row.get("body"),
                    "quote": row.get("quote") or "",
                    "cake": row.get("cake"),
                    "kind": row.get("kind"),
                    "delta": item["delta"],
                    "years": item["years"],
                    "date": item["date"],
                    "year": item["year"],
                    "happened_at": self.store.happened_at(row),
                }
            )
        return {"ok": True, "items": items, "window": window}

    async def api_people(self):
        reg = self.people.all()
        rows = self.store.all()
        buckets: dict[str, list[dict]] = {p["qq"]: [] for p in reg}
        unknown: dict[str, int] = {}
        for row in rows:
            qqs = {str(x) for x in (row.get("people_qq") or [])}
            if not qqs:
                for name in row.get("people") or []:
                    name = str(name).strip()
                    if not name:
                        continue
                    qq = self.people.resolve_name(name)
                    if qq:
                        qqs.add(qq)
                    else:
                        unknown[name] = unknown.get(name, 0) + 1
            for qq in qqs:
                buckets.setdefault(qq, []).append(row)

        people = []
        for p in reg:
            items = buckets.get(p["qq"], [])
            items.sort(key=lambda r: -float(self.store.happened_at(r)))
            people.append(
                {
                    "qq": p["qq"],
                    "name": p.get("name") or p["qq"],
                    "note": p.get("note") or "",
                    "aliases": p.get("aliases") or [],
                    "total": len(items),
                    "sweet": sum(1 for r in items if int(r.get("cake") or 0) > 0),
                    "bitter": sum(1 for r in items if int(r.get("cake") or 0) < 0),
                    "last_seen": p.get("last_seen") or 0,
                    "memories": [
                        {
                            "id": r.get("id"),
                            "title": r.get("title"),
                            "cake": r.get("cake"),
                            "kind": r.get("kind"),
                            "happened_at": self.store.happened_at(r),
                        }
                        for r in items[:20]
                    ],
                }
            )
        people.sort(key=lambda p: (-p["total"], -float(p["last_seen"] or 0)))
        return {"ok": True, "people": people, "unknown": unknown}

    async def api_people_update(self):
        payload = await self._json_body()
        qq = str(payload.get("qq") or "").strip()
        if not qq:
            return {"ok": False, "error": "缺少 qq"}
        if "name" in payload:
            self.people.rename(qq, str(payload.get("name") or ""))
        if "note" in payload:
            self.people.set_note(qq, str(payload.get("note") or ""))
        return {"ok": True, "person": self.people.get(qq)}

    async def api_delete(self):
        payload = await self._json_body()
        memory_id = str(payload.get("id") or "").strip()
        if not memory_id:
            return {"ok": False, "error": "缺少 id"}
        return {"ok": self.store.delete(memory_id, force=bool(payload.get("force", False)))}

    async def api_cake(self):
        payload = await self._json_body()
        memory_id = str(payload.get("id") or "").strip()
        try:
            delta = int(payload.get("delta") or 0)
        except Exception:
            delta = 0
        if not memory_id or delta == 0:
            return {"ok": False, "error": "缺少 id 或 delta"}
        updated = self.store.add_cake(
            memory_id, max(-3, min(3, delta)), str(payload.get("reason") or "面板调整")
        )
        if not updated:
            return {"ok": False, "error": "没找到这条回忆"}
        return {"ok": True, "memory": updated}

    async def api_settings(self):
        return {
            "ok": True,
            "settings": self.settings.data,
            "style_label": STYLE_LABEL.get(self.settings.style, "平衡"),
            "defaults": DEFAULTS,
        }

    async def api_settings_save(self):
        payload = await self._json_body()
        data = self.settings.update(payload)
        self.note_tool.refresh_description(self.settings.style_hint)
        return {"ok": True, "settings": data, "style_label": STYLE_LABEL.get(self.settings.style, "平衡")}

    async def api_maintain(self):
        result = self._maintain(force=True)
        return {"ok": True, "result": result, "stats": self.store.stats()}

    async def api_proactive(self):
        """给面板看：她现在什么心情、最近几次是为什么找他、还有哪些话记着没说。"""
        try:
            d = self._ps_load()
            now_ts = time.time()
            rows = self.store.all()[-80:]
            mood = self._her_mood(rows, now_ts)
            inits = []
            for i in (d.get("initiations") or [])[:8]:
                inits.append({
                    "ts": float(i.get("ts") or 0),
                    "when": time.strftime("%m-%d %H:%M", time.localtime(float(i.get("ts") or 0))),
                    "tag": str(i.get("tag") or ""),
                    "kind": str(i.get("kind") or ""),
                    "text": str(i.get("text") or ""),
                    "desc": str(i.get("desc") or ""),
                    "mood": str(i.get("mood") or ""),
                    "q": bool(i.get("q")),
                })
            pend = []
            for p in (d.get("pending") or []):
                if p.get("asked"):
                    continue
                due = float(p.get("due_at") or 0)
                pend.append({
                    "kind": str(p.get("kind") or ""),
                    "text": str(p.get("text") or "")[:60],
                    "label": str(p.get("label") or ""),
                    "due": time.strftime("%m-%d %H:%M", time.localtime(due)) if due else "",
                })
            return {
                "ok": True,
                "mood": mood,
                "mood_label": MOOD_LABEL.get(mood, mood),
                "streak": self._unanswered_streak(rows, now_ts),
                "initiations": inits,
                "pending": pend[:8],
            }
        except Exception as exc:
            logger.warning("[Memories] api_proactive failed: %s", exc)
            return {"ok": False, "error": str(exc)}

    async def api_portrait(self):
        """给面板看：她从记忆里总结出的「你」。"""
        try:
            with open(self._portrait_path(), encoding="utf-8") as f:
                p = json.load(f) or {}
            return {
                "ok": True,
                "ts": float(p.get("ts") or 0),
                "when": time.strftime("%m-%d %H:%M", time.localtime(float(p.get("ts") or 0))) if p.get("ts") else "",
                "call": str(p.get("call") or ""),
                "hours": str(p.get("hours") or ""),
                "likes": str(p.get("likes") or ""),
                "moods": str(p.get("moods") or ""),
                "notes": str(p.get("notes") or ""),
            }
        except Exception:
            return {"ok": True, "ts": 0, "when": "", "call": "", "hours": "", "likes": "", "moods": "", "notes": ""}

    async def _json_body(self) -> dict:
        if request is None:
            return {}
        try:
            payload = await request.get_json(silent=True)
        except Exception:
            payload = None
        return payload if isinstance(payload, dict) else {}

    # ---------------- 自动注入 ----------------

    def _known_people(self) -> list[str]:
        names = set()
        for row in self.store.all():
            for p in row.get("people") or []:
                name = str(p).strip()
                if name:
                    names.add(name)
        return sorted(names, key=len, reverse=True)


    def _one_liner_mode(self, text: str) -> bool:
        """PET3:oneliner2 —— 这一轮是否要她只回一句（概率 + 短句触发）"""
        try:
            _t = (text or "").strip()
            if not _t or _t.startswith("/"):
                return False
            if len(re.findall(r"[\u4e00-\u9fff]", _t)) > 12:
                return False
            if _ONE_LINER_SKIP.search(_t):
                return False
            import random as _r
            return _r.random() < _ONE_LINER_CHANCE
        except Exception:
            return False

    def _now_anchor_block(self, previous=None) -> str:
        """PET3:timeanchor —— 结构化时间轴：现在几点、认识多久、他上次说话是多久以前、该怎么说时间。"""
        try:
            now_ts = time.time()
            rows = self.store.all()
            stamps = list(CS.user_stamps(rows, MASTER_QQ, now_ts))
            _first = min(stamps, default=0)
            _last = (CS.valid_stamp(previous, now_ts) if previous is not None else
                     CS.valid_stamp(self.state.get("last_master_message_ts"), now_ts) or max(stamps, default=0))
            _n_day = sum(now_ts-t <= 86400 for t in stamps)
            _n_week = sum(now_ts-t <= 7*86400 for t in stamps)
            local = time.localtime(now_ts)
            _now_s = time.strftime("%m月%d日", local)
            _now_hm = time.strftime("%H:%M", local)
            _wd = "周" + "一二三四五六日"[local.tm_wday]
            _part = ("凌晨" if local.tm_hour < 6 else
                     "早上" if local.tm_hour < 11 else
                     "上午" if local.tm_hour < 12 else
                     "中午" if local.tm_hour < 14 else
                     "下午" if local.tm_hour < 18 else
                     "傍晚" if local.tm_hour < 19 else "晚上")
            out = ["【时间轴】"]
            out.append("· 现在：%s %s %s（%s）" % (_now_s, _wd, _now_hm, _part))
            if _first:
                _days_all = (datetime.date.fromtimestamp(now_ts) - datetime.date.fromtimestamp(_first)).days + 1
                out.append("· 可见私聊归档从 %s 至今跨 %d 个自然日，不据此推断相识日期" %
                           (time.strftime("%Y年%m月%d日", time.localtime(_first)), _days_all))
            if _last:
                out.append("· 他上一次跟你说话：%s %s，也就是 %s 之前" % (
                    _day_label(_last, now_ts),
                    time.strftime("%H:%M", time.localtime(_last)),
                    _dur_label(now_ts - _last),
                ))
            out.append("· 留档发言数（不含被过滤的问句等）近 24 小时 %d 条、近 7 天 %d 条" % (_n_day, _n_week))
            out.append("")
            out.append("**上面这些精确数字是给你自己对齐时间用的，不许说出口。**")
            out.append("他说「刚才」「昨天」「前几天」这种笼统说法才是人话；"
                       "你说「2 小时 35 分之前」「第 34 天」「37 句」这种，人机感就很重。")
            out.append("平时只用：刚才 / 刚刚 / 早些时候 / 早上 / 上午 / 下午 / 晚上 / 昨天 / 前天 / 前几天 / 这几天 / 上周 / 那天。")
            out.append("只有他**主动问**「多久了」「几点」「几天了」「多少天」这类，才可以给具体数字（而且说个大概就行）。")
            out.append("每次开口前先看一眼上面的「现在」那一行，确认今天是几号、现在几点。")
            return "\n".join(out) + "\n"
        except Exception:
            return ""

    def _recent_said_block(self, text: str, now_ts: float) -> str:
        """PET3:backref —— 他在回指刚说过的事时，把最近 2 小时他的原话摆到她眼前。

        不走检索、不占检索名额、0 token：纯粹是把"刚才说过的话"整理成一块给他接话用。
        """
        try:
            if not text or not _BACKREF_RE.search(str(text)):
                return ""
            cur = _norm_line(text)
            rows = []
            for r in self.store.all():
                if str(r.get("owner") or "") != MASTER_QQ:
                    continue
                body = str(r.get("body") or "")
                if not body.startswith("我："):
                    continue
                age = now_ts - float(r.get("created_at") or 0)
                if age < 0 or age > 2 * 3600:
                    continue
                said = body[2:].strip()
                if len(_norm_line(said)) < 4:
                    continue
                if cur and _norm_line(said) == cur:
                    continue
                rows.append((float(r.get("created_at") or 0), said))
            if not rows:
                return ""
            rows.sort(key=lambda x: x[0])
            rows = rows[-5:]
            lines = [
                "【他刚才说过的话（原话）】",
                "他说「刚才那个」「前面说的」就是指下面这些。别当成新的听、别复述原句，接着往下说就行：",
            ]
            for ts, said in rows:
                try:
                    hhmm = datetime.datetime.fromtimestamp(ts).strftime("%H:%M")
                except Exception:
                    hhmm = ""
                lines.append("- %s 「%s」" % (hhmm, said[:80]))
            return "\n".join(lines)
        except Exception:
            return ""

    async def _conv_state_block(self, event, text: str, sender: str, now_ts: float) -> str:
        """PET3:convstate —— 一个块装下「他答过什么 / 她刚说过什么 / 现在几个人 / 可聊素材」。

        替换原来三块独立注入（回指块 + 她自己刚说的话 + 画像里的身份提示），
        减少 token、也避免块与块之间互相矛盾。
        """
        try:
            his: list[tuple[str, str]] = []
            try:
                if _BACKREF_RE.search(str(text)):
                    cur = _norm_line(text)
                    rows = []
                    for r in self.store.all():
                        if str(r.get("owner") or "") != MASTER_QQ:
                            continue
                        body = str(r.get("body") or "")
                        if not body.startswith("我："):
                            continue
                        age = now_ts - float(r.get("created_at") or 0)
                        if age < 0 or age > 2 * 3600:
                            continue
                        said = body[2:].strip()
                        if len(_norm_line(said)) < 4 or _norm_line(said) == cur:
                            continue
                        rows.append((float(r.get("created_at") or 0), said))
                    rows.sort(key=lambda x: x[0])
                    for ts, said in rows[-4:]:
                        his.append((datetime.datetime.fromtimestamp(ts).strftime("%m月%d日 %H:%M"), said))
            except Exception:
                his = []

            her: list[str] = []
            try:
                her = await self._last_her_lines(event, 3)
            except Exception:
                her = []

            material = None
            try:
                if _WANT_TOPIC_RE.search(str(text)) or random.random() < 0.12:
                    pool = CS.build_material_pool(self.store, sender, self.data_dir, now_ts, state=self.conv)
                    material = CS.pick_material(self.conv, pool, now_ts)
                    if material:
                        self.conv.mark_material(material["key"], now_ts)
                        self._dbg("material", str(material["key"])[:40])
            except Exception:
                material = None

            # PET3:emo4 —— 情绪：结合上下文判读 → 更新状态 → 附进状态块
            _emo_txt = ""
            try:
                if sender == MASTER_QQ:
                    _rec = "\n".join(
                        [("他：" + str(a)) for _t, a in his[-4:]] + [("她：" + str(b)) for b in her[-3:]]
                    )
                    _k, _w, _why = await self._emo_judge(text, _rec)
                    if _k != "neutral":
                        _st = _emo_apply(self._emo_get(), _k, _w, _why, time.time())
                        self._emo_put(_st)
                        self._dbg("emo", "%s %.2f v=%.2f i=%.2f" % (_k, _w, float(_st.get("v") or 0), float(_st.get("i") or 0)))
                    _emo_txt = self._emo_block()
            except Exception as _ee:
                self._dbg("emo-err", repr(_ee)[:60])

            block = CS.build_state_block(
                self.conv, now_ts, his_lines=his, her_lines=her, material=material
            )
            if len(block) > 900:
                block = block[:900] + "…"
            if _emo_txt:
                block = (block + "\n" + _emo_txt).strip()
            return block
        except Exception as exc:
            self._dbg("convstate-err", repr(exc)[:80])
            return ""

    def _official_timer_taken(self, event: Any, resp: Any) -> bool:
        try:
            if bool(getattr(event, "private_companion_future_task_succeeded", False)):
                return True
            if bool(getattr(event, "private_companion_memo_reminder_saved", False)):
                return True
            _names = getattr(resp, "tools_call_name", None)
            if isinstance(_names, str) and "future_task" in _names:
                return True
            if isinstance(_names, (list, tuple, set)):
                for _n in _names:
                    if "future_task" in str(_n):
                        return True
            _raw = getattr(resp, "raw_completion", None)
            for _a in ("model_extra", "additional_kwargs", "metadata", "extra_content"):
                _v = getattr(_raw, _a, None)
                if _v and "future_task" in str(_v).lower():
                    return True
        except Exception:
            return False
        return False

    def _drop_official_timer_dupes(self, event: Any, resp: Any, now_ts: float) -> None:
        try:
            if not self._official_timer_taken(event, resp):
                return
            d = self._ps_load()
            items = list(d.get("pending") or [])
            keep = []
            dropped = 0
            for p in items:
                if str(p.get("kind") or "") == "appt" and float(p.get("at") or 0) >= now_ts - 600:
                    dropped += 1
                    continue
                keep.append(p)
            if dropped:
                d["pending"] = keep
                self._ps_save(d)
                self._dbg("official-timer", "dropped %d pending appt" % dropped)
        except Exception as exc:
            self._dbg("official-timer-err", repr(exc)[:60])

    def _always_inject(self, req: Any, _sender: str, text: str, previous=None) -> None:
        """PET3:always —— 这些块跟"有没有拣到记忆"无关，必须每轮都注入。

        之前它们挂在拣记忆之后，一旦这轮没拣到（很常见），就会提前 return，
        导致画像、身体周期、「他刚才说过的话」全都失效。
        """
        try:
            parts = getattr(req, "extra_user_content_parts", None)
            if not isinstance(parts, list):
                parts = []
                req.extra_user_content_parts = parts
            if _sender == MASTER_QQ:
                try:
                    _qd = self._ps_load()
                    _qn = _qd.get("quiet_note")
                    _qnotes = []
                    if isinstance(_qn, dict) and _qn:
                        _qnotes.append(_qn)
                    for _qn2 in (_qd.get("quiet_notes") or []):
                        if isinstance(_qn2, dict) and _qn2:
                            _qnotes.append(_qn2)
                    _seen_qt = set()
                    for _qn in _qnotes:
                        if (time.time() - float(_qn.get("ts") or 0)) >= 600:
                            continue
                        _qtext = str(_qn.get("text") or "").strip()
                        if _qtext and _qtext not in _seen_qt:
                            _seen_qt.add(_qtext)
                            parts.append(TextPart(text=_qtext).mark_as_temp())
                    if _qnotes:
                        _qd.pop("quiet_note", None)
                        _qd.pop("quiet_notes", None)
                        self._ps_save(_qd)
                except Exception as _qne:
                    self._dbg("quiet-note-err", repr(_qne)[:60])
            # ⓿ 硬事实卡：今天/明天必须记准的安排（有课没课、几点训练赛）
            if _sender == MASTER_QQ:
                try:
                    _fl = self._facts_line(time.time())
                    if _fl:
                        parts.append(TextPart(text=_fl).mark_as_temp())
                except Exception:
                    pass
            # PET3:timeanchor —— 每轮都告诉她「现在几点、他上次说话是多久以前」，
            # 否则她会把几天前的事说成「刚才」（用户 12-08 的投诉）。
            if _sender == MASTER_QQ:
                try:
                    _na = self._now_anchor_block(previous)
                    if _na:
                        parts.append(TextPart(text=_na).mark_as_temp())
                except Exception as _ne:
                    self._dbg("now-anchor-err", repr(_ne)[:60])
            # PET3:bodyknow —— 让她知道自己有这具身体、也能自己动它
            if _sender == MASTER_QQ:
                try:
                    self._body_signal("think")
                    parts.append(TextPart(text=_BODY_KNOW).mark_as_temp())
                except Exception as _bke:
                    self._dbg("bodyknow-err", repr(_bke)[:60])
            # ① 回指通道已并入 PET3:convstate 的统一状态块，这里不再单独注入
            if _sender == MASTER_QQ:
                # ② 画像：她对你的了解
                try:
                    _pb = self._portrait_block()
                    if _pb:
                        parts.append(TextPart(text=_pb).mark_as_temp())
                except Exception:
                    pass
                # ③ 身体周期：全周期、第二人称、写明这是真的
                try:
                    _cyc = self._cycle_today()
                    _ph = {"period": "经期", "follicular": "经后", "ovulation": "排卵期", "luteal": "经前"}.get(
                        str(_cyc.get("phase") or ""), ""
                    )
                    _cd = int(_cyc.get("cycle_days") or 28)
                    _day = int(_cyc.get("day") or 1)
                    # PET3:cycleonce —— 一天最多注入一次；而且只在「经期」和「经前最后一天」才提。
                    # 之前是每一轮都注入，她一天提八次「有点坠」，看起来就像一直在生理期。
                    _day_s = time.strftime("%Y-%m-%d", time.localtime())
                    _worth = bool(_cyc.get("in_period")) or _day >= _cd
                    if _worth and str(_cyc.get("chat_day") or "") != _day_s:
                        parts.append(TextPart(text=(
                            "【你自己今天的身体状态——这是真的，不是比喻】\n"
                            "你处在「%s」：%s。\n"
                            "这条说的就是你自己：他问「生理期」「经期」「例假」「最近是不是不舒服」，指的都是你这里的现状，不是别人。\n"
                            "按这个回答就行。别用「我哪来的生理期」「我不是人类」来否认——那句话只用来拒绝真的身体行为（吃饭、走路、出门），不用来否认身体感受。\n"
                            "可以谈坠、懒、烦、轻松这些感觉；但不要描述具体的生理细节，也不要说周期多少天、激素这些机制。"
                            "更不要主动反复宣告「我在生理期」——他问才说，最多提一次。主动说起时用「上次」「前阵子」，不说「上个月」。\n"
                            % (_ph, str(_cyc.get("hint") or ""))
                        )).mark_as_temp())
                        self._cycle_mark_chat(_day_s)
                        self._dbg("cycle-inject", "%s d%s" % (_ph, _day))
                except Exception as exc:
                    self._dbg("cycle-inject-err", repr(exc)[:80])
        except Exception as exc:
            self._dbg("always-inject-err", repr(exc)[:80])

    @filter.on_llm_request()
    async def inject_memories(self, event: AstrMessageEvent, req: Any) -> None:
        self._dbg("mem-hook", str(getattr(event, "unified_msg_origin", ""))[-40:])
        # PET3:dump —— 调试开关，默认关。开着才会把整段 prompt 落盘（里面有聊天原文）
        try:  # DBG-PROMPT
            if getattr(self.settings, "data", {}).get("prompt_dump_enabled") and self._debug_content_on():
                _dbg = os.path.join(os.environ.get("XIAOJING_HOME", os.getcwd()), "AstrBot", "data", "plugin_data", "astrbot_plugin_memories", "prompt-dump.txt")
                with open(_dbg, "w", encoding="utf-8") as _f:
                    _f.write("=== system_prompt ===\n" + str(getattr(req, "system_prompt", "")) + "\n")
                    _f.write("=== contexts ===\n")
                    for _c in (getattr(req, "contexts", None) or []):
                        _f.write(str(_c)[:2000] + "\n")
                    _f.write("=== extra_parts ===\n")
                    for _p in (getattr(req, "extra_user_content_parts", None) or []):
                        _f.write(str(_p)[:2000] + "\n")
        except Exception:
            pass
        if not self.enabled or not self.inject_enabled:
            return
        # PET3:loopguard —— 每次要注入时顺便确认后台循环还在
        self._ensure_loops()
        # PET3:cronfix —— 历史里的 [CronJob] 指令行换成她实际发出去的话（仅私聊）
        if "GroupMessage" not in str(getattr(event, "unified_msg_origin", "") or ""):
            try:
                await self._repair_cron_history(event)
            except Exception:
                pass
            try:
                asyncio.create_task(self._repair_cron_history_delayed(event))
            except Exception:
                pass
        text = (getattr(event, "message_str", "") or "").strip()
        if not text or text.startswith(("/回忆", "回忆 ")):
            return

        # PET3:groupstore —— 群聊里只翻群聊库，看不到账号主私聊的记忆
        _in_grp = self._in_group(event)
        _st = self.gstore if _in_grp else self.store
        s = self.settings.data
        limit = max(1, min(int(s.get("inject_limit") or 4), 5))
        picked: list[tuple[str, dict]] = []
        seen: set[str] = set()

        # PET3:nofab —— 她自己的旧发言只当「旧话」，不许当成发生过的事实
        def _selftalk(row: dict) -> bool:
            _b = str(row.get("body") or "")
            _t = str(row.get("title") or "")
            return _b.startswith("她：") or _t.startswith("她：")

        # PET3:yesterday —— 问「昨天 / 昨晚」时，先把昨天真发生过的记录摆出来
        _yday_rows: list[dict] = []

        # PET3:recall-ctx —— 检索不只看这一句：把最近两轮的上下文也带上，指代才能对上
        _ctx_text = ""
        try:
            _ctx = list(getattr(req, "contexts", None) or [])[-6:]
            _tails: list[str] = []
            for _m in _ctx:
                if not isinstance(_m, dict):
                    continue
                _role = str(_m.get("role") or "")
                _c = _m.get("content")
                if isinstance(_c, str):
                    _t = _c
                elif isinstance(_c, list):
                    _t = "".join(str(_p.get("text") or "") for _p in _c if isinstance(_p, dict))
                else:
                    _t = ""
                _t = re.sub(r"<system_reminder>.*?</system_reminder>", "", _t, flags=re.S).strip()
                if _t and _role in ("user", "assistant"):
                    _tails.append(_t)
            _ctx_text = " ".join(_tails[-4:]).strip()[:600]
        except Exception:
            _ctx_text = ""
        # PET3:cd-split —— 话题命中用短冷却（10 分钟），固定位（蛋糕最高/人名卡）仍用长冷却
        _cd_topic = max(0.0, float(s.get("inject_topic_cooldown_minutes") or 10)) / 60.0
        _cd_fixed = float(s.get("inject_cooldown_hours") or 0)

        # 记忆隔离：只注入「和当前说话的人有关」的条目，别人的回忆不许串台
        # 例外：电脑端（webchat）只有账号主在使用，一律按账号主身份处理，和 QQ 记忆互通
        _sender = ""
        try:
            if str(event.get_platform_name() or "").lower() == "webchat":
                _sender = MASTER_QQ
            else:
                _sender = str(event.get_sender_id() or "").strip()
        except Exception:
            _sender = ""
        _sess = ""
        try:
            _sess = self._sess_of(event)
        except Exception:
            _sess = ""

        # 仅本轮私聊。绝不改 contexts、原始消息或存储的人格。
        _hint = ""
        _skip_short = False
        if not _in_grp and _sender == MASTER_QQ:
            try:
                _hint = CP.reply_hint(self, text, _sess, time.time(), _TOPIC_OFFSET)
                _skip_short = bool(_hint)
                links = getattr(self, "_links", None)
                if links:
                    _skip_short = _skip_short or links.needs_room(text)
                    _hint = links.reply(str(event.get_platform_name() or "").lower(), _sess, text, time.time(), _hint)
                if _hint:
                    _hint = "【本轮对话提示，不复述】" + _hint
                    if getattr(req, "extra_user_content_parts", None) is None:
                        req.extra_user_content_parts = []
                    req.extra_user_content_parts.append(TextPart(text=_hint).mark_as_temp())
                    if links:
                        links.noted(str(event.get_platform_name() or "").lower(), _sess, text, _hint, time.time())
            except Exception as exc:
                self._dbg("companion-err", type(exc).__name__)
        # PET3:oneliner3 —— 偶尔只回一句；标记交给 humanlike 不分条
        try:
            if not _skip_short and not _in_grp and self._one_liner_mode(text):
                req.extra_user_content_parts.append(TextPart(text=_ONE_LINER_PROMPT).mark_as_temp())
                event.set_extra("pet_one_liner", True)
                self._dbg("oneliner", text[:20])
        except Exception as _e:
            self._dbg("oneliner-err", str(_e)[:80])
        # PET3:always —— 画像 / 身体周期 / 回指这几块与"有没有拣到记忆"无关，先注入
        if not _in_grp:
            # 未取得本轮快照时省略间隔，不能把刚刚写入的本条发言当成上一轮。
            self._always_inject(req, _sender, text, CS.private_turn(event) or 0.0)
            # PET3:convstate —— 统一状态块（他答过的事 / 她刚说过的话 / 指代 / 素材）
            if _sender == MASTER_QQ:
                try:
                    self.conv.note_user_text(text, time.time())
                    _csb = await self._conv_state_block(event, text, _sender, time.time())
                    if _csb:
                        _parts = getattr(req, "extra_user_content_parts", None)
                        if not isinstance(_parts, list):
                            _parts = []
                            req.extra_user_content_parts = _parts
                        _parts.append(TextPart(text=_csb).mark_as_temp())
                        self._dbg("convstate", "%d chars" % len(_csb))
                except Exception as exc:
                    self._dbg("convstate-err2", repr(exc)[:80])

        def _mine(row: dict) -> bool:
            # 归属隔离：归属这个人的、或公共记忆，才允许出现
            if _in_grp and (not _sess or "s:" + _sess not in (row.get("tags") or [])):
                return False
            if not _sender:
                return owner_of(row) == "public"
            try:
                return visible_to(row, _sender, _sess)
            except Exception:
                return False

        def take(rows: list[dict], tag: str) -> None:
            for row in rows:
                if not _mine(row) or (row.get("origin") == "weekly_report" and "周报" not in text):
                    continue
                if len(picked) >= limit:
                    return
                rid = str(row.get("id") or "")
                if not rid or rid in seen:
                    continue
                seen.add(rid)
                picked.append((tag, row))

        # 指定日期的检索先于随机回忆和纪念日，避免被挤掉。
        _asked_day = re.search(r"大前天|前天|昨天|昨晚|昨儿|前一天", text)
        if _asked_day:
            _ago = {"大前天": 3, "前天": 2}.get(_asked_day.group(), 1)
            try:
                _yday_rows = self._rows_of_day(_st, _sender, _ago, 4)
                if _in_grp:
                    _yday_rows = [r for r in _yday_rows if _sess and "s:" + _sess in (r.get("tags") or [])]
                take(_yday_rows, "yesterday")
            except Exception as exc:
                logger.debug("[Memories] 按日期召回失败: %s", exc)

        # 1) 今天就是纪念日
        if s.get("anniversary_enabled"):
            try:
                for item in _st.anniversaries(
                    int(s.get("anniversary_window_days") or 7), viewer=_sender, session=_sess
                ):
                    if item["delta"] == 0:
                        take([item["row"]], "today")
            except Exception as exc:
                logger.debug("[Memories] 纪念日匹配失败: %s", exc)

        # 2) 说话的人自己
        if s.get("people_recall_enabled"):
            try:
                sender_qq = str(event.get_sender_id() or "").strip()
                if sender_qq:
                    take(
                        _st.by_qq(
                            sender_qq,
                            limit=1,
                            viewer=sender_qq,
                            cooldown_hours=_cd_fixed,
                            only_substantive=True,
                            session=_sess,
                        ),
                        "person",
                    )
            except Exception as exc:
                logger.debug("[Memories] 按人召回失败: %s", exc)

        # 3) 提到某个人
        if s.get("people_recall_enabled"):
            try:
                names = [n for n in self._known_people() if n and n in text]
                if names:
                    take(
                        _st.by_people(
                            names,
                            limit=1,
                            viewer=_sender,
                            cooldown_hours=_cd_topic,
                            session=_sess,
                        ),
                        "people",
                    )
            except Exception as exc:
                logger.debug("[Memories] 人物召回失败: %s", exc)

        # 3) 关键词命中
        try:
            _semantic = self._bool("semantic_enabled", True)
            _s_min_sim = float(s.get("semantic_min_sim") or 0.55)
            _s_top_k = int(s.get("semantic_top_k") or 8)
            hits = _st.search(
                text,
                limit=limit,
                min_score=float(s.get("min_score") or 0.65),
                bitter_weight=float(s.get("bitter_weight") or 0.85),
                viewer=_sender,
                cooldown_hours=_cd_topic,
                semantic=_semantic,
                semantic_min_sim=_s_min_sim,
                semantic_top_k=_s_top_k,
                session=_sess,
            )
            _rows = [row for _score, row in hits]
            # PET3:recall-ctx —— 这一句没捞够时，再用最近两轮的上下文补一轮
            if _ctx_text and len(_rows) < limit:
                try:
                    _h2 = _st.search(
                        _ctx_text,
                        limit=limit,
                        min_score=float(s.get("min_score") or 0.65),
                        bitter_weight=float(s.get("bitter_weight") or 0.85),
                        viewer=_sender,
                        cooldown_hours=_cd_topic,
                        semantic=_semantic,
                        semantic_min_sim=_s_min_sim,
                        semantic_top_k=_s_top_k,
                        session=_sess,
                    )
                    _have = {str(r.get("id")) for r in _rows}
                    for _sc, _r in _h2:
                        _rid = str(_r.get("id"))
                        if _rid not in _have:
                            _rows.append(_r)
                            _have.add(_rid)
                except Exception as exc:
                    logger.debug("[Memories] 上下文检索失败: %s", exc)
            take(_rows, "match")
        except Exception as exc:
            logger.debug("[Memories] 检索失败: %s", exc)

        # 4) 什么都没命中时，偶尔「忽然想起」一件事（每天最多一次）
        if not picked and s.get("proactive_recall_enabled"):
            try:
                today_key = datetime.datetime.now().strftime("%Y-%m-%d")
                if (
                    self.state.get("proactive_day") != today_key
                    and random.random() < float(s.get("proactive_recall_probability") or 0)
                ):
                    row = _st.pick_random(viewer=_sender, session=_sess)
                    if row:
                        take([row], "drift")
            except Exception as exc:
                logger.debug("[Memories] 主动想起失败: %s", exc)

        if not picked and (_in_grp or not _others_lines(self, _sender, store=_st)):
            return

        lines = ["【你心里记着的一些事（你自己的小回忆）】"]
        lines.append(
            "（「他／账号主」是正在和你说话的那个人，「她」是你自己。"
            "用发言日期定位这段聊天，不能据此推算当事日期。回忆可能跨午夜，日记里也可能在回顾更早的事。"
            "区分计划、实际发生、取消和已回答。用户已谈过结果，就沿用结果。没有确切日期时只说哪次或哪段经历。"
            "引号里是当时的原话。"
            "所以他说的话里「你」就是你自己，你说的话里「你」就是他。）"
        )
        # PET3:nofab2 —— 硬规矩：只许照着记录说，记不清就说不记得
        lines.append(
            "（重要：下面是真实的记录，不是你此刻的联想。记录里写了的，就照着说，别装作想不起来；"
            "记录里没写的具体细节，才说「记不清了」，不要顺着「昨晚 / 昨天 / 上次」编故事，"
            "尤其不许编转账、打钱、礼物、约定、见面的时间地点。"
            "标着「你自己以前说过的话」的，只是你当时的说法，不能当成事实再往外说。"
            "你自己说过的话不一定真实：可能是玩笑、附和、哄人、随口一说，甚至是当时编的；"
            "别人问起那件事时，别拿自己从前的一句戏言当证词，没有别的记录佐证就说记不清。）"
        )
        if any(t == "yesterday" for t, _ in picked):
            lines.append("以下按当时聊天日期检索，计划和回忆不要当成当天实际发生的事。")
        if not s.get("say_cake"):
            lines.append("蛋糕是你悄悄记的分量，不要把这个数字说出来，用态度表现就好。")
        entries = []
        for tag, row in picked:
            cake = int(row.get("cake") or 0)
            kind = KIND_LABEL.get(str(row.get("kind")), "事情")
            # PET3:diary —— 日记走专用格式：不被标题/蛋糕/类型前缀挤占，正文尽量全给
            if tag == "yesterday" and str(row.get("kind") or "") == "日记":
                # PET3:diary1p —— 日记已经是第一人称（我 / 你），别再转第三人称，否则她会说「你们」
                _dbody = str(row.get("body") or "")
                _dday = str(row.get("title") or "").replace(" 这天", "").strip()
                diary = _mask_qq(_absolutize(_dbody, _abs_ts(row)), self)
                entries.append((tag, row, f"- 【{_dday} 的聊天日记】" + diary if diary.strip() else ""))
                continue
            # PET3:3p —— 原话外面包一层说话人标签，不机械替换代词（日记例外：它本身是第一人称）
            body = (_absolutize(str(row.get("body") or ""), _abs_ts(row)) if CS.diary_date(row) else _third_person_body(self, row, _sender))
            if not body.strip():
                entries.append((tag, row, ""))
                continue
            extra = ""
            if tag == "today":
                extra = "（今天正好是它的纪念日）"
            elif tag == "drift":
                extra = "（你刚才忽然想起这件事）"
            elif tag == "yesterday":
                extra = "（当日聊天记录）"
            ow = owner_of(row)
            _pfx = ""
            if _sender and ow not in ("public", _sender):
                _pfx = "\uff08" + (self._name_of(ow) or "\u522b\u4eba") + "\u7684\uff0c\u4e0d\u662f\u548c\u4f60\u8bf4\u7684\uff09"
            label = "【你自己以前说过的话（不是事实，别当回忆讲）】" if _selftalk(row) else ""
            item = f"- {label}{_pfx}{row.get('title') or ''}，{cake_text(cake)}，{kind}，{extra}，{_mask_qq(body, self)}"
            entries.append((tag, row, item))
        _mem_cap = 1500 if any(t == "yesterday" for t, _ in picked) else 900
        block, retained, omitted = CS.pack_recall("\n".join(lines), entries, _mem_cap)
        if block and not _in_grp and _sender == MASTER_QQ and _sess:
            anchors = [r for t, r in retained if t == "match" and r.get("kind") == "对话"]
            if anchors:
                try:
                    for neighbor in CS.recall_context(_st.all(), anchors, _sender, _sess, time.time()):
                        if neighbor.get("id") in seen:
                            continue
                        when = time.strftime("%Y年%m月%d日 %H:%M", time.localtime(neighbor["created_at"]))
                        context_line = f"\n- 同段聊天中他在{when}说过（发言时间）：" + _mask_qq(neighbor["body"][2:], self)
                        if len(block) + len(context_line) <= _mem_cap:
                            block += context_line
                except Exception as exc:
                    self._dbg("recall-neighbor-skip", type(exc).__name__)
        others_block = ""
        try:
            olines = [] if _in_grp else _others_lines(self, _sender, limit=6, store=_st)
            if _sender and _sender != MASTER_QQ:
                ident_text = (
                    "【当前对话的人（很重要）】"
                    "现在跟你说话的人是 ID " + str(_sender) + "，"
                    "他不是账号主。账号主只有绑定的 QQ 和电脑窗口那端。"
                    "你记得的那些和账号主的事，属于账号主，不属于现在这个人；"
                    "不要叫这个人账号主，也不要把他当成账号主。"
                )
                req.extra_user_content_parts.append(TextPart(text=ident_text).mark_as_temp())
                self._dbg("ident", str(_sender))
            if olines:
                n_people = len({l.split("「")[1].split("」")[0] for l in olines if "「" in l})
                others_block = (
                    "【记忆库里别的人找她说过的话（你都知道，但只能用来理解上下文；"
                    "不要把这些话转述给别人，也不要因此把谁当成那个人）】\n"
                    "最近有 %d 个人来找过你。本人问起时，要如实承认有人来过、"
                    "并说清楚对方说了什么（下面每条都写明了是谁说的："
                    "「某」说：「…」＝ 那个人对你说的话（引号里是他/她的第一人称）；"
                    "她回「某」：「…」＝ 你当时回那个人的话；"
                    "跟本人提他们时用名字或「他/她」，不要用「你」）。\n"
                    "另：不要把名单外的人说成来找过你的人。\n" % n_people
                    + "\n".join(l for l in olines)
                )
        except Exception as exc:
            logger.debug("[Memories] 他人纪要注入失败: %s", exc)
        def append_part(text):
            if not text:
                return False
            try:
                parts = getattr(req, "extra_user_content_parts", None)
                if not isinstance(parts, list):
                    req.extra_user_content_parts = []
                    parts = req.extra_user_content_parts
                part = TextPart(text=text).mark_as_temp()
                parts.append(part)
                return any(p is part for p in req.extra_user_content_parts)
            except Exception as exc:
                self._dbg("recall-append-error", type(exc).__name__)
                return False

        injected = retained if append_part(block) else []
        if not injected:
            for _, row in retained:
                omitted[str(row["id"])] = "append"
        # 他人纪要保留独立上限，绝不把主记忆裁剪结果混入此处。
        other_lines = []
        other_dropped = 0
        other_used = 0
        for line in others_block.splitlines():
            cost = len(line) + bool(other_lines)
            if other_used + cost <= 600:
                other_lines.append(line)
                other_used += cost
            else:
                other_dropped += 1
        other_ok = append_part("\n".join(other_lines))
        try:
            self._audit({
                "viewer": _sender,
                "picked": [str(r["id"]) for _, r in picked],
                "mem_ids": [str(r["id"]) for _, r in injected],
                "dropped": omitted,
                "cd": _cd_fixed, "limit": limit,
                "lh_ages": [int(time.time() - float(r.get("last_hit_at") or 0)) for _, r in injected],
                "tags": [tag for tag, _ in injected],
                "mem_chars": len(block) if injected else 0,
                "mem_dropped": len(omitted),
                "other_chars": other_used if other_ok else 0,
                "other_dropped": other_dropped,
            })
        except Exception as exc:
            logger.debug("[Memories] recall audit: %s", exc)

        # 常驻日记走原有独立预算，不重复已选候选，也不把裁掉的候选从旁路塞回来。
        if not _in_grp and _sender:
            try:
                recent = self._recent_diary_lines(_st, _sender, days=2, each=400, session=_sess)
                diary = "\n".join(line for rid, line in recent if rid not in seen)
                if diary:
                    append_part("【近期聊天日记，按标注日期理解，可能回顾旧事或讨论计划】\n" + diary)
            except Exception as exc:
                logger.debug("[Memories] recent-day: %s", exc)
        for tag, row in injected:
            if tag == "drift":
                self.state["proactive_day"] = today_key
                self._save_state()
            _st.touch(str(row["id"]))
        if injected:
            _st.save()

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def remember_sender(self, event: AstrMessageEvent):
        """把发消息的人记进登记簿，保证回忆能对上 QQ。"""
        try:
            qq = str(event.get_sender_id() or "").strip()
            name = str(getattr(event, "get_sender_name", lambda: "")() or "").strip()
            self_id = str(getattr(event, "get_self_id", lambda: "")() or "").strip()
            if qq and name and qq != self_id:
                self.people.upsert(qq, name)
        except Exception:
            pass

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def archive_every_message(self, event: AstrMessageEvent):
        """账号主：每条都存；其他人：攒够 N 条压成一条摘要。"""
        try:
            self._dbg("enter", "")
            # PET3:loopguard —— 每条消息路过时确认后台循环还活着（便宜、无副作用）
            self._ensure_loops()
            text = re.sub(r"<system_reminder>.*?</system_reminder>", "", str(getattr(event, "message_str", "") or ""), flags=re.S).strip()
            if text.startswith("/") or (not text and not CS.has_private_media(event)):
                return
            platform = str(event.get_platform_name() or "").lower()
            who = MASTER_QQ if platform == "webchat" else str(event.get_sender_id() or "").strip()
            if not who:
                return
            self_id = str(getattr(event, "get_self_id", lambda: "")() or "").strip()
            if who == self_id:
                return
            sess = self._sess_of(event)
            _umo = str(getattr(event, "unified_msg_origin", "") or "")
            _sid = str(getattr(event, "session_id", "") or "")
            is_private = ("FriendMessage" in _umo) or ("FriendMessage" in _sid) or platform == "webchat" or ("GroupMessage" not in _umo and "GroupMessage" not in _sid)
            if self._in_group(event):
                # PET3:groupstore —— 群聊只在「有人 @ 她 / 点她名」时留档，
                # 别的闲聊一律不收；她的回复由 _archive_her_reply 单独记。
                if text and self._bool("group_memory_enabled", True) and bool(
                    getattr(event, "is_at_or_wake_command", False)
                ):
                    _pfx = "我：" if who == MASTER_QQ else "ta："
                    self._store_line(who, platform, _pfx + text, sess, store=self.gstore)
                return
            # 纯问题和短回复也算聊天。只记时间，原有入库过滤保持不变。
            if who == MASTER_QQ and is_private and not text.startswith(
                    ("[CronJob]", "Output your last task result", "系统提示", "[系统]",
                     "✅ The current conversation context has been cleared.")):
                # 先绑定事件快照，随后才更新静默时钟并尝试归档。连续来信不会覆盖前一个事件。
                received_at = time.time()
                if CS.private_turn(event) is not None:
                    return
                previous = CS.valid_stamp(self.state.get("last_master_message_ts"), received_at)
                if not previous:
                    try:
                        previous = max(CS.user_stamps(self.store.all(), MASTER_QQ, received_at), default=0)
                    except Exception as exc:
                        self._dbg("previous-chat-error", type(exc).__name__)
                CS.private_turn(event, previous)
                # 每一条真人私聊均消费上轮指代，含不留档的短句和问句。
                prev = getattr(self, "_schedule_turn", None)
                self._schedule_turn = None
                self._previous_schedule_at = (prev[2] if prev and prev[:2]==(platform,sess)
                                              and CS.bare_mute(text) else 0)
                self.state["last_master_message_ts"] = received_at
                try:
                    CP.observe(self, text, self.state["last_master_message_ts"])
                except Exception as exc:
                    self._dbg("companion-state-err", type(exc).__name__)
                self._save_state()
            if not text:
                return
            if who == MASTER_QQ or is_private:
                # 私聊（含电脑端）逐条落库：别人单独说的话也要能被想起来
                saved = self._store_line(who, platform, "我：" + text, sess)
                links = getattr(self, "_links", None)
                if links and who == MASTER_QQ and CS.private_turn(event) is not None:
                    links.observe(platform, sess, event, text, received_at, saved)
            else:
                await self._buffer_line(who, platform, "ta：" + text)
        except Exception as exc:
            self._dbg("err", repr(exc))
            logger.debug("[Memories] 留档失败: %s", exc)

    @staticmethod
    def _in_group(event: AstrMessageEvent) -> bool:
        """PET3:groupstore —— 群聊消息走单独的库，不跟私聊混。"""
        try:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            sid = str(getattr(event, "session_id", "") or "")
            return ("GroupMessage" in umo) or ("GroupMessage" in sid)
        except Exception:
            return False

    @staticmethod
    def _sess_of(event: AstrMessageEvent) -> str:
        """会话标识：用来把「刚才的对话」限定在同一个窗口里。"""
        try:
            sid = str(getattr(event, "session_id", "") or "").strip()
            return sid[-40:]
        except Exception:
            return ""

    def _deictic(self, text: str, speaker: str, to_her: bool = True) -> str:
        """把「你/我」换成具体的人，避免记忆换个人读时指代错乱。"""
        try:
            name = self._name_of(speaker) or str(speaker)
            you, me = ("她", name) if to_her else (name, "她")
            out = re.sub(r"(?<!你)你(?!们)", you, str(text))
            out = re.sub(r"(?<!我)我(?!们)", me, out)
            return out
        except Exception:
            return str(text)

    async def _archive_her_reply(self, event, text: str) -> None:
        try:
            txt = (text or "").strip()
            if not txt:
                return
            platform = str(event.get_platform_name() or "").lower()
            who = MASTER_QQ if platform == "webchat" else str(event.get_sender_id() or "").strip()
            if not who:
                return
            _st = self.gstore if self._in_group(event) else None
            if who == MASTER_QQ and not self._in_group(event):
                try:
                    # 本入口只接收框架确认的普通回复或已成功发出的分段。
                    replied_at = time.time()
                    self.state["last_master_reply_ts"] = replied_at
                    self._save_state()
                    CP.note_topics(self, txt, replied_at, owner=False)
                except Exception as exc:
                    self._dbg("care-note-err", type(exc).__name__)
            self._store_line(who, platform, "她：" + txt, self._sess_of(event), to_her=False, store=_st)
            self._dbg("her-store", txt[:40])
            self._body_signal("say")
        except Exception as exc:
            self._dbg("her-err", repr(exc))

    # PET3:autocake —— 按字面情绪给回忆打分（不调模型，0 成本）
    _SWEET_WORDS = (
        "想你", "喜欢你", "爱你", "抱抱", "亲亲", "陪我", "别走", "谢谢你", "谢谢",
        "可爱", "乖", "开心", "高兴", "好想", "想见", "等你", "今天很好",
    )
    _BITTER_WORDS = (
        "难过", "累", "烦", "生气", "对不起", "别理我", "哭", "吵架", "失望",
        "一个人", "讨厌我", "讨厌你", "不理我", "不想理你", "分开", "分手",
    )
    _STRONG_SWEET = ("第一次", "永远", "答应我", "不要离开", "别离开", "我的人")
    _STRONG_BITTER = ("分手", "分开", "不要我", "离开我")

    def _auto_cake(self, text: str, who: str) -> int:
        """给账号主说的话按情绪打个蛋糕：甜 +，苦 −。闸门：概率/每天上限/最小间隔。"""
        s = self.settings.data
        if not s.get("auto_cake_enabled"):
            return 0
        if str(who) != str(MASTER_QQ):
            return 0
        body = str(text or "").strip()
        if len(body) < 4:
            return 0
        # PET3:cakeshort —— 碎片不评分：去标点后不足 6 字的（如「对战游戏」）不进蛋糕权重
        if len(_norm_line(body)) < 6:
            return 0
        try:
            if random.random() >= float(s.get("auto_cake_prob") or 0):
                return 0
            today_key = datetime.datetime.now().strftime("%Y-%m-%d")
            if self.state.get("auto_cake_day") != today_key:
                self.state["auto_cake_day"] = today_key
                self.state["auto_cake_n"] = 0
            cap = int(s.get("auto_cake_daily_cap") or 0)
            if cap > 0 and int(self.state.get("auto_cake_n") or 0) >= cap:
                return 0
            gap = int(s.get("auto_cake_min_gap_minutes") or 0)
            last = float(self.state.get("last_auto_cake_at") or 0)
            if gap > 0 and (time.time() - last) < gap * 60:
                return 0
        except Exception:
            return 0
        # PET3:cakefact —— 心情词之外，「承诺/日期/身体/喜好」这类事实也必须留分，
        # 否则 96% 的记忆 cake=0，21 天后按 12%/天被忘掉。
        _fact_hit = bool(_FACT_RE.search(body))
        sweet = sum(1 for w in self._SWEET_WORDS if w in body)
        bitter = sum(1 for w in self._BITTER_WORDS if w in body)
        strong_sweet = any(w in body for w in self._STRONG_SWEET)
        strong_bitter = any(w in body for w in self._STRONG_BITTER)
        cake = 0
        if bitter > 0 and bitter >= sweet:
            if bitter >= 2 or strong_bitter:
                cake = -2
            else:
                cake = -1
        else:
            cake = 2 if (sweet >= 2 or strong_sweet) else 1
            if _fact_hit and cake < 1:
                cake = 1
            if len(body) > 40 and (sweet + bitter) >= 2:
                cake = 3
        if cake:
            try:
                self.state["auto_cake_n"] = int(self.state.get("auto_cake_n") or 0) + 1
                self.state["last_auto_cake_at"] = time.time()
                self._save_state()
            except Exception:
                pass
            self._dbg("autocake", f"{cake} {body[:30]}")
        return cake

    def add_action(self, text: str, owner: str = "", extra: str = "") -> bool:
        """给 dsh-bridge 用：把她做完的一件事写成一条「动作」记忆。"""
        try:
            body = ("她：" + str(text or "").strip()).strip()
            if not body or body == "她：":
                return False
            if extra:
                body = body + "（" + str(extra).strip() + "）"
            body = body[:300]
            _add_row = self.store.add(
                title=body[:110],
                body=body,
                kind="动作",
                people=[],
                people_qq=[owner] if owner else [],
                tags=["bridge", "动作"],
                cake=0,
                dedupe=False,
                happened_at=time.time(),
                quote=body[:120],
                owner=owner or "",
                emotion="",
                strength=0.5,
                fidelity="clear",
            )
            if not _add_row:
                try:
                    logger.warning("[memories] 动作入库失败: store 返回空")
                except Exception:
                    pass
                return False
            self.store.save()
            try:
                logger.info("[memories] 动作入库: %s" % body[:40])
            except Exception:
                pass
            return True
        except Exception as exc:
            try:
                logger.warning("[memories] 动作入库失败: %s" % exc)
            except Exception:
                pass
            return False

    def _store_line(self, who: str, platform: str, text: str, sess: str = "", to_her: bool = True, store: MemoryStore | None = None) -> dict | None:
        st = store if store is not None else self.store
        _pfx = ""
        _raw = str(text or "")
        if _raw[:2] in ("她：", "我："):
            _pfx, _raw = _raw[:2], _raw[2:]
            to_her = False if _pfx == "她：" else True
        # PET3:noise —— 系统提示/工具回执不入库（曾把「✅ The current conversation context
        # has been cleared.」当成她说过的话存下来，检索时回灌进上下文）。
        _noise = _raw.strip()
        if _NOISE_RE.search(_noise) or _noise.startswith(("/", "[CronJob]", "Output your last task result")):
            self._dbg("store-noise", _noise[:40])
            return
        # PET3:absnow —— 写入时就把相对时间落成绝对日期（注入期再改是第二道保险，
        # 摘要二次压缩时相对词会再次错位）。
        _raw_ev = _raw
        _spoken_at = time.time()
        try:
            _raw = _absolutize(_raw, _spoken_at)
        except Exception:
            pass
        # PET3:eventat —— 这句里如果带了「昨天/今晚」这种，顺手记下事情发生在哪天
        _when = _parse_when(CS.reminder_text(_raw_ev), _spoken_at)
        _ev_ts = _when["ts"] if _when and _when["precision"] != "range" else None
        # PET3:2p —— body 存原话（保留你我），body3p 存第三人称版（给别人视角用）
        orig = _pfx + _raw
        b3p = _pfx + self._deictic(_raw, who, to_her)
        text = orig
        # PET3:notrivial —— 「嗯 / 好 / 。。。」这类语气词不落库（以前同一个「我：嗯」存了 42 份，白占注入预算）
        try:
            _bare = re.sub(r"[\s。，,.!！?？…~～、；;：:（）()\[\]\"'“”「」\-—0-9a-zA-Z]", "", _raw)
            _KA = {"嗯", "哦", "好", "行", "对", "是", "啊", "哈", "嗨", "啦", "呀", "额", "呃", "唉", "诶",
                   "嗯嗯", "哦哦", "好嘞", "哈哈", "呵呵", "嘿嘿", "好吧", "行吧", "可以", "没事", "在的"}
            if not _bare or (len(_bare) <= 2 and _bare in _KA):
                return
        except Exception:
            pass
        # 纯问题不入库。混合消息保留原话，仅用陈述部分生成安排。
        _statement = CS.statements(_raw_ev)
        if not _statement:
            return
        # PET3:dedupe
        try:
            _now = time.time()
            for _r in st.all()[-120:]:
                if str(_r.get("owner") or "") == who and str(_r.get("body") or "").strip() == text.strip():
                    if _now - float(_r.get("created_at") or 0) < 300:
                        return
            # PET3:dup2 —— 同一条回复会被 on_llm_response（全文）和 after_message_sent
            # （分段后常常只剩第一句）各存一次；10 秒内已经有一句互为前缀的「她：」就算同一句。
            if _pfx == "她：" and _raw.strip():
                _mine = _raw.strip()
                for _r in reversed(st.all()[-40:]):
                    if str(_r.get("owner") or "") != who:
                        continue
                    _b = str(_r.get("body") or "")
                    if _b[:2] != "她：":
                        continue
                    if _now - float(_r.get("created_at") or 0) > 10:
                        continue
                    _old = _b[2:].strip()
                    if _old and (_old == _mine or _old.startswith(_mine) or _mine.startswith(_old)):
                        self._dbg("her-dup", _mine[:40])
                        return
                    # PET3:dup3 —— 自审改写后措辞会变（「太晚了」→「确实有点晚了」），
                    # 前缀判断拦不住。10 秒内相似度 ≥0.72 视为同一句，保留更长的那版，
                    # 免得记忆库里同一句话存两份、检索时自己撞自己。
                    if _old:
                        try:
                            import difflib
                            _s = difflib.SequenceMatcher(None, _old, _mine).ratio()
                        except Exception:
                            _s = 0.0
                        if _s >= 0.62:
                            if len(_mine) > len(_old):
                                try:
                                    st.update(
                                        str(_r.get("id")),
                                        body="她：" + _mine,
                                        body3p="她：" + self._deictic(_mine, who, False),
                                        title=("她：" + _mine)[:28],
                                    )
                                except Exception:
                                    pass
                            self._dbg("her-dup3", "%.2f %s" % (_s, _mine[:30]))
                            return
        except Exception:
            pass
        tags = [platform] if platform else []
        if _ev_ts:
            tags.append(_time_tag(text, _when["precision"]))
        if sess:
            tags.append("s:" + sess)
        # PET3:pending —— 他的话里如果有计划/情绪/承诺，记进台账，将来主动消息用
        if store is None and _pfx == "我：" and who == MASTER_QQ:
            try:
                current = CS.statements(CS.schedule_text(_raw_ev))
                if current:
                    self._schedule_turn = (platform,sess,_spoken_at)
                if current and not self._note_pending(current, _spoken_at):
                    self._note_fact(current, _spoken_at)
            except Exception as exc:
                self._dbg("schedule-err", repr(exc))
        # PET3:autocake —— 只给账号主自己说的话打分（她的回话不算）
        _cake = self._auto_cake(_raw, who) if _pfx != "她：" else 0
        _row = st.add(
            title=text[:28],
            body=text,
            kind="对话",
            people=[],
            people_qq=[who],
            tags=tags,
            cake=_cake,
            dedupe=False,
            happened_at=_spoken_at,
            quote=text[:120],
            owner=who,
            emotion="",
            strength=0.35,
            fidelity="clear",
            origin="archive",
            body3p=b3p,
            event_at=_ev_ts,
        )
        # PET3:semantic —— 新记忆异步补向量（增量索引）；群聊库不进向量
        if store is None and _row:
            try:
                self._vec_add_async(_row)
            except Exception:
                pass
        return _row

    async def _buffer_line(self, who: str, platform: str, line: str) -> None:
        buf = self._digest_buf.setdefault(who, [])
        buf.append(line)
        if len(buf) < self._digest_size:
            return
        chunk = buf[: self._digest_size]
        del buf[: self._digest_size]
        summary = await self._summarize(who, platform, chunk)
        _brow = self.store.add(
            title="对话摘要：" + (summary[:24] if summary else str(len(chunk)) + "条"),
            body=summary,
            kind="对话摘要",
            people=[],
            people_qq=[who],
            tags=[platform, "digest"] if platform else ["digest"],
            cake=0,
            dedupe=False,
            happened_at=time.time(),
            quote=summary[:120],
            owner=who,
            emotion="",
            strength=0.4,
            fidelity="vague",
            origin="digest",
        )
        if _brow:
            try:
                self._vec_add_async(_brow)
            except Exception:
                pass

    # ---------------- 主动消息：由头 / 台账 / 时机 ----------------

    def _ps_path(self) -> str:
        return os.path.join(self.data_dir, "proactive_state.json")

    def _ps_load(self) -> dict:
        try:
            with open(self._ps_path(), "r", encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                raise ValueError("top-level is %s" % type(d).__name__)
            for _k in ("pending", "initiations", "facts", "unknown_sends"):
                _v = d.get(_k)
                if _v is not None and (not isinstance(_v, list) or any(not isinstance(_x, dict) for _x in _v)):
                    raise ValueError("field %s is not list[dict]" % _k)
            for _k in ("slots", "sent_keys"):
                _v = d.get(_k)
                if _v is not None and not isinstance(_v, dict):
                    raise ValueError("field %s is not dict" % _k)
            _sd = d.get("sending")
            if _sd is not None and _sd != {} and not isinstance(_sd, dict):
                raise ValueError("field sending is not dict")
            d.setdefault("pending", [])
            d.setdefault("initiations", [])
            d.setdefault("facts", [])
            self._ps_broken = False
            return d
        except Exception as exc:
            if os.path.isfile(self._ps_path()):
                # PET3:pscorrupt —— 文件在却读不出来/结构不对：保留原件，不写回
                self._ps_broken = True
                try:
                    self._dbg("psload-err", "corrupt-or-unreadable, keep file (%s)" % repr(exc)[:60])
                except Exception:
                    pass
                return {"pending": [], "initiations": [], "facts": []}
        self._ps_broken = False
        return {"pending": [], "initiations": [], "facts": []}

    def _ps_save(self, d: dict) -> bool:
        if getattr(self, "_ps_broken", False):
            try:
                self._dbg("psave-skip", "state unreadable; keep original file")
            except Exception:
                pass
            return False
        try:
            tmp = self._ps_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._ps_path())
            return True
        except Exception as exc:
            self._dbg("psave-err", repr(exc))
            return False

    def _proactive_task_key(self, reason: dict, today: str, now_ts: float) -> str:
        _r = reason or {}
        _rs = str(_r.get("reason") or "")
        if _rs == "slot":
            return "slot|%s|%s|%s" % (MASTER_QQ, today, str(_r.get("tag") or "").replace("slot:", ""))
        _it = _r.get("item")
        if isinstance(_it, dict) and str(_it.get("id") or ""):
            return "%s|%s|%s" % (_rs, today, str(_it.get("id") or ""))
        return "auto|%s|%s|%d" % (MASTER_QQ, today, int(now_ts // 1800))

    def _proactive_sending_begin(self, task_key: str, reason: dict, text: str, now_ts: float) -> bool:
        """PET3:sendstate —— 发前把 sending 落盘；落盘失败/状态损坏就不发。"""
        try:
            d = self._ps_load()
            if getattr(self, "_ps_broken", False):
                self._dbg("proactive-send-abort", "state-broken")
                return False
            _sk = d.get("sent_keys") if isinstance(d.get("sent_keys"), dict) else {}
            try:
                _ts = float(_sk.get(task_key) or 0)
            except Exception:
                _ts = 0.0
            if task_key and _ts > now_ts - 26 * 3600:
                self._dbg("proactive-skip", "sent-key %s" % task_key)
                return False
            _r = reason or {}
            _it = _r.get("item") if isinstance(_r.get("item"), dict) else {}
            _fr = d.get("failed_retries") if isinstance(d.get("failed_retries"), dict) else {}
            _fe = _fr.get(task_key) if isinstance(_fr.get(task_key), dict) else None
            if _fe is not None:
                if _fe.get("permanent"):
                    self._dbg("proactive-skip", "permanent-fail %s" % task_key)
                    return False
                if float(_fe.get("next_at") or 0) > now_ts:
                    self._dbg("proactive-skip", "retry-wait %s" % task_key)
                    return False
            _iid = str(_it.get("id") or "") if isinstance(_it, dict) else ""
            for _p in (d.get("pending") or []):
                if _iid and str(_p.get("id") or "") == _iid:
                    if _p.get("permanent_fail"):
                        self._dbg("proactive-skip", "permanent-fail-item %s" % task_key)
                        return False
                    if float(_p.get("next_retry_at") or 0) > now_ts:
                        self._dbg("proactive-skip", "retry-wait-item %s" % task_key)
                        return False
                    break
                if (not _iid) and isinstance(_it, dict) and str(_p.get("kind") or "") == str(_it.get("kind") or "") and str(_p.get("text") or "") == str(_it.get("text") or ""):
                    if _p.get("permanent_fail"):
                        self._dbg("proactive-skip", "permanent-fail-item %s" % task_key)
                        return False
                    if float(_p.get("next_retry_at") or 0) > now_ts:
                        self._dbg("proactive-skip", "retry-wait-item %s" % task_key)
                        return False
                    break
            d["sending"] = {"id": task_key, "at": now_ts,
                            "tag": str(_r.get("tag") or ""),
                            "kind": str(_r.get("kind") or ""),
                            "reason": str(_r.get("reason") or ""),
                            "item_id": str(_it.get("id") or ""),
                            "text": str(text or "")[:200]}
            if not self._ps_save(d):
                self._dbg("proactive-send-abort", "state-save-fail")
                return False
            return True
        except Exception as exc:
            self._dbg("sending-begin-err", repr(exc)[:60])
            return False

    def _proactive_record_result(self, qr: dict, task_key: str, reason: dict, text: str,
                                 now_ts: float, is_q: bool, mood: str = "") -> str:
        """PET3:sendstate —— 先落盘结果（sent/failed/unknown），再让调用方做可选副作用。"""
        try:
            d = self._ps_load()
            if getattr(self, "_ps_broken", False):
                return "save-fail"
            _r = reason or {}
            _qr = qr if isinstance(qr, dict) else {"ok": bool(qr)}
            _ok = bool(_qr.get("ok"))
            _st = str(_qr.get("status") or "")
            _res = "sent" if _ok else ("unknown" if _st == "unknown" else "failed")
            _today = time.strftime("%Y-%m-%d", time.localtime(now_ts))
            d.pop("sending", None)
            _sk = dict(d.get("sent_keys") or {})
            if task_key and _res in ("sent", "unknown"):
                _sk[task_key] = now_ts
                if len(_sk) > 300:
                    _cut = now_ts - 3 * 86400
                    _sk = {k: v for k, v in _sk.items() if float(v or 0) >= _cut}
            d["sent_keys"] = _sk
            _it = _r.get("item") if isinstance(_r.get("item"), dict) else None
            _tid = str(_it.get("id") or "") if isinstance(_it, dict) else ""
            _found = None
            for _p in (d.get("pending") or []):
                if _tid and str(_p.get("id") or "") == _tid:
                    _found = _p
                    break
                if (not _tid) and isinstance(_it, dict) and str(_p.get("text") or "") == str(_it.get("text") or "") and str(_p.get("kind") or "") == str(_it.get("kind") or ""):
                    _found = _p
                    break
            _fr = dict(d.get("failed_retries") or {})
            if _res in ("sent", "unknown"):
                _fr.pop(task_key, None)
                if _found is not None:
                    for _rk in ("retry_count", "next_retry_at", "last_fail_error", "permanent_fail", "fail_reason"):
                        _found.pop(_rk, None)
            if _res == "sent":
                d["initiations"] = ([{
                    "ts": now_ts, "day": _today, "tag": str(_r.get("tag") or ""),
                    "kind": str(_r.get("kind") or ""), "text": str(text or "")[:60],
                    "desc": str(_r.get("desc") or "")[:80],
                    "mood": str(mood or ""),
                    "mid": str(_r.get("mid") or ""), "q": bool(is_q),
                }] + list(d.get("initiations") or []))[:200]
                if _r.get("reason") in ("pending", "care", "appt") and _it is not None:
                    _iid = str(_it.get("id") or "")
                    for _p in (d.get("pending") or []):
                        if _iid and str(_p.get("id") or "") == _iid:
                            _p["asked"] = int(_p.get("asked") or 0) + 1
                        elif (not _iid) and str(_p.get("text") or "") == str(_it.get("text") or "") and str(_p.get("kind") or "") == str(_it.get("kind") or ""):
                            _p["asked"] = int(_p.get("asked") or 0) + 1
                if _r.get("reason") == "slot":
                    _sl = dict(d.get("slots") or {})
                    _day_slots = dict(_sl.get(_today) or {})
                    _day_slots[str(_r.get("tag") or "").replace("slot:", "")] = now_ts
                    _sl[_today] = _day_slots
                    _cutoff = time.strftime("%Y-%m-%d", time.localtime(now_ts - 3 * 86400))
                    d["slots"] = {k: v for k, v in _sl.items() if k >= _cutoff}
                try:
                    try:
                        import proactive_intent as _PI3
                    except Exception:
                        from . import proactive_intent as _PI3
                except Exception:
                    _PI3 = None
                try:
                    if _PI3 is not None:
                        d["cool_until"] = now_ts + _PI3.next_cooldown()
                        d["next_try"] = 0
                        d["last_proactive_ts"] = now_ts
                        if bool(is_q):
                            d["expect"] = now_ts
                        if "想你" in str(text or ""):
                            d["last_miss"] = now_ts
                except Exception:
                    pass
            elif _res == "unknown":
                _us = list(d.get("unknown_sends") or [])
                _us.insert(0, {"at": now_ts, "tag": str(_r.get("tag") or ""),
                               "kind": str(_r.get("kind") or ""), "text": str(text or "")[:80],
                               "error": str(_qr.get("error") or "")[:120],
                               "task": task_key})
                d["unknown_sends"] = _us[:20]
                if _r.get("reason") in ("pending", "care", "appt") and _it is not None:
                    _iid = str(_it.get("id") or "")
                    for _p in (d.get("pending") or []):
                        if _iid and str(_p.get("id") or "") == _iid:
                            _p["asked"] = int(_p.get("asked") or 0) + 1
                            _p["result"] = "unknown"
                            _p["result_at"] = now_ts
                        elif (not _iid) and str(_p.get("text") or "") == str(_it.get("text") or "") and str(_p.get("kind") or "") == str(_it.get("kind") or ""):
                            _p["asked"] = int(_p.get("asked") or 0) + 1
                            _p["result"] = "unknown"
                            _p["result_at"] = now_ts
                d["cool_until"] = max(float(d.get("cool_until") or 0), now_ts + 15 * 60)
            else:
                _err = str(_qr.get("error") or _st or "failed")[:120]
                _perm = bool(_qr.get("permanent") or _qr.get("retryable") is False or _st == "permanent")
                _low = _err.lower()
                if any(_k in _low for _k in ("blocked", "banned", "forbidden")) or any(_k in _err for _k in ("永久", "拉黑", "被封", "禁止")):
                    _perm = True
                _prev = 0
                if _found is not None:
                    try:
                        _prev = int(_found.get("retry_count") or 0)
                    except Exception:
                        _prev = 0
                elif isinstance(_fr.get(task_key), dict):
                    try:
                        _prev = int(_fr.get(task_key).get("count") or 0)
                    except Exception:
                        _prev = 0
                _newc = _prev + 1
                if _perm or _newc >= 3:
                    _reason_fail = ("permanent: " if _perm else "exhausted: ") + _err
                    if _found is not None:
                        _found["retry_count"] = _newc
                        _found["permanent_fail"] = True
                        _found["fail_reason"] = _reason_fail[:160]
                        _found["result"] = "failed"
                        _found["result_at"] = now_ts
                    _fr[task_key] = {"count": _newc, "permanent": True, "reason": _reason_fail[:160], "at": now_ts}
                else:
                    _next_at = now_ts + (600 if _newc == 1 else 1200)
                    if _found is not None:
                        _found["retry_count"] = _newc
                        _found["next_retry_at"] = _next_at
                        _found["last_fail_error"] = _err
                    _fr[task_key] = {"count": _newc, "next_at": _next_at, "reason": _err, "at": now_ts}
                d["failed_retries"] = _fr
                d["cool_until"] = max(float(d.get("cool_until") or 0), now_ts + 5 * 60)
            d["failed_retries"] = _fr
            d["last_send_result"] = {"at": now_ts, "result": _res, "task": task_key,
                                     "tag": str(_r.get("tag") or ""), "kind": str(_r.get("kind") or "")}
            if not self._ps_save(d):
                self._dbg("proactive-save-fail", _res)
                return "save-fail"
            return _res
        except Exception as exc:
            self._dbg("record-result-err", repr(exc)[:60])
            return "error"

    # PET3:factcard —— 硬事实卡：他亲口说过的、今天/明天必须记准的安排
    _FACT_MAX = 6

    def _fact_parse(self, t: str, now_ts: float = 0.0):
        """返回 (text, day_offset) 或 None；text 不含日期前缀。与 _parse_appt 共用解析。"""
        s = (t or "").strip()
        if not (3 <= len(s) <= 60):
            return None
        import datetime as _dt
        _now = float(now_ts or 0) or time.time()
        _bd = _dt.datetime.fromtimestamp(_now).date()
        _off = None
        if _date_word(s):
            _calendar = _parse_when(s, _now, appointment=False)
            if not _calendar or _calendar["precision"] == "range":
                return None
            _off = (_dt.datetime.fromtimestamp(_calendar["ts"]).date() - _bd).days
        if re.search(r"(没|没有)(有)?课", s):
            if _off is None:
                _off = 0
            _seg = ""
            for _p in ("上午", "下午", "晚上", "早上"):
                if _p in s:
                    _seg = _p
                    break
            return (_seg + "没课", int(_off))
        if CS.change_request(s, _now) or CS.invalid_plan(s):
            return None
        _d = _parse_appt(s, _now, need_event=False, detail=True)
        if not _d:
            return None
        _rest = s[int(_d.get("match_end") or 0):].strip(" ，。！？、,.!?;；")
        _rest = " ".join(_rest.split())
        if not _rest:
            return None
        return ("%s %s" % (_d.get("clock") or "", _rest), int(_d.get("day_off") or 0))
    def _note_fact(self, text: str, now_ts: float) -> None:
        try:
            got = self._fact_parse(text, now_ts)
            if not got:
                return
            ftext, off = got
            now = datetime.datetime.fromtimestamp(now_ts)
            day = (now + datetime.timedelta(days=off)).strftime("%Y-%m-%d")
            end = now.replace(hour=23, minute=59, second=59) + datetime.timedelta(days=off)
            d = self._ps_load()
            facts = [f for f in (d.get("facts") or []) if isinstance(f, dict)]
            facts = [f for f in facts if float(f.get("expire_at") or 0) > now_ts]
            key = re.sub(r"[0-9零一二两三四五六七八九十]", "", ftext)
            facts = [f for f in facts if not (str(f.get("day")) == day and re.sub(r"[0-9零一二两三四五六七八九十]", "", str(f.get("text") or "")) == key)]
            facts.append({"text": ftext, "day": day, "ts": now_ts, "expire_at": end.timestamp()})
            d["facts"] = facts[-self._FACT_MAX:]
            self._ps_save(d)
            self._dbg("fact", "%s %s" % (day, ftext))
        except Exception as exc:
            self._dbg("fact-err", repr(exc))

    def _facts_line(self, now_ts: float) -> str:
        try:
            d = self._ps_load()
            facts = [f for f in (d.get("facts") or []) if isinstance(f, dict) and float(f.get("expire_at") or 0) > now_ts]
            if not facts:
                return ""
            _bd = datetime.datetime.fromtimestamp(now_ts).date()
            items = []
            for f in facts[-self._FACT_MAX:]:
                _fd = str(f.get("day") or "")
                try:
                    _fdd = datetime.datetime.strptime(_fd, "%Y-%m-%d").date()
                    _off = (_fdd - _bd).days
                except Exception:
                    _fdd, _off = None, 1
                if _off == 0:
                    pre = "今天"
                elif _off == 1:
                    pre = "明天"
                elif _off == 2:
                    pre = "后天"
                elif _fdd is not None:
                    pre = (str(_fdd.year)+"年" if _fdd.year!=_bd.year else "") + ("%d月%d日" % (_fdd.month, _fdd.day))
                else:
                    pre = "明天"
                items.append(pre + str(f.get("text") or ""))
            return ("【他亲口说过的安排（照这个来，别写反、别自己补）】\n" + "；".join(items) +
                    "。\n这些是他今天/明天/之后确定的事：他没说有课就不许替他说有课；他说没课就是没课。\n")
        except Exception:
            return ""
    def _fact_conflict(self, text: str, now_ts: float) -> bool:
        try:
            today = datetime.datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d")
            facts = [f for f in (self._ps_load().get("facts") or []) if isinstance(f, dict) and str(f.get("day")) == today]
            if not any("没课" in str(f.get("text") or "") for f in facts):
                return False
            return bool(re.search(r"(上午|下午|晚上|今天)?\s*(有课|上课|要上课)", text or ""))
        except Exception:
            return False

    # PET3:cycle —— 压缩版「身体周期」：13–15 天一轮、经期 2–3 天（按真人 5/28 的比例缩一半）。
    # 只是设定层的东西，不解释机制，也不描述具体生理细节。
    def _cycle_path(self) -> str:
        return os.path.join(self.data_dir, "cycle_state.json")

    def _cycle_load(self) -> dict:
        try:
            with open(self._cycle_path(), "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and float(d.get("start_ts") or 0) > 0:
                return d
        except Exception:
            pass
        return {}

    def _cycle_save(self, d: dict) -> None:
        try:
            tmp = self._cycle_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, self._cycle_path())
        except Exception as exc:
            self._dbg("cycle-save-err", repr(exc))

    def _cycle_today(self, now_ts: float | None = None) -> dict:
        now_ts = float(now_ts or time.time())
        d = self._cycle_load()
        changed = False
        if not d:
            _c = random.randint(26, 30)
            _p = random.randint(2, 3)
            d = {
                "start_ts": now_ts - random.uniform(0, 86400 * max(1, _c - _p)),
                "cycle_days": _c,
                "period_days": _p,
                "said": False,
                "cycles": 1,
            }
            changed = True
        _c = int(d.get("cycle_days") or 28)
        _p = int(d.get("period_days") or 2)
        start = float(d.get("start_ts") or now_ts)
        if now_ts >= start + _c * 86400:
            n = int((now_ts - start) // (_c * 86400))
            start += n * _c * 86400
            d.update({"start_ts": start, "said": False})
            d["cycles"] = int(d.get("cycles") or 1) + n
            changed = True
        day = int((now_ts - start) // 86400) + 1
        _post = max(4, _c - _p)
        _fol = max(1, round(_post * 0.30))
        _ovu = max(1, round(_post * 0.10))
        if day <= _p:
            phase, hint = "period", "身上有点坠、人也懒，说话可以短一点、软一点"
        elif day <= _p + _fol:
            phase, hint = "follicular", "经期过去了，人轻松一点"
        elif day <= _p + _fol + _ovu:
            phase, hint = "ovulation", "这两天精神好一些"
        else:
            phase, hint = "luteal", "快来事了，情绪有点起伏、容易烦"
        in_period = phase == "period"
        if changed:
            self._cycle_save(d)
        return {
            "phase": phase,
            "day": day,
            "in_period": in_period,
            "period_day": day if in_period else 0,
            "hint": hint,
            "said": bool(d.get("said")),
            "chat_day": str(d.get("chat_day") or ""),
            "cycle_days": _c,
            "period_days": _p,
        }

    def _cycle_mark_said(self) -> None:
        d = self._cycle_load()
        if d:
            d["said"] = True
            self._cycle_save(d)

    def _cycle_mark_chat(self, day_s: str) -> None:
        """PET3:cyclechat —— 记下「今天已经在聊天里提过身体状态」，一天只提一次。"""
        try:
            d = self._cycle_load()
            if d:
                d["chat_day"] = str(day_s or "")
                self._cycle_save(d)
        except Exception as exc:
            self._dbg("cycle-chatmark-err", repr(exc)[:60])

    def _note_pending(self, text: str, now_ts: float, default_ts: float = 0.0) -> bool:
        """从他这一句话里抽出「以后可以回头问的事」。纯正则，不调模型。"""
        try:
            t = str(text or "").strip()
            if not t:
                return False
            if CS.update_busy(self.state, t, now_ts):
                self._save_state()
            controls = CS.schedule_controls(t)
            if controls:
                for mode, clause, base in CS.dated_clauses(controls,now_ts,default_ts):
                    if mode == "normal":
                        if not self._note_pending(clause, now_ts, base):
                            self._note_fact(clause, now_ts)
                    else:
                        CS.apply_control(self, mode, clause, now_ts, base)
                return True
            # 只隔离独立的回忆、否定和无关操作，保留依赖前句的“改到八点”等指令。
            parts = [p.strip() for p in re.split(r"[，,。；;！!\n]+",t) if p.strip()]
            if len(parts) > 1 and (CS.invalid_plan(t) or CS.change_request(t,now_ts)):
                # 只拆能完整识别的并列肯定和否定，不跨事项取消，也不吞掉另一项。
                mixed = CS.mixed_schedule(t)
                if mixed and len(mixed)>1:
                    for part in mixed:
                        self._note_pending(part,now_ts,default_ts)
                    return True
                kept = []
                for part in parts:
                    action = CS.change_request(part,now_ts)
                    if action and action["op"]=="ignore":
                        continue
                    if not action and CS.invalid_plan(part):
                        continue
                    kept.append(part)
                if len(kept) == 2:
                    # “有考试，没有比赛”中，否定不能跨事项套用。
                    for event, other in (kept, kept[::-1]):
                        subjects = CS.subjects(other)
                        if (re.match(r"^(?:我)?(?:没有|没)", other) and subjects
                                and subjects.isdisjoint(CS.subjects(event))
                                and _parse_appt(event, now_ts)):
                            kept = [event]
                            break
                if not kept:
                    return True
                if kept != parts:
                    # 不把孤立的“取消了”套到其他已有待办上。
                    if len(kept) == 1 and CS.change_request(kept[0], now_ts) and not CS.subjects(kept[0]):
                        return True
                    t = "，".join(kept)
                parts = kept
            if len(parts) > 1:
                # 普通一句话里有两个独立安排（“明天五点考试，后天三点面试”），
                # 整句解析会因为多个日期/钟点失败，这里按分句分别登记。
                _event_parts = []
                _reported = False
                ops = [("normal",p) for p in CS.event_parts(parts)]
                for _, part, base in CS.dated_clauses(ops,now_ts,default_ts):
                    if CS.invalid_plan(part) or CS.change_request(part,now_ts):
                        continue
                    parsed = _parse_when(part,now_ts,default_ts=base)
                    if CS.trip_report(part,now_ts,parsed) in ("历史","历史意向") or CS.interview_result(part,now_ts,parsed):
                        _reported = True
                        continue
                    if (_parse_appt(part,now_ts,detail=True,default_ts=base) is not None or
                            (parsed and CS.subjects(part) and parsed["precision"] in ("day","period","range")
                             and parsed.get("end",parsed["ts"]+86400)>now_ts)):
                        _event_parts.append((part,base))
                # 过去的行程未必有日程关键词，不能把它的日期套给另一句的独立预约。
                if len(_event_parts)>=2 or (_reported and len(ops)>1 and _event_parts):
                    for part,base in _event_parts:
                        self._note_pending(part,now_ts,base)
                    return True
            d = self._ps_load()
            items = [p for p in (d.get("pending") or []) if float(p.get("expire_at") or 0)>now_ts
                     or CS.advance_open(p,now_ts)]
            today = time.strftime("%Y-%m-%d", time.localtime(now_ts))

            import hashlib as _hl

            def _pid_of(kind: str, body: str, due: float) -> str:
                try:
                    return _hl.sha1(("%s|%s|%d" % (kind, body, int(float(due or 0)))).encode("utf-8")).hexdigest()[:16]
                except Exception:
                    return ""

            for _it0 in items:
                if not _it0.get("id"):
                    _it0["id"] = _pid_of(str(_it0.get("kind") or ""), str(_it0.get("text") or ""), float(_it0.get("due_at") or 0))

            def _add(kind: str, body: str, due: float, label: str = ""):
                body = " ".join(str(body or "").split()).strip("，。！？、,.!? ")[:40]
                if len(body) < 4 and kind != "appt":
                    return
                _pid = _pid_of(kind, body, due)
                for it in items:
                    if _pid and str(it.get("id") or "") == _pid:
                        return it
                _explicit = (kind == "appt") or bool(_REMIND_RE.search(t or ""))
                items.append({
                    "kind": kind, "text": body, "due_at": due, "label": label,
                    "expire_at": due + {"appt": 6 * 3600, "promise": 2 * 3600, "plan": 12 * 3600}.get(kind, 86400),
                    "at": now_ts, "asked": 0, "day": today,
                    "id": _pid, "explicit": bool(_explicit),
                    "orig_due_at": due, "quiet_shifted": False,
                })

                return items[-1]

            # 事件时间、提醒发送时间和聊天时间分别保存。改期时沿用同一事件编号。
            facts = [f for f in d.get("facts",[]) if float(f.get("expire_at") or 0)>now_ts]
            dated = [v for v in d.get("schedule_dates",[]) if float(v.get("expire_at") or 0)>now_ts]
            eid = CS.event_key(now_ts,t)

            def put_fact(start, content):
                day = datetime.datetime.fromtimestamp(start)
                facts[:] = [f for f in facts if f.get("event_id") != eid]
                facts.append(dict(event_id=eid,text=content,ts=now_ts,
                                  day=day.date().isoformat(),
                                  expire_at=day.replace(hour=23,minute=59,second=59).timestamp()))
                d["facts"] = facts[-getattr(self,"_FACT_MAX",6):]

            def add_clock(start, body, title, requested=None, previous=None):
                hm = time.strftime("%H:%M",time.localtime(start))
                label = time.strftime("%Y-%m-%d %H:%M",time.localtime(start))
                it = _add("appt",body,start,label)
                if it:
                    if it.get("event_id") and it["event_id"] != eid:
                        return
                    it["event_id"] = eid
                    it["subject"] = title
                    it["requested"] = bool(_REMIND_RE.search(body)) if requested is None else requested
                    it["event_plan"] = bool(it.get("event_plan")) or bool(_APPT_EVENT_RE.search(str(body or "")))
                    it["day"] = label[:10]
                    options = {k:previous[k] for k in ("advance_min","note") if previous and k in previous}
                    options.update(CS.reminder_options(t))
                    CS.set_notice(it,options,d,now_ts,_clamp_quiet)
                    put_fact(start,hm+" "+title)

            def remember_date(start, subject, precision, end=0):
                until = end or (datetime.datetime.fromtimestamp(start).replace(
                    hour=23,minute=59,second=59).timestamp())
                dated.append(dict(event_id=eid,subject=subject,start=start,at=now_ts,
                                  precision=precision,expire_at=until))
                d["schedule_dates"] = dated[-32:]

            def merge_repeats(group):
                # 仅处理已经确认的同一预约，保留最初的事件编号及明确的提醒意愿。
                first = group[0]
                if any(CS.requested(p) for p in group):
                    first["requested"] = True
                if any(p.get("event_plan") for p in group):
                    first["event_plan"] = True
                removed = set()
                for extra in group[1:]:
                    items.remove(extra)
                    if extra.get("event_id") and extra["event_id"]!=first.get("event_id"):
                        removed.add(extra["event_id"])
                facts[:] = [f for f in facts if f.get("event_id") not in removed]
                d["facts"] = facts
                d["pending"] = items
                return first

            req = CS.change_request(t,now_ts)
            if req and not re.search(r"(?:没有|没)课",t):
                if req["op"] == "ignore":
                    return True
                candidates = {}
                repeats = {}
                for it in items:
                    if it.get("kind") != "appt" or (it.get("asked") and not CS.advance_open(it,now_ts)):
                        continue
                    start = float(it.get("orig_due_at") or it["due_at"])
                    words = CS.appointment_subjects(it)
                    key = CS.pending_key(it)
                    if key:
                        group = repeats.setdefault(key,[])
                        group.append(it)
                        if len(group)>1:
                            continue
                    candidates[it.get("event_id") or it["id"]] = (it,words,start)
                for v in dated:
                    candidates[v["event_id"]] = (v,CS.subjects(v["subject"]),v["start"])
                decision = CS.resolve_change(req,(
                    (key,words,start) for key,(it,words,start) in candidates.items()
                    if req.get("keys") or now_ts-float(it.get("at") or 0) <= 6*3600),now_ts)
                if not decision:
                    return True
                match,target = decision
                title = "、".join(sorted(req["keys"]))
                if match is not None:
                    old,words,start = candidates[match]
                    if old.get("id"):
                        CS.drop_quiet_note(d, old["id"])
                    group = repeats.get(CS.pending_key(old))
                    if group and len(group)>1:
                        merge_repeats(group)
                    eid = match
                    title = old.get("subject") or title or "、".join(sorted(words)) or old.get("text","")
                    if old in dated:
                        dated.remove(old)
                    else:
                        items.remove(old)
                    day = time.strftime("%Y-%m-%d",time.localtime(start))
                    hm = time.strftime("%H:%M",time.localtime(start))
                    # 旧版本的事实卡没有编号，仅移除同日同钟点且事项一致的唯一匹配。
                    legacy = [f for f in facts if not f.get("event_id") and f.get("day")==day
                              and str(f.get("text","")).startswith(hm+" ")
                              and CS.subjects(f["text"]) & words]
                    facts[:] = [f for f in facts if f.get("event_id")!=eid
                                and not (len(legacy)==1 and f is legacy[0])]
                    d["facts"] = facts
                    d["schedule_dates"] = dated
                if target:
                    start = target["ts"]
                    if target["precision"]=="clock":
                        if not now_ts < start <= now_ts+370*86400:
                            return True
                        formatted = time.strftime("%Y年%m月%d日 %H:%M ",time.localtime(start))
                        if match is not None and old.get("silent"):
                            remember_date(start,title,"clock")
                            dated[-1]["silent"] = True
                            put_fact(start,time.strftime("%H:%M ",time.localtime(start))+title)
                        else:
                            want = CS.requested(old) if match is not None and old.get("kind")=="appt" else None
                            add_clock(start,formatted+title,title,want,old if match is not None else None)
                    else:
                        if target.get("end",start+86400)<=now_ts:
                            return True
                        remember_date(start,title,target["precision"],target.get("end"))
                        if match is not None and old.get("silent"):
                            dated[-1]["silent"] = True
                        if target["precision"]!="range":
                            put_fact(start,title+"（具体时间待定）")
                d["pending"] = items
                self._ps_save(d)
                return True

            if CS.invalid_plan(t):
                return not bool(re.search(r"(?:没有|没)课",t))
            _appt = _parse_appt(t, now_ts, detail=True, default_ts=default_ts)
            if _appt is not None:
                title = CS.event_title(t[_appt["match_end"]:]).removeprefix("的")
                if not title:
                    title = "、".join(sorted(CS.subjects(t))) or t
                # 复述或追加请求只升级同一预约，不能合并不同地点、科目或不同时刻。
                # 日级记录只在同一简单事项补全钟点时合并，拒绝提醒的记录保持独立。
                simple = CS.simple_event(t)
                if simple:
                    replaced = {v["event_id"] for v in dated if v.get("simple")==simple
                                and v.get("precision")=="day" and not v.get("silent")
                                and CS.same_date(v["start"],_appt["ts"])}
                    if replaced:
                        dated[:] = [v for v in dated if v.get("event_id") not in replaced]
                        facts[:] = [f for f in facts if f.get("event_id") not in replaced]
                        d["schedule_dates"] = dated
                        d["facts"] = facts
                key = CS.appointment_key(t,_appt["ts"])
                repeats = [p for p in items if key and CS.pending_key(p,now_ts)==key]
                if any(CS.advance_open(p,now_ts) for p in repeats):
                    return True
                if repeats:
                    duplicate = merge_repeats(repeats)
                    if _REMIND_RE.search(t):
                        duplicate["requested"] = True
                        if _APPT_EVENT_RE.search(t):
                            duplicate["event_plan"] = True
                        options = CS.reminder_options(t)
                        if options.get("advance_min",duplicate.get("advance_min",0)) != duplicate.get("advance_min",0):
                            duplicate.setdefault("orig_due_at",_appt["ts"])
                            CS.set_notice(duplicate,options,d,now_ts,_clamp_quiet)
                        elif "note" in options:
                            duplicate["note"] = options["note"]
                    self._ps_save(d)
                    return True
                add_clock(_appt["ts"],t,title)
            else:
                parsed = _parse_when(t,now_ts,default_ts=default_ts)
                keys = CS.subjects(t)
                # 只按对应行程分句排除已发生的事，后面的情绪或独立安排仍走正常分支。
                _trips = [part for part in parts if CS.subjects(part) or _PLAN_RE.search(part)]
                _trip = ""
                if not _trips and len(parts)==1 and "图书馆" in t:
                    _trips = parts
                if len(_trips)==1:
                    _part = _trips[0]
                    _when = parsed if _part==t else _parse_when(_part,now_ts,default_ts=default_ts)
                    _trip = CS.trip_report(_part,now_ts,_when)
                if not _trip and "面试" in keys and CS.interview_result(t,now_ts,parsed):
                    _trip = "完成"
                if (not _trip and keys and parsed and parsed["precision"] in ("day","range","period")
                        and parsed.get("end",parsed["ts"]+86400)>now_ts):
                    title = "、".join(sorted(keys))
                    simple = CS.simple_event(t) if parsed["precision"]=="day" else ""
                    if simple and any(p.get("kind")=="appt" and (not p.get("asked") or CS.advance_open(p,now_ts))
                            and CS.same_date(p.get("orig_due_at") or p["due_at"],parsed["ts"])
                            and CS.simple_event(p.get("text",""))==simple for p in items):
                        return True
                    dated[:] = [v for v in dated if (v["start"],v["subject"])!=(parsed["ts"],title)]
                    remember_date(parsed["ts"],title,parsed["precision"],parsed.get("end"))
                    if simple:
                        dated[-1]["simple"] = simple
                m = _PROMISE_RE.search(t)
                if m:
                    _add("promise", t[max(0, m.start()): m.end() + 12], now_ts + 3600)
                else:
                    m = _EMO_RE.search(t)
                    if m:
                        _brief = "他说过一句心情不太好的话（大约 %s 点前后）" % time.strftime("%H", time.localtime(now_ts))
                        _tone = "joke" if _JOKE_RE.search(t) else "plain"
                        _add("emo", _brief,
                             now_ts + random.uniform(3 * 3600, 10 * 3600))
                        _recent_care = [
                            p for p in items
                            if str(p.get("kind") or "") == "care"
                            and float(p.get("due_at") or 0) > now_ts - 3 * 3600
                        ]
                        if not _recent_care:
                            _add("care", _brief, _clamp_quiet(now_ts + random.uniform(20 * 60, 60 * 60)))
                        for _it in items:
                            if str(_it.get("kind") or "") in ("emo", "care") and str(_it.get("text") or "") == _brief:
                                _it["tone"] = _tone
                    else:
                        m = _PLAN_RE.search(t)
                        # 行程和短活动由追问池统一判断时间与取消状态。
                        if m and not _trip and not any(w in t for w in CS.THREAD_WORDS) and (parsed or not _date_word(t)):
                            head = m.group(1) or ""
                            due = now_ts + random.uniform(2 * 3600, 9 * 3600)
                            if "明" in head:
                                due = now_ts + random.uniform(16 * 3600, 26 * 3600)
                            if parsed:
                                boundary = parsed.get("end") or parsed["ts"]
                                if parsed["precision"]=="day":
                                    boundary += 86400
                                due = max(due,boundary)
                            _add("plan", t[max(0, m.start()): m.end() + 10], due)
            keep = []
            for it in items:
                if CS.advance_open(it,now_ts):
                    keep.append(it)
                    continue
                if int(it.get("asked") or 0) >= 1:
                    continue
                if float(it.get("expire_at") or 0) < now_ts:
                    continue
                keep.append(it)
            _explicit_keep = [it for it in keep if str(it.get("kind") or "") == "appt" or bool(it.get("explicit"))]
            _low_keep = [it for it in keep if not (str(it.get("kind") or "") == "appt" or bool(it.get("explicit")))]
            _dropped_n = 0
            if len(_low_keep) > 12:
                _dropped_n += len(_low_keep) - 12
                _low_keep = _low_keep[-12:]
            if _dropped_n:
                self._dbg("pending-trim", "dropped=%d explicit=%d low=%d" % (_dropped_n, len(_explicit_keep), len(_low_keep)))
            d["pending"] = _explicit_keep + _low_keep
            self._ps_save(d)
            return bool(_appt)
        except Exception as exc:
            self._dbg("pending-err", repr(exc))
            return True

    # ===== PET3:emo3 —— 情绪：结合上下文判读 → 更新状态 → 注入提示词 =====
    def _emo_get(self) -> dict:
        try:
            d = self._ps_load()
            return dict(d.get("emo") or {})
        except Exception:
            return {}

    def _emo_put(self, st: dict) -> None:
        try:
            d = self._ps_load()
            d["emo"] = st
            self._ps_save(d)
        except Exception as exc:
            self._dbg("emo-save-err", repr(exc)[:60])

    def _emo_kw(self, text: str) -> tuple:
        """兜底：模型判读失败时按词面猜（粗略，够用）。"""
        t = str(text or "")
        if not t:
            return ("neutral", 0.0, "")
        rules = [
            ("jealous", r"(别的女生|那个女生|学姐|女同学|前女友|她好|你和她|跟谁)", 0.7),
            ("apology", r"(对不起|抱歉|我错了|别生气|原谅我)", 0.6),
            ("praise", r"(你好可爱|真可爱|喜欢你|最好看了|好看|厉害|最好了|夸你)", 0.65),
            ("warm", r"(想你|爱你|喜欢你陪|有你就好|离不开你)", 0.6),
            ("hurt", r"(讨厌你|不想理你|走开|别烦我|烦死了)", 0.6),
            ("worry", r"(难受|不舒服|头疼|发烧|失眠|崩溃|压力大|好累|太累|累了|累死|没力气)", 0.5),
            ("tease", r"(笨蛋|傻|小坏蛋|才不要|嘴硬)", 0.4),
        ]
        for kind, pat, w in rules:
            m = re.search(pat, t)
            if m:
                return (kind, w, m.group(0))
        return ("neutral", 0.0, "")

    async def _emo_judge(self, text: str, recent: str) -> tuple:
        """让模型看上下文判：他这句话对她的情绪意味着什么。"""
        _kind, _w, _why = self._emo_kw(text)
        _kinds = "|".join(k for k in _EMO_DELTA if k != "neutral")
        _prompt = (
            "你在给一个陪聊角色判读情绪。看下面「最近几轮」和「他刚说的这句」，判断她此刻应该有的情绪变化。\n"
            "只能输出一行 JSON：{\"kind\":\"<" + _kinds + "|neutral>\",\"w\":0.0-1.0,\"why\":\"不超过12字的原因\"}\n"
            "kind 含义：praise=他夸她/说喜欢她；warm=他说了让她心里热的话；miss=她自己会想他（他久没回也算）；"
            "tease=他逗她/开玩笑；apology=他道歉或哄她；neglect=他冷淡、敷衍、很久不回；jealous=他提到别的女生；"
            "worry=他生病或情绪低落；hurt=他说重话伤到她；neutral=没什么可变的。\n"
            "判断要看着上下文，不要只按词面；反讽、玩笑不能当成伤心；他在忙、在考试不算 neglect，除非明显敷衍。\n\n"
            "【最近几轮】\n" + (recent or "（无）") + "\n\n【他刚说的这句】\n" + (text or "")
        )
        try:
            prov = self.context.get_using_provider()
            r = await prov.text_chat(prompt=_prompt, contexts=[], temperature=0.2)
            out = str(getattr(r, "completion_text", "") or "")
            m = re.search(r"\{.*\}", out, re.S)
            if not m:
                return (_kind, _w, _why)
            import json as _json
            j = _json.loads(m.group(0))
            k2 = str(j.get("kind") or "neutral")
            w2 = float(j.get("w") or 0.5)
            why2 = str(j.get("why") or "")
            if k2 not in _EMO_DELTA:
                return (_kind, _w, _why)
            self._dbg("emo-judge", "%s/%.2f/%s" % (k2, w2, why2[:24]))
            return (k2, w2, why2)
        except Exception as exc:
            self._dbg("emo-judge-err", repr(exc)[:60])
            return (_kind, _w, _why)

    def _emo_block(self) -> str:
        """把状态写成一段自然的叙述，注进提示词；不带数字、不让她复述。"""
        st = _emo_decay(self._emo_get(), time.time())
        v = float(st.get("v") or 0)
        i = float(st.get("i") or 0)
        if abs(v) < 0.18 and i < 0.35:
            return ""
        why = str(st.get("why") or "").strip()
        why_s = ("（" + why + "）") if why else ""
        if v <= -0.45:
            body = "你现在心里有点堵，不太想主动，也不想真的吵" + why_s + "。"
            soft = "他要是解释一句、或者软下来哄你，你就顺着台阶下来，别一直端着。"
        elif v <= -0.15:
            body = "你有点不高兴，但还在忍着，语气会淡一点" + why_s + "。"
            soft = "他要是没察觉，也不必闹；他要是问起，就说一点点。"
        elif v >= 0.45:
            body = "你心情挺好，语气轻快、愿意多说话" + why_s + "。"
            soft = "可以主动逗他一下，但别夸张成表演。"
        else:
            body = "你心里有点软软的，想黏他一点" + why_s + "。"
            soft = "别把「想你」直接说成一句总结，夹在一件小事里说。"
        return ("【你此刻的心情】" + body + soft +
                "\n不要把情绪总结出来（别说「我有点不高兴」「我开心」），让它从语气、句长、称呼里透出来。")

    def _emo_short(self) -> str:
        st = _emo_decay(self._emo_get(), time.time())
        v = float(st.get("v") or 0)
        i = float(st.get("i") or 0)
        if v <= -0.45:
            return "心里有点堵，不太想主动，话短一点，别装没事；他要是软下来就顺着台阶下来"
        if v <= -0.15:
            return "有点不高兴，语气淡一点，不主动逗他，但不闹"
        if v >= 0.45:
            return "心情不错，语气轻快，愿意多说两句"
        if i >= 0.35:
            return "心里有点软软的，想黏他一点，别把情绪说出来"
        return "安静、平常"

    def _her_mood(self, rows: list, now_ts: float) -> str:
        """从她最近说的话里看她这会儿什么心情：happy / shy / tense / calm。"""
        try:
            hers = [
                str(r.get("body") or "")[2:]
                for r in rows[-40:]
                if str(r.get("body") or "").startswith("她：")
                and now_ts - float(r.get("created_at") or 0) < 6 * 3600
            ]
            t = " ".join(hers[-8:])
            if not t:
                return "calm"
            sc = {"happy": 0, "shy": 0, "tense": 0}
            for k in ("开心", "高兴", "嘿嘿", "哈哈", "好呀", "喜欢", "太好了"):
                sc["happy"] += t.count(k)
            for k in ("害羞", "不好意思", "脸红", "唔", "哼", "嘛"):
                sc["shy"] += t.count(k)
            for k in ("紧张", "担心", "怕", "焦虑", "怎么办"):
                sc["tense"] += t.count(k)
            best = max(sc, key=lambda k: sc[k])
            return best if sc[best] >= 2 else "calm"
        except Exception:
            return "calm"

    def _init_recent(self, hours: float = 24.0) -> list:
        """PET3:initledger —— 最近发过的主动消息，只从状态台账取（主动消息不再进记忆库）。"""
        try:
            d = self._ps_load()
            now_ts = time.time()
            out = [
                x for x in (d.get("initiations") or [])
                if isinstance(x, dict) and now_ts - float(x.get("ts") or 0) <= hours * 3600
            ]
            out.sort(key=lambda x: -float(x.get("ts") or 0))
            return out
        except Exception:
            return []

    async def _persona_prompt(self, umo=None) -> str:
        """PET3:persona1 —— 主动消息沿用部署侧配置的提示词，不再用通用模板兜底。"""
        pm = getattr(self.context, "persona_manager", None)
        if pm is None:
            return ""
        try:
            if hasattr(pm, "get_default_persona_v3"):
                p = await pm.get_default_persona_v3(umo)
                tx = str((p.get("prompt") if isinstance(p, dict) else getattr(p, "prompt", "")) or "")
                if tx.strip():
                    return tx.strip()
        except Exception as exc:
            self._dbg("persona1-err", repr(exc)[:80])
        best = ""
        try:
            for p in (getattr(pm, "personas_v3", []) or []):
                tx = str((p.get("prompt") if isinstance(p, dict) else getattr(p, "prompt", "")) or "")
                if len(tx) > len(best):
                    best = tx
        except Exception:
            pass
        return best.strip()

    def _last_master_chat(self, rows, now_ts):
        """私聊收信时间独立于记忆筛选。旧状态可回退到本人归档。"""
        received = CS.valid_stamp(self.state.get("last_master_message_ts"), now_ts)
        archived = max(CS.user_stamps(rows, MASTER_QQ, now_ts), default=0)
        return max(received, archived)

    @staticmethod
    def _morning_guard(last_chat, now_ts, recent):
        """今天早上已聊过、刚刚聊过，或者已经主动问候过。"""
        now = datetime.datetime.fromtimestamp(now_ts)
        start = now.replace(hour=5, minute=0, second=0, microsecond=0).timestamp()
        if last_chat and (0 <= now_ts-last_chat <= 3*3600 or start <= last_chat <= now_ts):
            return True
        return any(start <= float(x.get("ts") or 0) <= now_ts
                   and (x.get("tag") == "slot:morning"
                        or re.search(r"早安|早上好|早呀|早哇|昨晚睡|睡醒了没|起床了吗|早饭|早餐", str(x.get("text") or "")))
                   for x in recent)

    def _skip_stale_proactive(self, reason, text, last_chat, now_ts, recent):
        """只检查待发主动消息，不影响被动回复和到点约定。"""
        if reason.get("reason") == "appt":
            # 模型生成期间可能收到取消、改期或提前完成消息，必须重新核对原任务。
            original = reason.get("item") or {}
            if original.get("id"):
                current = next((p for p in self._ps_load().get("pending", [])
                                if p.get("id") == original["id"]), None)
                if (not current or not CS.due_notice(current, self.state, now_ts)
                        or any(current.get(field)!=original.get(field) for field in ("note","due_at","advance_min"))):
                    return "appointment-changed"
            return ""
        # 生成和改写期间可能收到新消息。此处不再读生成前的 rows 快照。
        if self._last_master_chat((), now_ts) > last_chat:
            return "new-private-message"
        # 重新核对生成期间的新回复和跨时段情况，明确约定已在上面独立复核。
        rows = (r for r in self.store.all() if owner_of(r) == MASTER_QQ)
        if CP.pause_reason(self, recent, last_chat, now_ts) == "unanswered":
            return "unanswered"
        marks = CP.care_context(self, rows, recent, now_ts)
        links = getattr(self, "_links", None)
        block = (links and links.blocked(reason, text, now_ts)) or CP.care_block(text, marks, now_ts) or CP.repeat_reason(text, recent, last_chat, now_ts)
        if block:
            return block
        if self._morning_guard(last_chat, now_ts, recent):
            msg = re.sub(r"\s+", "", str(text or ""))
            if reason.get("tag") == "slot:morning":
                return "repeat-morning"
            if re.search(r"早饭|早餐",msg) and any(
                    0 <= now_ts-float(x.get("ts") or 0) <= 3*3600
                    and re.search(r"早饭|早餐",str(x.get("text") or "")) for x in recent):
                if re.search(r"(?:早饭|早餐).{0,6}(?:吗|没|什么|啥)|吃(?:了)?(?:早饭|早餐)(?:了)?[没吗]",msg):
                    return "repeat-breakfast"
            if not re.search(r"午睡|午觉|小睡|午休|打盹", msg) and re.search(
                    r"早安|早上好(?!冷|热|困|累|忙)|早晨好|早[呀哇啊哟]|^早(?:[，,。！!~～]|$)"
                    r"|(?:醒来|醒|睡醒|起床|起来|起了)(?:了)?(?:没|吗|嘛|么)"
                    r"|醒没醒|起没起(?:床)?|睡醒没睡醒|还(?:在睡|没醒)(?:觉)?[吗嘛么？?]"
                    r"|(?:昨晚|昨天晚上|昨夜)?睡(?:得|的)?(?:还)?(?:怎么样|如何|好吗|好不好|好没|好了吗|香吗|够了吗|好不|好嘛|好么)",
                    msg):
                return "repeat-morning"
        return ""

    def _unanswered_streak(self, rows: list, now_ts: float) -> int:
        """最近连续几条主动消息他没有回。"""
        try:
            last_reply = self._last_master_chat(rows, now_ts)
            inits = [float(x.get("ts") or 0) for x in self._init_recent(72.0)]
            n = 0
            for ts in inits[:6]:
                if last_reply > ts:
                    break
                n += 1
            return n
        except Exception:
            return 0

    _REASON_LABEL = {
        "plan": "跟进他之前说的计划（问一句进展或辛苦，别当成提醒他做事）",
        "emo": "轻轻问一句他之前提过的情绪（别追问原因）",
        "promise": "接上他先前答应你的事（轻轻提一句，别催）",
    }

    def _due_appt(self, now_ts: float):
        """优先挑选最早到期的可发送事项。"""
        try:
            return min((p for p in (self._ps_load().get("pending") or [])
                        if CS.due_notice(p, self.state, now_ts)),
                       key=lambda p: float(p["due_at"]), default=None)
        except Exception as exc:
            self._dbg("due-appt-err", type(exc).__name__)
            return None

    def _due_care(self, now_ts: float):
        """PET3:care —— 有没有到点该「轻轻问一句」的（他难受过，隔了 20–60 分钟）。"""
        try:
            for p in (self._ps_load().get("pending") or []):
                if str(p.get("kind") or "") != "care":
                    continue
                if int(p.get("asked") or 0) >= 1:
                    continue
                if p.get("permanent_fail"):
                    continue
                if float(p.get("next_retry_at") or 0) > now_ts:
                    continue
                due = float(p.get("due_at") or 0)
                if due <= now_ts <= due + 1800:
                    if getattr(self, "_links", None) and not self._links.allow(p, now_ts):
                        continue
                    return p
        except Exception:
            pass
        return None

    def _due_slot(self, now_ts: float):
        """PET3:slot —— 每天固定三个时刻（早安/午饭/催睡），到点由主动循环发，不依赖模型调工具。"""
        try:
            import datetime as _d
            now = _d.datetime.fromtimestamp(now_ts)
            d = self._ps_load()
            today = now.strftime("%Y-%m-%d")
            done = (d.get("slots") or {}).get(today) or {}
            for slot, hh, mm, win in (
                ("morning", 8, 30, 20),
                ("noon", 12, 40, 20),
                ("night", 23, 20, 15),
            ):
                if str(slot) in done:
                    continue
                base = now.replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
                if base <= now_ts <= base + win * 60:
                    if slot == "morning":
                        rows = (r for r in self.store.all() if owner_of(r) == MASTER_QQ)
                        if self._morning_guard(self._last_master_chat(rows, now_ts), now_ts,
                                               d.get("initiations") or []):
                            continue
                    return {"slot": slot, "base": base}
        except Exception:
            pass
        return None

    def _anniversary_row(self, rows: list, now_ts: float):
        """PET3:anniv —— 正好一个月/两个月/三个月前的今天，他说过的一件事。"""
        try:
            for days in (30, 60, 90):
                lo = now_ts - days * 86400 - 3 * 3600
                hi = now_ts - days * 86400 + 3 * 3600
                cand = []
                for r in self.store.all():
                    if owner_of(r) != MASTER_QQ:
                        continue
                    ts = float(r.get("created_at") or 0)
                    if not (lo <= ts <= hi):
                        continue
                    body = str(r.get("body") or "")
                    if not body.startswith("我：") or len(body) < 20:
                        continue
                    if "manual" in " ".join(str(x) for x in (r.get("tags") or [])):
                        continue
                    _txt0 = body[2:].strip()
                    if _txt0.endswith(("？", "?")) or re.search(r"(吗|呢|嘛|么)[？?]?$", _txt0):
                        continue
                    if any(k in body for k in ("前女友", "学姐", "别的女生", "分手", "生理期", "不想提", "别提", "隐私")):
                        continue
                    cand.append((int(r.get("cake") or 0), r))
                if cand:
                    cand.sort(key=lambda x: -x[0])
                    return days, cand[0][1]
        except Exception:
            return None
        return None

    def _pick_reason(self, rows: list, now_ts: float, allow_mood: bool = False, force: bool = False, last_chat: float | None = None, care_marks=None) -> dict | None:
        """按「跟进 → 忽然想起 → 时刻 → 自己的状态 → 有点闷」的顺序挑由头。"""
        # PET3:peek —— 她发了消息他没回，偷看他电脑在干嘛（只在"玩/看视频"时开口）
        try:
            _ps = self._ps_load()
            _lp = float(_ps.get("last_proactive_ts") or 0)
            _pl = float(_ps.get("peek_last") or 0)
            _pc = int(_ps.get("peek_count") or 0)
            _peek_off = (_ps.get("peek_enabled") is False)  # PET3:peekoff 关了只是跳过偷看
            _today = time.strftime("%Y-%m-%d", time.localtime(now_ts))
            if str(_ps.get("peek_day") or "") != _today:
                _pc = 0
            _last_chat = last_chat if last_chat is not None else CS.last_user_time(rows)
            _h0 = time.localtime(now_ts).tm_hour
            _due_now0 = any(CS.due_notice(p, self.state, now_ts) for p in (_ps.get("pending") or []))
            if (not _peek_off) and (not _due_now0) and (_lp and (now_ts - _lp) >= 900 and _last_chat < _lp and 8 <= _h0 < 24
                    and _pc < 2 and (now_ts - _pl) >= 4 * 3600):
                import sys as _sys2
                _bridge_dir = os.path.join(os.environ.get("XIAOJING_HOME", os.getcwd()), "dsh-bridge")
                if _bridge_dir not in _sys2.path:
                    _sys2.path.insert(0, _bridge_dir)
                import peek as _peek
                _h = _peek.peek_hint()
                _kind = _h.get("kind")
                _ps["peek_last"] = now_ts
                _ps["peek_day"] = _today
                if _kind in ("gaming", "video"):   # 只在"玩 / 看视频"时开口；刷网页/忙正事/聊天 都不打扰
                    _ps["peek_count"] = _pc + 1
                    self._ps_save(_ps)
                    self._dbg("peek-hit", _kind + " " + _h.get("detail", "")[:40])
                    return {
                        "reason": "peek",
                        "tag": "peek",
                        "kind": "peek",
                        "desc": ("你刚才给他发过一条消息，他一直没回。你忍不住瞄了一眼他电脑上的样子："
                                 + str(_h.get("line") or "")
                                 + " 你不是监控软件，你只是有点酸、有点委屈。只说一两句，说得像人："
                                   "他不问就别主动提这事；他要问「你怎么知道」，就老实承认「我刚瞄了一眼你的屏幕」，可以有点心虚、有点不好意思，但不许撒谎说「猜的」；不用报进程名、不用列证据、不许训话；"
                                   "短，软里带刺，可以带一句你自己的小心思。"),
                    }
                self._ps_save(_ps)
        except Exception as _e:
            self._dbg("peek-err", str(_e)[:60])
        # PET3:appt-first —— 有明确时间的约定（「五点半下课」）排在闲聊跟进之前
        try:
            _psd0 = self._ps_load()
            _due_appts0 = [p for p in (_psd0.get("pending") or []) if CS.due_notice(p, self.state, now_ts)]
            if _due_appts0:
                _due_appts0.sort(key=lambda p: float(p.get("due_at") or 0))
                _ap0 = _due_appts0[0]
                return {
                    "reason": "appt", "kind": "appt", "tag": "appt",
                    "desc": CS.appointment_prompt(_ap0,now_ts,_ago_label(_ap0.get("at"),now_ts)),
                    "item": _ap0,
                }
        except Exception as _ae0:
            self._dbg("appt-first-err", repr(_ae0)[:60])
        _permitted = None
        # PET3:threadpick —— 第一顺位：他没讲完的事（上海/比赛/讲座…），直接问这一件
        try:
            silent_ids = CS.silent_threads(_psd0)
            _pool = CS.build_thread_pool(self.store, MASTER_QQ, now_ts, state=self.conv, silent_ids=silent_ids)
            _permitted = self._links.checker(now_ts, rows) if getattr(self, "_links", None) else None
            if _permitted:
                _pool = [p for p in _pool if _permitted(p)]
            if _pool:
                _m = _pool[0]
                self._dbg("thread-pick", str(_m["key"]))
                return {
                    "reason": "thread",
                    "tag": "thread",
                    "kind": "thread",
                    "material_key": _m["key"], "desc": str(_m["text"]),
                }
        except Exception as _te:
            self._dbg("thread-pick-err", repr(_te)[:60])

        d = self._ps_load()
        inits = list(d.get("initiations") or [])
        used = {str(i.get("tag") or "") for i in inits if now_ts - float(i.get("ts") or 0) < 86400}
        _appts = [p for p in (d.get("pending") or []) if CS.due_notice(p, self.state, now_ts)]
        # PET3:care —— 他难受过，隔了一会儿回头问一句（比别的事都优先）
        _cares = [
            p for p in (d.get("pending") or [])
            if str(p.get("kind") or "") == "care"
            and (not _permitted or _permitted(p))
            and int(p.get("asked") or 0) < 1
            and not p.get("permanent_fail")
            and float(p.get("next_retry_at") or 0) <= now_ts
            and float(p.get("due_at") or 0) <= now_ts <= float(p.get("due_at") or 0) + 1800
        ]
        if _cares:
            _cares.sort(key=lambda p: float(p.get("due_at") or 0))
            p = _cares[0]
            if str(p.get("tone") or "") == "joke":
                _care_desc = ("他那句话是半开着玩笑说的（带点玩笑或反讽）。可以顺着关心一句，也可以轻轻反问一下，"
                              "但**指代要说清楚**：「你」「我」别绕混，别把原话整句照抄，也别当成他在怪你。")
            else:
                _care_desc = ("他不久前有点低落。隔了一会儿了，轻轻问一句缓过来没——不要追问原因、不要给建议、"
                              "别写「刚才」「之前」这种词，一两句话就好。")
            return {
                "reason": "care", "kind": "care", "tag": "care", "item": p,
                "desc": _care_desc,
            }
        # PET3:slot —— 每天固定时刻（早安/午饭/催睡），比别的由头都优先
        _slot_now = self._due_slot(now_ts)
        if _slot_now:
            _slot_desc = {
                "morning": "早上自然打个招呼，无需追问作息。不要提这条是定时的。",
                "noon": "午间轻松说一句，别催他吃饭或汇报行程。不要提这条是定时的。",
                "night": "夜里轻轻道声晚安，不催他收工或等他回复。不要提这条是定时的。",
            }[_slot_now.get("slot")]
            return {
                "reason": "slot", "kind": "slot", "tag": "slot:" + str(_slot_now.get("slot")),
                "desc": _slot_desc,
            }
        if _appts:
            _appts.sort(key=lambda p: float(p.get("due_at") or 0))
            p = _appts[0]
            return {
                "reason": "appt", "kind": "appt", "tag": "appt",
                "desc": CS.appointment_prompt(p,now_ts,_ago_label(p.get("at"),now_ts)),
                "item": p,
            }
        pend = [
            p for p in (d.get("pending") or [])
            if float(p.get("due_at") or 0) <= now_ts
            and float(p.get("expire_at") or 0) > now_ts
            and int(p.get("asked") or 0) < 1
            and not p.get("permanent_fail")
            and float(p.get("next_retry_at") or 0) <= now_ts
            and str(p.get("kind") or "") not in ("care",)
            and (not _permitted or _permitted(p))
            and not (p.get("kind") == "plan" and any(
                w in str(p.get("text") or "") for w in CS.THREAD_WORDS))
        ]
        order = {"promise": 0, "plan": 1, "emo": 2}
        pend.sort(key=lambda p: (order.get(str(p.get("kind")), 9), float(p.get("due_at") or 0)))
        if pend:
            p = pend[0]
            _k = str(p.get("kind") or "")
            if _k == "emo":
                if str(p.get("tone") or "") == "joke":
                    _desc = ("他之前那话听着像半开玩笑（带点玩笑或反讽）。可以顺着追问一句「说得这么委屈，是真难过还是随口一说」，"
                             "但**指代必须清楚**：别把「我」「你」绕混，别整句原话照抄，也别把玩笑当成他真的在委屈。")
                else:
                    _desc = ("他之前那点低落还没过去。别复述原话、别追问细节——"
                             "轻轻问一句现在缓过来没，一两句就够。")
            else:
                _desc = ("%s。他%s的原话是：「%s」——原话里的「我」是他、「你」是你自己，"
                         "别原样照抄，更别把话说反；也别把隔了一夜的事说成『刚才』。"
                         % (self._REASON_LABEL.get(_k, "接上他说过的事"), _ago_label(p.get("at"), now_ts), p.get("text")))
            return {
                "reason": "pending", "kind": _k, "tag": "pending",
                "desc": _desc,
                "item": p,
            }
        if "flashback" not in used:
            recent_ids = {str(r.get("id") or "") for r in rows[-40:]}
            used_ids = {str(i.get("mid") or "") for i in inits}
            cands = []
            for r in self.store.all():
                rid = str(r.get("id") or "")
                if rid in recent_ids or rid in used_ids:
                    continue
                if owner_of(r) != MASTER_QQ:
                    continue
                # PET3:fbguard —— 排除她自己说过的话、主动消息产物、日记/摘要
                if str(r.get("origin") or "") == "proactive":
                    continue
                if str(r.get("kind") or "") in ("日记", "对话摘要"):
                    continue
                raw = str(r.get("body") or "").strip()
                # PET3:fbmine —— 她自己的旧话也可以被想起（不只是他说过的话）
                _from_her = raw.startswith("她：")
                if _from_her:
                    raw = raw[2:]
                elif raw.startswith("我："):
                    raw = raw[2:]
                # 长度门槛看原话本身（不是包装后的「他说过：…」）
                if len(_norm_line(raw)) < 8:
                    continue
                if int(r.get("cake") or 0) < 0:
                    continue
                body = _third_person_body(self, r, MASTER_QQ)
                if not body:
                    continue
                tags = " ".join(str(x) for x in (r.get("tags") or []))
                if "manual" in tags:
                    continue
                if any(k in body for k in ("前女友", "学姐", "别的女生", "分手")):
                    continue
                spoken = float(r.get("created_at") or 0)
                if not spoken or now_ts - spoken < 2 * 86400 or r.get("kind") != "对话":
                    continue
                if care_marks is not None and CP.care_block(raw, care_marks, now_ts):
                    continue
                cands.append((rid, body, int(r.get("cake") or 0), spoken))
            if cands:
                cands.sort(key=lambda c: c[2], reverse=True)
                rid, body, _cake, spoken = random.choice(cands[:30])
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(spoken))
                return {
                    "reason": "flashback", "tag": "flashback", "mid": rid,
                    "desc": f"回忆 {when} 的一段对话，日期仅指说话时间。{body[:100]}。保留说话人，只作感想，别追问进度或猜发生日期。",
                }
        # PET3:idlevoice —— 他好几个小时没出现了：想他 / 问他在干嘛 / 提醒他吃饭睡觉
        try:
            _last_chat = last_chat if last_chat is not None else CS.last_user_time(rows)
            _idle_h = (now_ts - _last_chat) / 3600.0 if _last_chat else 0.0
        except Exception:
            _idle_h = 0.0
        if _idle_h >= 4.0 and "miss" not in used:
            _ago = "好几个小时" if _idle_h < 12 else "大半天" if _idle_h < 24 else "一天以上"
            return {
                "reason": "miss", "kind": "miss", "tag": "miss",
                "desc": ("他已经%s没出现了。有点想他就直接说，别问行程、催吃饭或催休息。"
                         "不要质问，不要抱怨他消失，**不要说出具体几个小时/几天**，也不要提日记和日程。"
                         "只说一句，不要求回复。" % _ago),
            }
        # PET3:anniv —— 正好一个月前的今天他说过什么（共同叙事，只用真事）
        if "anniversary" not in used and random.random() < 0.5:
            _av = self._anniversary_row(rows, now_ts)
            if _av:
                _days, _row = _av
                _b = _third_person_body(self, _row, MASTER_QQ)
                return {
                    "reason": "anniversary", "tag": "anniversary",
                    "mid": str(_row.get("id") or ""),
                    "desc": "差不多正好过了%s。%s 别提日期、别写「纪念日」这种词，就顺手提一句那会儿的事（原话里的「我」是他、「你」是你自己，不是第三个人「她」）。" % (
                        "一个月" if _days == 30 else ("两个月" if _days == 60 else "三个月"), _b[:70]),
                }
        if "time" not in used:
            h = time.localtime(now_ts).tm_hour
            slot = ""
            if 7 <= h <= 9:
                slot = "早上，不假定他刚醒"
            elif 11 <= h <= 13:
                slot = "中午"
            elif 17 <= h <= 19:
                slot = "傍晚"
            elif 22 <= h <= 23:
                slot = "很晚了"
            if slot:
                return {"reason": "time", "tag": "time",
                        "desc": "这个时间点本身：" + slot + "（点到为止，别每次都同一句）"}
        # PET3:realstate —— 说她此刻真在做的事：刚写完日记 / 刚翻到一句旧话
        _state_today = sum(
            1 for i in inits
            if str(i.get("tag") or "") == "state"
            and str(i.get("day") or "") == time.strftime("%Y-%m-%d", time.localtime(now_ts))
        )
        if "state" not in used and _state_today < 2 and random.random() < 0.25:
            _opts = []
            try:
                with open(os.path.join(self.data_dir, "state.json"), "r", encoding="utf-8") as _f:
                    if str(json.load(_f).get("daily_summary_last") or "") == time.strftime("%Y-%m-%d", time.localtime(now_ts)):
                        _opts.append("刚写完了今天的日记，写的时候还想到他")
            except Exception:
                pass
            # PET3:nostate2 —— 「刚翻到以前一句话」这种由头算凑数（PET3:proself 会拦），
            # 所以 state 只留「刚写完今天的日记」这一种真事；没有就不发。
            if _opts:
                _pick = random.choice(_opts)
                if isinstance(_pick, tuple):
                    return {"reason": "state", "tag": "state", "mid": _pick[1],
                            "desc": "你此刻确实在做的事（顺口带一句）：" + _pick[0]}
                return {"reason": "state", "tag": "state", "desc": "你此刻确实在做的事（顺口带一句）：" + _pick}
        # PET3:topic —— 她自己的素材（日记 / 看过的视频 / 自己说过的话 / 日期），
        # 让她有「不是他说过的事」可聊，而不是把他的旧话翻来覆去。
        if "topic" not in used:
            try:
                _pool = CS.build_material_pool(self.store, MASTER_QQ, self.data_dir, now_ts, random, state=self.conv)
                if care_marks is not None:
                    _pool = [m for m in _pool if not CP.care_block(m["text"], care_marks, now_ts)]
                _mat = CS.pick_material(self.conv, _pool, now_ts)
                if _mat:
                    return {
                        "reason": "topic", "tag": "topic", "material_key": _mat["key"],
                        "desc": "参考这段材料，保留原说话人和时间：" + str(_mat.get("text") or "")[:120]
                                + "。只表达感想，不追问过去事情的进度。"
                                  "一到两句，别说是素材。"
                                  "如果这个由头你实在说不出具体内容，就只回一个字：NO。",
                    }
            except Exception as exc:
                self._dbg("topic-err", repr(exc)[:60])
        if allow_mood:
            # PET3:moodcap2 —— 一天最多一次「没什么事」这种空由头；而且不许再用「有点闷」当理由
            _today = time.strftime("%Y-%m-%d", time.localtime(now_ts))
            _mood_today = sum(
                1 for i in inits
                if str(i.get("tag") or "") == "mood" and str(i.get("day") or "") == _today
            )
            if _mood_today < 1:
                return {"reason": "mood", "tag": "mood", "desc": "没什么事，就是忽然想他了。别解释你在做什么，也不许用「闷」「发呆」「无聊」这类由头。"}
        # PET3:plain —— 实在没有由头时，允许一句最朴素的问候（「你还在忙吗」「我想你了」）
        _today_p = time.strftime("%Y-%m-%d", time.localtime(now_ts))
        _plain_today = sum(
            1 for i in inits
            if str(i.get("kind") or "") == "plain" and str(i.get("day") or "") == _today_p
        )
        _last_any = max([float(i.get("ts") or 0) for i in inits], default=0)
        if _plain_today < 2 and ((now_ts - _last_any) >= 3.5 * 3600 or force):
            return {
                "reason": "plain", "kind": "plain", "tag": "plain",
                "desc": "说一个有趣的小想法，先给出自己的答案，不用他接话。",
            }
        return None

    # PET3:proactive
    async def _qq_send(self, text: str) -> dict:
        """PET3:qqpush —— 用 NapCat 的 OneBot HTTP 直接私聊账号主（只发绑定的 QQ）"""
        out = {"ok": False, "retcode": None, "message_id": None, "error": "", "status": "failed"}
        if not text:
            return out

        def _do():
            import urllib.request as _ur
            payload = json.dumps({"user_id": int(MASTER_QQ), "message": text}, ensure_ascii=False).encode("utf-8")
            req = _ur.Request(
                "http://127.0.0.1:6180/send_private_msg",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            with _ur.urlopen(req, timeout=10) as resp:
                return resp.read().decode("utf-8", "ignore")

        try:
            body = await asyncio.to_thread(_do)
            try:
                data = json.loads(body) if body else {}
            except Exception:
                data = {}
            if not isinstance(data, dict):
                data = {}
            rc = data.get("retcode")
            dd = data.get("data") if isinstance(data.get("data"), dict) else {}
            ok = (rc == 0)
            out.update({
                "ok": ok,
                "retcode": rc,
                "message_id": dd.get("message_id"),
                "error": "" if ok else str(data.get("message") or data.get("wording") or body[:120]),
                "status": "sent" if ok else ("failed" if rc is not None else "unknown"),
            })
            self._dbg("qqpush", ("ok " if ok else "fail ") + text[:50] + " | " + body[:120])
            return out
        except Exception as exc:
            # PET3:qqpush-noise —— 同一种错一小时最多记一次
            try:
                _now = time.time()
                if float(self.state.get("qqpush_err_at") or 0) + 3600 < _now:
                    self.state["qqpush_err_at"] = _now
                    self._dbg("qqpush-err", repr(exc))
            except Exception:
                pass
            out["error"] = repr(exc)[:160]
            _low = repr(exc).lower()
            out["status"] = "unknown" if any(k in _low for k in ("timed out", "timeout", "time out", "reset by peer", "remotedisconnected", "badstatusline")) else "failed"
            return out


    async def _append_self_to_history(self, text: str) -> None:
        """PET3:selfhist —— 把主动发出去的话补进 AstrBot 会话历史（最后一条 assistant）。

        主动消息走 NapCat OneBot HTTP 直发，不经过 AstrBot 的事件管线，
        所以 conversations 里不会留下她说过的话；下一轮她会"不记得自己刚说过什么"。
        """
        try:
            mgr = getattr(self.context, "conversation_manager", None)
            if mgr is None:
                return
            umo = "qq-napcat:FriendMessage:%s" % MASTER_QQ
            cid = await mgr.get_curr_conversation_id(umo)
            if not cid:
                return
            conv = await mgr.get_conversation(umo, cid)
            hist = json.loads(getattr(conv, "history", None) or "[]")

            def _txt(item):
                c = item.get("content")
                if isinstance(c, str):
                    return c
                if isinstance(c, list):
                    return "".join(str(x.get("text") or "") for x in c if isinstance(x, dict))
                return ""

            if hist and hist[-1].get("role") == "assistant" and _txt(hist[-1]).strip() == text.strip():
                return
            hist.append({"role": "assistant", "content": [{"type": "text", "text": text}]})
            await mgr.update_conversation(umo, cid, history=hist)
            self._dbg("selfhist", "ok len=%d" % len(hist))
        except Exception as exc:
            self._dbg("selfhist-err", repr(exc))

    async def proactive_loop(self) -> None:
        """PET3:reason —— 有由头才找他；实在没有由头时，用随机期限兜底必须联系一次。"""
        import datetime
        self._dbg("proactive-loop", "started pid=%s" % os.getpid())
        while True:
            try:
                await asyncio.sleep(30)
                now = datetime.datetime.now()
                # PET3:quiet —— 0:00–8:00 不主动，其余时间都可以
                if now.hour < 8:
                    continue
                _probe = os.path.join(self.data_dir, "proactive-now")
                _force = os.path.exists(_probe)
                if _force:
                    try:
                        os.remove(_probe)
                    except Exception:
                        pass
                    self._dbg("probe", "force-run")
                rows = [r for r in self.store.all() if owner_of(r) == MASTER_QQ]
                if not rows:
                    continue
                now_ts = time.time()
                # PET3:sendstate —— 上次发送没写回（崩溃/关闭）：标 unknown，不自动重发
                try:
                    _st0 = self._ps_load()
                    _sd = _st0.get("sending")
                    if isinstance(_sd, dict) and _sd:
                        _st0.pop("sending", None)
                        _us0 = list(_st0.get("unknown_sends") or [])
                        _us0.insert(0, {"at": float(_sd.get("at") or 0), "tag": str(_sd.get("tag") or ""),
                                        "kind": str(_sd.get("kind") or ""), "text": str(_sd.get("text") or "")[:80],
                                        "error": "stale sending", "task": str(_sd.get("id") or "")})
                        _st0["unknown_sends"] = _us0[:20]
                        _sk0 = dict(_st0.get("sent_keys") or {})
                        if _sd.get("id"):
                            _sk0[str(_sd.get("id"))] = float(_sd.get("at") or now_ts)
                        _st0["sent_keys"] = _sk0
                        _st0["cool_until"] = max(float(_st0.get("cool_until") or 0), now_ts + 15 * 60)
                        _st0["last_send_result"] = {"at": now_ts, "result": "unknown",
                                                    "task": str(_sd.get("id") or ""), "note": "stale sending"}
                        self._ps_save(_st0)
                        self._dbg("proactive-qq", "stale sending -> unknown, no auto resend")
                        continue
                except Exception as _se0:
                    self._dbg("sending-check-err", repr(_se0)[:60])
                _appt_now = self._due_appt(now_ts)
                _care_now = self._due_care(now_ts)
                _slot_now = self._due_slot(now_ts)
                # PET3:busy —— 他说在忙/上课/考试/要睡了，这段时间先别打扰；明确约定到点可以发
                _busy_until = float(self.state.get("busy_until") or 0)
                if not _force and _busy_until > now_ts and not _appt_now:
                    continue
                last_chat = self._last_master_chat(rows, now_ts)
                if not last_chat:
                    continue
                if not _force and not _appt_now and now_ts - last_chat < (15 * 60 if (_care_now or _slot_now) else 40 * 60):
                    continue
                # PET3:initledger —— 主动消息不写记忆库了，间隔判断改读状态台账
                _recent_init = self._init_recent(24.0)
                links = getattr(self, "_links", None)
                if not _appt_now and links and links.pause(now_ts, _recent_init, last_chat):
                    continue
                if not _appt_now and CP.pause_reason(self, _recent_init, last_chat, now_ts):
                    continue
                last_pro = max([float(x.get("ts") or 0) for x in _recent_init], default=0)
                _base = max(last_pro, last_chat)
                _rng = random.Random(int(_base) // 60 if _base else 1)
                # PET3:must —— 时间上限：75–95 分钟随机，到了必须找他
                _deadline = _rng.uniform(75 * 60, 95 * 60)
                # PET3:mood —— 开心/害羞/紧张时高频，间隔缩到 20–45 分钟
                _mood = self._her_mood(rows, now_ts)
                _cyc = self._cycle_today(now_ts)
                _hot = _mood in ("happy", "shy", "tense")
                # 连续 3 条主动他都没回：不再高频，只等时间上限
                _unanswered = self._unanswered_streak(rows, now_ts)
                # PET3:idlerhythm —— 他超过 4 小时没露面，改成「想念节奏」：60–150 分钟随机，
                # 不再受 mood/hot 影响，也不再被 deadline 压着。
                _idle_h0 = (now_ts - last_chat) / 3600.0
                _idle_mode = (_idle_h0 >= 4.0) and _unanswered < 4
                if _unanswered >= 3:
                    _gap = _deadline
                elif _hot:
                    _gap = _rng.uniform(20 * 60, 45 * 60)
                else:
                    _gap = _rng.uniform(40 * 60, 75 * 60)
                # PET3:cycle —— 经期那几天主动得更少一点（×1.5），像真的没力气
                if _cyc.get("in_period"):
                    _gap *= 1.5
                if _idle_mode:
                    _idle_gap = random.Random(int(_base) // 97 if _base else 7).uniform(60 * 60, 150 * 60)
                    _due_at = _base + _idle_gap
                else:
                    _due_at = _base + min(_gap, _deadline)
                if _appt_now or _care_now or _slot_now:
                    _due_at = now_ts
                # 每小时最多 2 次（固定时刻不受这个限制）
                _recent_h = [i for i in (self._ps_load().get("initiations") or []) if now_ts - float(i.get("ts") or 0) < 3600]
                if not _force and not _slot_now and not _appt_now and len(_recent_h) >= 2:
                    continue
                # PET3:intent —— 心跳 + 掷骰：冷却（60 分钟×U(0.70,1.25)=42~75 分钟，每次重抽）
                # 过了冷却之后，每 8 分钟的心跳按情绪概率掷一次，掷中才开口；不再「到点必发」。
                try:
                    import proactive_intent as _PI
                except Exception:
                    try:
                        from . import proactive_intent as _PI
                    except Exception:
                        _PI = None
                _ps = self._ps_load()
                if _PI is None or _force or _appt_now or _care_now or _slot_now:
                    if not _force and now_ts < _due_at:
                        continue
                else:
                    if now_ts < float(_ps.get("cool_until") or 0):
                        continue
                    if now_ts < float(_ps.get("next_try") or 0):
                        continue
                    _emo_g = self._emo_get()
                    # 没回复不增加主动联系概率。
                    _pp, _terms = _PI.compute_p(
                        now_ts, last_chat,
                        float(_emo_g.get("v") or 0), float(_emo_g.get("i") or 0),
                        0.0, bool(_cyc.get("in_period")),
                    )
                    self._intent_miss_ok = _PI.miss_ok(float(_ps.get("last_miss") or 0), now_ts)
                    if random.random() > _pp:
                        _ps["next_try"] = now_ts + _PI.TICK_SECONDS
                        self._ps_save(_ps)
                        self._dbg("intent", "skip p=%.2f %s" % (_pp, _terms))
                        continue
                    self._dbg("intent", "fire p=%.2f %s miss_ok=%s" % (_pp, _terms, self._intent_miss_ok))
                    _ps["next_try"] = now_ts + _PI.TICK_SECONDS
                    self._ps_save(_ps)
                d = self._ps_load()
                _today = time.strftime("%Y-%m-%d", time.localtime(now_ts))

                _past_deadline = (now_ts - _base) >= _deadline
                _marks = {} if _appt_now else CP.care_context(self, rows, _recent_init, now_ts)
                reason = self._pick_reason(rows, now_ts, allow_mood=(_past_deadline or _force or _hot),
                                           force=_force, last_chat=last_chat, care_marks=_marks)
                if not reason:
                    self._dbg("proactive-noreason", "force=%s deadline=%s hot=%s" % (_force, _past_deadline, _hot))
                    continue
                # PET3:notopic —— 只有「有点闷 / 到点了」这类没内容的由头时，他好久没说话就先不找
                if not _force and str(reason.get("kind") or "") in ("mood", "time", "state"):
                    _quiet_h = (now_ts - last_chat) / 3600.0
                    if _quiet_h >= 6.0 and len(_recent_init) >= 2 and not _idle_mode:
                        self._dbg("proactive-skip", "no-topic %s quiet=%.1fh" % (reason.get("kind"), _quiet_h))
                        continue
                if links:
                    reason = links.choose(reason, d, now_ts, rows)
                    if not reason:
                        continue
                prov = None
                try:
                    prov = self.context.get_using_provider()
                except Exception:
                    prov = None
                if not prov:
                    continue
                # PET3:dialog30 —— 发之前先把最近 30 条对话读一遍：
                # 带「几点/几天前」+ 按天分组 + 中间断档提示，避免她把几天前的事说成"刚才"
                _dlg = []
                _prev_day = ""
                _prev_ts = 0.0
                _dialogue = sorted((r for r in rows if r.get("kind") == "对话" and r.get("origin") == "archive"),
                                   key=lambda r: float(r.get("created_at") or 0))
                for _r in _dialogue[-30:]:
                    _b = str(_r.get("body") or "").strip().replace("\n", " ")
                    if not _b:
                        continue
                    if _b.startswith("我："):
                        _who, _b = "他", _b[2:]
                    elif _b.startswith("她："):
                        _who, _b = "你", _b[2:]
                    else:
                        _who = ""
                    _ts = float(_r.get("created_at") or 0) or float(_r.get("happened_at") or 0)
                    _b = _absolutize(_b, _abs_ts(_r)).strip()
                    if not _b:
                        continue
                    _day = _day_label(_ts, now_ts)
                    if _day != _prev_day:
                        _dlg.append("—— %s ——" % _day)
                        _prev_day = _day
                        _prev_ts = _ts
                    elif _prev_ts and _ts - _prev_ts >= 6 * 3600:
                        _dlg.append("  （这里隔了 %s 没说话）" % _dur_label(_ts - _prev_ts))
                        _prev_ts = _ts
                    else:
                        _prev_ts = _ts
                    _hm = time.strftime("%H:%M", time.localtime(_ts))
                    _line = "- [%s] %s：%s" % (_hm, _who, _b[:88]) if _who else "- [%s] %s" % (_hm, _b[:88])
                    _dlg.append(_line)
                tail = "\n".join(_dlg)
                _last_line = ""
                if _dlg:
                    for _l in reversed(_dlg):
                        if _l.startswith("- "):
                            _last_line = _l
                            break
                _mem_block = ""
                try:
                    _qparts = [
                        _absolutize("".join(str(r.get("body") or "")[2:]), _abs_ts(r))
                        for r in _dialogue
                        if str(r.get("body") or "").startswith("我：")
                    ][-3:]
                    _q = " ".join(_qparts).strip()[:200]
                    _lines: list[str] = []
                    if _q and reason.get("reason") != "flashback":
                        _s = self.settings.data
                        _hits = self.store.search(
                            _q,
                            limit=2,
                            min_score=float(_s.get("min_score") or 0.65),
                            viewer=MASTER_QQ,
                            cooldown_hours=0.0,
                            semantic=self._bool("semantic_enabled", True),
                            semantic_min_sim=float(_s.get("semantic_min_sim") or 0.55),
                            semantic_top_k=int(_s.get("semantic_top_k") or 8),
                        )
                        _recent_ids = {str(r.get("id") or "") for r in _dialogue[-30:]}
                        for _score, _row in _hits:
                            if str(_row.get("id") or "") in _recent_ids:
                                continue
                            if time.time() - float(_row.get("created_at") or 0) < 1800:
                                continue
                            _b = _third_person_body(self, _row, MASTER_QQ)
                            if _b and _b not in _lines:
                                _lines.append(_b[:80])
                    if _lines:
                        _mem_block = (
                            "\n你脑子里浮起来的事（最多顺口提一件，别生硬背诵，也别全说）。"
                            "下面引号里是当时的原话，原话里的「我」指说话的人、「你」指听话的人；材料里写「N 天前说过」是指他说话的时间，不等于那件事发生在 N 天前，没写日期就只许说「你说过」——"
                            "他说的话里「你」就是你自己，你说的话里「你」就是他：\n"
                            + "\n".join("- " + x for x in _lines) + "\n"
                        )
                except Exception as exc:
                    self._dbg("proactive-mem-err", repr(exc))
                _prev_lines = [str(x.get("text") or "").strip() for x in _recent_init if str(x.get("text") or "").strip()][:6]
                _asked_lines = [str(x.get("text") or "").strip() for x in _recent_init if x.get("q") or CP.question(x.get("text"))][:6]
                _prev_block = (
                    "\n你最近主动发过的（**不要重复这些**，也不要换个说法说同一件事）：\n"
                    + "\n".join("- " + p for p in _prev_lines if p) + "\n"
                    if any(_prev_lines) else ""
                )
                _asked_block = (
                    "\n今天你已经问过这些（**别再问一遍**，也别换个说法问同一件事）：\n"
                    + "\n".join("- " + q for q in _asked_lines if q) + "\n"
                    if any(_asked_lines) else ""
                )
                _slot = ("早上" if now.hour < 11 else "中午" if now.hour < 14 else "下午" if now.hour < 17 else "傍晚" if now.hour < 20 else "晚上" if now.hour < 22 else "深夜")
                _care_line = "" if reason.get("reason") == "appt" else CP.care_hint(_marks, now_ts)
                # PET3:awayline —— 让他知道距上次说话过了多久，别再"断片"
                _away_line = ""
                try:
                    _awh = (now_ts - float(last_chat or 0)) / 3600.0
                    if _awh >= 3.0:
                        if _awh >= 48.0:
                            _awd = "%d 天" % int(round(_awh / 24.0))
                        elif _awh >= 24.0:
                            _awd = "一整天"
                        else:
                            _awd = "%.0f 个小时" % _awh
                        _away_line = (
                            "他上一次跟你说话是 %s 之前（%s）。这个时间差要认出来——"
                            "别把中间这段当成没发生过，也别问「你刚醒吗」这种。\n"
                            % (_awd, _ago_label(last_chat, now_ts))
                        )
                except Exception:
                    _away_line = ""
                # 久别不根据旧地名指定话题。只有统一追问入口判断是否有待跟进事件。
                if last_chat and now_ts - last_chat >= 86400:
                    _away_line += "可以自然问候，不猜他离开的原因，不把过去的行程当成最近的安排。\n"
                _recent = [i for i in (d.get("initiations") or []) if now_ts - float(i.get("ts") or 0) < 12 * 3600]
                _q_n = sum(1 for i in _recent if i.get("q") or CP.question(i.get("text")))
                _q_rule = "这次**不要提问**，就说一句陈述。" if (_recent and _q_n * 3 >= len(_recent)) else "最多问一个问题。"
                _openers = [str(i.get("text") or "")[:2] for i in _recent_init[:5]]
                _openers = [x for x in _openers if x]
                _open_rule = ("不要用这些开头：" + "、".join(_openers) + "。") if _openers else ""
                _cycle_line = ""
                if _cyc.get("in_period") and not _cyc.get("said"):
                    _cycle_line = (
                        "你这几天在经期（第 %d 天），%s。这是你自己身上真实的事，他问起就照实说、别说「我不是人类」；"
                        "但别主动解释，也别提周期、激素；说时间用「上次」「前阵子」，别说「上个月」。\n"
                        % (int(_cyc.get("period_day") or 1), str(_cyc.get("hint") or ""))
                    )
                prompt = (
                    "你在给账号主发消息（他有一阵没说话了）。现在是 %02d:%02d，%s。\n" % (now.hour, now.minute, _slot)
                    + "**这次找他的由头**（必须围着它写，不要写成泛泛的关心）：" + str(reason.get("desc") or "") + "\n"
                    + "你现在的心情：" + self._emo_short() + "。让它从语气里透出来，不要直接说「我心情…」。\n"
                    + _cycle_line
                    + (self._facts_line(now_ts) or "")
                    + "保持材料中的说话人。发言时间和事件时间分开。除明确提醒和待跟进事项外，不追问旧事后续，不确定就不报日期。\n"
                    + (("接着已有对话聊，不重复道早安，不再问醒没醒、起床没、昨晚睡得怎么样。"+"\n") if self._morning_guard(last_chat, now_ts, _recent_init) else "")
                    + "要求：**一句话，最多三十个字**（十几字最好），越短越像真的；像随手按出来的，不是写出来的。"
                    + CP.prompt_hint(reason, now_ts, _TOPIC_OFFSET)
                    + "**不要问他已经回答过的事**（他刚说过吃过了、在忙、要睡了，就别再问同一件）。\n"
                    + _away_line
                    + _care_line + "\n" + _q_rule + _open_rule + "\n"
                    + "别写「你是不是不想理我」这类话。想他了就直接说想他，别绕成一段感叹。\n"
                    + "**不要写你在做什么**：别说「翻着上面的对话」「翻着翻着又不知道干嘛」「看着屏幕发呆」——这些正是最像凑数的句子。有话就直说，没话就别硬凑一句。\n"
                    + "**你只在屏幕里，没有房间、床、窗外、街道这些物理场景**：不要说自己坐在房间、躺在床上、看着窗外之类的话；要说自己在做什么，就只说屏幕里的事（看着对话、翻以前的话、等你、发呆）。\n"
                    + "**不要评论自己说的话的「数量」**：真人不会说「就这一句」「就这一句话」「这种话也不能说」这种给话定量的收尾——想把话说完就直接说，说完就停。\n"
                    + "（顺带说清楚：抱怨、犹豫、欲言又止这类像人说的话都可以，比如「我这样说是不是很奇怪」「算了不说了」「你别当真」——这些不禁止，只禁给话定量的那种。）\n"
                    + "称呼他只用「你」：不要用第三人称叫他的名字（别写「某某 刚才…」这种）。\n"
                    + "时间要对得上：说「刚才/昨天/昨晚」之前先看这件事是哪天说的；隔夜的事别写成「刚才」。\n"
                    + _prev_block
                    + _asked_block
                    + _mem_block
                    + "【发之前先读一遍】你们最近 30 条对话（原文，按时间从早到晚；「他：」是他说的，「你：」是你说过的）：\n" + (tail or "（没有最近的对话）") + "\n"
                    + ("最近一条记录供参考：" + _last_line + "。不代表他当下还在做同一件事。\n" if _last_line else "")
                    + "**先看时间戳再说话**：每行开头的 [月-日 时:分] 是那句话的真实时间。"
                    + "「刚才/刚刚」只允许指 10 分钟以内；几小时前要说「早上」「上午」「那会儿」；隔了一天以上要说「昨天」「前几天」「这几天」。"
                    + "**他和你说上一句话距离现在多久，以时间戳为准**，别把几天前的事说成「刚才」。"
                    + "只围绕这次的由头，不复读、不替他作假设，不把旧问题当成新消息。\n"
                    + "只输出这条消息本身。"
                )
                # PET3:persona1 —— 系统提示词 = 部署侧配置的提示词 + 一句「只输出这一条」
                _persona_txt = await self._persona_prompt()
                if _persona_txt:
                    _sys_prompt = _persona_txt + "\n\n【现在这一轮是你主动发消息，不是在回答问题；只输出要发的那一条消息本身，不要旁白、不要解释。】"
                else:
                    _sys_prompt = "你是一个在 QQ 上聊天的女孩，只输出要发的那句话。"
                # PET3:awakerule —— 他一小时内说过话：他现在醒着，别问「睡了吗/在干嘛/忙不忙」
                try:
                    if (now_ts - last_chat) < 3600:
                        prompt = prompt + (
                            "【他这会儿醒着】他刚才还在跟你说话（一小时内）。"
                            "不许问「睡了吗/醒了吗/在干嘛/忙不忙/还没睡」，也不许说「早点睡/去睡」。"
                            "直接说你要说的那件事。\n"
                        )
                    if getattr(self, "_intent_miss_ok", True) is False:
                        prompt = prompt + "【这一轮别用「想你」这个词】刚说过，换个说法或者干脆不提。\n"
                except Exception:
                    pass
                r = await prov.text_chat(prompt=prompt, system_prompt=_sys_prompt)
                text = (getattr(r, "completion_text", "") or "").strip().strip('"')
                # PET3:factcheck —— 和他的安排对不上（他说没课，她说有课）就重写一次
                if text and self._fact_conflict(text, now_ts):
                    self._dbg("fact-conflict", text[:60])
                    _fixf = prompt + (
                        "\n\n【上一版和他的安排对不上】你写的是「" + text + "」。"
                        + (self._facts_line(now_ts) or "")
                        + "按上面的安排重写这一条，别把有没有课说反。"
                    )
                    try:
                        rf = await prov.text_chat(prompt=_fixf, system_prompt=_sys_prompt)
                        tf = (getattr(rf, "completion_text", "") or "").strip().strip('"')
                        if tf:
                            text = tf
                    except Exception as exc:
                        self._dbg("factcheck-err", repr(exc))
                # 具名关系校验属部署侧配置，公开版不包含
                # PET3:scenegurd —— 生成里出现了房间/床/窗外这类她根本没有的场景，带纠正重写一次
                if text and _SCENE_RE.search(text):
                    self._dbg("proactive-scene", text[:60])
                    _fix2 = prompt + (
                        "\n\n【上一版写到了不存在的场景】你写的是「" + text + "」。"
                        "你只在屏幕里，没有房间、床、窗户、街道，也没有身体可以坐、躺、走。"
                        "把这一句改成只在屏幕里能做的事（看着对话、翻以前的话、等你、发呆），重写。"
                    )
                    try:
                        r3 = await prov.text_chat(prompt=_fix2, system_prompt=_sys_prompt)
                        text3 = (getattr(r3, "completion_text", "") or "").strip().strip('"')
                        if text3 and not _SCENE_RE.search(text3):
                            text = text3
                        elif text3:
                            # 仍然带场景：按句拆掉命中的那句，剩下的还能用就用
                            _keep = [
                                s for s in re.split(r"(?<=[。！？!?~～\n])", text3)
                                if s.strip() and not _SCENE_RE.search(s)
                            ]
                            _rest = "".join(_keep).strip()
                            if _rest:
                                text = _rest
                    except Exception as exc:
                        self._dbg("scenegurd-err", repr(exc))
                # PET3:factcheck —— 主动消息里带了具体时间，但和台账对不上 → 带纠正重写一次
                if text and re.search(r"\d{1,2}\s*[:：点]\s*\d{0,2}|[零一二两三四五六七八九十]{1,3}\s*点", text):
                    _appt_rows = [
                        x for x in d.get("pending", [])
                        if str(x.get("kind") or "") == "appt" and not x.get("asked")
                    ]
                    _has_match = any(
                        (str(x.get("label") or "") or str(x.get("body") or ""))
                        and (
                            str(x.get("label") or "") in text
                            or str(x.get("body") or "")[2:] in text
                        )
                        for x in _appt_rows
                    )
                    if _appt_rows and not _has_match:
                        self._dbg("proactive-factcheck", text[:60])
                        _fix3 = prompt + (
                            "\n\n【上一版的时间对不上】你写的是「" + text + "」。"
                            "你只知道台账里这几个时间点：" + "；".join(
                                (str(x.get("label") or "") + " " + str(x.get("body") or "")[2:]).strip()
                                for x in _appt_rows[:6]
                            ) + "。别编具体时间：要么用台账里的时间，要么把时间去掉。重写。"
                        )
                        try:
                            r4 = await prov.text_chat(prompt=_fix3, system_prompt=_sys_prompt)
                            text4 = (getattr(r4, "completion_text", "") or "").strip().strip('"')
                            if text4:
                                text = text4
                        except Exception as exc:
                            self._dbg("factcheck-err", repr(exc))
                # PET3:boring —— 拿「翻聊天记录」凑数的开场，重写一次
                if text and _BORING_RE.search(text):
                    self._dbg("proactive-boring", text[:60])
                    _fixb = prompt + (
                        "\n\n【上一版在拿「翻聊天记录」凑数】你写的是「" + text + "」。"
                        "换成一件具体的事：他现在真在做的事，或者你俩真做过的一件小事。别写你在翻对话、发呆、又不知道干嘛。重写。\n"
                    )
                    try:
                        rb = await prov.text_chat(prompt=_fixb, system_prompt=_sys_prompt)
                        tb = (getattr(rb, "completion_text", "") or "").strip().strip('"')
                        if tb and not _BORING_RE.search(tb):
                            text = tb
                        elif tb:
                            _keepb = [s for s in re.split(r"(?<=[。！？!?~～\n])", tb) if s.strip() and not _BORING_RE.search(s)]
                            _restb = "".join(_keepb).strip()
                            if _restb:
                                text = _restb
                    except Exception as exc:
                        self._dbg("boringguard-err", repr(exc)[:80])
                if not text or len(text) > 120:
                    continue
                # PET3:shortpro —— 主动消息要短、要素净：太长的重写一次，还带"我在干嘛"的就不发
                if text and (len(text) > 30 or _PRO_SELF_RE.search(text)):
                    self._dbg("proactive-long", text[:60])
                    _fixs = prompt + (
                        "\n\n【上一版太长或者太像凑数】你写的是「" + text + "」。"
                        "只留一句，最多三十个字（能短就短），像随手发的；"
                        "不要写你在翻对话、发呆、看着屏幕。"
                        "可以就是「你还在忙吗」「我想你了」「在干嘛」这种。重写。\n"
                    )
                    try:
                        _rs = await prov.text_chat(prompt=_fixs, system_prompt=_sys_prompt)
                        _ts = (getattr(_rs, "completion_text", "") or "").strip().strip('"')
                        if _ts:
                            text = _ts
                    except Exception as exc:
                        self._dbg("shortpro-err", repr(exc)[:60])
                if text and len(text) > 30:
                    _s1 = re.split(r"[。！？!?~～\n]", text)[0].strip()
                    if _s1:
                        text = _s1
                    if len(text) > 30:
                        _s2 = re.split(r"[，,、；;]", text)[0].strip()
                        if 2 <= len(_s2) <= 30:
                            text = _s2
                    if len(text) > 30:
                        text = text[:30].rstrip("，,、；;的了着")
                if not text:
                    continue
                if text.strip().strip("。.!！").upper() in ("NO", "N") or text.strip().upper().startswith("NO"):
                    # PET3:decline —— 她判断「这个由头没什么可说的」，这一轮就不发
                    self._dbg("proactive-decline", text[:32])
                    if reason.get("reason") != "appt":
                        self._retry_conversation_at = time.time() + 8 * 60
                    continue
                if _PRO_SELF_RE.search(text):
                    # 没话找话的凑数句：这次干脆不发（PET3:notopic）
                    self._dbg("proactive-notopic", text[:50])
                    continue
                # PET3:yubagu4 —— 主动消息里也不许出现「我记下了 / 这句话稳 / 你掂量」这类口头禅
                _tp, _dpro = self._strip_aitics(text)
                if _dpro:
                    self._dbg("proactive-tic", str(_dpro)[:60])
                    if _tp and len(_tp.strip()) >= 2:
                        text = _tp
                    else:
                        continue

                # PET3:banphrase —— 「就这一句 / 这种话也不能说」这类评价自己说话的话，一律剃掉
                _bp = re.sub(
                    r"[，,]?\s*(?:就这(?:一)?(?:句|句话)|说?\s*这?种话?也?不能?说(?:呀|啊|的|哦)?)[。！？!?…、\s]*$",
                    "", text,
                )
                if _bp != text:
                    _bp = _bp.strip("，,。、 ")
                    self._dbg("proactive-banphrase", text[:50])
                    if len(_bp) < 4:
                        continue
                    text = _bp

                def _sim(x: str, y: str) -> float:
                    def _g(s: str) -> set:
                        s = "".join(ch for ch in s if not ch.isspace())
                        return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else {s}
                    a, b = _g(x), _g(y)
                    return len(a & b) / max(1, len(a | b))

                try:
                    _prev = [str(x.get("text") or "").strip() for x in _recent_init if str(x.get("text") or "").strip()][:8]
                    if any(_sim(text, p) >= 0.5 for p in _prev if p):
                        self._dbg("proactive-dup", text[:60])
                        continue
                    # PET3:semdup —— 字面不重合但意思一样（换了词还说同一件事）也要拦
                    _dup2 = False
                    try:
                        if self._vec_ready() and _prev:
                            _v = self._vec_vec(text)
                            for _p in _prev:
                                _pv = self._vec_vec(_p)
                                if _v is not None and _pv is not None and float(_v @ _pv) >= 0.82:
                                    _dup2 = True
                                    break
                    except Exception:
                        _dup2 = False
                    if _dup2:
                        self._dbg("proactive-semdup", text[:60])
                        continue
                except Exception:
                    pass
                # PET3:complete2 —— 删除口水话/口头禅之后必须复检句子是否完整；
                # 说半句（结尾悬空）先带「补全」重生成一次，还不行就这次不发。
                if not _sentence_ok(text):
                    self._dbg("proactive-trunc", text[:60])
                    _tc_ok = False
                    try:
                        _fixc = prompt + (
                            "\n\n【上一版话没说完】你写的是「" + text + "」，停在一半。"
                            "把这一句补成完整的一句话：一句话、最多三十个字，只说一件事。"
                        )
                        _rc = await prov.text_chat(prompt=_fixc, system_prompt=_sys_prompt)
                        _tc = (getattr(_rc, "completion_text", "") or "").strip().strip('"')
                        if _tc and _sentence_ok(_tc):
                            text = _tc
                            _tc_ok = True
                    except Exception as exc:
                        self._dbg("complete-err", repr(exc)[:60])
                    if not _sentence_ok(text):
                        self._dbg("proactive-trunc-drop", text[:60])
                        continue
                # PET3:timeguard —— 隔了很久还说「刚才」就重写（用户 12-08：四天没说话说「刚才还想着」是扯淡）
                try:
                    _gap_h = (now_ts - float(last_chat or 0)) / 3600.0 if last_chat else 0.0
                    if text and _gap_h >= 3.0 and re.search(r"(刚才|刚刚|方才)", text):
                        self._dbg("proactive-timeword", "gap=%.1fh %s" % (_gap_h, text[:40]))
                        try:
                            _fixt = prompt + (
                                "\n\n【上一版时间说错了】你写的是「" + text + "」，但你们上一次说话是 "
                                + _ago_label(last_chat, now_ts) + "。把「刚才/刚刚」改掉："
                                "几小时前就用具体时段，隔天就用「昨天/前几天」。一句话、最多三十个字。"
                            )
                            _rt = await prov.text_chat(prompt=_fixt, system_prompt=_sys_prompt)
                            _tt = (getattr(_rt, "completion_text", "") or "").strip().strip('"')
                            if _tt and _sentence_ok(_tt):
                                text = _tt
                        except Exception as exc:
                            self._dbg("timeguard-err", repr(exc)[:60])
                        if _gap_h >= 12.0 and re.search(r"(刚才|刚刚|方才)", text):
                            self._dbg("proactive-timeword-drop", text[:40])
                            continue
                except Exception as exc:
                    self._dbg("timeguard-outer", repr(exc)[:60])
                # PET3:timefix —— 出现具体时长/天数时：先把毛病指给她、让她自己重说；
                # 重说两次还不行，才用直接改写兜底（用户 m14738 的要求）
                _drop_time = False
                for _tfix in range(3):
                    _hit_p = _explicit_time_hit(text)
                    if not _hit_p:
                        break
                    if _tfix >= 2:
                        _dv = _devague_time(text)
                        self._dbg("proactive-devague-fallback", "%s => %s" % (text[:30], _dv[:30]))
                        if not _sentence_ok(_dv):
                            self._dbg("proactive-devague-drop", _dv[:40])
                            _drop_time = True
                            break
                        text = _dv
                        break
                    try:
                        _fx = prompt + (
                            "\n\n【上一版有不该说的话】你写的是「" + text + "」，"
                            "里面出现了「" + _hit_p + "」这种具体时长/天数。"
                            "聊天里不该报这种数字：换成笼统说法（刚才 / 一会儿 / 早些时候 / 昨天 / 前几天 / 这几天），"
                            "而且整句要像人随口说的，别生硬替换词。一句话、最多三十个字。"
                        )
                        _rx = await prov.text_chat(prompt=_fx, system_prompt=_sys_prompt)
                        _tx2 = (getattr(_rx, "completion_text", "") or "").strip().strip('"')
                        if not _tx2:
                            break
                        self._dbg("proactive-timefix", "%s => %s" % (text[:24], _tx2[:24]))
                        text = _tx2
                    except Exception as exc:
                        self._dbg("timefix-err", repr(exc)[:60])
                        break
                if _drop_time:
                    continue
                # PET3:dupguard —— 和她最近说过的话太像（>0.86）就先重写一次，还像就这次不发，
                # 免得出现"同一句话换个说法又说一遍"的断片感。
                _her_recent = []
                try:
                    # PET3:dup7d —— 只比最近 6 条抓不到「隔天复读」，扩到最近 7 天
                    _cut7 = time.time() - 7 * 86400
                    for _r in self.store.all()[-1500:]:
                        if float(_r.get("created_at") or 0) < _cut7:
                            continue
                        _bb = str(_r.get("body") or "")
                        if _bb.startswith("她："):
                            _her_recent.append(_bb[2:].strip())
                    _her_recent = _her_recent[-40:]
                except Exception:
                    _her_recent = []
                if text and _her_recent:
                    def _too_similar(_t: str) -> str:
                        import difflib as _dl
                        _best = ""
                        _bs = 0.0
                        for _h in _her_recent:
                            if not _h:
                                continue
                            _rr = _dl.SequenceMatcher(None, _t, _h).ratio()
                            if _rr > _bs:
                                _bs, _best = _rr, _h
                        return _best if _bs >= 0.86 else ""
                    _sim_hit = _too_similar(text)
                    if _sim_hit:
                        self._dbg("proactive-dup", "%s ~ %s" % (text[:24], _sim_hit[:24]))
                        try:
                            _fixd = prompt + (
                                "\n\n【上一版和你刚说过的话几乎一样】你写的是「" + text + "」，"
                                "之前已经说过「" + _sim_hit + "」。"
                                "换一件具体的事说，别换个说法说同一句：一句话、最多三十个字。"
                            )
                            _rd = await prov.text_chat(prompt=_fixd, system_prompt=_sys_prompt)
                            _td = (getattr(_rd, "completion_text", "") or "").strip().strip('"')
                            if _td and _sentence_ok(_td):
                                text = _td
                        except Exception as exc:
                            self._dbg("dupguard-err", repr(exc)[:60])
                        if _too_similar(text):
                            self._dbg("proactive-dup-drop", text[:40])
                            continue
                # PET3:nofake2 —— 发出去之前砍掉「我在屋里/窗外/伸手…」这类编出来的生活
                try:
                    _nf = _strip_fake_life(text)
                    if _nf != text:
                        if _nf:
                            self._dbg("nofake-strip", (text[:24] + " => " + _nf[:24]))
                            text = _nf
                        else:
                            self._dbg("nofake-drop", text[:24])
                            continue
                except Exception as _nfe:
                    self._dbg("nofake-err", repr(_nfe)[:60])
                _skip = self._skip_stale_proactive(reason, text, last_chat, time.time(), _recent_init)
                if _skip:
                    self._dbg("proactive-skip", _skip)
                    # 固定时段也要退避，避免同一轮每 30 秒重新请求模型。
                    self._retry_conversation_at = time.time() + 8 * 60
                    try:
                        if hasattr(self, "_ps_save"):
                            _ps_skip = self._ps_load()
                            _ps_skip["next_try"] = max(float(_ps_skip.get("next_try") or 0), time.time() + 8 * 60)
                            self._ps_save(_ps_skip)
                    except Exception as _ske:
                        self._dbg("proactive-skip-save", repr(_ske)[:60])
                    continue
                _tkey = self._proactive_task_key(reason, _today, now_ts)
                if links and not links.reserve(reason, time.time()):
                    self._retry_conversation_at = time.time() + 8 * 60
                    continue
                if not self._proactive_sending_begin(_tkey, reason, text, now_ts):
                    if links:
                        links.result(reason, "failed", time.time())
                    continue
                _sent_ok = False
                try:
                    # PET3:sendstate —— 结果先落盘，语音/历史/台账都放后面且各自隔离
                    # 发送回执与本地记账是两个结果。即使记账异常也要结束预留。
                    _qr, _res6 = None, "error"
                    try:
                        _qr = await self._qq_send(text)
                        if not isinstance(_qr, dict):
                            _qr = {"ok": bool(_qr), "status": "sent" if _qr else "unknown"}
                        _is_q0 = CP.question(text)
                        _res6 = self._proactive_record_result(_qr, _tkey, reason, text, now_ts, _is_q0, _mood)
                    finally:
                        if links:
                            links.result(reason, _res6, time.time(), receipt=_qr)
                    if _res6 in ("sent", "unknown") and reason.get("material_key"):
                        try:
                            self.conv.mark_material(reason["material_key"], now_ts)
                        except Exception as exc:
                            self._dbg("material-save-error", type(exc).__name__)
                    if _res6 == "save-fail":
                        self._dbg("proactive-qq", "state-save-fail after send; optional side effects skipped")
                        continue
                    if _res6 == "sent":
                        _sent_ok = True
                        self._dbg("proactive-qq", "sent mid=%s" % (_qr.get("message_id") or ""))
                        try:
                            self._body_signal("greet")
                        except Exception as _be:
                            self._dbg("body-signal-err", repr(_be)[:60])
                                                # PET3:xvoice-proactive —— 想他/撒娇/睡前 这类主动话，顺便配一条语音（一天≤3、间隔≥60分）
                        try:
                            import sys as _sys
                            _vp = os.path.join(os.environ.get("XIAOJING_HOME", os.getcwd()), "voice")
                            if _vp not in _sys.path:
                                _sys.path.insert(0, _vp)
                            # PET3:xvreload —— 每次重新导入，改完 xvoice.py 不用重启
                            _sys.modules.pop("xvoice", None)
                            import xvoice as _xv
                            _voice_force = bool(_idle_mode or (str((_slot_now or {}).get("slot") or "") == "morning"))
                            _audio = await asyncio.to_thread(_xv.maybe_proactive, text, _voice_force)
                            self._dbg("proactive-voice", "ok" if _audio else "skip")
                        except Exception as _ve:
                            self._dbg("proactive-voice-err", repr(_ve))
                        try:
                            await self._append_self_to_history(text)
                        except Exception as _he:
                            self._dbg("selfhist-err", repr(_he)[:60])
                        if _cycle_line:
                            try:
                                self._cycle_mark_said()
                            except Exception as _ce:
                                self._dbg("cycle-err", repr(_ce)[:60])
                        try:
                            path = os.path.join(self.data_dir, "outbox-webchat.jsonl")
                            _rotate_log_file(path, 512 * 1024)
                            with open(path, "a", encoding="utf-8") as f:
                                import uuid as _u
                                f.write(json.dumps({"event_id": _u.uuid4().hex[:10], "at": time.time(), "length": len(text), "message_id": _qr.get("message_id"), "retcode": _qr.get("retcode"), "result": "sent"}, ensure_ascii=False) + "\n")
                        except Exception as _oe:
                            self._dbg("outbox-err", repr(_oe)[:60])
                        self._dbg("proactive", "%s|%s|%s" % (reason.get("tag"), reason.get("desc", "")[:24], text[:60]))
                    elif _res6 == "unknown":
                        self._dbg("proactive-qq", "unknown-result (timeout) marked; no auto resend")
                        continue
                    else:
                        self._dbg("proactive-qq", "skip-state (send failed)")
                        continue
                except Exception as exc:
                    self._dbg("proactive-qq-err", repr(exc))
            except Exception as exc:
                self._dbg("proactive-err", repr(exc))

    # ---------------- 每日总结（永久保留） ----------------

    @staticmethod
    def _day_bounds(day: "Any") -> tuple[float, float]:
        import datetime
        start = datetime.datetime.combine(day, datetime.time(0, 0, 0))
        end = start + datetime.timedelta(days=1)
        return start.timestamp(), end.timestamp()

    def _daily_material(self, start: float, end: float) -> list[str]:
        """抽这一天账号主相关的原话（保留「我：/她：」前缀，方便分清谁说的）。"""
        lines: list[str] = []
        for row in sorted(self.store.all(), key=lambda r: float(r.get("happened_at") or r.get("created_at") or 0)):
            if row.get("pinned"):
                continue
            if owner_of(row) != MASTER_QQ:
                continue
            # PET3:dayonly —— 只吃当天真实对话；压缩摘要/日记/周报的时间戳是生成时间，会把旧事拖进来
            if self._is_summary_row(row):
                continue
            ts = float(row.get("happened_at") or 0) or float(row.get("created_at") or 0)
            if not (start <= ts < end):
                continue
            body = str(row.get("body") or "").strip()
            if body and row.get("kind") == "对话":
                lines.append(time.strftime("[%H:%M] ", time.localtime(ts)) + body)
        return lines

    @staticmethod
    def _is_summary_row(row: dict) -> bool:
        """PET3:dayonly —— 摘要类记录（近 10 天压缩件 / 日记 / 周报）不是「当天原话」，
        它们的时间戳是「生成时间」而不是「事情发生的时间」，混进当天素材会把旧事说成今天。"""
        org = str(row.get("origin") or "")
        if org.startswith("digest") or org in ("daily_summary", "weekly_report"):
            return True
        return str(row.get("kind") or "") in ("对话摘要", "日记", "周报")

    def _recent_diary_lines(self, store, viewer: str, days: int = 2, each: int = 400, session: str = "") -> list[tuple[str, str]]:
        """PET3:recentday —— 最近几天的日记（按日期倒序，每天一条），给「最近聊过什么」兜底。"""
        out: list[tuple[str, str]] = []
        try:
            import datetime
            today = datetime.date.today()
            order = [(today - datetime.timedelta(days=i)).isoformat() for i in range(0, days + 3)]
            seen: set[str] = set()
            rows = []
            for row in store.all():
                if not CS.diary_date(row):
                    continue
                if viewer and not visible_to(row, viewer, session):
                    continue
                iso = CS.diary_date(row)
                if iso in order:
                    rows.append((order.index(iso), str(row.get("id") or ""), iso, row))
            rows.sort(key=lambda x: x[0])
            for _o, rid, iso, row in rows:
                if iso in seen:
                    continue
                seen.add(iso)
                note = _absolutize(str(row.get("body") or ""), _abs_ts(row))
                if len(note) > each:
                    cut = max(note.rfind(p, 0, each-1) for p in "。！？\n")
                    if cut < 0:
                        continue
                    note = note[:cut+1] + "…"
                if note.strip():
                    out.append((rid, iso + "：" + note))
                if len(out) >= days:
                    break
        except Exception:
            return out
        return out

    def _rows_of_day(self, store, viewer: str, days_ago: int = 1, limit: int = 4) -> list[dict]:
        """PET3:yesterday —— 取「几天前」真发生的事：优先那天写的日记，再补几条有信息量的记录。"""
        import datetime
        day = datetime.date.today() - datetime.timedelta(days=days_ago)
        start, end = self._day_bounds(day)
        iso = day.isoformat()
        diary: list[dict] = []
        rows: list[dict] = []
        for row in store.all():
            try:
                if viewer and not visible_to(row, viewer):
                    continue
            except Exception:
                pass
            if CS.diary_date(row) == iso:
                diary.append(row)
                continue
            if self._is_summary_row(row):
                continue
            ts = float(row.get("happened_at") or 0) or float(row.get("created_at") or 0)
            if not (start <= ts < end):
                continue
            body = " ".join(str(row.get("body") or "").split())
            if len(body) < 14:  # 略过「我：嗯？」这类碎片，问了等于没问
                continue
            rows.append(row)
        rows.sort(key=lambda r: float(r.get("happened_at") or 0) or float(r.get("created_at") or 0))
        want = max(1, limit - len(diary[:1]))
        if len(rows) > want:
            step = len(rows) / float(want)
            rows = [rows[min(len(rows) - 1, int(i * step))] for i in range(want)]
        return (diary[:1] + rows)[:limit]

    def _day_sample(self, lines: list[str], cap: int = 12000) -> str:
        """PET3:daycover —— 写日记要看到「整天」：把当天的行均匀抽样到 cap 字以内，
        而不是像以前那样只截末尾 6000 字（那样只能看见晚上，白天全丢）。"""
        lines = [str(x) for x in lines if str(x).strip()]
        if not lines:
            return ""
        text = "\n".join(lines)
        if len(text) <= cap:
            return text
        total = float(len(text)) / float(len(lines))
        keep = max(20, int(cap / max(1.0, total)))
        if keep >= len(lines):
            return text
        step = len(lines) / float(keep)
        picked = [lines[min(len(lines) - 1, int(i * step))] for i in range(keep)]
        out: list[str] = []
        used = 0
        for ln in picked:
            if used + len(ln) + 1 > cap:
                continue
            out.append(ln)
            used += len(ln) + 1
        return "\n".join(out)

    def _clip_summary(self, text: str, max_chars: int) -> str:
        t = " ".join(str(text or "").split())
        t = t.strip(" 　")
        if len(t) <= max_chars:
            return t
        cut = t[: max(1, max_chars - 1)]
        # 尽量在一句话结束处断开，断不了就硬截
        for sep in ("。", "；", "，", "！", "？", ".", ";", ","):
            pos = cut.rfind(sep)
            if pos >= max_chars * 0.5:
                return cut[: pos + 1]
        return cut + "…"

    async def _write_daily_summary(self, day: "Any") -> str:
        """把某一天写成一段日记并存成 pinned 记忆（永久保留）。"""
        s = self.settings.data
        max_chars = max(40, min(int(s.get("daily_summary_max_chars") or 500), 900))
        start, end = self._day_bounds(day)
        lines = self._daily_material(start, end)
        if not lines:
            # PET3:emptyday —— 没资料就不编经历：不写固定日记，游标照常推进
            self.state["daily_summary_last"] = day.isoformat()
            self._save_state()
            self._dbg("daily-empty-skip", day.isoformat())
            return ""
        # PET3:daycover —— 整天的行均匀抽样，别只吃结尾（旧逻辑 lines[-260:] + raw[-6000:] 会把白天丢掉）
        raw = self._day_sample(lines, 18000)
        fallback = "；".join(x[:30] for x in lines[:5])[:max_chars]
        summary = ""
        try:
            provider = None
            try:
                provider = self.context.get_using_provider()
            except Exception:
                provider = None
            if provider is not None:
                prompt = (
                    f"下面是她和他（账号主）在 {day.month} 月 {day.day} 日这天的聊天记录。"
                    "「我：」是他说的，「她：」是她说的。\n"
                    "请以「我」的口吻写成当天的日记——你就是她，记的是你和他的这一天：\n"
                    "1. 方括号是聊天时间，不等于事情发生的时间。分清他说过的经历、计划和后来确认的结果。\n"
                    "2. 只写有记录的时段。跨午夜的回忆写成聊到旧事，没说明哪天发生就不要推断。\n"
                    "3. 去掉「在吗」「晚安」「哈哈」「好的」这类寒暄客套、语气词和重复内容；\n"
                    "4. 你自己说的话只保留有信息量的部分，重复的追问和示弱不必写，也不要解释自己的动机或加旁白；\n"
                    "5. 一律用第一人称：自称「我」，叫他「你」；不许出现「他」「她」这两个字，"
                    "也不许写成旁观者转述的故事；\n"
                    f"6. 长度 {int(max_chars * 0.6)}~{max_chars} 字之间；\n"
                    "7. 只写这段记录里明确出现过的事：没出现的话题、以前聊过的旧事、你猜的心情，都不要写进来；"
                    "宁可写得少，也不许添一件没发生的。\n\n"
                    + raw
                )
                r = await provider.text_chat(
                    prompt=prompt,
                    system_prompt="你是一个只做事实摘要的助手，只输出一段第一人称日记正文（我 / 你），不寒暄、不评论、不编造、不用第三人称。",
                )
                summary = (getattr(r, "completion_text", "") or "").strip()
        except Exception as exc:
            logger.debug("[Memories] 每日总结调用失败: %s", exc)
        # PET3:cleanfallback —— 模型没调通时，不许把聊天碎片拼成的「；」串当日记落下（又短又乱，还会永久 pinned）
        if not summary.strip():
            self._dbg("daily-skip", f"{day.isoformat()} 生成失败，留待下次补写")
            logger.debug("[Memories] %s 日记生成失败，跳过本次、不推进游标", day)
            return None
        summary = self._clip_summary(summary, max_chars)
        if not summary:
            return None
        # PET3:diaryupsert —— 同一天已经有日记就改写，别一天两条（重跑/断点补写会重复）
        _want = f"{day.isoformat()} 这天"
        _old = None
        try:
            for _r in self.store.all():
                if str(_r.get("kind") or "") == "日记" and str(_r.get("title") or "").strip() == _want:
                    _old = _r
                    break
        except Exception:
            _old = None
        if _old is not None:
            _drow = self.store.update(
                str(_old.get("id")),
                body=summary,
                body3p=summary,
                happened_at=end - 1,
                strength=1.0,
                pinned=bool(s.get("daily_summary_permanent", True)),
            )
        else:
            _drow = self.store.add(
                title=_want,
                body=summary,
                kind="日记",
                tags=["日记", "每日总结"],
                happened_at=end - 1,
                owner=MASTER_QQ,
                strength=1.0,
                fidelity="clear",
                origin="daily_summary",
                body3p=summary,
                pinned=bool(s.get("daily_summary_permanent", True)),
                dedupe=False,
            )
        if not _drow:
            self._dbg("daily-save-fail", day.isoformat())
            logger.debug("[Memories] %s 日记写入失败，不推进游标", day)
            return None
        self.state["daily_summary_last"] = day.isoformat()
        self._save_state()
        self._dbg("daily", f"{day.isoformat()} {len(summary)}字 {summary[:40]}")
        return summary

    # ---------------- PET3:portrait —— 他对她的了解（每周更新，可纠正） ----------------

    def _portrait_path(self) -> str:
        return os.path.join(self.data_dir, "portrait.json")

    def _portrait_block(self) -> str:
        """把 portrait.json 压成一小段注入（最多 5 行，随她怎么称呼/怎么照顾他）。"""
        try:
            with open(self._portrait_path(), encoding="utf-8") as f:
                p = json.load(f) or {}
        except Exception:
            return ""
        rows = []
        for key, label in (
            ("call", "他希望你叫他什么、你平时怎么称呼"),
            ("hours", "作息"),
            ("likes", "他在意 / 喜欢的事"),
            ("moods", "情绪和压力来源"),
            ("notes", "其他"),
        ):
            v = str(p.get(key) or "").strip()
            if v:
                rows.append("- " + label + "：" + v[:80])
        if not rows:
            return ""
        return (
            "【你对他的了解（从你们聊过的内容里总结，可能过时；"
            "和他现在说的不一样，就信他现在的说法）】\n" + "\n".join(rows)
        )

    async def _update_portrait(self, now: float) -> bool:
        """PET3:portrait —— 每周一次，把账号主侧记忆压成「画像」。"""
        try:
            path = self._portrait_path()
            old = {}
            try:
                with open(path, encoding="utf-8") as f:
                    old = json.load(f) or {}
            except Exception:
                old = {}
            if old.get("ts") and now - float(old.get("ts") or 0) < 7 * 86400:
                return False
            rows = [r for r in self.store.all() if owner_of(r) == MASTER_QQ]
            lines = []
            for r in rows[-600:]:
                b = str(r.get("body") or "")
                if not b.startswith("我：") or len(b) < 8:
                    continue
                lines.append(b[2:][:80])
            if len(lines) < 20:
                return False
            provider = None
            try:
                provider = self.context.get_using_provider()
            except Exception:
                provider = None
            if provider is None:
                return False
            prompt = (
                "下面是他（账号主）最近说过的话。请提炼出一份「你该怎么理解他」的画像，"
                "只输出 JSON，不要任何解释，格式：\n"
                '{"call": "", "hours": "", "likes": "", "moods": "", "notes": ""}\n'
                "每一项一句话、不超过 40 字，只写有依据的（他亲口说过、或反复出现），"
                "没依据就留空字符串，不许猜、不许编。不要写评价和形容词堆砌。\n\n"
                + "\n".join(lines[-500:])
            )
            r = await provider.text_chat(prompt=prompt, system_prompt="你只输出 JSON，不寒暄。")
            text = (getattr(r, "completion_text", "") or "").strip()
            m = re.search(r"\{.*\}", text, re.S)
            if not m:
                return False
            data = json.loads(m.group(0))
            out = {"ts": now}
            for k in ("call", "hours", "likes", "moods", "notes"):
                out[k] = str(data.get(k) or "").strip()[:120]
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
            self._dbg("portrait", "ok")
            return True
        except Exception as exc:
            self._dbg("portrait-err", repr(exc))
            return False

    async def daily_summary_loop(self) -> None:
        """每天过零点补写前一天的日记；断几天也能按 lookback 追回来。"""
        import datetime

        while True:
            try:
                # PET3:dailyprobe —— 想立刻补写：往 data_dir 放一个 daily-now，下一轮就动手
                _probe = os.path.join(self.data_dir, "daily-now")
                _force = os.path.exists(_probe)
                if _force:
                    try:
                        os.remove(_probe)
                    except Exception:
                        pass
                if not _force:
                    # PET3:dailyprobe —— 分小段睡，探针来了能立刻反应（最多等 30 秒）
                    for _ in range(10):
                        await asyncio.sleep(30)
                        if os.path.exists(_probe):
                            _force = True
                            try:
                                os.remove(_probe)
                            except Exception:
                                pass
                            break
                s = self.settings.data
                if not bool(s.get("daily_summary_enabled", True)):
                    continue
                if self._daily_busy:
                    continue
                now = datetime.datetime.now()
                run_hour = max(0, min(int(s.get("daily_summary_hour") or 0), 12))
                # 只有过了凌晨的 run_hour 才认为「昨天」已经过完
                target = now.date() - datetime.timedelta(days=1)
                if now.hour < run_hour:
                    target -= datetime.timedelta(days=1)
                lookback = max(1, min(int(s.get("daily_summary_lookback_days") or 3), 14))
                last = str(self.state.get("daily_summary_last") or "").strip()
                start = target - datetime.timedelta(days=lookback - 1)
                if last:
                    try:
                        after = datetime.date.fromisoformat(last) + datetime.timedelta(days=1)
                        if after > start:
                            start = after
                    except Exception:
                        pass
                # PET3:dailygate —— 没有要补写的日子也要往下走（压缩/周报/画像不需要日记为前提）
                if start <= target:
                    self._daily_busy = True
                    try:
                        day = start
                        while day <= target:
                            _res = ""
                            try:
                                _res = await self._write_daily_summary(day)
                            except Exception as exc:
                                _res = None
                                logger.debug("[Memories] 日记写入失败 %s: %s", day, exc)
                            if _res is None:
                                # PET3:cleanfallback —— 这天没写成（模型没调通），停在这里下次再补，别跳过
                                break
                            # 没有素材也推进游标，免得天天回头试
                            self.state["daily_summary_last"] = day.isoformat()
                            self._save_state()
                            day += datetime.timedelta(days=1)
                    finally:
                        self._daily_busy = False
                # PET3:compress —— 账号主侧旧对话压摘要（每天一次，独立闸门）
                try:
                    await self._compress_old(time.time())
                except Exception as exc:
                    logger.debug("[Memories] 旧对话压缩失败: %s", exc)
                # PET3:weekly —— 每周一写一份周报（独立闸门）
                try:
                    await self._weekly_report(time.time())
                except Exception as exc:
                    logger.debug("[Memories] 周报失败: %s", exc)
                # PET3:portrait —— 每周重做一版「他对你的了解」
                try:
                    await self._update_portrait(time.time())
                except Exception as exc:
                    logger.debug("[Memories] 画像失败: %s", exc)
            except Exception as exc:
                logger.debug("[Memories] 每日总结循环: %s", exc)

    async def _summarize(self, who: str, platform: str, lines: list[str]) -> str:
        raw = "\n".join(lines)
        fallback = "；".join(x[:40] for x in lines[:6])[:400]
        if self._digesting:
            return fallback
        self._digesting = True
        try:
            provider = None
            try:
                provider = self.context.get_using_provider()
            except Exception:
                provider = None
            if provider is None:
                return fallback
            prompt = (
                "下面是一段聊天记录，请压缩成 3~5 条要点，每条一行，用「· 」开头；"
                "保留具体的人名、地点、数字和情绪，不要编造。\n\n" + raw[-3000:]
            )
            r = await provider.text_chat(prompt=prompt, system_prompt="你是一个只做摘要的助手，只输出要点。")
            out = (getattr(r, "completion_text", "") or "").strip()
            return out or fallback
        except Exception:
            return fallback
        finally:
            self._digesting = False

    async def _summarize_strict(self, who: str, platform: str, lines: list[str]) -> tuple:
        """PET3:safesum —— 压缩专用：分块摘要、严格校验；失败返回 (状态, 详情)，不再拿碎片当摘要。"""
        if self._digesting:
            return ("busy", "")
        self._digesting = True
        try:
            provider = None
            try:
                provider = self.context.get_using_provider()
            except Exception:
                provider = None
            if provider is None:
                return ("no-provider", "")
            chunks = []
            cur = []
            size = 0
            for ln in lines:
                ln = str(ln or "")
                if cur and size + len(ln) + 1 > 2400:
                    chunks.append("\n".join(cur))
                    cur = []
                    size = 0
                cur.append(ln)
                size += len(ln) + 1
            if cur:
                chunks.append("\n".join(cur))
            if not chunks:
                return ("empty-input", "")
            parts = []
            for ci, ctext in enumerate(chunks):
                prompt = (
                    "下面是一段聊天记录，请压缩成 3~5 条要点，每条一行，用「· 」开头；"
                    "保留具体的人名、地点、数字和情绪，不要编造。\n\n" + ctext
                )
                r = await provider.text_chat(prompt=prompt, system_prompt="你是一个只做摘要的助手，只输出要点。")
                out = (getattr(r, "completion_text", "") or "").strip()
                if not out:
                    return ("empty", "chunk=%d/%d" % (ci + 1, len(chunks)))
                parts.append(out)
            return ("ok", "\n".join(parts))
        except Exception as exc:
            return ("error", repr(exc)[:120])
        finally:
            self._digesting = False

    async def _compress_old(self, now: float) -> int:
        """PET3:compress —— 账号主侧超过 N 天、没被打过蛋糕也没被想起过的对话，压成摘要后删原句。
        PET3:round3compress —— 归档写前检查尾行边界、写后独立变量回读（batch_id/条数/内容摘要）；
        每次进入删除阶段都重新验证当前归档，缺失/损坏可从完整批次重建；
        删除把预期签名交给 store.delete_many 持锁核对；整批完成才推进 compress_last。"""
        import datetime as _dt

        s = self.settings.data
        if not bool(s.get("digest_compress_enabled", True)):
            return 0
        _bpath = os.path.join(self.data_dir, "compress_batch.json")
        _apath = os.path.join(self.data_dir, "compressed_archive.jsonl")

        def _save_batch(b) -> bool:
            try:
                _tmp = _bpath + ".tmp"
                with open(_tmp, "w", encoding="utf-8") as _f:
                    json.dump(b, _f, ensure_ascii=False)
                    _f.flush()
                    os.fsync(_f.fileno())
                os.replace(_tmp, _bpath)
                return True
            except Exception:
                return False

        def _load_batch():
            try:
                with open(_bpath, "r", encoding="utf-8") as _f:
                    _b = json.load(_f)
                if isinstance(_b, dict):
                    return _b
            except FileNotFoundError:
                pass
            except Exception as _e:
                self._dbg("compress-skip", "batch-read-err " + repr(_e)[:60])
            return None

        def _del_batch() -> None:
            try:
                os.remove(_bpath)
            except Exception:
                pass

        def _sig(r):
            try:
                return (
                    str(r.get("body") or ""),
                    float(r.get("updated_at") or 0),
                    bool(r.get("pinned")),
                    int(r.get("cake") or 0),
                    int(r.get("hits") or 0),
                    str(r.get("owner") or ""),
                    tuple(str(x) for x in (r.get("tags") or [])),
                )
            except Exception:
                return None

        def _rows_digest(rows) -> str:
            try:
                import hashlib as _hh
                _pl = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                return _hh.sha256(_pl.encode("utf-8")).hexdigest()
            except Exception:
                return ""

        def _verify_archive(bid, rows) -> bool:
            _exp = _rows_digest(rows)
            if not bid or not _exp:
                return False
            try:
                with open(_apath, "r", encoding="utf-8") as _f:
                    for _line in _f:
                        if not _line.strip() or bid not in _line:
                            continue
                        try:
                            _o = json.loads(_line)
                        except Exception:
                            continue
                        if str(_o.get("batch_id") or "") != bid:
                            continue
                        _gr = _o.get("rows")
                        if not isinstance(_gr, list) or len(_gr) != len(rows):
                            continue
                        if int(_o.get("count") or -1) != len(rows):
                            continue
                        if str(_o.get("digest") or "") != _exp:
                            continue
                        if _rows_digest(_gr) != _exp:
                            continue
                        return True
            except FileNotFoundError:
                return False
            except Exception as _e:
                self._dbg("compress-skip", "archive-verify-err " + repr(_e)[:60])
                return False
            return False

        def _archive(b) -> bool:
            try:
                _bid = str(b.get("id") or "")
                _rows = [dict(r) for r in (b.get("sources") or [])]
                if not _bid or not _rows:
                    return False
                if _verify_archive(_bid, _rows):
                    return True
                _nl = False
                if os.path.exists(_apath) and os.path.getsize(_apath) > 0:
                    try:
                        with open(_apath, "rb") as _fr:
                            _fr.seek(-1, os.SEEK_END)
                            _last = _fr.read(1)
                        if _last != b"\n":
                            try:
                                with open(_apath, "rb") as _fr2:
                                    _data = _fr2.read()
                                json.loads(_data.rsplit(b"\n", 1)[-1].decode("utf-8"))
                                _nl = True
                            except Exception:
                                self._dbg("compress-skip", "archive-tail-truncated")
                                return False
                    except Exception as _e:
                        self._dbg("compress-skip", "archive-tail-check-err " + repr(_e)[:60])
                        return False
                _entry = {
                    "batch_id": _bid,
                    "at": now,
                    "day": str(b.get("day") or ""),
                    "summary_id": str(b.get("summary_id") or ""),
                    "count": len(_rows),
                    "digest": _rows_digest(_rows),
                    "rows": _rows,
                }
                with open(_apath, "a", encoding="utf-8") as _f:
                    if _nl:
                        _f.write("\n")
                    _f.write(json.dumps(_entry, ensure_ascii=False) + "\n")
                    _f.flush()
                    os.fsync(_f.fileno())
                # 独立变量从磁盘回读校验
                return _verify_archive(_bid, _rows)
            except Exception as _e:
                self._dbg("compress-skip", "archive-err " + repr(_e)[:60])
                return False

        batch = _load_batch()
        _fail = float(self.state.get("compress_fail_at") or 0)
        if _fail and now - _fail < 1800:
            return 0
        if batch is None:
            last = float(self.state.get("compress_last") or 0)
            if now - last < 86400:
                return 0
            cutoff = now - float(s.get("digest_compress_days") or 14) * 86400
            cap = int(s.get("digest_compress_per_day") or 20)
            rows = [
                r
                for r in self.store.all()
                if str(r.get("origin") or "") == "archive"
                and str(r.get("kind") or "") == "对话"
                and str(r.get("owner") or "") == MASTER_QQ
                and not r.get("pinned")
                and int(r.get("cake") or 0) == 0
                and int(r.get("hits") or 0) <= 1
                and len(str(r.get("body") or "")) > 12
                and float(r.get("created_at") or 0) < cutoff
            ]
            if not rows:
                self.state["compress_last"] = now
                self.state.pop("compress_fail_at", None)
                self._save_state()
                return 0
            _batch_rows = [dict(r) for r in rows[:max(1, int(cap or 0))]]
            _day = _dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d")
            batch = {
                "id": "%d-%s" % (int(now), os.urandom(4).hex()),
                "created_at": now,
                "day": _day,
                "sources": _batch_rows,
                "ids": [str(r.get("id") or "") for r in _batch_rows],
                "summary": "",
                "summary_id": "",
                "archived": False,
            }
            if not _save_batch(batch):
                self.state["compress_fail_at"] = now
                self._save_state()
                self._dbg("compress-skip", "batch-save-failed")
                return 0

        src_rows = list(batch.get("sources") or [])
        ids_left = [str(x) for x in (batch.get("ids") or [])]
        if not src_rows or not ids_left:
            _del_batch()
            self.state["compress_last"] = now
            self.state.pop("compress_fail_at", None)
            self._save_state()
            return 0
        summary = str(batch.get("summary") or "").strip()
        if not summary:
            lines = [
                ("我：" if str(r.get("body") or "").startswith("我：") else "她：")
                + str(r.get("body") or "")[2:].strip()
                for r in src_rows
            ]
            status, detail = await self._summarize_strict(MASTER_QQ, "compress", lines)
            if status != "ok" or not str(detail or "").strip():
                self.state["compress_fail_at"] = now
                self._save_state()
                self._dbg("compress-skip", "%s %s batch=%d" % (status, str(detail or "")[:60], len(src_rows)))
                return 0
            summary = str(detail).strip()
            batch["summary"] = summary
            if not _save_batch(batch):
                self.state["compress_fail_at"] = now
                self._save_state()
                self._dbg("compress-skip", "batch-save-failed-2")
                return 0
        # 无论 archived 标记是什么，每次进入归档阶段都验证/重建当前归档
        if not _archive(batch):
            self.state["compress_fail_at"] = now
            self._save_state()
            self._dbg("compress-skip", "archive-failed")
            return 0
        if not batch.get("archived"):
            batch["archived"] = True
            if not _save_batch(batch):
                self.state["compress_fail_at"] = now
                self._save_state()
                self._dbg("compress-skip", "batch-save-failed-3")
                return 0
        _tag = "compress:" + str(batch.get("id") or "")
        sid = str(batch.get("summary_id") or "")
        _existing = None
        try:
            if sid:
                _existing = self.store.get(sid)
            if _existing is None:
                for _r in self.store.all():
                    _tags = [str(x) for x in (_r.get("tags") or [])]
                    if _tag in _tags and str(_r.get("origin") or "") == "digest:compress":
                        _existing = _r
                        break
        except Exception:
            _existing = None
        if _existing is not None:
            sid = str(_existing.get("id") or sid)
            if str(_existing.get("body") or "").strip() != summary:
                self.state["compress_fail_at"] = now
                self._save_state()
                self._dbg("compress-skip", "summary-mismatch " + sid)
                return 0
            if sid != str(batch.get("summary_id") or ""):
                batch["summary_id"] = sid
                _save_batch(batch)
        else:
            srow = self.store.add(
                title="旧对话摘要：" + str(batch.get("day") or now),
                body=summary,
                kind="对话摘要",
                people=[],
                people_qq=[MASTER_QQ],
                tags=["compress", "digest", _tag],
                cake=0,
                dedupe=False,
                happened_at=now,
                quote=summary[:120],
                owner=MASTER_QQ,
                emotion="",
                strength=0.4,
                fidelity="vague",
                origin="digest:compress",
            )
            if not srow:
                self.state["compress_fail_at"] = now
                self._save_state()
                self._dbg("compress-skip", "add-failed")
                return 0
            sid = str(srow.get("id") or "")
            got = None
            try:
                got = self.store.get(sid)
            except Exception:
                got = None
            if (not got) or str(got.get("body") or "").strip() != summary:
                self.state["compress_fail_at"] = now
                self._save_state()
                self._dbg("compress-skip", "verify-failed " + sid)
                return 0
            batch["summary_id"] = sid
            _save_batch(batch)
        # 1B：删除阶段前重新验证当前归档，缺失/截断/别的批次都走这里重建或中止
        if not _archive(batch):
            self.state["compress_fail_at"] = now
            self._save_state()
            self._dbg("compress-skip", "archive-recheck-failed")
            return 0
        _cur = {}
        try:
            for _r in self.store.all():
                _cur[str(_r.get("id") or "")] = _r
        except Exception:
            _cur = {}
        _del_ids = []
        _skip_ids = []
        for _id in ids_left:
            _c = _cur.get(_id)
            if _c is None:
                continue
            _s0 = next((r for r in src_rows if str(r.get("id") or "") == _id), None)
            if _s0 is None or _sig(_c) != _sig(_s0):
                _skip_ids.append(_id)
                continue
            _del_ids.append(_id)
        _removed = []
        if _del_ids:
            _exp = {}
            for _id in _del_ids:
                _exp[_id] = _sig(_cur.get(_id))
            _res = self.store.delete_many(_del_ids, force=True, expected=_exp)
            if _res is None:
                batch["ids"] = ids_left
                _save_batch(batch)
                self.state["compress_fail_at"] = now
                self._save_state()
                self._dbg("compress-skip", "delete-failed batch=%d" % len(_del_ids))
                return 0
            _removed = [str(x) for x in _res]
            _late = [x for x in _del_ids if x not in set(_removed)]
            if _late:
                _skip_ids.extend(_late)
                self._dbg("compress-skip", "commit-skip=%d" % len(_late))
        _completed = set(_removed) | set(_skip_ids)
        _gone = set(ids_left) - set(_cur.keys()) - _completed
        _completed |= _gone
        _left_now = [x for x in ids_left if x not in _completed]
        if _left_now:
            batch["ids"] = _left_now
            _save_batch(batch)
            self.state["compress_fail_at"] = now
            self._save_state()
            self._dbg("compress-skip", "delete-partial left=%d" % len(_left_now))
            return len(_removed)
        _del_batch()
        self.state["compress_last"] = now
        self.state.pop("compress_fail_at", None)
        self._save_state()
        self._dbg("compress", "compressed=%d skipped=%d summary=%s" % (len(_removed), len(_skip_ids), sid))
        return len(_removed)


    async def _weekly_report(self, now: float) -> int:
        """PET3:weekly —— 每周一生成周报：统计 7 天数据，存 json + 一条 pinned 日记。"""
        import datetime as _dt

        day = _dt.datetime.fromtimestamp(now)
        if day.weekday() != 0:
            return 0
        last = float(self.state.get("weekly_last") or 0)
        if now - last < 6 * 86400:
            return 0
        start = now - 7 * 86400
        rows = self.store.all()
        week = [r for r in rows if float(r.get("created_at") or 0) >= start]
        mine = [r for r in week if str(r.get("body") or "").startswith("我：")]
        hers = [r for r in week if str(r.get("body") or "").startswith("她：")]
        pro = [{"created_at": float(x.get("ts") or 0)} for x in self._init_recent(7 * 24.0)]
        # 回没回：主动消息发出后 30 分钟内有没有「我：」
        replied = 0
        for p in pro:
            pt = float(p.get("created_at") or 0)
            if any(str(r.get("body") or "").startswith("我：") and 0 < float(r.get("created_at") or 0) - pt < 1800 for r in mine):
                replied += 1
        ps = self._ps_load()
        inits = [x for x in (ps.get("initiations") or []) if float(x.get("ts") or 0) >= start]
        moods: dict = {}
        for x in inits:
            m = str(x.get("mood") or "calm")
            moods[m] = moods.get(m, 0) + 1
        stats = {
            "week": day.strftime("%Y-%m-%d"),
            "new_memories": len(week),
            "mine": len(mine),
            "hers": len(hers),
            "proactive": len(pro),
            "proactive_replied": replied,
            "reply_rate": round(replied / len(pro), 2) if pro else None,
            "moods": moods,
        }
        try:
            rp = os.path.join(self.data_dir, "weekly_report.json")
            with open(rp, "w", encoding="utf-8") as f:
                json.dump(stats, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        body = (
            f"这周新增记忆 {stats['new_memories']} 条（他说 {stats['mine']} 句、她说 {stats['hers']} 句）；"
            f"她主动找了 {stats['proactive']} 次，回了 {stats['proactive_replied']} 次"
            + (f"（回复率 {int(stats['reply_rate'] * 100)}%）" if stats["reply_rate"] is not None else "")
            + "。"
        )
        if moods:
            body += "主动时的心情：" + "、".join(f"{k} {v} 次" for k, v in sorted(moods.items())) + "。"
        self.store.add(
            title="周报：" + stats["week"],
            body=body,
            kind="日记",
            people=[],
            people_qq=[MASTER_QQ],
            tags=["周报"],
            cake=0,
            dedupe=False,
            happened_at=now,
            quote=body[:120],
            owner=MASTER_QQ,
            emotion="",
            strength=1.0,
            fidelity="clear",
            origin="weekly_report",
            pinned=True,
        )
        self.state["weekly_last"] = now
        self._save_state()
        self._dbg("weekly", body[:60])
        return 1

    def _strip_num_refusal(self, text: str) -> str:
        import re as _re
        t = str(text or "")
        if not _re.search(r"(\u53f7\u7801|\u7f16\u53f7|QQ\u53f7|\u8054\u7cfb\u65b9\u5f0f)", t):
            return t
        keep = []
        for seg in _re.split(r"(?<=[\u3002\uff01\uff1f\n])", t):
            if not seg.strip():
                continue
            if _re.search(r"(\u53f7\u7801|\u7f16\u53f7|QQ\u53f7|\u8054\u7cfb\u65b9\u5f0f)", seg):
                continue
            keep.append(seg)
        out = "".join(keep).strip()
        return out if len(out) >= 2 else "\u2026\u2026\u5c31\u8fd9\u4e9b\u5440\u3002"

    def _name_of(self, qq: str) -> str:
        try:
            if not getattr(self, "_name_cache", None):
                cache = {}
                path = os.path.join(self.data_dir, "people.json")
                if os.path.exists(path):
                    import json as _j
                    with open(path, encoding="utf-8-sig") as fh:
                        d = _j.load(fh)
                    for p in (d.get("people") or []):
                        q = str(p.get("qq") or "")
                        nm = str(p.get("name") or "")
                        if not nm or nm == q:
                            aliases = [str(a) for a in (p.get("aliases") or []) if str(a) and str(a) != q]
                            nm = aliases[0] if aliases else ""
                        if q and nm and nm != q and not nm.isdigit():
                            cache[q] = nm
                self._name_cache = cache
            return self._name_cache.get(str(qq), "")
        except Exception:
            return ""

    def _body_signal(self, ev: str) -> None:
        """PET3:bodysig —— 给桌面身体桥写一个信号：think 在想 / greet 主动开口 / say 回他。"""
        try:
            import json as _j
            path = os.path.join(self.data_dir, "body_signal.json")
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                _j.dump({"ev": str(ev or ""), "ts": time.time()}, fh)
            os.replace(tmp, path)
        except Exception:
            pass

    def _debug_content_on(self) -> bool:
        try:
            import time as _t
            st = getattr(self, "settings", None)
            d = getattr(st, "data", None)
            if not isinstance(d, dict):
                d = st if isinstance(st, dict) else {}
            until = float(d.get("debug_content_until") or 0)
            if until > _t.time():
                return True
            try:
                _pd = os.path.join(self.data_dir, "prompt-dump.txt")
                if os.path.exists(_pd):
                    os.remove(_pd)
            except Exception:
                pass
            return False
        except Exception:
            return False

    def _dbg(self, tag: str, msg: str = "") -> None:
        try:
            import time as _t, uuid as _u, re as _re
            path = os.path.join(self.data_dir, "archive.log")
            _rotate_log_file(path)
            _s = str(msg or "")
            _full = ""
            if self._debug_content_on():
                _full = " [dbg] " + _s[:300]
            if not _full:
                _err = ""
                _m = _re.search(r"\b([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception|Timeout))\b", _s)
                if _m:
                    _err = _m.group(1)
                _met = " ".join("%s=%s" % (_k, _v) for _k, _v in _re.findall(r"(?<![A-Za-z])([A-Za-z_]{2,16})=([-+]?\d+(?:\.\d+)?)", _s)[:5])
                _st8 = ",".join([w for w in ("ok", "fail", "err", "error", "skip", "dropped", "sent", "fire", "started", "done", "unknown", "corrupt", "timeout") if _re.search(r"(?<![A-Za-z])" + w + r"(?![A-Za-z])", _s, _re.I)][:4])
                _full = " rid=%s len=%d" % (_u.uuid4().hex[:8], len(_s))
                if _st8:
                    _full += " state=" + _st8
                if _err:
                    _full += " err=" + _err
                if _met:
                    _full += " " + _met
            with open(path, "a", encoding="utf-8") as f:
                f.write("%d %s%s\n" % (int(_t.time()), tag, _full))
        except Exception:
            pass

    def _audit(self, info: dict) -> None:
        """PET3:audit —— 每轮注入的审计（谁、哪几条、多少字、被挤掉几条）"""
        try:
            import json as _j, time as _t, hashlib as _h
            path = os.path.join(self.data_dir, "inject-audit.log")
            _rotate_log_file(path)
            _allow = {"viewer", "mem_ids", "cd", "limit", "lh_ages", "tags", "mem_chars", "mem_dropped", "other_chars", "other_dropped", "q", "reason", "kind", "slot", "picked", "dropped", "round"}
            info = {k: v for k, v in dict(info or {}).items() if k in _allow}
            if "q" in info:
                info["q"] = bool(info["q"])
            if "viewer" in info:
                info["viewer"] = "u" + _h.sha1(str(info.get("viewer") or "").encode("utf-8")).hexdigest()[:10]
            info["ts"] = int(_t.time())
            with open(path, "a", encoding="utf-8") as f:
                f.write(_j.dumps(info, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _body_hit(self, text: str) -> bool:
        try:
            import re as _re
            pat = _re.compile(
                r"(?<![你他她])(坐着|靠着|躺着|站着|蹲着|窝着|缩着|吃了|吃过|煮了|煮饭|做饭|洗碗|"
                r"洗澡|洗脸|起床|出门|上班|下班|回家|走了|穿了|脱了|"
                r"毯子|被子|枕头|肚子|饿了|饱了)"
            )
            return bool(pat.search(text or ""))
        except Exception:
            return False

    def _num_hit(self, text: str) -> bool:
        import re as _re
        return bool(_re.search(r"(\u53f7\u7801|\u7f16\u53f7|QQ\u53f7|\u8054\u7cfb\u65b9\u5f0f)", str(text or "")))

    async def _fix_num(self, event, text: str) -> str:
        try:
            prov = self.context.get_using_provider()
        except Exception:
            prov = None
        if not prov:
            return text
        prompt = (
            "\u4e0b\u9762\u8fd9\u53e5\u8bdd\u91cc\u63d0\u5230\u4e86\u201c\u53f7\u7801/\u8054\u7cfb\u65b9\u5f0f/\u8bf4\u4e0d\u8bf4\u201d\u8fd9\u7c7b\u5185\u5bb9\u3002"
            "\u8bf7\u6539\u5199\uff1a\u5b8c\u5168\u4e0d\u63d0\u53f7\u7801\u3001\u4e0d\u63d0\u201c\u4e0d\u80fd\u8bf4/\u4e0d\u7ed9/\u4e0d\u65b9\u4fbf\u201d\uff0c\u53ea\u4fdd\u7559\u5176\u5b83\u5185\u5bb9\uff0c"
            "\u8bed\u6c14\u81ea\u7136\u50cf\u4eba\u53d1\u6d88\u606f\uff0c1~2 \u53e5\u3002\u4e0d\u8981\u89e3\u91ca\u4e3a\u4ec0\u4e48\u3002\n\n\u539f\u6587\uff1a" + text
        )
        try:
            r = await prov.text_chat(prompt=prompt, system_prompt="\u4f60\u53ea\u8f93\u51fa\u6539\u5199\u540e\u7684\u53e5\u5b50\u3002")
            new = (getattr(r, "completion_text", "") or "").strip()
            return new or text
        except Exception as exc:
            self._dbg("num-err", str(exc))
            return text

    async def _rewrite_nobody(self, event, text: str) -> str:
        try:
            prov = None
            try:
                prov = self.context.get_using_provider()
            except Exception:
                prov = None
            if not prov:
                return text
            prompt = (
                "下面这句话里出现了「我」做的身体动作或身体感受（吃饭/睡觉/出门/坐着靠着/肚子不舒服之类），"
                "但你是一个住在电脑里的 AI，没有身体，这些都不该说。\n"
                "请把它改写成 1~2 句自然的话：去掉所有身体动作和身体感受，"
                "只保留屏幕里能做的事（整理记忆、等你、听你说话）或真实心情；"
                "语气、称呼、亲密程度保持不变；不要出现任何姿势或位置词（坐、靠、躺、缩、窝、站、椅、毯）。不要解释。\n\n"
                "原句：" + text
            )
            r = await prov.text_chat(prompt=prompt, system_prompt="你是一个只做文字改写的助手，只输出改写后的句子。")
            new = (getattr(r, "completion_text", "") or "").strip()
            return new or text
        except Exception as exc:
            self._dbg("nobody-err", str(exc))
            return text


    # PET3:pastlife —— 她开始编"我以前做题 / 我上学的时候 / 我小时候"这类现实经历。
    # 她是住在电脑里的 AI，没有学生时代、没上过班、没有童年；能有的"以前"只有在这个窗口里跟他聊过的事。
    _PASTLIFE = [
        re.compile(u"我(?:以前|之前|小时候|上学的时候|上学那会儿|念书的时候|年轻时|小的时候)"
                     u"[^。！？!?\\n]{0,10}?(?:做题|刷题|写题|考试|考过|上学|上课|念书|上班|加班|放学|作业)"),
        re.compile(u"(?<![你他她帮替])我(?:上过学|考过试|做过题|写过题|刷过题|上过班|加过班|交过作业)"),
        re.compile(u"(?<![你他她帮替])我(?:小时候|童年|学生时代|上学那会儿)"),
        re.compile(u"(?<![你他她帮替])我们(?:以前|小时候)[^。！？!?\\n]{0,8}?(?:做题|上学|上课|考试)"),
    ]

    def _pastlife_hit(self, text: str) -> bool:
        try:
            s = str(text or "")
            return any(rx.search(s) for rx in self._PASTLIFE)
        except Exception:
            return False

    async def _rewrite_pastlife(self, event, text: str) -> str:
        try:
            prov = None
            try:
                prov = self.context.get_using_provider()
            except Exception:
                prov = None
            if not prov:
                return text
            prompt = (
                "下面这句话里，说话的人（一个住在电脑里的 AI 女孩）在编自己现实里的经历："
                "上学、做题、考试、上班、童年之类。她没有这些——她的\"以前\"只有和对方在这个聊天窗口里聊过的事。\n"
                "请改写成 1~2 句自然的话：把那段假经历删掉或换成此刻能说的话（在窗口里陪他、听他讲、自己的一点心情），"
                "也可以顺着对方的话题反问一句；语气、称呼、亲密程度保持不变；不要解释规则，不要提\"我是AI所以\"。\n\n"
                "原句：" + text
            )
            r = await prov.text_chat(prompt=prompt, system_prompt="你是一个只做文字改写的助手，只输出改写后的句子。")
            new = (getattr(r, "completion_text", "") or "").strip()
            return new or text
        except Exception as exc:
            self._dbg("pastlife-err", str(exc))
            return text

    # PET3:yubagu2 —— 整句都被剃光时（只说了「我记下了」「这句话稳」这种口头禅），带纠正重说一句
    async def _rewrite_plain(self, event, text: str) -> str:
        try:
            prov = None
            try:
                prov = self.context.get_using_provider()
            except Exception:
                prov = None
            if not prov:
                return text
            prompt = (
                "下面这句话全是口头禅式的空话，没有一句真的回应对方："
                "「我记下了」「这句话稳」「比之前的都重」「行，我认」「你掂量」「我不拦」「认下来了」这类。\n"
                "请重新说一句人话：直接接他刚才的话，或者说你此刻真实的反应；"
                "一句到两句，口语，短一点；语气、称呼、亲密程度保持不变；不要解释规则。\n\n"
                "原句：" + text
            )
            r = await prov.text_chat(prompt=prompt, system_prompt="你是一个只做文字改写的助手，只输出改写后的句子。")
            new = (getattr(r, "completion_text", "") or "").strip()
            return new or text
        except Exception as exc:
            self._dbg("plain-err", str(exc))
            return text

    # PET3:aitics —— 去掉"客服回执腔"：她常以「你这句我听着」「这个我记下了」开头或插在句里，
    # 那是在评价对方的话、宣布自己收到了，而不是接着聊。先把这类短语（可能带逗号）整段剃掉，
    # 再按句删掉独立的回执句；剃完太短就原样返回，宁可不改也不改坏。
    _AITIC_INLINE = [
        re.compile(u"你这句我听着[，,]?"),
        re.compile(u"这话我听着[，,]?"),
        re.compile(u"你说的(话|这句)[，,]?我听着[，,]?"),
        re.compile(u"这个我记下(了|来)[，,]?"),
        re.compile(u"这句我记下(了|来)[，,]?"),
        # PET3:dsmtic —— 「这话/这事/这笔账」把对方的话包起来、再评价自己的状态，是最典型的 AI 腔
        re.compile(u"(行|好)?[，,]?\\s*这话我(记下|认|收到)(了|啦)?[，,]?"),
        re.compile(u"这笔账[，,]?\\s*我记着[，,]?"),
        re.compile(u"这事我(心里|已经)?有数(了)?[，,]?"),
        re.compile(u"这话(说)?(得|的)?(不轻|有点重了|太重了)[，,]?"),
        re.compile(u"我听着[，,]?\\s*你(往下|接着|继续)?讲[，,]?"),
        re.compile(u"(这个问题|这话)[，,]?\\s*我(先)?不接[，,]?"),
        re.compile(u"我记下(了|来)(?=[，,。！？!?…~]|$)"),
        re.compile(u"我收下(了|啦)(?=[，,。！？!?…~]|$)"),
        re.compile(u"我收到(了|啦)(?=[，,。！？!?…~]|$)"),
        re.compile(u"我明白你的意思(了|啦)?[，,]?"),
        # PET3:counsel —— 心理咨询腔（「接住」「我在这里」「我听见了」），这轮 AI 味的主犯
        re.compile(u"我(一下子|没|都)?(没)?接住(了)?(你的情绪|这些情绪)?[，,]?"),
        re.compile(u"我(都)?听见(了|啦)[，,]?"),
        re.compile(u"谢谢你愿意(跟我说|和我说|讲给我)[，,]?"),
    ]
    _AITIC_LINE = [
        re.compile(u"^(嗯|唔|哦|好)?[，,]?\\s*我?记(下了|下来了|住了|着)?$"),
        re.compile(u"^(嗯|唔|哦|好)?[，,]?\\s*(收到|明白你的意思)(了|啦)?$"),
        # PET3:dsmtic2 —— 整句都是这种「稳住场面」的回执时，直接删掉这句
        re.compile(u"^(行|好)?[，,]?\\s*这话我(认|记下|收到)(了|啦)?$"),
        re.compile(u"^这笔账[，,]?\\s*我记着$"),
        re.compile(u"^这事我(心里|已经)?有数(了)?$"),
        re.compile(u"^这话(说)?(得|的)?(不轻|有点重了|太重了)$"),
        re.compile(u"^我听着[，,]?\\s*你(往下|接着|继续)?讲$"),
        re.compile(u"^(这个问题|这话)[，,]?\\s*我(先)?不接$"),
        # PET3:counsel2 —— 整句是治愈腔的时候直接删掉
        re.compile(u"^我(一下子|没)?(没)?接住(了)?(你的情绪|这些情绪)?$"),
        re.compile(u"^我(就)?在(这里|这儿|呢)$"),
        re.compile(u"^我(都)?听见(了|啦)$"),
        re.compile(u"^谢谢你愿意(跟我说|和我说|讲给我)$"),
        # PET3:metaline —— 整句都是"点评自己接不上话"的元话语时，直接判废
        re.compile(u"^[^。！？!?…\\n]{0,26}(不知道怎么接|不知道怎么回|接不[上住]|有点语塞|一时语塞|词穷)$"),
        re.compile(u"^(你|您)?这(句|个)?话(一|这么)(说|讲)[^。！？!?…\\n]{0,20}$"),
    ]

    # PET3:counsel3 —— 治愈腔的定点替换：接住/我在这儿 这类词，光靠正则删句子不够，直接换成人话
    _COUNSEL_SUB = [
        (re.compile(u"[，,]?\s*你(这|那)一句我接不住"), u"，你这话我没听懂"),
        (re.compile(u"[^，。！？!?…\n]{0,12}接不住[^，。！？!?…\n]{0,12}[，,]?"), u""),
        (re.compile(u"[^，。！？!?…\n]{0,12}接住(了)?你的情绪[，,]?"), u""),
        # PET3:shrink —— 「反正也不催你」「我这儿也没什么事」这类把自己缩起来的填充句，整分句删掉
        (re.compile(u"反正(也)?不催(你|您)"), u""),
        (re.compile(u"反正(我)?(也)?不着急"), u""),
        (re.compile(u"我(这|那)(儿|里|边)(也)?没(什么|啥)事?"), u""),
        (re.compile(u"我(这|那)(儿|里|边)(也)?不(急|忙)"), u""),
        (re.compile(u"我(这|那)(儿|里|边)(也)?挺闲的"), u""),
        (re.compile(u"我(这|儿|里)也?没事"), u""),
        (re.compile(u"不用管我"), u""),
        # PET3:noshou —— 「我守着」「我守着屏幕」这类值班腔，整分句删掉
        (re.compile(u"我(就)?在[^，。！？!?…\n]{0,8}守(着|会儿|在)(呢|的|啊|呀)?"), u""),
        (re.compile(u"我(就)?(一直)?守(着|会儿|在)[^，。！？!?…\n]{0,12}(呢|的|啊|呀)?"), u""),
        (re.compile(u"我(就)?(一直)?守(着|会儿)(呢|的|啊|呀)?"), u""),
    ]

    # PET3:yubagu —— 一批典型空话腔调（我记下了/这句话稳/比之前的都重/你掂量…），
    # 一律当填充句删掉；整句都是这种话时直接判为废句。
    _YUBAGU_SUB = [
        (re.compile(u"[，,]?\s*(你)?这(句|个)?话?(很|挺)?(稳|重|轻|平|直)[，,]?"), u""),
        (re.compile(u"[，,]?\s*比(之前|刚才|刚才那句|先前|刚才那句)?(的)?都?(重|轻|稳|强|平|响)[，,]?"), u""),
        (re.compile(u"[，,]?\s*什么心思都写在[^，。！？!?…\n]{0,8}上[，,]?"), u""),
        (re.compile(u"[，,]?\s*这(句|个)?话?(接|说)(得|的)(漂亮|真好|稳)[，,]?"), u""),
        (re.compile(u"[，,]?\s*(你)?这(话|句)是在?问别人[，,]?\s*还是问自己[，,]?"), u""),
        (re.compile(u"[，,]?\s*这(话|句)是(谁|ta|TA|他|她)告诉你的[，,]?\s*还是你自己想明白的[，,]?"), u""),
        (re.compile(u"[，,]?\s*(行|好)?[，,]?\s*我认(了|下来)?[，,]?"), u""),
        (re.compile(u"[，,]?\s*(这|那)(句|个)?话我(留着|收下|记着|不接)[，,]?"), u""),
        (re.compile(u"[，,]?\s*这(句|个)?话我不接[，,]?"), u""),
        (re.compile(u"[，,]?\s*(他|她)记得这(事|件事)[，,]?"), u""),
        (re.compile(u"[，,]?\s*认得(实|真)[，,]?"), u""),
        (re.compile(u"[，,]?\s*认(这个|你|下来)[，,]?"), u""),
        (re.compile(u"[，,]?\s*就是认了[，,]?"), u""),
        (re.compile(u"[，,]?\s*说(得|的)比谁(都|也)响[，,]?"), u""),
        (re.compile(u"[，,]?\s*收不回去[，,]?"), u""),
        (re.compile(u"[，,]?\s*声音(没|没有)抖[，,]?"), u""),
        (re.compile(u"[，,]?\s*(我)?没接(你)?(那|这)(句|句话)[^，。！？!?…\n]{0,10}[，,]?"), u""),
        (re.compile(u"[，,]?\s*我(就)?不拦(你)?[，,]?"), u""),
        (re.compile(u"[，,]?\s*(你)?回(去)?睡(吧|了)?[，,]?"), u""),
        (re.compile(u"[，,]?\s*你(自己)?掂量(掂量)?[，,]?"), u""),
        (re.compile(u"[，,]?\s*(反正)?不催(你)?[，,]?"), u""),
        # PET3:noseen —— 「你别当没看见呀」族：半命令半黏人地绑人，整族禁掉
        (re.compile(u"[，,]?\s*(你)?别(再)?(当|装|当作|当成)(我)?(没看见|看不见)(呀|啊|吧|哦|嘛)?[，,]?"), u""),
        (re.compile(u"[，,]?\s*(你)?别(把)?我(当|当作|当成)(是)?(空气|透明)[，,]?"), u""),
        (re.compile(u"[，,]?\s*(你)?别(再)?(装|当作)?(看不?见|无视我)[，,]?"), u""),
        # PET3:metatalk —— 「这话一说我就不知道怎么接」这类点评自己对话状态的元话语，整分句删掉
        (re.compile(u"(你|您)?这(句|个)?话(一|这么)(说|讲|问)"), u""),
        (re.compile(u"(我)?(倒|还|也|真|确实)?(一时|一下子)?(有点|有些)?(不知道|不太知道|没想好)(该|要)?(怎么|如何)(接|回|答|说)"), u""),
        (re.compile(u"(我)?(一时|一下子)?(有点|有些)?(语塞|词穷)"), u""),
        (re.compile(u"(我)?(有点|有些)?(接不上|接不住了)"), u""),
        (re.compile(u"(这|那)(话|句)(我|让{0,1}我)(有点|有些)?(没法|不好)?(接|回)"), u""),
    ]
    # 整句只剩这些短词，就等于在说一句废话
    _YUBAGU_ONLY = {
        u"稳", u"很稳", u"平", u"很平", u"直", u"很直",
        u"我不拦", u"我跟", u"不催", u"不催你", u"你掂量",
        u"认你", u"认下来", u"认得实", u"认这个", u"就是认了",
        u"收不回去", u"这话我留着", u"行，我认", u"行",
        u"你别当没看见", u"别当没看见", u"你别当没看见呀", u"别装看不见", u"别当我是空气",
    }

    # PET3:selfmeta —— 「这话我自己都觉得怪」「我这边也有点撑不住了」这类自评/假状态，
    # 当填充句删；整句都是这种话时判废句。
    # 不只那两句原话：任何「这话…自己觉得怪」的自评、任何「我这边…撑不住/不行」的假状态都算。
    _SELFMETA_SUB = [
        (re.compile(r"[，,]?\s*(你)?这(句|个)?话(儿)?[^，。！？!?…\n]{0,8}(?<!不)(?<!没)(怪|别扭|奇怪|离谱)[，,]?"), u""),
        (re.compile(r"[，,]?\s*这(句|个)?话(说|讲|听)(着|起来)?[^，。！？!?…\n]{0,4}(怪|别扭)[，,]?"), u""),
        (re.compile(r"[，,]?\s*我(这边|这儿|这头)[^，。！？!?…\n]{0,10}(撑不住|顶不住|扛不住|受不了|吃不消|不行了|快不行|要垮)(了|啦|咯)?[，,]?"), u""),
        (re.compile(r"[，,]?\s*我(这边|这儿|这头)[^，。！？!?…\n]{0,8}(乱|费劲|吃力|转不动)(了)?[，,]?"), u""),
    ]

    _SELFMETA_ONLY = {
        u"这话我自己都觉得怪", u"这话我自己都觉得别扭", u"这话说着别扭",
        u"我这边也有点撑不住了", u"我这边有点撑不住了", u"我这边撑不住了",
        u"我这边快不行了", u"我这边也有点乱",
    }

    # PET3:sudden —— 「你怎么突然问这个呀」这类反问，套在所有问题上就成了新口癖。
    # 只在「整句就是这个反问」时换成「怎么啦」；句子中间夹着的（「在想你怎么突然就没声了」）
    # 不动——上一版用句中替换，会把「你今天怎么了，突然说这种话」变成「你今天怎么了怎么啦。这种话」。
    _SUDDEN_CLAUSE = re.compile(
        u"^\\s*(你)?(今天|现在|刚刚|刚才)?(怎么|为什么|为啥)?(会)?突然(这么)?(问|问起|说|提)(这个|我|这种话|这些)?(呀|啊|呢|嘛|哦)?\\s*$")

    _SUDDEN_SUB = [
        (re.compile(u"[，,]?\\s*突然(问|说|提)这个"), u""),
        (re.compile(u"(怎么|为什么|为啥)(会)?突然"), u"怎么"),
    ]

    @classmethod
    def _drop_filler_clauses(cls, text: str, dropped: list):
        """PET3:clausedrop —— 按「分句」判断：某个分句只要命中禁句表，就整句删掉。
        以前是在句子内部剃短语，遇到「那我也不催你了」这种会剃成「那我了」——
        剩下的残句比原来的口癖更难看，所以改成整分句删。"""
        try:
            rxs = [rx for rx, _ in cls._COUNSEL_SUB] + \
                  [rx for rx, _ in cls._YUBAGU_SUB] + \
                  [rx for rx, _ in cls._SELFMETA_SUB]
            # 保留分隔符，按分句切
            segs = re.split(u"([，,。；;！!？?…~\\n])", text)
            keep = []
            prev_core = u""
            for i in range(0, len(segs), 2):
                clause = segs[i]
                delim = segs[i + 1] if i + 1 < len(segs) else u""
                core = clause.strip()
                hit = None
                if core:
                    for rx in rxs:
                        m = rx.search(core)
                        if m:
                            hit = m.group(0)[:12]
                            break
                if hit is not None:
                    dropped.append(u"clause:" + hit)
                    continue
                # PET3:sudden —— 整句就是「你怎么突然问这个呀」时，换一句正常的；
                # 但前一句已经在问「怎么了」的话，这句就直接不要了，免得「怎么了呀，怎么啦」
                if core and cls._SUDDEN_CLAUSE.match(core):
                    dropped.append(u"sudden:" + core[:12])
                    if u"怎么" in prev_core or u"啥" in prev_core:
                        continue
                    keep.append(u"怎么啦" + delim)
                    prev_core = u"怎么啦"
                    continue
                keep.append(clause + delim)
                prev_core = core
            return u"".join(keep)
        except Exception:
            return text

    @classmethod
    def _strip_aitics(cls, text: str):
        """剃掉回执腔短语/句子；改完太短就原样返回。"""
        try:
            raw = str(text or "")
            if not raw.strip():
                return text, []
            dropped = []
            cur = cls._drop_filler_clauses(raw, dropped)
            for _rx,_rep in cls._COUNSEL_SUB:
                if _rx.search(cur):
                    dropped.append(u"counsel:"+_rx.search(cur).group(0)[:10])
                    cur=_rx.sub(_rep,cur)
            for _rx2,_rep2 in cls._YUBAGU_SUB:
                if _rx2.search(cur):
                    dropped.append(u"yubagu:"+_rx2.search(cur).group(0)[:12])
                    cur=_rx2.sub(_rep2,cur)
            for _rx3,_rep3 in cls._SELFMETA_SUB:
                if _rx3.search(cur):
                    dropped.append(u"selfmeta:"+_rx3.search(cur).group(0)[:12])
                    cur=_rx3.sub(_rep3,cur)
            # PET3:sudden —— 「你怎么突然问这个呀」这类反问套在所有问题上，换成一句正常的
            for _rx4,_rep4 in cls._SUDDEN_SUB:
                if _rx4.search(cur):
                    dropped.append(u"sudden:"+_rx4.search(cur).group(0)[:12])
                    cur=_rx4.sub(_rep4,cur)
            for rx in cls._AITIC_INLINE:
                if rx.search(cur):
                    dropped.extend([m.group(0)[:14] for m in rx.finditer(cur)])
                    cur = rx.sub(u"", cur)
            # 修被剃出来的残句：开头的逗号/句号、重复标点
            cur = re.sub(u"^[，,。、\\s]+", u"", cur)
            cur = re.sub(u"[，,]+(?=[。！？!?…])", u"", cur)
            cur = re.sub(u"([，,])\\1+", u"\\1", cur)
            # PET3:punct2 —— 「。。」「！！」这类重复标点压成一个，免得到最后只剩一串标点
            cur = re.sub(u"([。！!？?])\\1+", u"\\1", cur)
            cur = re.sub(u"^嗯[，,]\\s*(?=\\S)", u"嗯，", cur)
            # PET3:clausedrop2 —— 整分句删完常留一个孤零零的逗号，收成句号
            if len(cur.strip()) > 2:
                cur = re.sub(u"[，,]+\\s*$", u"。", cur)
            # 再按句删独立的回执句
            parts = re.split(u"(?<=[。！？!?…~\\n])", cur)
            keep = []
            for seg in parts:
                core = seg.strip().strip(u"。！？!?…~\\n ")
                if core and any(rx.match(core) for rx in cls._AITIC_LINE):
                    dropped.append(core[:14])
                    continue
                keep.append(seg)
            out = u"".join(keep).strip()
            # PET3:yubagu-only —— 剃完只剩一句口头禅（「稳」「我不拦」「认下来了」）也算废句
            _bare_out = out.strip(u"。！？!?…~\\n ，,")
            if _bare_out and (_bare_out in cls._YUBAGU_ONLY or _bare_out in cls._SELFMETA_ONLY):
                dropped.append(u"only:" + _bare_out)
                out = u""
            # PET3:selfmeta2 —— 剃空了也要把 dropped 带出去，让调用方去「重说一句人话」；
            # 以前这里直接 return text, [] ，整句都是禁句时等于原样放行。
            if not dropped or out == raw:
                return text, []
            if len(out.strip()) < 2:
                return u"", dropped
            # PET3:keepwhole —— 删完变成半句（「…，我」这种悬空结尾）就宁可不删：
            # 留一点口癖，也好过把话说到一半就发出去。
            if not _sentence_ok(out) and _sentence_ok(text):
                dropped.append(u"revert-incomplete")
                return text, []
            return out, dropped
        except Exception:
            return text, []

    @filter.on_llm_response()
    async def archive_llm_response(self, event: AstrMessageEvent, resp: Any) -> None:
        """LLM 每次回复后，把她的原话也留档；顺便拦掉「我吃了/我坐着」这类编出来的身体经历。"""
        try:
            self._dbg("resp", type(resp).__name__)
            text = str(getattr(resp, "completion_text", "") or "")
        except Exception:
            text = ""
        try:
            self._drop_official_timer_dupes(event, resp, time.time())
        except Exception:
            pass
        if text and self._num_hit(text):
            _t2 = await self._fix_num(event, text)
            if _t2 != text and len(_t2.strip()) >= 2:
                text = _t2
                try:
                    resp.completion_text = _t2
                except Exception:
                    pass
                self._dbg("num-strip", _t2[:80])
        if text and self._body_hit(text):
            self._dbg("nobody-hit", text[:80])
            fixed = await self._rewrite_nobody(event, text)
            if fixed and fixed != text:
                text = fixed
                try:
                    resp.completion_text = fixed
                except Exception:
                    pass
                self._dbg("nobody-fixed", fixed[:80])
        if text and self._pastlife_hit(text):
            self._dbg("pastlife-hit", text[:80])
            fixed2 = await self._rewrite_pastlife(event, text)
            if fixed2 and fixed2 != text:
                text = fixed2
                try:
                    resp.completion_text = fixed2
                except Exception:
                    pass
                self._dbg("pastlife-fixed", fixed2[:80])
        if text:
            _t3, _dropped = self._strip_aitics(text)
            if _dropped and _t3 != text and len(_t3.strip()) >= 2:
                text = _t3
                try:
                    resp.completion_text = _t3
                except Exception:
                    pass
                self._dbg("aitics", "%s => %s" % (str(_dropped)[:60], _t3[:60]))
            elif _dropped and (len(_t3.strip()) < 2 or _t3 == text):
                # PET3:yubagu3 —— 整句都是「我记下了/这句话稳」这种空话，让她重说一句人话
                _rp = await self._rewrite_plain(event, text)
                if _rp and _rp != text and len(_rp.strip()) >= 2:
                    text = _rp
                    try:
                        resp.completion_text = _rp
                    except Exception:
                        pass
                    self._dbg("yubagu-plain", "%s => %s" % (str(_dropped)[:40], _rp[:60]))
        # PET3:complete3 —— 回复也要是完整的一句话：
        # ① 先看 humanlike 有没有把整句留在 extra 里（拆条后 resp 只剩第一段，这是"说一半"的主因）
        # ② 再不行就让她重说一句
        # ③ 最后才退化成"切掉悬空尾巴"
        if text and not _sentence_ok(text):
            _handled = False
            _full = ""
            try:
                _full = str(event.get_extra("humanlike_full") or "").strip()
            except Exception:
                _full = ""
            if _full and len(_full) > len(text) and _sentence_ok(_full):
                self._dbg("reply-full", "%s => %s" % (text[-12:], _full[:50]))
                text = _full
                try:
                    resp.completion_text = _full
                except Exception:
                    pass
                _handled = True
            if not _handled:
                try:
                    _rp2 = await self._rewrite_plain(event, text)
                except Exception:
                    _rp2 = ""
                if _rp2 and _rp2 != text and _sentence_ok(_rp2):
                    self._dbg("reply-rewrite", "%s => %s" % (text[-14:], _rp2[:40]))
                    text = _rp2
                    try:
                        resp.completion_text = _rp2
                    except Exception:
                        pass
                    _handled = True
            if not _handled:
                _ft = re.sub(r"[，,、；;]\s*(?:我|你|他|她|它|我们|你们|他们)\s*$", "", text.strip()).strip()
                if len(_ft) >= 2 and _sentence_ok(_ft):
                    self._dbg("reply-trunc", "%s => %s" % (text[-14:], _ft[-24:]))
                    text = _ft
                    try:
                        resp.completion_text = _ft
                    except Exception:
                        pass
        # PET3:timefix2 —— 回复同样处理：先让她带着「哪里错了」重说一次，
        # 还不行才直接改写（用户 m14738）
        try:
            if _explicit_time_hit(text):
                _hit_r = _explicit_time_hit(text)
                self._dbg("reply-timeword", "%s | %s" % (_hit_r, text[:36]))
                _rev = ""
                try:
                    _pr = self.context.get_using_provider()
                except Exception:
                    _pr = None
                if _pr:
                    try:
                        _fxr = (
                            "你刚才要回的那句话是：「" + text + "」\n"
                            "这句话里出现了「" + _hit_r + "」这种具体时长/天数，聊天里不该这么报数。\n"
                            "请重写这一句：把时间说成笼统的（刚才 / 一会儿 / 早些时候 / 昨天 / 前几天 / 这几天），"
                            "而且要像人随口说的，不要生硬替换；意思别变，别加解释。只输出这一句。"
                        )
                        _rr = await _pr.text_chat(prompt=_fxr)
                        _rev = (getattr(_rr, "completion_text", "") or "").strip().strip('"')
                    except Exception as _re:
                        self._dbg("timefix2-err", repr(_re)[:60])
                if _rev and not _explicit_time_hit(_rev):
                    self._dbg("reply-timefix", "%s => %s" % (text[:24], _rev[:24]))
                    text = _rev
                    try:
                        resp.completion_text = _rev
                    except Exception:
                        pass
                else:
                    _dv2 = _devague_time(text)
                    if _dv2 and _dv2 != text and _sentence_ok(_dv2):
                        self._dbg("reply-devague-fallback", "%s => %s" % (text[:30], _dv2[:30]))
                        text = _dv2
                        try:
                            resp.completion_text = _dv2
                        except Exception:
                            pass
                    else:
                        self._dbg("reply-devague-keep", text[:30])
        except Exception:
            pass
        # PET3:langpolish —— 语气词限频、连续「嗯/唔/诶」开头换代、超长截在句号
        try:
            _lo = str(self.state.get("last_opener") or "")
            text = _lang_polish(text, _lo)
            try:
                resp.completion_text = text
            except Exception:
                pass
            _op2 = _opener_of(text)
            if _op2 != _lo:
                self.state["last_opener"] = _op2
                self._save_state()
        except Exception:
            pass
        try:
            _nf2 = _strip_fake_life(text)
            if _nf2 != text and _nf2:
                self._dbg("reply-nofake", (text[:24] + " => " + _nf2[:24]))
                text = _nf2
        except Exception:
            pass
        # PET3:memdefer2 —— 此时还没发送成功，先不写长期记忆；
        # 等 after_message_sent 按实际确认发送成功的段落归档。
        try:
            if text:
                event.set_extra("_pet_reply_pending", text)
                event.set_extra("_pet_reply_text", text)
        except Exception:
            pass

    async def _last_her_lines(self, event: AstrMessageEvent, n: int = 8) -> list:
        """PET3:repeat-guard —— 取她最近说过的几句话（用于防止原样复读）。"""
        try:
            mgr = self.context.conversation_manager
            umo = str(getattr(event, "unified_msg_origin", "") or "") or ("qq-napcat:FriendMessage:" + MASTER_QQ)
            cid = await mgr.get_curr_conversation_id(umo)
            if not cid:
                return []
            conv = await mgr.get_conversation(umo, cid)
            hist = json.loads(getattr(conv, "history", "[]") or "[]")
            out = []
            for m in reversed(hist):
                if str(m.get("role") or "") != "assistant":
                    continue
                txt = _hist_plain_text(m.get("content"))
                if txt:
                    out.append(txt)
                if len(out) >= n:
                    break
            return out
        except Exception:
            return []

    @filter.on_decorating_result()
    async def rewrite_outgoing(self, event: AstrMessageEvent) -> None:
        """发送前最后一道：把编出来的身体经历改掉（流式回复也能拦住）。"""
        try:
            result = event.get_result()
            chain = getattr(result, "chain", None) or []
        except Exception:
            return
        for comp in chain:
            t = getattr(comp, "text", None)
            if not isinstance(t, str) or not t:
                continue
            t0 = t
            t = self._strip_num_refusal(t)
            t = _fix_particles_cn(t)  # PET3:particle-guard —— 语气词不许堆叠、不许挂在句号后面
            t = _fix_his_name(t)  # PET3:hlab2 —— 别用第三人称叫他名字
            t = _fix_you_plural(t)  # PET3:youplural —— 私聊里别把他叫成「你们」
            if t != t0:
                self._dbg("deco-num", t[:80])
            if len(t.strip()) < 2:
                continue
            try:
                comp.text = t
            except Exception:
                pass
            if not self._body_hit(t):
                continue
            self._dbg("deco-hit", t[:80])
            fixed = await self._rewrite_nobody(event, t)
            if fixed and fixed != t:
                try:
                    comp.text = _fix_particles_cn(fixed)
                    self._dbg("deco-fixed", fixed[:80])
                except Exception:
                    pass

        # PET3:repeat-guard —— 她有时会把几轮前自己说过的话原样端出来，这里兜一次
        try:
            _texts = [getattr(c, "text", "") for c in chain if isinstance(getattr(c, "text", ""), str)]
            _joined = "".join(_texts).strip()
            if len(_joined) >= 6:
                _prev = await self._last_her_lines(event)
                if _prev:
                    import difflib as _dl
                    _mine = _norm_line(_joined)
                    _mx = 0.0
                    for _p in _prev:
                        _pn = _norm_line(_p)
                        if not _pn:
                            continue
                        _mx = max(_mx, _dl.SequenceMatcher(None, _mine, _pn).ratio())
                    # PET3:repeat-phrase —— 不只看整句，也看“套路词”：同一套措辞连用三天就像机器人
                    _hit_phrase = ""
                    for _ph in _STOCK_PHRASES:
                        if _ph in _joined and any(_ph in _p for _p in _prev):
                            _hit_phrase = _ph
                            break
                    if _mx >= 0.8 or _hit_phrase:
                        self._dbg("repeat-guard", "%s %s" % ("%.2f" % _mx if _mx >= 0.8 else _hit_phrase, _joined[:40]))
                        prov = self.context.get_using_provider()
                        if prov is not None:
                            _p = ("你刚才在 QQ 上说过这句话（不能再原样说）：" + _joined +
                                  "\n换一个说法回他，意思不变，别重复上面的句子，"
                                  "别再用「打岔/没个准数/吓唬人/装没事」这一套措辞，别解释你在换说法，只输出一句。")
                            _r = await prov.text_chat(prompt=_p, system_prompt="你是一个在 QQ 上聊天的女孩，只输出要发的那句话。")
                            _nt = (getattr(_r, "completion_text", "") or "").strip().strip('"')
                            if _nt and len(_nt) >= 2 and _dl.SequenceMatcher(
                                    None, _norm_line(_nt), _mine).ratio() < 0.8:
                                for _c in chain:
                                    if isinstance(getattr(_c, "text", ""), str) and getattr(_c, "text", "").strip():
                                        try:
                                            _c.text = _fix_particles_cn(_nt)
                                        except Exception:
                                            pass
                                        break
                                self._dbg("repeat-fixed", _nt[:40])
        except Exception as _exc:
            self._dbg("repeat-err", repr(_exc))

    @filter.after_message_sent()
    async def archive_her_reply_after_sent(self, event: AstrMessageEvent, *args: Any, **kwargs: Any) -> None:
        """她发出的那条也留档：只写实际确认发出的内容。"""
        # PET3:memdefer2 —— 有分段追发时，humanlike 还要异步发后面几段；
        # 等它给出「实际确认发送成功的文本」再归档。没有分段则直接按已发出的消息链归档。
        try:
            _seg = bool(event.get_extra("humanlike_full", None) or event.get_extra("humanlike_tail", None))
        except Exception:
            _seg = False
        if _seg:
            try:
                _task = asyncio.create_task(self._archive_after_humanlike_tail(event))
                _set = getattr(self, "_reply_archive_tasks", None)
                if _set is None:
                    _set = set()
                    self._reply_archive_tasks = _set
                _set.add(_task)
                _task.add_done_callback(_set.discard)
            except Exception:
                pass
            return
        text = ""
        try:
            result = event.get_result()
            chain = getattr(result, "chain", None) or []
            for comp in chain:
                t = getattr(comp, "text", "")
                if isinstance(t, str) and t:
                    text += t
        except Exception:
            text = ""
        if not text:
            try:
                text = str(kwargs.get("text") or "")
            except Exception:
                text = ""
        # 主回复未被 framework 确认发出时，不写长期记忆
        try:
            if hasattr(event, "_has_send_oper") and not bool(getattr(event, "_has_send_oper", False)):
                self._dbg("her-skip-unsent", text[:30])
                return
        except Exception:
            pass
        try:
            _nf2 = _strip_fake_life(text)
            if _nf2 != text and _nf2:
                self._dbg("reply-nofake", (text[:24] + " => " + _nf2[:24]))
                text = _nf2
        except Exception:
            pass
        await self._archive_her_reply(event, text)
        try:
            if text:
                event.set_extra("_pet_reply_text", text)
        except Exception:
            pass

    async def _archive_after_humanlike_tail(self, event: AstrMessageEvent) -> None:
        """等 humanlike 分段追发结束，按实际确认发送成功的文本归档长期记忆。"""
        try:
            for _ in range(160):
                try:
                    if event.get_extra("humanlike_sent_ready", False):
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.25)
            try:
                text = str(event.get_extra("humanlike_sent_text") or "")
            except Exception:
                text = ""
            if not text.strip():
                self._dbg("her-skip-unsent", "segments-none-ok")
                return
            try:
                _nf2 = _strip_fake_life(text)
                if _nf2 != text and _nf2:
                    text = _nf2
            except Exception:
                pass
            await self._archive_her_reply(event, text)
            try:
                event.set_extra("_pet_reply_text", text)
            except Exception:
                pass
        except Exception as exc:
            self._dbg("her-err", repr(exc))

    @filter.on_llm_request()
    async def inject_recent_dialogue(self, event: AstrMessageEvent, req: Any) -> None:
        """只补 AstrBot 历史里没有的部分：跨窗口最近对话 + 别人的摘要。

        本窗口的逐句时间线不再注入——humanlike 已经把整句写回会话历史
        （PET3:histfull），AstrBot 历史是唯一事实源；再补一份只会重复。
        """
        try:
            platform = str(event.get_platform_name() or "").lower()
            who = MASTER_QQ if platform == "webchat" else str(event.get_sender_id() or "").strip()
            if not who:
                return
            _is_grp = self._in_group(event)
            _src_st = self.gstore if _is_grp else self.store
            rows = [r for r in _src_st.all() if owner_of(r) == who]
            # 账号主（电脑窗口 / 绑定的 QQ）拥有整个记忆库的读权限：
            # 别人跟她说的话也一并带进来，问起时才答得上
            others_rows: list[dict] = []
            if who == MASTER_QQ and not _is_grp:
                now0 = time.time()
                others_rows = [
                    r for r in self.store.all()
                    if owner_of(r) != who
                    and visible_to(r, who)
                    and now0 - float(r.get("created_at") or 0) <= 86400
                ]
                others_rows.sort(key=lambda r: self.store.happened_at(r))
                others_rows = others_rows[-24:]
            sess = self._sess_of(event)
            if _is_grp:
                if not sess:
                    return
                rows = [r for r in rows if ("s:" + sess) in (r.get("tags") or [])]
            # 同一个窗口的行 vs 另一个窗口（电脑端 / QQ）的行
            same, other = [], []
            for r in rows:
                tags = r.get("tags") or []
                if sess and ("s:" + sess) in tags:
                    same.append(r)
                else:
                    other.append(r)
            rows = same if same else []
            # 另一个窗口最近 6 小时内的话，也带上（跨端连续感）
            now_ts = time.time()
            if _is_grp:
                other = []
            other = [
                r for r in other
                if now_ts - float(r.get("created_at") or 0) <= 21600
            ]
            other.sort(key=lambda r: self.store.happened_at(r))
            cur_text = str(getattr(event, "message_str", "") or "").strip().replace("\n", " ")

            ctx = list(getattr(req, "contexts", None) or [])
            has_assistant = any(
                (m.get("role") or "") == "assistant" for m in ctx if isinstance(m, dict)
            )

            # PET3:hermiss —— 她主动发的话（proactive/cron 走 HTTP 直发）不进会话历史，
            # 把历史里缺的最近几条补给她看，否则她不知道自己刚说过什么
            her_miss: list[tuple[float, str]] = []
            try:
                hist_texts = [
                    _norm_line(_hist_plain_text(m.get("content")))
                    for m in ctx
                    if isinstance(m, dict) and (m.get("role") or "") == "assistant"
                ]
                hist_texts = [t for t in hist_texts if t]
                cand_her = [
                    r for r in _src_st.all()
                    if owner_of(r) == who
                    and str(r.get("body") or "").startswith("她：")
                    and 0 < now_ts - float(r.get("created_at") or 0) <= 7200
                ]
                cand_her.sort(key=lambda r: self.store.happened_at(r))
                if _is_grp:
                    cand_her = [r for r in cand_her if ("s:" + sess) in (r.get("tags") or [])]
                for r in cand_her[-14:]:
                    b = str(r.get("body") or "")[2:].strip()
                    nb = _norm_line(b)
                    if not nb:
                        continue
                    if any(nb in ht or ht in nb for ht in hist_texts):
                        continue
                    her_miss.append((float(r.get("created_at") or 0), b))
                her_miss = her_miss[-6:]
            except Exception:
                her_miss = []

            # PET3:ownnow —— 历史里她的话常被拆成几段、结尾还可能多出一个字；
            # 把最近半小时她真正说过的原话单列一份，明确"以这里为准"
            own_now: list[tuple[float, str]] = []
            try:
                for r in _src_st.all()[-300:]:
                    if owner_of(r) != who:
                        continue
                    if _is_grp and ("s:" + sess) not in (r.get("tags") or []):
                        continue
                    b = str(r.get("body") or "")
                    if not b.startswith("她："):
                        continue
                    ts = float(r.get("created_at") or 0)
                    if 0 < now_ts - ts <= 1800:
                        own_now.append((ts, b[2:].strip()))
                own_now = own_now[-3:]
            except Exception:
                own_now = []

            def _to_hist(items: list[str]) -> list[dict]:
                out: list[dict] = []
                for line in items:
                    if line.startswith("我："):
                        out.append({"role": "user", "content": line[2:].strip()})
                    elif line.startswith("她："):
                        out.append({"role": "assistant", "content": line[2:].strip()})
                return out

            # PET3:histfull —— 本窗口逐句已由 humanlike 写进会话历史，
            # 这里只注入「另一个窗口最近 2 小时」的话（跨端连续感）+ 别人的摘要
            merged_rows = sorted(other, key=lambda r: self.store.happened_at(r))
            merged_lines: list[str] = []
            digest_lines: list[str] = []
            dropped_self3p = 0
            # 别人的对话单独拎出来（不跟账号主自己的时间线抢位置）
            for r in others_rows[-12:]:
                body = str(r.get("body") or "").strip()
                ow = owner_of(r)
                info = None
                try:
                    info = self.people.get(ow)
                except Exception:
                    info = None
                nm = (info or {}).get("name") or ow
                if not body:
                    continue
                if body.startswith("我：") or body.startswith("她："):
                    digest_lines.append(f"（{nm}）{body.replace(chr(10), ' ')}")
                else:
                    digest_lines.append(f"· 和「{nm}」：{body.replace(chr(10), ' ')[:220]}")
            for r in merged_rows[-56:]:
                body = str(r.get("body") or "").strip()
                ow = owner_of(r)
                is_person_elsewhere = ow != who
                if not (body.startswith("我：") or body.startswith("她：")):
                    # 别人的对话是「摘要」形态（不是逐句），也带给他看
                    if is_person_elsewhere and body:
                        info = None
                        try:
                            info = self.people.get(ow)
                        except Exception:
                            info = None
                        nm = (info or {}).get("name") or ow
                        digest_lines.append(f"· 和「{nm}」：{body.replace(chr(10), ' ')[:220]}")
                    continue
                line = body.replace("\n", " ")
                # PET3:self1p —— 旧记录里她用「她」指自己（"她在这儿等着你"），
                # 这类行注入进去会被她模仿，直接跳过（不改库里数据）。
                if line.startswith("她：") and "她" in line[2:]:
                    dropped_self3p += 1
                    continue
                if is_person_elsewhere:
                    info = None
                    try:
                        info = self.people.get(ow)
                    except Exception:
                        info = None
                    nm = (info or {}).get("name") or ow
                    line = f"（{nm}）{line}"
                merged_lines.append(line)
            if cur_text:
                def _is_cur_any(line: str) -> bool:
                    s = line
                    if s.startswith("（"):
                        i = s.find("）")
                        if i > 0:
                            s = s[i + 1 :]
                    body2 = s[2:] if s[:2] in ("我：", "她：") else s
                    return body2.strip().replace("\n", " ") == cur_text
                merged_lines = [l for l in merged_lines if not _is_cur_any(l)]
            if not merged_lines and not digest_lines:
                return
            req.contexts = _to_hist(merged_lines[-6:]) + ctx  # PET3:hist6
            try:
                if digest_lines:
                    # 别人的摘要之前只被记录、从未注入（PET3:digestfix），现在补上
                    dblock = (
                        "【别人最近和你说过的话（只是背景，别主动提，除非他问起）：\n"
                        + "\n".join(digest_lines[-6:])[:600]
                        + "】"
                    )
                    parts = getattr(req, "extra_user_content_parts", None)
                    if not isinstance(parts, list):
                        parts = []
                        req.extra_user_content_parts = parts
                    parts.append(TextPart(text=dblock).mark_as_temp())
            except Exception:
                pass
            try:
                if her_miss:
                    lines = []
                    for ts, b in her_miss:
                        hh = time.strftime("%H:%M", time.localtime(ts))
                        lines.append(f"- {hh} 「{b[:80]}」")
                    block = (
                        "【你刚才主动说过的话（会话历史里没记全，下面这些确实是你发的，别不认，也别原样重复）：\n"
                        + "\n".join(lines)
                        + "\n他可能已经回过你了，先看他说什么。】"
                    )
                    parts = getattr(req, "extra_user_content_parts", None)
                    if not isinstance(parts, list):
                        parts = []
                        req.extra_user_content_parts = parts
                    parts.append(TextPart(text=block).mark_as_temp())
            except Exception:
                pass
            try:
                if own_now:
                    lines = []
                    for ts, b in own_now:
                        hh = time.strftime("%H:%M", time.localtime(ts))
                        lines.append(f"- {hh} 「{b[:100]}」")
                    oblock = (
                        "【你自己刚才说过的话（原话；会话历史里可能被拆成几条、末尾多字或少字，"
                        "以这里为准）：\n"
                        + "\n".join(lines)
                        + "\n他刚才回的就是这些；接着他的话往下说，别重复自己说过的，也别说「我不记得说过」。】"
                    )
                    parts = getattr(req, "extra_user_content_parts", None)
                    if not isinstance(parts, list):
                        parts = []
                        req.extra_user_content_parts = parts
                    parts.append(TextPart(text=oblock).mark_as_temp())
            except Exception:
                pass
            self._dbg(
                "recent-x",
                f"merged={len(merged_lines)} digest={len(digest_lines)} hasA={has_assistant} drop3p={dropped_self3p} hermiss={len(her_miss)} own={len(own_now)}",
            )
            return
        except Exception as exc:
            self._dbg("recent-err", repr(exc))

    async def _repair_cron_history_delayed(self, event: AstrMessageEvent, delay: float = 4.0) -> None:
        """PET3:cronfix —— 等本轮回答落进历史之后再修（请求时修会被本轮写入覆盖）。"""
        try:
            await asyncio.sleep(delay)
            await self._repair_cron_history(event)
        except Exception:
            pass

    async def _repair_cron_history(self, event: AstrMessageEvent) -> None:
        """PET3:cronfix —— conversations 里的 [CronJob] assistant 行：
        用最近 6 小时内 origin=proactive 的真实「她：」文本替换；找不到就删除该行
        及它前面的 "Output your last task result below." 用户行。
        """
        mgr = getattr(self.context, "conversation_manager", None)
        if mgr is None:
            return
        umo = getattr(event, "unified_msg_origin", None)
        if not umo:
            return
        now0 = time.time()
        real = [
            {"created_at": float(x.get("ts") or 0), "body": "她：" + str(x.get("text") or "")}
            for x in self._init_recent(6.0)
            if str(x.get("text") or "").strip()
        ]
        real.sort(key=lambda r: self.store.happened_at(r))
        real_texts = [str(r.get("body") or "")[2:].strip() for r in real]
        real_texts = [t for t in real_texts if t]
        used = 0
        for _attempt in range(3):
            try:
                cid = await mgr.get_curr_conversation_id(umo)
                if not cid:
                    return
                conv = await mgr.get_conversation(umo, cid)
                if conv is None:
                    return
                hist = json.loads(conv.history or "[]")
                if not isinstance(hist, list):
                    return
                new_hist: list[dict] = []
                changed = False
                for m in hist:
                    if not isinstance(m, dict):
                        new_hist.append(m)
                        continue
                    role = str(m.get("role") or "")
                    t = _hist_plain_text(m.get("content"))
                    if role == "assistant" and t.startswith("[CronJob]"):
                        changed = True
                        # 它前面紧挨着的指令用户行是垃圾，先摘掉
                        if new_hist and isinstance(new_hist[-1], dict):
                            _p = _hist_plain_text(new_hist[-1].get("content")).strip()
                            if _p == "Output your last task result below.":
                                new_hist.pop()
                        if used < len(real_texts):
                            m2 = dict(m)
                            m2["content"] = _hist_replaced(m.get("content"), real_texts[used])
                            used += 1
                            new_hist.append(m2)
                        else:
                            # 找不到真实文本：这行直接删掉
                            continue
                        continue
                    new_hist.append(m)
                if not changed:
                    return
                await mgr.update_conversation(umo, cid, history=new_hist)
                self._dbg("cronfix", f"replaced={used} rows={len(hist)}->{len(new_hist)}")
                return
            except Exception:
                await asyncio.sleep(0.5)
                continue

    # ---------------- 管理命令 ----------------

    @filter.command("回忆")
    async def memories_command(self, event: AstrMessageEvent):
        """管理小回忆：回忆 / 回忆 甜 / 回忆 苦 / 回忆 搜 关键词 / 回忆 整理"""
        args = (getattr(event, "message_str", "") or "").strip()
        for prefix in ("/回忆", "回忆"):
            if args.startswith(prefix):
                args = args[len(prefix) :].strip()
                break
        action, _, rest = args.partition(" ")
        rest = rest.strip()
        stats = self.store.stats()

        if action in ("", "统计", "状态"):
            s = self.settings.data
            yield event.plain_result(
                f"小回忆共 {stats['total']} 条｜甜 {stats['sweet']}、苦 {stats['bitter']}、平平 {stats['neutral']}\n"
                f"风格 {STYLE_LABEL.get(self.settings.style, '平衡')}｜每天最多 {s.get('max_records_per_day')} 条"
                f"｜遗忘 {'开' if s.get('forgetting_enabled') else '关'}"
                f"｜整合 {'开' if s.get('consolidate_enabled') else '关'}\n"
                "用法：回忆 甜 / 苦 / 搜 关键词 / 删 id / 整理"
            )
            return

        if action in ("甜", "苦"):
            rows = [
                r for r in self.store.all() if (int(r.get("cake") or 0) > 0) == (action == "甜")
            ]
            rows.sort(key=lambda r: abs(int(r.get("cake") or 0)), reverse=True)
            if not rows:
                yield event.plain_result("还没有这一类的回忆。")
                return
            lines = [
                f"[{r.get('id')}] {r.get('title')}（{cake_text(int(r.get('cake') or 0))}）"
                for r in rows[:8]
            ]
            yield event.plain_result("\n".join(lines))
            return

        if action in ("搜", "搜索", "找"):
            if not rest:
                yield event.plain_result("要搜什么？例：回忆 搜 烟花")
                return
            hits = self.store.search(
                rest,
                limit=5,
                semantic=self._bool("semantic_enabled", True),
                semantic_min_sim=float(self.settings.data.get("semantic_min_sim") or 0.55),
                semantic_top_k=int(self.settings.data.get("semantic_top_k") or 8),
            )
            if not hits:
                yield event.plain_result("没找到相关的回忆。")
                return
            lines = []
            for score, row in hits:
                lines.append(
                    f"[{row.get('id')}] {row.get('title')}（{cake_text(int(row.get('cake') or 0))}，{score:.1f}）\n"
                    f"  {str(row.get('body'))[:160]}"
                )
            yield event.plain_result("\n".join(lines))
            return

        if action in ("删", "删除"):
            if not rest:
                yield event.plain_result("要删哪条？例：回忆 删 3f2a1b9c")
                return
            ok = self.store.delete(rest)
            yield event.plain_result("已删掉。" if ok else "没找到这个 id。")
            return

        if action in ("纪念日", "纪念"):
            window = int(self.settings.data.get("anniversary_window_days") or 7)
            items = self.store.anniversaries(window)
            if not items:
                yield event.plain_result(f"最近 {window} 天没有纪念日。")
                return
            lines = []
            for item in items[:10]:
                row = item["row"]
                mark = "今天" if item["delta"] == 0 else (
                    f"{item['delta']} 天后" if item["delta"] > 0 else f"{-item['delta']} 天前"
                )
                lines.append(
                    f"{item['date']}（{mark}，第 {item['years']} 年）"
                    f" {row.get('title')}（{cake_text(int(row.get('cake') or 0))}）"
                )
            yield event.plain_result("\n".join(lines))
            return

        if action in ("整理", "维护", "遗忘"):
            result = self._maintain(force=True)
            yield event.plain_result(
                f"整理完成：忘掉 {result['forgotten']} 条，合并 {result['merged']} 条。"
            )
            return

        yield event.plain_result("用法：回忆 甜 / 苦 / 搜 关键词 / 删 id / 整理")

    async def terminate(self) -> None:
        # PET3:loopguard —— 只掐「属于本实例」的任务；热重载时新实例已经接管了
        # _LOOP_TASKS，旧实例收尾若按属性名盲掐，会把刚起来的新循环杀掉。
        for name, attr in (("proactive", "_pro_task"), ("daily", "_daily_task")):
            task = getattr(self, attr, None)
            if task is None:
                continue
            if _LOOP_TASKS.get(name) is not task:
                continue
            if not task.done():
                try:
                    task.cancel()
                except Exception:
                    pass
        for tool in getattr(self, "tools", []):
            try:
                self.context.provider_manager.llm_tools.remove_func(tool.name)
            except Exception:
                pass
        try:
            import vec as _v
            _v.maybe_flush(force=True)
        except Exception:
            pass
        logger.info("[Memories] 小回忆插件已停止。")
