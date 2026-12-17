# -*- coding: utf-8 -*-
# 出处：astrbot_plugin_memories（原作者：若剑清，MIT License）
# 本项目在原作者 v0.5.1 的基础上做了修改（记忆注入、日记总结、语言过滤等，详见 THIRD-PARTY.md）。
# 修改者：XiaoJing contributors

"""PET3:convstate —— 对话状态层。

目的：把「他答过什么」「她刚才说过什么」「现在对话里有几个人」这类
每轮都必须知道、但现在散落在七八个临时块里的东西，收敛成一个状态块。

全部本地计算，0 token。数据落在 data_dir/conv_state.json。
"""
from __future__ import annotations

import datetime
import json
import os
import random
import re
import time

ANSWER_TTL = 6 * 3600
FACT_MAX = 40

# 会被反复问到的「事」
TOPICS = (
    "头疼", "头痛", "头晕", "体育课", "上课", "下课", "考试", "作业", "比赛",
    "训练", "午饭", "晚饭", "早饭", "吃饭", "睡觉", "熬夜", "感冒", "发烧",
    "牙", "胃", "眼睛", "脖子", "腰", "论文", "项目", "答辩", "面试",
    "兼职", "实习", "图书馆", "宿舍", "教室", "回家", "生日", "洗澡",
)

# 「已经答过 / 已经解决」的说法
_STATUS = re.compile(
    r"(好了|好差不多|差不多好|好很多|好多了|不疼了|不难受了|缓过来了|没事了|"
    r"吃过了|吃完了|已经吃了|下课了|上完课|做完了|写完了|考完了|忙完了|"
    r"到了|到家了|睡醒了|已经睡了|请过假了|不去了|取消了)"
)
_NEG_STATUS = re.compile(r"(没好|还疼|还难受|更疼|还是有点疼|又疼)")

_PRONOUN_RULE = (
    "现在这段对话里只有你和他两个人。他说的「你」就是你；"
    "你称呼他只用「你」，不要用「你们」——「你们」是两个人以上的说法。"
)

# 说法归一：把「头还疼」「吃过了」这类换成台账里的话题词
_ALIASES = (
    ("头还疼", "头疼"), ("头有点疼", "头疼"), ("头痛", "头疼"), ("头不疼", "头疼"),
    ("吃过了", "吃饭"), ("吃完饭", "吃饭"), ("已经吃了", "吃饭"), ("吃过饭", "吃饭"),
    ("下完课", "下课"), ("上完课", "下课"),
    ("睡醒了", "睡觉"), ("醒了", "睡觉"),
)


def _normalize(text: str) -> str:
    out = str(text or "")
    for a, b in _ALIASES:
        out = out.replace(a, b)
    return out


def _now() -> float:
    return time.time()


def _hm(ts: float) -> str:
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%H:%M")
    except Exception:
        return "--:--"


class ConvState:
    """极小的本地状态库：facts + 素材使用记录。"""

    def __init__(self, path: str):
        self.path = path
        self.data = {"facts": [], "materials": []}
        self.load()

    # ---------- 存取 ----------
    def load(self) -> None:
        try:
            if os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict):
                    self.data["facts"] = list(d.get("facts") or [])
                    self.data["materials"] = list(d.get("materials") or [])
        except Exception:
            pass

    def save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except Exception:
            pass

    # ---------- 事实 ----------
    def note_user_text(self, text: str, now: float | None = None) -> list[dict]:
        """从他的话里抽「已答事实」，写进台账。返回新写入的条目。"""
        now = now or _now()
        text = (text or "").strip()
        if not text:
            return []
        norm = _normalize(text)
        topic = next((t for t in TOPICS if t in norm), "")
        # 状态词在原句里找（归一化会把「吃过了」换成「吃饭」，状态就丢了）
        status = ""
        m = _STATUS.search(text)
        if m:
            status = m.group(1)
        if _NEG_STATUS.search(text):
            status = "还没好"
        if not topic or not status:
            self.prune(now)
            return []
        # 同一话题：新状态覆盖旧状态
        self.data["facts"] = [f for f in self.data["facts"] if f.get("topic") != topic]
        item = {
            "topic": topic,
            "status": status,
            "ts": now,
            "quote": text[:60],
        }
        self.data["facts"].append(item)
        self.prune(now)
        self.save()
        return [item]

    def prune(self, now: float | None = None) -> None:
        now = now or _now()
        keep = [
            f for f in self.data["facts"]
            if now - float(f.get("ts") or 0) <= ANSWER_TTL and f.get("topic")
        ]
        if len(keep) > FACT_MAX:
            keep = keep[-FACT_MAX:]
        self.data["facts"] = keep

    def facts_block(self, now: float | None = None, limit: int = 4) -> str:
        now = now or _now()
        self.prune(now)
        rows = sorted(self.data["facts"], key=lambda f: -float(f.get("ts") or 0))[:limit]
        if not rows:
            return ""
        lines = []
        for f in rows:
            lines.append("    - %s：%s（%s 说的）" % (f["topic"], f["status"], _hm(f["ts"])))
        return "\n".join(lines)

    # ---------- 素材 ----------
    def material_used(self, key: str, now: float, window: float = 86400) -> bool:
        rows = [m for m in self.data["materials"] if now - float(m.get("ts") or 0) <= window]
        return any(m.get("key") == key for m in rows)

    def mark_material(self, key: str, now: float | None = None) -> None:
        now = now or _now()
        self.data["materials"] = [
            m for m in self.data["materials"] if now - float(m.get("ts") or 0) <= 7 * 86400
        ]
        self.data["materials"].append({"key": key, "ts": now})
        if len(self.data["materials"]) > 60:
            self.data["materials"] = self.data["materials"][-60:]
        self.save()


# ---------------- 素材池 ----------------

def _date_material(now: float) -> tuple[str, str]:
    """日期类素材：星期、距离周末、月初月末。返回 (key, 文案)。"""
    d = datetime.datetime.fromtimestamp(now)
    wd = "一二三四五六日"[d.weekday()]
    key = "date:%s" % d.strftime("%Y-%m-%d")
    # PET3:datemat2 —— 「今天是周三」这种空日历不再当话题：只有带信息的日子才算素材
    if d.weekday() == 0:
        text = "今天是周一，一周刚开头"
    elif d.weekday() == 4:
        text = "今天周五，明天就周末了"
    elif d.weekday() >= 5:
        text = "今天周%s，是周末" % wd
    elif d.day == 1:
        text = "今天是%s月1号，这个月刚开头" % d.month
    elif d.day <= 3:
        text = "今天是%s月%s号，月初这几天" % (d.month, d.day)
    elif d.month == 12 and d.day >= 28:
        text = "今天是12月%s号，今年快过完了" % d.day
    elif d.day >= 28:
        text = "今天是%s月%s号，这个月快到月底了" % (d.month, d.day)
    elif d.month in (3, 4, 5):
        text = "今天周%s，春天了" % wd
    else:
        return None, None      # 普通的一天：什么都不产出，免得她拿空日历当话题
    return key, text


# 只从有明确计划或进行中证据的用户消息中选出可跟进事项。
THREAD_WORDS_SHORT = ("比赛", "训练赛", "讲座", "面试", "考试", "答辩", "复试")
THREAD_WORDS_LONG = ("实习", "出差", "旅行", "回家", "上海", "北京", "深圳", "杭州", "南京", "成都", "西安", "广州")
THREAD_WORDS = THREAD_WORDS_SHORT + THREAD_WORDS_LONG
THREAD_SHORT_MAX_AGE = 24 * 3600
THREAD_CITY_WORDS = ("上海", "北京", "深圳", "杭州", "南京", "成都", "西安", "广州")
def _thread_word_ok(body: str, w: str) -> bool:
    """城市词要真有出行/所在地语境；短事件词要有“明天/在/要/去/报名”等未完成线索，
    避免“上海菜”“上海很好”“比赛和游戏设计是两类东西”这种误命中。"""
    if w in THREAD_WORDS_SHORT:
        try:
            _b = str(body or "")
            _w = re.escape(w)
            _cue = r"(?:明天|后天|今天|今晚|明晚|明早|下周|周末|(?:周|星期|礼拜)[一二三四五六日天]|月\d+[日号]|\d{1,2}[:：]\d\d|[零一二两三四五六七八九十0-9]{1,3}点|月底|早上|上午|下午|晚上|凌晨|待会|一会儿|马上|快|要|得|准备|打算|去|在|参加|开始|还没|报名|报了|有)"
            return bool(
                re.search(_cue + r"[^，。！？；\s]{0,8}" + _w, _b)
                or re.search(_w + r"[^，。！？；\s]{0,8}" + _cue, _b)
            )
        except Exception:
            return False
    if w not in THREAD_CITY_WORDS:
        return True
    try:
        _b = str(body or "")
        _w = re.escape(w)
        if re.search(r"(?:没|没有|不去|没去|没到|不到|不是|别去|不在|没在)[^，。！？；\s]{0,3}" + _w, _b):
            return False
        # 每次出现逐个排除菜名和方言，保留句中独立的地名。
        _b = re.sub(_w + r"(?=菜|人|话|腔)", "某地", _b)
        _travel = bool(
            re.search(
                r"(?:去|到|来|回|在|往|飞往|飞|从|离开|经过|住|呆|待|玩|出差|旅行|旅游|实习)"
                r"[^，。！？；\s]{0,5}" + _w, _b)
            or re.search(
                _w + r"[^，。！？；\s]{0,6}(?:出差|旅行|旅游|玩|待|呆|住|几天|三天|两天|一周|半个月|回来|那里|那边)", _b)
        )
        return _travel
    except Exception:
        return False
_PAST = re.compile(r"去年|以前|上次|那次|那回|那天|当时|之前|前阵|上周|上个月|曾经|回忆|去过|吃过|吃的[是很]|吃了|玩了|比完|回到|已经回来|后来|昨天|昨晚|前天")
_OPEN = re.compile(r"要去|准备|打算|计划|明天|明早|明晚|后天|下周|下个月|月底|今天|今晚|马上|待会|出发去|正在|在听|在打|在参加|报名|会去|要参加|还没|得去|将去|去.*出差|去.*比赛")
_TRIP = set(THREAD_CITY_WORDS) | {"出差", "旅行", "回家"}
_RETURN = re.compile(r"回来[了啦喽]|回到家|到家了|回学校了|回宿舍了|回来了")
_CANCEL = re.compile(r"取消|不去了|没去|不考了|改期|推迟|延期|放弃")
_DONE = re.compile(r"结束了?|散场|打完|比完|考完|听完|讲完|面完|答完|成绩出来|比得|输了|赢了|完赛")
_MEDIA = re.compile(r"视频|录像|集锦|回放|直播|照片|攻略|新闻|电影|电视剧|资料|题解")
_STAY = re.compile(r"(?:待|呆|住|停留|出差|玩)(?:上|个|了)?(\d{1,2}|[一二两三四五六七八九十]{1,3})(天|周|星期)")
_CONDITIONAL = re.compile(r"(?:考完试?|看完|打完比赛|比完赛?|结束|回来|到家)(?:以后|之后|再|就|后|了再|了就|时|的时候|才)")


def diary_date(row):
    """日记与同日周报分开。旧库没有 origin 时只接受完整标题。"""
    if row.get("kind") != "日记" or row.get("origin") == "weekly_report":
        return ""
    m = re.fullmatch(r"(\d{4}-\d\d-\d\d)(?:\s*这天)?", str(row.get("title", "")).strip())
    return m.group(1) if m else ""


def recall_context(rows, anchors, viewer, session, now):
    """取一个已命中旧话的相邻证据，严格限制同一人、同一会话、同一段聊天。"""
    if not viewer or not session or not anchors:
        return []
    eligible = sorted((r for r in rows if r.get("owner") == viewer and r.get("origin") == "archive"
                       and r.get("kind") == "对话" and "s:" + session in (r.get("tags") or [])
                       and 0 < float(r.get("created_at") or 0) < now-300),
                      key=lambda r: float(r["created_at"]))
    positions = {r.get("id"): i for i,r in enumerate(eligible)}
    for anchor in anchors:
        i = positions.get(anchor.get("id"))
        if i is None:
            continue
        t = float(eligible[i]["created_at"])
        around = eligible[max(0,i-16):i+9]
        user = [r for r in around if abs(float(r["created_at"])-t) <= 600
                and str(r.get("body","")).startswith("我：")]
        before = [r for r in user if float(r["created_at"]) < t]
        after = [r for r in user if float(r["created_at"]) > t]
        return before[-2:] + after[:2]
    return []


def valid_stamp(value, now):
    try:
        ts = float(value or 0)
    except (ValueError, TypeError, OverflowError):
        return 0.0
    return ts if 0 < ts <= now else 0.0


def user_stamps(rows, owner, now):
    """只接受本人私聊归档的收录时间。计划日期、回忆日期不计入聊天时间。"""
    for row in rows:
        if (row.get("owner") == owner and row.get("kind") == "对话"
                and row.get("origin") == "archive" and str(row.get("body") or "").startswith("我：")):
            stamp = valid_stamp(row.get("created_at"), now)
            if stamp:
                yield stamp


def private_turn(event, previous=None):
    """同一事件可重复读取。0 表示已确认没有前一轮，不能从本轮归档再补。"""
    key = "_memories_previous_private_ts"
    if previous is not None:
        try:
            event.set_extra(key, previous)
        except (AttributeError, TypeError):
            try:
                setattr(event, key, previous)
            except (AttributeError, TypeError):
                pass
        return previous
    try:
        return event.get_extra(key, None)
    except (AttributeError, TypeError):
        return getattr(event, key, None)


def has_private_media(event):
    try:
        return any(type(part).__name__ in ("Face", "Image", "Record", "Video", "MFace")
                   for part in event.get_messages())
    except Exception:
        return False


def pack_recall(header, candidates, cap):
    """按完整条目装入主记忆块。返回正文、实际选中项和未选原因，不截断多行或句末否定。"""
    priority = {"yesterday": 0, "match": 1}
    used = len(header)
    kept, fragments, dropped = [], [], {}
    for tag, row, fragment in sorted(candidates, key=lambda x: priority.get(x[0], 2)):
        rid = str(row["id"])
        if not fragment:
            dropped[rid] = "empty"
        elif used + 1 + len(fragment) > cap:
            dropped[rid] = "budget"
        else:
            used += 1 + len(fragment)
            kept.append((tag, row))
            fragments.append(fragment)
    return ("\n".join([header, *fragments]) if kept else ""), kept, dropped


def last_user_time(rows):
    return max((float(r.get("created_at") or 0) for r in rows
                if str(r.get("body", "")).startswith("我：")
                and r.get("kind", "对话") == "对话" and r.get("origin", "archive") == "archive"), default=0)


# 提醒、事实卡、历史回放共用的意图和目标选择。
_MOVE = re.compile(r"改期到|改到|改在|改成|改为|换到|挪到|调到|推迟到|延期到|延后到|提前到|推到|改时间|换时间|改日子|改一下|改期|推迟|延期")
_STOP = re.compile(r"取消|不去了|没去|不考了|不比了|不面了|不上了|不参加了|不开了|不搞了|别开了|不弄了|放弃")
_KEEP = re.compile(r"(?:没(?:有)?|不(?:要|用|想|打算)?|别|无需|并未|未)(?:再|被|给我|真的|决定)?(?:取消|改期|推迟|延期|改到|改时间)|取消不了|是否取消|要不要取消")
_EVENTS = re.compile(r"下课|上课|有课|没课|放学|上学|开会|会议|比赛|训练赛|考试|答辩|训练|上机|出发|动身|回来|回家|到家|到校|吃饭|午饭|晚饭|早饭|看电影|电影|聚餐|睡觉|起床|见面|集合|练车|健身|打工|上班|下班|值班|上台|表演|面试|复试|复诊|看病|取快递|拿快递|车站|机场|高铁|火车|飞机|宿舍|寝室|接我|送我|自习|讲座|出门|去图书馆|出差|旅行|实习|喝水|吃药|交作业|交报告|"+ "|".join(THREAD_CITY_WORDS))
_ALIAS = {"会议":"开会","有课":"上课","没课":"上课","动身":"出发","拿快递":"取快递","寝室":"宿舍"}
_NEG_EVENT = re.compile(r"(?:没有|没(?:去|有)?|不(?:要|去|会|想|打算|参加)?|别去)[^，。；！？\n]{0,10}?(?:"+_EVENTS.pattern+r")|(?:考试|比赛|面试|讲座|会议|上课)(?:没有了|没了|不去了|不参加了)")
_BARE_STOP = re.compile(r"(?:我|已经|老师说|后来|刚|临时|活动|主办方|通知|那边|说|这个|那个){0,5}(?:不去了|不考了|不比了|不面了|取消了|延期了|推迟了)[啦啊哦呢吧]*")


def statements(text):
    """混合问句只取确定的陈述。原始归档仍保留完整上下文。"""
    text = str(text or "").strip()
    if not re.search(r"[？?]|[吗呢嘛么][呀啊]?$",text):
        return text
    keep = []
    for match in re.finditer(r"([^，,。！!；;？?\n]+)([，,。！!；;？?\n]?)",text):
        clause, stop = match.groups()
        if stop in ("？","?") or re.search(r"是不是|有没有|会不会|[吗呢嘛么][呀啊]?$",clause):
            continue
        keep.append(clause.strip())
    return "，".join(keep)


def subjects(text):
    return {_ALIAS.get(w,w) for w in _EVENTS.findall(text)}


def invalid_plan(text):
    return bool(_KEEP.search(text) or _NEG_EVENT.search(text)
                or re.search(r"去年|前年|上次|那次|当时|以前|曾经|上个月|去过|已经.{0,5}完了|一点(?:也|都)",text)
                or (_MEDIA.search(text) and re.search(r"看完|听完|比赛视频|比赛回放",text)))


def event_key(ts, text):
    import hashlib
    from .absdate import _ALREADY
    raw = re.sub(_ALREADY,"",text).strip()
    return hashlib.sha256(("%.6f|%s" % (ts,raw)).encode()).hexdigest()[:20]


def change_request(text, now):
    """None 表示普通消息。ignore 表示明确不能修改既有安排。"""
    from .absdate import parse_when,date_word
    text = text.strip(" ，。！!~")
    # 只有整句为明确的撤销操作时，“会”才表示会议。不能扩大全局关键词。
    short = re.fullmatch(r"(.*?)会(不用了|取消了?|不开了)[啦啊哦]?",text)
    if short:
        from .absdate import _EV_DATE, _CLOCK
        prefix = _CLOCK.sub("",_EV_DATE.sub("",short[1],count=1),count=1)
        if re.fullmatch(r"(?:我|的|那场|那个|这个|这场| )*",prefix):
            text = short[1]+"会议"+short[2]
    move = _MOVE.search(text)
    negative = _NEG_EVENT.search(text)
    if not (move or _STOP.search(text) or negative or _MIX_END.search(text)):
        return None
    ignore = {"op":"ignore"}
    if _KEEP.search(text) or _MEDIA.search(text) or re.search(r"还没|尚未|没想到|没想过|没说|未必|不想错过|不想迟到|不确定|不一定|不是|是否|会不会|有没有|[?？吗]|去年|前年|上次|当时",text):
        return ignore
    ending = _MIX_END.search(text)
    if ending:
        # “不用了”只能关闭本人明确指向的单个安排，不能把他人或推测套到自己身上。
        from .absdate import _EV_DATE, _CLOCK
        prefix = _CLOCK.sub("",_EV_DATE.sub("",text[:ending.start()],count=1),count=1)
        if text.endswith("吧") or not re.fullmatch(r"(?:我|的|那场|那个|这场|这个| )*",prefix):
            return ignore
    if negative and not move and len(subjects(text))>1 and re.search(r"但|而|不过|可是|并且|所以|有.+没|[，,]",text):
        # 无法完整拆解的否定句不应以全部关键词撤销唯一的已有预约。
        return ignore
    if negative and not (move or _STOP.search(text)):
        # “不想去”“不一定去”表达意向，不撤销已登记的提醒。
        definite = re.search(r"(?:没有|没|不再|不参加|不去|不)(?:了|要去|参加|去)?(?:"+_EVENTS.pattern+r")|(?:考试|比赛|面试|讲座|会议|上课)(?:没有了|没了)",text)
        if not definite:
            return ignore
    if move and re.search(r"取消.{0,6}(?:改期|延期|推迟)",text):
        return ignore
    left = text[:move.start()] if move else text
    tail = text[move.end():].strip(" ，。") if move else ""
    keys = subjects(left) or subjects(tail)
    if "不考了" in text:
        keys.add("考试")
    if "不比了" in text:
        keys.add("比赛")
    if "不面了" in text:
        keys.add("面试")
    old = parse_when(left,now)
    if not old and date_word(left):
        return ignore
    if not keys and not _BARE_STOP.fullmatch(text):
        if not move or not re.fullmatch(r"(?:我|把|原来|那个|这个|时间|活动|提醒|约定|的|\s)*",left):
            return ignore
    return dict(op="move" if move else "cancel", keys=keys,old=old,tail=tail)


def resolve_change(req, entries, now):
    """entries 为 (标识, 关键词集合, 事件原时间)。歧义时不修改。"""
    from .absdate import parse_when
    if req["op"] == "ignore":
        return None
    matches = []
    for key, words, start in entries:
        if req["keys"] and not req["keys"].intersection(words):
            continue
        old = req["old"]
        if old:
            if old["precision"]=="clock" and (old.get("explicit_date") or start):
                if old.get("explicit_date"):
                    if abs(start-old["ts"]) >= 60:
                        continue
                elif time.strftime("%H:%M",time.localtime(start)) != time.strftime("%H:%M",time.localtime(old["ts"])):
                    continue
            elif old["precision"]=="range":
                if not old["ts"] <= start < old["end"]:
                    continue
            elif datetime.date.fromtimestamp(start) != datetime.date.fromtimestamp(old["ts"]):
                continue
        matches.append((key,start))
    if len(matches) > 1:
        return None
    key,start = matches[0] if matches else (None,0)
    if req["op"] == "cancel":
        return (key,None) if key is not None else None
    default = start or (req["old"] or {}).get("ts",0)
    target = parse_when(req["tail"], now, default_ts=default)
    if not target:
        # 确认延期但未给新时间，停止旧提醒。无法解析的新日期不能覆盖原安排。
        if key is not None and re.fullmatch(r"(?:了|啦|待定|了待定|另行通知)?",req["tail"]):
            return key,None
        return None
    if key is None and (not req["keys"] or not (default or target.get("explicit_date"))):
        return None
    if target["precision"]=="clock" and not now < target["ts"] <= now+370*86400:
        return None
    if target.get("end",target["ts"]+86400)<=now:
        return None
    return key,target


# 只处理本人明确说出的当前活动。计划、假设、转述和否定不启动忙碌。
_WORKING = re.compile(
    r"^(?:我)?(?:今天|现在|这会儿|马上|先|快要?|要|该|准备|开始)?(?:我)?(?:正在|还在|正|还|在)?(?:去)?"
    r"(上课|有课|开会|考试|自习|做实验|写作业|赶工|打比赛|训练|赶ddl|刷题|复习|答辩|面试|忙着|忙)"
    r"(?:去了|去|了|中|着)?(?:呢|呐|啊|呀|啦|喽)?(?:一直|直到|要)?(?:到(.+))?$")
_DONE_KIND = {
    "下课": "课", "上完课": "课", "课上完": "课", "放学": "课",
    "开完会": "开会", "会开完": "开会", "散会": "开会", "会议结束": "开会",
    "考试结束": "考试", "考完试": "考试", "考完": "考试",
    "面试结束": "面试", "面完": "面试", "比赛结束": "比赛", "比完赛": "比赛", "打完比赛": "比赛",
    "答辩结束": "答辩", "讲座结束": "讲座", "写完作业": "写作业", "作业写完": "写作业",
    "忙完": "*", "有空": "*", "回来": "*",
}
_FINISHED = re.compile(
    r"^(?:我|今天|这节|这场|刚刚|刚|终于|已经|提前|总算|现在|刚才|比预计|早就){0,6}"
    r"(" + "|".join(_DONE_KIND) + r")(?:了|啦|喽|咯)(?:呀|啊|哦|啦|呢)?[~～]*$")
_BUSY_KIND = {"上课":"课", "有课":"课", "打比赛":"比赛", "忙着":"忙"}


def finished(text):
    t = re.sub(r"(会议|考试|面试|比赛|答辩|讲座)(?:已经|刚刚|刚|提前|终于|总算){1,3}结束", r"\1结束", text.strip())
    m = _FINISHED.fullmatch(t)
    return _DONE_KIND[m[1]] if m else ""


_UNTIL_PART = re.compile(r"^(?:预计|大概|可能|要|得|一直)?(?:一直)?到(.+)$")
_EARLY_TIME = re.compile(r"^(?:凌晨|清晨|早晨|早上|上午|早间|半夜|午夜)")


def _busy_end(value, now):
    """只给晚间明确的凌晨/早晨钟点跨日，含日期的原话优先。"""
    from .absdate import parse_when, date_word
    text = value.strip()
    end = parse_when(text, now)
    if not end or end["precision"] != "clock":
        return None
    if end["ts"] > now:
        return end["ts"]
    start = datetime.datetime.fromtimestamp(now)
    if (not end.get("explicit_date") and not date_word(text) and start.hour >= 18
            and _EARLY_TIME.match(text)):
        following = datetime.datetime.fromtimestamp(end["ts"]) + datetime.timedelta(days=1)
        if following.hour <= 10 and following-start <= datetime.timedelta(hours=14):
            return following.timestamp()
    return None


def update_busy(state, text, now):
    """只接紧邻的结束时间。未给出可信结束时间时使用短暂静默，不据此创建提醒。"""
    before = (state.get("busy_until"), state.get("busy_kind"))
    parts = [p.strip() for p in re.split(r"[，,。；;！!\n]+",text) if p.strip()]
    for index, part in enumerate(parts):
        done = finished(part)
        if done:
            if done == "*" or state.get("busy_kind") in (None, "", "忙", done):
                state.pop("busy_until", None)
                state.pop("busy_kind", None)
            continue
        m = _WORKING.fullmatch(part)
        if not m or re.search(r"[?？吗]|昨天|前天|上周|上次|刚才",part):
            continue
        value = m[2]
        if not value and index+1 < len(parts):
            follow = _UNTIL_PART.fullmatch(parts[index+1])
            if follow and not (subjects(follow[1]) or _REQUESTED.search(follow[1])
                               or re.search(r"[?？吗]|才|就|然后|再",follow[1])):
                value = follow[1]
        stop = _busy_end(value,now) if value else None
        kind = _BUSY_KIND.get(m[1], m[1])
        if not stop:
            stop = now + 75*60
            if kind == state.get("busy_kind"):
                stop = max(stop, float(state.get("busy_until") or 0))
        state.update(busy_kind=kind, busy_until=stop)
    return before != (state.get("busy_until"), state.get("busy_kind"))


_AMOUNT = r"(?:(?:[0-9]{1,4}(?:\.5)?|[零一二两三四五六七八九十]{1,3})个?半?|半个?)"
_INTERVAL = (r"提前\s*" + _AMOUNT + r"\s*(?:小时(?:\s*" + _AMOUNT +
             r"\s*分钟)?|分钟|天(?:半)?)")
_REMIND_MOD = (r"(?:到时候|到点(?:了)?|届时|" + _INTERVAL +
               r"\s*|提前(?:一点儿?)?|早(?:点(?:一点)?|一点儿?))")
_NO_NOTICE = re.compile(
    r"(?:别|不要|不用|不需要|无需|不必|别再|不想让你)(?:再|特意|专门|主动|给我|来)?" + _REMIND_MOD + r"?(?:提醒|叫我|喊我|通知我)"
    r"|取消(?:掉)?[^，。；！？\n]{0,20}提醒|提醒(?:不用了|取消了?|关掉)")
_REQUESTED = re.compile(r"提醒我|叫我|喊我|记得提醒|给我.{0,6}提醒|帮我.{0,6}提醒")



# 先找肯定陈述的事项，再判断“没复习”等尾句修饰的动作。保留原话作凭证。
_PREP_TAIL = re.compile(
    r"(?P<event>考试|面试|比赛|答辩|复试|开会|会议|上课)"
    r"(?:[，, ]*(?:但(?:是)?|可(?:是)?|不过|而|却)?(?:我)?(?:到现在|一直|还|都|也|竟然|完全){0,3}"
    r"(?:没有|没|不想|不会|不打算|不准备|不用|来不及)(?:好好|认真|怎么|开始|来得及)?"
    r"(?:复习|准备|练习|训练|背书|预习|看书|刷题|做准备|写稿|看资料|睡好|吃饭)"
    r"(?:过|好|完|够|呢|啊|呀|了|哦|吧|一分钟|一遍|一下|一点|怎么办){0,3})[。！! ]*$")
_REQUEST_WORDS = r"(?:记得(?:提醒我?|叫我|喊我)|提醒我|叫我|喊我)"
_REQUEST_PREFIX = (r"(?:请你|麻烦你|顺便(?:帮我|给我)?|" + _REMIND_MOD + r"|记得|请|你|一定要|要|别忘了|帮我){0,4}")
_CARRY = r"(?:带|拿|携带|准备)(?!走|来|去)[^，,。；;！!？?\n]{1,48}"
_REQUEST_TAIL = re.compile(
    r"[，, ]*" + _REQUEST_PREFIX + _REQUEST_WORDS + r"(?:一声|一下)?(?:"
    + _REMIND_MOD + r")?(?:记得|要)?(?P<carry>" + _CARRY + r")?(?:哦|啊|呀|吧|哈|啦|~|～|！|!|。)*$")
_REQUEST_HEAD = re.compile(r"^" + _REQUEST_PREFIX + _REQUEST_WORDS + r"(?:一下|一声)?[，, ]*")
_REQUEST_NOTE = re.compile(r"[，, ]+(?:记得|顺便|别忘了|还要|记住)(?:要)?(?P<carry>" + _CARRY + r")$")
_DEGREE_REQUEST = re.compile(r"(提前|早点|早)一点点?儿?(?=(?:记得|给我|帮我|要)?" + _REQUEST_WORDS + r")")
_ADVANCE = re.compile(_INTERVAL)
_DURATION_PART = re.compile(r"("+_AMOUNT+r")\s*(小时|分钟|天)(半?)")
_ARRIVAL_TAIL = re.compile(
    r"(?<=[^\s，,])[，, ]+(?:我)?(?:会|要|打算|准备|可能|应该|就){0,3}"
    r"(?:提前(?:\s*(?:" + _AMOUNT + r")\s*(?:个)?(?:小时|分钟|天)|一点|一会儿)?"
    r"|准时|按时|早点|早一点|晚点|晚一点)"
    r"(?:到现场|到场|到那里|到那儿|过去|到|去)(?:哦|啊|呀|吧|哈|啦|~|～|！|!|。)*$")


def appointment_subjects(item):
    """备注中的“考试资料”等不提供取消其他事项的依据。"""
    raw = str(item.get("text") or "")
    return subjects(event_title(raw)) | subjects(str(item.get("subject") or ""))


def reminder_text(text):
    """提前一点是程度。只处理与提醒词相邻的形式，不改动“提前到一点”。"""
    t = _DEGREE_REQUEST.sub(lambda m:"提前" if m[1]=="提前" else "早点",text)
    return re.sub("("+_REQUEST_WORDS+r")(?:一下)?提前一点点?儿?",r"\1提前",t)


def reminder_options(text):
    """只从明确请求中读取提前量和携带备注。没有指定的选项在复述时沿用。"""
    from .absdate import cn_num, _CLOCK, date_word
    if not _REQUESTED.search(text) or no_notice(text) or quoted_request(text):
        return {}
    opts = {}
    note = _REQUEST_NOTE.search(text)
    core = text[:note.start()] if note else text
    tail = _REQUEST_TAIL.search(core)
    if tail and tail.start():
        carry = note["carry"] if note else tail["carry"]
        if carry and not (_CLOCK.search(carry) or date_word(carry)):
            from .continuity import SENSITIVE
            if not SENSITIVE.search(carry.replace("身份证","")) and not re.search(r"身份证(?:号|码|是|[：:])",carry):
                opts["note"] = carry
    request = tail or _REQUEST_HEAD.match(core)
    if not request:
        return opts
    offset = _ADVANCE.search(request[0])
    if offset:
        minutes = 0
        for amount,unit_name,extra_half in _DURATION_PART.findall(offset[0]):
            count = amount.replace("个","").replace(".5","半")
            half = count.endswith("半")
            number = count.removesuffix("半")
            n = cn_num(number) if number else 0
            unit = {"天":1440,"小时":60,"分钟":1}[unit_name]
            if n<0 or (half and unit==1):
                return opts
            minutes += n*unit + (unit//2 if half else 0)
            if extra_half:
                if unit == 1:
                    return opts
                minutes += unit//2
        if 0 < minutes <= 370*1440:
            opts["advance_min"] = minutes
    elif "到点" in request[0] or "到时候" in request[0]:
        opts["advance_min"] = 0
    return opts


def drop_quiet_note(data, pid=None):
    """按 id 清理通知说明，兼容旧的单条 quiet_note 和新的 quiet_notes 列表。"""
    cur = data.get("quiet_note")
    if isinstance(cur, dict) and (pid is None or cur.get("id") == pid):
        data.pop("quiet_note", None)
    notes = [n for n in (data.get("quiet_notes") or [])
             if isinstance(n, dict) and (pid is None or n.get("id") != pid)]
    if notes:
        data["quiet_notes"] = notes
        if not isinstance(data.get("quiet_note"), dict):
            data["quiet_note"] = notes[-1]
    else:
        data.pop("quiet_notes", None)


def _store_quiet_note(data, note):
    cur = data.get("quiet_note")
    notes = [n for n in (data.get("quiet_notes") or [])
             if isinstance(n, dict) and n.get("id") != note.get("id")]
    if isinstance(cur, dict) and cur and cur.get("id") != note.get("id"):
        if not any(n.get("id") == cur.get("id") for n in notes):
            notes.append(cur)
    notes.append(note)
    data["quiet_notes"] = notes[-8:]
    data["quiet_note"] = note


def set_notice(p, options, data, now, clamp):
    """orig_due_at 始终为事件钟点。只调整同一条预约的通知时刻。"""
    start = float(p["orig_due_at"])
    if "note" in options:
        p["note"] = options["note"]
    minutes = int(options.get("advance_min",p.get("advance_min") or 0))
    requested_at = start - 60*minutes
    missed = bool(minutes and requested_at < now)
    target = start if missed else requested_at
    start_early = time.localtime(start).tm_hour < 8
    shifted = time.localtime(target).tm_hour < 8
    due = clamp(target) if shifted else target
    if shifted and due > start:
        due = min(due,start)
    fmt = lambda ts: time.strftime("%Y-%m-%d %H:%M",time.localtime(ts))
    label = fmt(start)
    if minutes or shifted:
        label += "（通知 " + fmt(due) + "）"
    p.update(advance_min=minutes, due_at=due, expire_at=(start if (start_early and shifted) else due+6*3600),
             label=label, quiet_shifted=shifted)
    if p.get("id"):
        drop_quiet_note(data,p["id"])
    if missed or shifted:
        why = ("希望提前的时刻已经过去，改按事项时间安排。" if missed else "")
        if shifted:
            if start_early:
                why += "事项本身在零点到早八点的免打扰时段，那时候不主动发消息，也没法提前提醒。"
            else:
                why += "通知落在零点到早八点的免打扰时段，已顺延。"
        if shifted and start_early:
            qtext = ("【通知时间说明】事项「%s」原定 %s。%s"
                     "请明确告诉他八点前不会主动发消息，这次没法提前提醒他，也不要承诺到点叫他。"
                     % (p["subject"][:40],fmt(start),why))
        else:
            qtext = ("【通知时间说明】事项「%s」原定 %s。%s"
                     "请明确告知他通知安排在 %s，不要承诺在更早的时间发出。"
                     % (p["subject"][:40],fmt(start),why,fmt(due)))
        _store_quiet_note(data, dict(ts=now,id=p["id"],text=qtext))


def appointment_prompt(p, now, ago):
    """两处主动挑选入口共用，提前通知不暗示事项已经开始。"""
    start = float(p.get("orig_due_at") or p["due_at"])
    note = ("。他还要求你提到「%s」" % p["note"]) if p.get("note") else ""
    if now < start or p.get("advance_min") or p.get("note"):
        when = time.strftime("%Y-%m-%d %H:%M",time.localtime(start))
        status = ("现在是提前通知，事项还没到时间。别说已经开始，也别问结果。" if now < start else
                  "原定时刻已到，是否开始未知。别声称正在提前通知。")
        return "他安排的「%s」原定 %s%s。%s自然地说一句，带上事项时间和必要的备注。" % (
            p.get("subject") or p.get("text"),when,note,status)
    return ("他%s说过「%s」，而 %s 这个时间已经到了。顺着这个时间点问一句（别提『提醒』『闹钟』，就像你一直记着这件事）。原话里的「我」是他、「你」是你自己，别反过来说。"
            % (ago,p.get("text"),p.get("label") or "") +
            ("（这条提醒已经比原定时间晚了不少：自然地说一句『刚才没顾上』或者直接提正事，别假装刚好到点。）"
             if now > float(p["due_at"])+1800 else ""))


def appointment_key(raw, start):
    """用原定时间和完整事项比较。保留钟点前后的地点、科目、人名等限定语。"""
    from .absdate import _CLOCK, _EV_DATE
    body = event_title(reminder_text(str(raw or "")))
    if not body or not start:
        return None
    clock = _CLOCK.search(body)
    if not clock:
        return None
    before = _EV_DATE.sub("",body[:clock.start()],count=1).strip().removeprefix("我")
    after = event_title(body[clock.end():]).removeprefix("的").removeprefix("有")
    simple = simple_event(body)
    if simple:
        return float(start), "", simple
    if not before and after=="拿快递":
        after = "取快递"
    if not (before or after):
        return None
    return float(start), before, after


def advance_open(item, now):
    """提前通知已经发出，事项尚未发生。仍允许按原定时刻取消或改期。"""
    return (item.get("kind")=="appt" and bool(item.get("asked")) and item.get("advance_min",0)>0
            and float(item.get("orig_due_at") or 0)>now)


def pending_key(item, now=None):
    if item.get("kind")!="appt" or (item.get("asked") and (now is None or not advance_open(item,now))):
        return None
    body = str(item.get("text") or "")
    if len(body)>=40:  # 老记录正文可能被截断，不能只看相同前缀。
        return None
    return appointment_key(body,item.get("orig_due_at") or item.get("due_at"))


def event_focus(text):
    """只截断有独立动作的否定尾句，不删除事件自身的否定、取消或改期。"""
    t=text.strip()
    # 携带备注只用于本次通知，生活事件只记录前面的事项及明确请求。
    note = _REQUEST_NOTE.search(t)
    core = t[:note.start()] if note and not subjects(note[0]) else t
    request = _REQUEST_TAIL.search(core)
    if (request and (note or request["carry"]) and subjects(core[:request.start()])
            and not no_notice(t) and not quoted_request(t)):
        return _PREP_TAIL.sub(r"\g<event>",_ARRIVAL_TAIL.sub("",core[:request.start()]))+"，提醒我"
    request=_REQUEST_TAIL.search(t)
    if request and request.start() and not no_notice(t) and not quoted_request(t):
        return _PREP_TAIL.sub(r"\g<event>",_ARRIVAL_TAIL.sub("",t[:request.start()]))+t[request.start():]
    return _PREP_TAIL.sub(r"\g<event>",_ARRIVAL_TAIL.sub("",t))


def event_title(text):
    """只清理显示和比较用的标题。提醒是否明确请求仍看原话。"""
    t=text.strip(" ，。！？、,.!?;；").lstrip("钟 ")
    if not no_notice(t) and not quoted_request(t):
        note=_REQUEST_NOTE.search(t)
        if note and _REQUEST_TAIL.search(t[:note.start()]) and not subjects(note[0]):
            t=t[:note.start()]
        t=_REQUEST_HEAD.sub("",t)
        t=_REQUEST_TAIL.sub("",t)
    return event_focus(t).strip(" ，。！？、,.!?;；")


def event_parts(parts):
    """将紧邻前一事项的独立请求后缀并回原句，不跨越其他事项。"""
    out=[]
    for part in parts:
        if (out and subjects(out[-1]) and
                (_REQUEST_TAIL.fullmatch(part) or bare_mute(part) or
                 (_REQUEST_TAIL.search(out[-1]) and _REQUEST_NOTE.fullmatch("，"+part) and not subjects(part)))):
            out[-1]+="，"+part
        else:
            out.append(part)
    return out


_MIX_EVENT = r"(?:考试|面试|比赛|答辩|复试|会议|开会|上课|讲座|复诊|取快递)"
_MIX_JOIN = re.compile(r"[，, ]*(?:然后|但是|不过|可是|而且|并且|所以|但|而|却|也|还)?[，, ]*")
_MIX_ACTION = re.compile(
    r"(?:我)?(?P<neg>没有|没|不参加|不去|不)?(?P<verb>有|要|去|参加)?(?:一场|个)?"
    r"(?P<topic>"+_MIX_EVENT+r")(?:了)?")
_MIX_PREP = re.compile(r"(?:我)?(?:还|也|都)?没(?:有)?(?:复习|准备|练习|预习)(?:好|完|过)?")
_MIX_END = re.compile(_MIX_EVENT+r"(?:就)?不用了[啦啊哦吧]?$")


def simple_event(text):
    """仅允许不含地点、科目或他人等限定语的单一事项补全日期与钟点。"""
    from .absdate import _CLOCK, _EV_DATE
    body = event_title(_EV_DATE.sub("",_CLOCK.sub("",text,count=1),count=1)).removeprefix("的")
    match = re.fullmatch(r"(?:我)?(?:有|要|去|参加)?(?:一场|个)?("+_MIX_EVENT+r")",body)
    return _ALIAS.get(match[1],match[1]) if match else ""


def same_date(ts, other):
    return datetime.date.fromtimestamp(ts)==datetime.date.fromtimestamp(other)


def mixed_schedule(text):
    """只拆完整匹配的并列日程。保留明确日期，不能把一件事的钟点借给另一件事。"""
    from .absdate import _EV_DATE, _CLOCK
    if len(text)>240 or ("没" not in text and "不" not in text):
        return None
    note=_REQUEST_NOTE.search(text)
    request=_REQUEST_TAIL.search(text[:note.start()] if note and not subjects(note[0]) else text)
    core=text[:request.start()] if request else text
    body=core.rstrip(" 。！!")
    events=[]
    pos=0
    day=""
    denied=set()
    accepted=set()
    while pos<len(body):
        if pos:
            join=_MIX_JOIN.match(body,pos)
            pos=join.end()
            # 日程已明确，连接词后的普通感想/准备动作不影响它。仍优先保留新日期或日程。
            rest=body[pos:]
            # 中间的准备动作允许后面继续接独立事项，不能截断第二个日期。
            prep_action = re.match(r"(?:我)?(?:想|要|得|准备|打算|需要|还要|想去|要去)(?:好好|先|再)?"
                                   r"(?:复习|准备|练习|预习|看书|刷题|看资料)(?:一下|一会儿|数学|英语)?"
                                   r"(?=，|,|但|而且|并且|不过|可是|然后|$)",rest)
            if join[0].strip() and accepted and denied and prep_action:
                pos += prep_action.end()
                continue
            if (join[0].strip() and accepted and denied and not request
                    and re.match(r"^(?:我)?(?:还|也|先|现在)?(?:想|要|得|打算|准备|需要|希望|打算去|有点|觉得)",rest)
                    and not (subjects(rest) or _CLOCK.search(rest) or _MOVE.search(rest)
                             or _STOP.search(rest) or _REQUESTED.search(rest)
                             or re.search(r"[？?吗呢]|取消|不用了|不开了|不去了|没了|没有了|别提醒|不考了|不比了",rest))):
                from .absdate import date_word
                if not date_word(rest):
                    break
        if body.startswith("我",pos):
            pos+=1
        date=_EV_DATE.match(body,pos)
        if date:
            day=date[0]
            pos=date.end()
        clock=_CLOCK.match(body,pos)
        if clock:
            pos=clock.end()
        prep=_MIX_PREP.match(body,pos)
        if prep and not clock:
            pos=prep.end()
            continue
        action=_MIX_ACTION.match(body,pos)
        if not action or (action["neg"] and action["verb"]=="有"):
            return None
        if events and not (action["neg"] or action["verb"] or date or clock):
            return None
        pos=action.end()
        topic=_ALIAS.get(action["topic"],action["topic"])
        negative=bool(action["neg"])
        (denied if negative else accepted).add(topic)
        # 否定句没有明确日期时，不用它撤销其他日期的预约。
        if not negative or day:
            events.append(day+(clock[0] if clock else "")+action[0])
    if denied and accepted and not denied.intersection(accepted):
        if request and not negative:
            events[-1]+=text[len(core):]
        return events
    return None


def positive_event(text):
    """各入口共用同一份日程语义，存档仍保留原文。"""
    text=reminder_text(text)
    text=re.sub(r"^(?:我)?(?:还)?没(?:有)?(?:复习|准备|练习|预习)(?:好|完|过)?(?:但是|但|不过|可是)"
                r"(?=(?:我)?(?:今天|明天|后天|下周[一二三四五六日天]?)(?:我)?有(?:考试|面试|比赛|答辩|会议))","",text)
    mixed=mixed_schedule(text)
    return "，".join(mixed) if mixed else text


def schedule_text(text):
    """保留存档原文，只有本轮新说的正文能改变日程。"""
    cleaned = re.sub(r"<(Quoted Message|system_reminder)>.*?</\1>", "", text, flags=re.I | re.S)
    return positive_event(re.sub(r'「[^」]*」|“[^”]*”|"[^"]*"', "", cleaned).strip())


def quoted_request(text):
    # 否认曾下过指令、引述他人的话，不应创建或撤销用户的提醒。
    return bool(re.search(r"(?:没(?:有)?(?:说过?|让|叫|要求)|不是(?:说|让|叫)|他(?:说|让)|她(?:说|让)|别人(?:说|让))[^，。！？；\n]{0,24}(?:提醒|喊我|叫我)",text))


def no_notice(text):
    return bool(_NO_NOTICE.search(text) and not _KEEP.search(text)
                and not re.search(r"没(?:有)?说|不是说|不是让|并不是|别忘了|不要忘|[？?]",text))


def requested(item):
    # 旧版 explicit 对所有 appt 都为真，不能用来区分随口一提与明确请求。
    if "requested" in item:
        return bool(item["requested"])
    text = str(item.get("text") or "")
    return not text or bool(_REQUESTED.search(text) and not no_notice(text))


def due_notice(p, state, now):
    """所有挑选入口及发送前共用，拒绝过期、撤销和不该打扰时的自动问候。"""
    if p.get("kind") != "appt" or int(p.get("asked") or 0) or p.get("permanent_fail"):
        return False
    due = float(p.get("due_at") or 0)
    if not due <= now <= float(p.get("expire_at") or due + 1800) or float(p.get("next_retry_at") or 0) > now:
        return False
    if no_notice(str(p.get("text") or "")) or quoted_request(str(p.get("text") or "")):
        return False
    if requested(p):
        return True
    # 免打扰期间错过的普通到点消息不补发。
    return (due >= float(state.get("quiet_until") or 0)
            and now >= float(state.get("busy_until") or 0))


def schedule_controls(text):
    """只在存在拒绝提醒或明确完成时拆分，避免影响普通多事项的日期继承。"""
    parts = [s.strip() for s in re.split(r"[，,。；;！!\n]+",text) if s.strip()]
    parts = event_parts(parts)
    if not any(quoted_request(p) or no_notice(p) or finished(p) not in ("","*") for p in parts):
        return []
    ops = []
    for p in parts:
        if quoted_request(p):
            ops.append(("ignore",p))
        elif no_notice(p):
            if (not subjects(p) and not re.search(r"点|时|[:：]|明天|后天|昨天|周[一二三四五六日天]",p)
                    and ops and ops[-1][0]=="normal" and subjects(ops[-1][1])):
                p = ops.pop()[1] + "，" + p
            ops.append(("mute",p))
        elif finished(p) not in ("","*"):
            ops.append(("done",p))
        else:
            ops.append(("normal",p))
    return ops


def dated_clauses(ops, now, default_ts=0):
    """同一条消息内按原顺序继承明确日期。控制语句可携带安排，纯指令不提供新日期。"""
    from .absdate import parse_when, date_word
    if len(ops)==1:
        yield (*ops[0], default_ts)
        return
    carry = default_ts
    for mode, part in ops:
        inherited = carry
        source = part
        if mode == "mute":
            source = part[:_NO_NOTICE.search(part).start()].strip(" ，,。的")
        if (mode in ("normal","mute") and source and not invalid_plan(source)
                and not change_request(source,now)
                and (subjects(source) or _REQUESTED.search(source) or date_word(source))):
            parsed = parse_when(source,now,default_ts=carry)
            if parsed and parsed["precision"] != "range" and parsed.get("explicit_date"):
                day = datetime.datetime.fromtimestamp(parsed["ts"]).date()
                carry = datetime.datetime.combine(day,datetime.time()).timestamp()
            elif date_word(source) and (not parsed or parsed["precision"]=="range"):
                carry = 0
        yield mode, part, inherited


_BARE_MUTE = re.compile(
    r"^(?:那|这次|你|请|就|先|还是|麻烦你|算了){0,3}(?:不用|不必|无需|不需要|别|不要)"
    r"(?:再|特意|专门)?" + _REMIND_MOD + r"?(?:提醒|叫|喊|通知)我(?:了|啦|吧|哦|呀|啊)?[~～]*$")


def bare_mute(text):
    return bool(_BARE_MUTE.fullmatch(text.strip(" 。！!")))


def silent_threads(data):
    keys = {p["event_id"] for p in (data.get("schedule_dates") or [])
            if p.get("silent") and p.get("event_id")}
    return keys.union(data.get("muted_thread_ids") or [])


def _previous_notice(bot, candidates, now):
    """只有同一会话的上一条新建了唯一待办，且尚未过去五分钟，才允许省略目标。"""
    last = getattr(bot, "_previous_schedule_at", 0)
    if not last or not 0 <= now-last <= 300:
        return None
    prior = [p for p,_,_ in candidates if p.get("at")==last]
    if len(prior)==1 and prior[0].get("kind")=="appt":
        return prior[0]
    return None


def _control_match(entries, mode, text, now, default_ts=0):
    """输入为 (标识, 事项集合, 原时间)，只允许命中唯一一条。"""
    from .absdate import parse_when, date_word
    if mode == "ignore":
        return None
    if mode == "done":
        kind = finished(text)
        keys = {"上课", "下课", "放学"} if kind == "课" else {kind}
        matches = [k for k,words,start in entries if keys & words
                   and datetime.date.fromtimestamp(start) == datetime.date.fromtimestamp(now)]
        return matches[0] if len(matches) == 1 else None
    old = parse_when(text,now,default_ts=default_ts)
    if default_ts and old and old["precision"]=="clock":
        old["explicit_date"] = True
    keys = subjects(text)
    if (not keys and not old) or (not old and date_word(text)):
        return None
    # 限制无主题的时间指令，避免“别提醒我买牛奶”误伤同一时刻的会议。
    if not keys and re.search(r"(?:提醒|叫|喊|通知)我(?!了|啦|吧|啊|呀|哦|$)[\u4e00-\u9fff]",text):
        return None
    result = resolve_change(dict(op="cancel",keys=keys,old=old),entries,now)
    return result[0] if result else None


def apply_control(bot, mode, text, now, default_ts=0):
    """完成会关闭相关自动事项。拒绝通知保留已知安排，独立的显式提醒仅在明确拒绝时撤销。"""
    from .absdate import parse_when
    if mode == "ignore":
        return
    data = bot._ps_load()
    items = list(data.get("pending") or [])
    dates = list(data.get("schedule_dates") or [])
    facts = list(data.get("facts") or [])
    candidates = []
    for p in items + dates:
        if p.get("kind") not in (None, "appt") or int(p.get("asked") or 0) or float(p.get("expire_at") or 0)<=now:
            continue
        if mode=="done" and p.get("kind")=="appt" and requested(p):
            continue
        start = float(p.get("orig_due_at") or p.get("due_at") or p.get("start") or 0)
        words = appointment_subjects(p)
        candidates.append((p,words,start))
    if mode=="mute" and bare_mute(text):
        hit = _previous_notice(bot,candidates,now)
        if hit is None:
            return
    else:
        hit = _control_match(candidates,mode,text,now,default_ts)
    if hit is not None:
        if mode=="mute" and hit.get("event_id"):
            # 取消后不让历史回放换一个入口再次追问。只保存有上限的事件哈希。
            ids = list(data.get("muted_thread_ids") or [])
            ids.append(hit["event_id"])
            if hit.get("at") and hit.get("text"):
                for clause in re.split(r"[，,。；;！!？?\n]+",hit["text"]):
                    if subjects(clause) & subjects(str(hit.get("subject") or hit["text"])):
                        ids.append(event_key(hit["at"],clause))
            data["muted_thread_ids"] = list(dict.fromkeys(ids))[-64:]
        if hit in dates and mode=="mute":
            hit["silent"] = True
        else:
            if hit.get("id"):
                drop_quiet_note(data,hit.get("id"))
            (items if hit in items else dates).remove(hit)
            eid = hit.get("event_id")
            if mode=="done":
                if eid:
                    facts = [f for f in facts if f.get("event_id")!=eid]
            elif eid and hit.get("event_plan"):
                start = hit.get("orig_due_at") or hit["due_at"]
                dates.append(dict(event_id=eid,subject=hit.get("subject") or hit["text"],
                                  start=start,at=now,precision="clock",silent=True,
                                  expire_at=datetime.datetime.fromtimestamp(start).replace(hour=23,minute=59,second=59).timestamp()))
            elif eid:
                facts = [f for f in facts if f.get("event_id")!=eid]
    elif mode=="mute":
        # “三点开会，不用提醒我”保留安排。“三点别提醒我喝水”本身不证明喝水计划。
        before = text[:_NO_NOTICE.search(text).start()].strip(" ，,。的")
        keys = subjects(before)
        when = parse_when(before, now, default_ts=default_ts)
        if not keys or not when or invalid_plan(before) or _REQUESTED.search(before):
            return
        start = when["ts"]
        if any(start == t and keys & words for _,words,t in candidates):
            return
        day = datetime.datetime.fromtimestamp(start)
        end = when.get("end") or day.replace(hour=23,minute=59,second=59).timestamp()
        if end <= now:
            return
        eid = event_key(now,before)
        title = "、".join(sorted(keys))
        dates.append(dict(event_id=eid,subject=title,start=start,at=now,precision=when["precision"],silent=True,expire_at=end))
        if when["precision"]!="range":
            label = day.strftime("%H:%M ") if when["precision"]=="clock" else ""
            facts.append(dict(event_id=eid,text=label+title,day=day.date().isoformat(),ts=now,expire_at=end))
    else:
        return
    data.update(pending=items,schedule_dates=dates[-32:],facts=facts[-getattr(bot,"_FACT_MAX",6):])
    bot._ps_save(data)


def _close_matching(active, clause, words, ts):
    """只有与本事项相符的完成语句才改变它。"""
    returned = _RETURN.search(clause)
    cancel = _CANCEL.search(clause)
    direct = {w for w in words if w in THREAD_WORDS_SHORT}
    if not direct:
        # 明确指向别的对象，不能用“打完游戏”“听完歌”关闭比赛或讲座。
        if re.search(r"打完(?:了)?(?:游戏|电话|球|牌)|听完(?:了)?(?:歌|音乐|故事)|考完(?:了)?驾照", clause):
            return True
        for phrase, group in (("考完", {"考试","复试"}), ("听完", {"讲座"}),
                              ("打完", {"比赛","训练赛"}), ("面完", {"面试"}),
                              ("答完", {"答辩"}), ("比完", {"比赛","训练赛"})):
            if phrase in clause:
                direct = group
                break
    if not (returned or cancel or _DONE.search(clause)):
        return False
    if cancel and not words and not re.fullmatch(
            r"(?:我|已经|老师说|后来|刚|临时|活动|主办方|通知|那边|说){0,5}(?:不去了|不考了|取消了|延期了|推迟了)[啦啊哦呢吧]*", clause):
        return True
    # 未复述具体事项时，最多关闭最近一个匹配的活动。
    for typ in ("short","trip"):
        if typ == "trip" and not (returned or cancel or words & _TRIP):
            continue
        if typ == "trip" and direct and not returned and not (cancel and words & _TRIP):
            continue
        if typ == "short" and not direct and (returned or words & _TRIP):
            continue
        for key,item in reversed(list(active.items())):
            if item["type"] != typ:
                continue
            targets = direct if typ == "short" else words & _TRIP
            if targets and not targets.intersection(item["words"]):
                continue
            if not targets and not returned and ts-item["ts"] > 6*3600:
                continue
            if not cancel and item["start"] > ts:
                continue
            active.pop(key)
            break
    return True



def elapsed_window(t, now, when):
    """时段默认钟点不是结束时间。今天仅在整个时段已过时判为过去。"""
    if re.search(r"昨天|昨晚|昨早|昨天下午|前天|上周|上星期|上个月|上月|去年|前年|上次|那次|以前|曾经", t):
        return True
    if not when:
        if not re.search(r"凌晨|早上|早晨|上午|中午|下午|傍晚",t) or re.search(r"明天|后天|下周|下个月",t):
            return False
        when={"ts":now,"precision":"period"}
    local = datetime.datetime.fromtimestamp(now)
    precision = when["precision"]
    if precision == "range":
        return when.get("end", now + 1) <= now
    if precision == "clock":
        return when["ts"] < now
    date = datetime.date.fromtimestamp(when["ts"])
    if date != local.date():
        return date < local.date()
    for word, end in (("凌晨",6), ("早上",10), ("早晨",10), ("上午",12), ("中午",14), ("下午",18), ("傍晚",20)):
        if word in t:
            return local.hour >= end
    return False


_DEST = r"(?:图书馆|" + "|".join(THREAD_CITY_WORDS) + r")(?!菜|人|话|味|路|馆|大学|电影)"
_ARRIVAL_IF = re.compile(r"(?:(?:等|等到)(?:我)?(?:到了?|抵达)|(?:到了?|抵达)" + _DEST +
                         r"(?:了)?(?:再|就|才|后|以后|之后|的话|时|的时候))")
_ACTIVITY = r"(?:面试|考试|比赛|答辩|复试|开会|上课)"
_SEEN_PLACE = r"(?:" + _DEST + r"|" + _ACTIVITY + r")"
_VISIT = re.compile(r"(?:去了|去过|到了|到过|抵达了|参加了)(?:一?趟|一次|一场|个|一回)?" + _SEEN_PLACE +
                    r"|(?:去|到|在|去参加)" + _SEEN_PLACE + r"(?:出差|学习|上课|自习|看书|开会|玩|旅游)?[了啦](?:[呀哦啊]?$|已经|刚才)"
                    r"|(?:出差|出发|旅行)(?:过|了)$")


def other_person_action(text):
    return bool(re.search(r"^(?:今天|昨天|明天|上午|下午|晚上|刚才|刚刚|刚|我(?:的)?){0,4}"
                          r"(?:朋友|同学|同事|室友|姐姐|妹妹|哥哥|弟弟|妈妈|爸爸|他|她)"
                          r"(?:今天|明天|昨天|刚|也|已经|要|准备|打算|还|说){0,4}(?:去|到|参加|有|面试|考试|提醒我)",text))


def trip_report(t, now, when):
    """旧台账和派生事件共用。只有明确动作证据才认定发生过。"""
    if (_ARRIVAL_IF.search(t) or re.search(r"(?:去|到|参加)(?:了)?" + _SEEN_PLACE + r"了?(?:再|就|才|以后|之后|的话)",t)):
        return "条件"
    if other_person_action(t):
        return "他人"
    if not re.search(_SEEN_PLACE + r"|出差|旅行|出发", t):
        return ""
    past = elapsed_window(t, now, when)
    if re.search(r"没(?:有)?去(?:成)?(?!过)|没能去|没出发|没到(?:达)?(?:图书馆|上海)", t):
        return "取消" if past and not re.search(r"还没|暂时没|尚未", t) else ""
    if re.search(r"还没|没去过|并未|没有|并不|不去|从没|未曾|差点|以为|希望|假如|如果|可能|听说|不是|没想到", t):
        return ""
    intent = re.search(r"准备|打算|计划|本来|原来想|原定|想去|想要|就要|马上|一会|待会|要去|要到|得去|将去|要出差|快到|等会", t)
    if intent:
        return "历史意向" if past or re.search(r"本来|原计划|原定",t) else ""
    if re.search(r"明天|后天|明晚|明早|下周|下星期|下个月", t):
        return ""
    # “今天上午去图书馆了”在上午也可能已发生，不能把时段的默认钟点当成预约。
    started=False
    if when and when["precision"]=="period":
        local=datetime.datetime.fromtimestamp(now)
        started=(datetime.date.fromtimestamp(when["ts"])==local.date() and
                 any(word in t and local.hour>=hour for word,hour in
                     (("早上",5),("上午",8),("中午",11),("下午",12),("傍晚",17),("晚上",18))))
    if when and when["ts"] > now and not past and not started:
        return ""
    if past and re.search(r"到" + _DEST + r"(?:出差|学习|开会|旅行)$",t):
        return "历史"
    # “今天”只给日期，不给时态。动作证据可以确认发生，不能由午夜时间戳推断。
    same_day=bool(when and when["precision"]=="day" and not re.search(r"刚刚?到|刚刚?抵达|现在|正在",t) and
                  datetime.date.fromtimestamp(when["ts"])==datetime.date.fromtimestamp(now))
    if re.search(r"还要|就要|正要|会去|将要|要参加|该去|等下|等我|一会儿|要面试|要考试|预计|可能|快要|打算|要是|才去|就去",t):
        return ""
    if (past or same_day or started) and re.fullmatch(
            r"(?:我|今天|昨天|前天|早上|上午|下午|中午|晚上|刚才|已经|终于|刚刚|也){1,6}面试了[啦啊呀哦]?",t):
        return "历史"
    if same_day and re.search(r"还在|正在|在上课|在开会|在面试",t):
        return ""
    if _VISIT.search(t) and (past or same_day or (started and re.search(r"去.{1,8}了$",t)) or re.search(r"去过|去了|已经去|刚去|去.*出差了|到过",t)):
        return "历史"
    return ""



def interview_result(t, now, parsed):
    """只接受本人断言的面试结论。不能从“还没通过”和条件句推断失败或成功。"""
    if "面试" not in t or re.search(
            r"他|她|你|朋友|同事|同学|室友|我[哥姐弟妹爸妈]|别人|听说|如果|假如|要是|可能|应该|希望|预计|据说|好像|也许|觉得|大概|能否|能不能|以为|没想到|不一定|还没|尚未|暂未|不是|并非|没有说|不确定|不知|没说|差点|假设|等我|[?？]|明[天早晚]|后天|下周|下个月", t):
        return ""
    if parsed and parsed["ts"]>now and not elapsed_window(t,now,parsed):
        return ""
    t=re.sub(r"面试了(?:但|但是|不过|可惜|结果)(?=(?:没|未|通过))","面试",t)
    m=re.search(r"(?:面试(?:结果)?(?:已经|终于|顺利|成功|刚刚|刚|也|竟然|还是|最终|是|总算|又|并|确定){0,4}(?P<neg>没(?:有)?|未)?(?:通过了?|过了|过)"
                r"|(?P<pre>没(?:有)?|未)?通过了?(?:这次|那次|今天的|昨天的)?面试)(?:啦|啊|呀|哦|哎|了|！|~|～)*$",t)
    if not m:
        return ""
    if m["neg"] or m["pre"]:
        return "未通过"
    return "通过" if "了" in m[0] or re.search("结果|成功|顺利|已|终于|通过啦",t) else ""


def _plans(rows, max_age):
    from .absdate import archived_when, cn_num, _ALREADY, parse_when
    active = {}
    for row in rows:
        ts = float(row.get("happened_at") or row["created_at"])
        text = re.sub(_ALREADY, "", str(row["body"])[2:]).strip()
        original = text
        text = statements(schedule_text(text))
        if not text:
            continue
        # 逗号后的持续时间仍属于前面的行程。问句只跳过问句本身，不能连前面的计划一起丢。
        parts = [s.strip() for s in re.split(r"[，,。；;！!？?\n]+(?!要?(?:待|呆|住|停留))", text) if s.strip()]
        ops = schedule_controls(text) or [("normal",part) for part in parts]
        for idx, (mode,part,base) in enumerate(dated_clauses(ops,ts)):
            if mode != "normal":
                k = _control_match(((k,v["words"],v["start"]) for k,v in active.items()
                                    if v["until"] > ts),mode,part,ts,base)
                if k is not None:
                    active.pop(k)
                continue
            if re.search(r"[？?]|是不是|会不会|有没有|吗[呀啊]?$", part):
                continue
            # “看完比赛视频就去上海”里的视频不是行程，也不是比赛完成的证据。
            if _MEDIA.search(part):
                linked = re.match(r"^(.*?)(?:看完|听完).{0,12}?(?:就|再|之后|以后)(.+)$", part)
                if not linked:
                    continue
                part = linked[1] + linked[2]
            if not part or re.search(
                    r"没(?:有)?取消|别取消|不要取消|还没(?:有)?(?:回来|结束|听完|考完|打完)|还没到家", part):
                continue
            if _REQUESTED.search(part):
                part = event_focus(part)
            words = {w for w in THREAD_WORDS if w in part}
            conditional = _CONDITIONAL.search(part)
            if not conditional and not _CANCEL.search(part) and re.search(
                    r"(?:明天|后天|明晚|下周|下星期|周末).*(?:考完|听完|打完|比完|面完|结束|回来)",part):
                continue
            req = change_request(part,ts)
            previous = None
            new_time = None
            if req:
                decision = resolve_change(req,(
                    (k,v["words"],v["start"]) for k,v in active.items()
                    if v["until"] > ts and (req.get("keys") or ts-v["ts"] <= 6*3600)),ts)
                if not decision:
                    continue
                matched,new_time = decision
                if matched is not None:
                    previous = active.pop(matched)
                    words = previous["words"]
                if not new_time:
                    continue
            elif not conditional and _close_matching(active,part,words,ts):
                continue
            stay = _STAY.search(part)
            if stay and "了" in stay.group(0) and not re.search(
                    r"要|打算|计划|准备|会|将|明天|后天|明早|明晚|下周|下个月|月底|还在|正在", part):
                # “我在上海待了三天”是已经发生/正在持续的事实，不是有待跟进的新行程。
                continue
            ongoing = bool(stay or re.search(r"还在|正在|要待|要呆|预计待", part))
            if not words or (_PAST.search(part) and not ongoing):
                continue
            parsed = new_time or (parse_when(part,ts,default_ts=base) if base else
                                  archived_when(row,part,ts,len(parts)==1 and part==original))
            if "面试" in words and interview_result(part,ts,parsed):
                words.discard("面试")
                if not words:
                    continue
            if not ongoing and not new_time and trip_report(part,ts,parsed) in ("历史","历史意向","取消","他人","条件"):
                continue
            if not (parsed or ongoing or conditional or _OPEN.search(part)):
                continue
            if not parsed and re.search(r"下个?月|月底|月末|[上本这]个月|下个?周|周末|今天|明天|后天|明早|明晚|明后天|\d+月\d+[日号]|(?:周|星期|礼拜)[一二三四五六日天]",part):
                continue
            stamped = (parsed or {}).get("ts",0)
            precision = (parsed or {}).get("precision","unknown")
            if precision == "range":
                ready = parsed["end"]
            elif precision == "day" and not re.search("正在|在听|在打|在参加",part):
                ready = stamped + 86400
            else:
                ready = stamped or ts
            keys = words if previous else {w for w in words if _thread_word_ok(part,w)}
            for typ in ("trip","short"):
                subset = keys.intersection(THREAD_WORDS_SHORT if typ=="short" else THREAD_WORDS_LONG)
                if not subset:
                    continue
                if typ=="trip" and re.search(r"那次|去年|以前|上次|吃过|吃了|去过|玩了",part):
                    continue
                # 行程与比赛共用来源，但独立关闭、过期和去重。
                start = stamped or ts
                # 已知日期按事件计算有效期，绝不按回忆的提及日重新开始。
                until = ready + (THREAD_SHORT_MAX_AGE if typ=="short" else max_age)
                if typ=="trip" and stay:
                    length = cn_num(stay[1]) * (1 if stay[2]=="天" else 7)
                    if length > 0:
                        # 范围未提供出发日，不把周一当成实际出发日。
                        until = (ready if precision=="range" else start) + length*86400
                        if precision=="day" and until <= ready:
                            until = ready + 86400
                if until <= ts:
                    continue
                same = [(k, old) for k, old in active.items()
                        if old["type"] == typ and old["words"] & subset]
                if same and precision in ("clock","day"):
                    simple = simple_event(part)
                    matching = [(k,v) for k,v in same if simple and same_date(v["start"],start)
                                and simple_event(v["body"])==simple]
                    if precision=="day" and any(v["precision"]=="clock" for k,v in matching):
                        continue
                    if precision=="clock":
                        for k,v in matching:
                            if v["precision"]=="day":
                                active.pop(k,None)
                if not stamped:
                    # 没有日期的补充（“考试还没开始”）不能覆盖/并列已有的日期计划。
                    if any(old["until"] > ts for k,old in same):
                        continue
                else:
                    for k, old in same:
                        if not old["dated"] or old["start"] == start:
                            active.pop(k,None)
                key = "thread:%s:%s:%d" % (row.get("id") or int(ts), typ, idx)
                eid = previous["event_id"] if previous else event_key(ts,part)
                active[key] = dict(type=typ,words=subset,ts=ts,start=start,ready=ready,event_id=eid,
                                   until=until,dated=bool(stamped),precision=precision,body=part,
                                   legacy="thread:"+str(row.get("id") or int(ts)))
    return active


def build_thread_pool(store, viewer: str, now: float, asked_ttl: float = 3 * 86400, state=None, max_age=7 * 86400, silent_ids=()) -> list:
    """只依据本人历史原话判断可跟进的事项，已发生的回忆不重新开放。"""
    rows = sorted((r for r in (store.all() if store else [])
                   if r.get("owner") == viewer and r.get("kind","对话")=="对话"
                   and r.get("origin","archive")=="archive" and str(r.get("body","")).startswith("我：")
                   and now-75*86400 <= float(r.get("created_at") or 0) <= now),
                  key=lambda r:float(r["created_at"]))
    out = []
    for key,item in reversed(list(_plans(rows,max_age).items())):
        if item["event_id"] in silent_ids:
            continue
        ts = item["ts"]
        if now-ts < 7200 or now < item["ready"] or now >= item["until"]:
            continue
        if state and (state.material_used(key, now, max(max_age,asked_ttl))
                      or state.material_used(item["legacy"],now,asked_ttl)
                      or any(state.material_used("thread:"+w,now,asked_ttl) for w in item["words"])):
            continue
        word = next(w for w in THREAD_CITY_WORDS+THREAD_WORDS if w in item["words"])
        when = time.strftime("%Y-%m-%d %H:%M",time.localtime(ts))
        precision = item["precision"]
        if precision in ("unknown","range"):
            plan = "具体发生时间未确认"
        else:
            fmt = "%m月%d日 %H:%M" if precision=="clock" else "%m月%d日"
            if time.localtime(item["start"]).tm_year != time.localtime(now).tm_year:
                fmt = "%Y年"+fmt
            plan = "提及日期为"+time.strftime(fmt,time.localtime(item["start"]))
        # 行程的提示不再引入过期的比赛或已结束的面试。
        subject = word+"行程" if word in THREAD_CITY_WORDS else word
        out.append(dict(key=key,kind="thread",word=word,ts=ts,
                        event_start=item["start"] if item["dated"] else 0,precision=precision,
                        text=f"他在{when}提过「{subject}」，{plan}。只关心这件事的近况，不假设进度，不要追问别的活动或已回答的事。"))
    return out

def build_material_pool(store, viewer: str, data_dir: str, now: float, rng: random.Random | None = None, state=None) -> list[dict]:
    """收集「她自己知道的事」，供找话题用。每项 {key, text}。"""
    rng = rng or random
    out: list[dict] = []

    # 追问只走主动循环的独立入口，不能混入机器人自己的素材。

    # 1) 昨天/今天的日记（周报不算日记）
    try:
        rows = [
            r for r in (store.all() if store else [])
            if diary_date(r) and r.get("owner") == viewer
        ]
        if rows:
            day_row = max(rows, key=diary_date)
            body = str(day_row.get("body") or "").strip()
            if body:
                out.append({"key": "diary:%s" % day_row.get("id"), "text": diary_date(day_row) + " 的聊天日记，可能提到旧事或计划：" + body[:160]})
    except Exception:
        pass

    # 2) 最近看过的 B 站视频
    try:
        p = os.path.join(data_dir, "..", "plugin_data", "astrbot_plugin_video_bridge", "bili_cache.json")
        p = os.path.normpath(p)
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                cache = json.load(f)
            items = sorted(
                [(k, v) for k, v in cache.items() if isinstance(v, dict) and v.get("title")],
                key=lambda kv: -float(kv[1].get("ts") or 0),
            )[:3]
            for k, v in items:
                out.append({"key": "bili:%s" % k, "text": "你之前看过一个视频《%s》，是 %s 做的" % (
                    str(v.get("title"))[:40], str(v.get("up") or "某个 UP 主")[:20])})
    except Exception:
        pass

    # 3) 她自己的、有蛋糕的旧话（不是他说的话）
    try:
        if store:
            rows = [
                r for r in store.all()
                if r.get("owner") == viewer and str(r.get("body") or "").startswith("她：")
                and abs(int(r.get("cake") or 0)) >= 2
                and str(r.get("origin") or "") != "proactive"
            ]
            rows.sort(key=lambda r: -float(r.get("created_at") or 0))
            for r in rows[:3]:
                body = str(r.get("body") or "")[2:].strip()
                if len(body) >= 12:
                    out.append({"key": "mine:%s" % r.get("id"), "text": "你以前说过一句：" + body[:80]})
    except Exception:
        pass

    # 3.5) 最近 14 天她自己提过的一个话题（不是他说的，也不跟他重复）
    try:
        if store:
            _lo = now - 14 * 86400
            rows = [
                r for r in store.all()
                if r.get("owner") == viewer and str(r.get("body") or "").startswith("她：")
                and str(r.get("origin") or "") != "proactive"
                and float(r.get("created_at") or 0) >= _lo
            ]
            rows.sort(key=lambda r: -float(r.get("created_at") or 0))
            _seen = set()
            for r in rows[:12]:
                body = str(r.get("body") or "")[2:].strip().replace("\n", " ")
                if len(body) < 14 or len(body) > 90:
                    continue
                core = body[:12]
                if core in _seen:
                    continue
                _seen.add(core)
                out.append({"key": "recent:%s" % r.get("id"),
                            "text": "你最近跟他提过一句：" + body[:80]})
                if len(_seen) >= 2:
                    break
    except Exception:
        pass

    # 月份只提供联想，不能说明当地气温或对方是否正要出门。
    month = datetime.datetime.fromtimestamp(now).month
    prompt = {
        1: "想一个新年的小愿望", 2: "假如二月多一天，会把它留给什么",
        3: "选一种颜色代表春天", 4: "想象把春天装进一张明信片",
        5: "给五月挑一首歌", 6: "给上半年想个简短的标题",
        7: "聊一个喜欢的夏日味道", 8: "想象给夏天拍一张收尾照片",
        9: "给秋天选一种声音", 10: "给十月起个有趣的名字",
        11: "想一个年底前值得留住的小瞬间", 12: "如果今年是一本书，给最后一章取个名字",
    }[month]
    out.append({"key": "season:%s" % month, "text": "可以分享一个想法，先说自己的答案。" + prompt})

    # 4) 日期（可能没有）
    key, text = _date_material(now)
    if key and text:
        out.append({"key": key, "text": text})

    rng.shuffle(out)
    return out


def pick_material(state: ConvState, pool: list[dict], now: float) -> dict | None:
    """挑一条 24h 内没用过的素材。"""
    for m in pool:
        if not state.material_used(m["key"], now):
            return m
    return None


# ---------------- 组装状态块 ----------------

def build_state_block(
    state: ConvState,
    now: float,
    his_lines: list[str] | None = None,
    her_lines: list[str] | None = None,
    material: dict | None = None,
    extra: str = "",
) -> str:
    parts = ["【这段对话的现状（每轮都按这个来，不要凭印象）】", "- " + _PRONOUN_RULE]
    fb = state.facts_block(now)
    if fb:
        parts.append("- 他最近已经说清 / 答过的事（别再问同一件，也别当成没说过）：")
        parts.append(fb)
    if her_lines:
        parts.append("- 你刚才对他说过的（原话，别重复、别装作没说过）：")
        for line in her_lines[:3]:
            parts.append("  「%s」" % line[:60])
    if his_lines:
        parts.append("- 他刚才说过的话（他说「刚才那个」「前面说的」就是指这些）：")
        for hm, line in his_lines[:4]:
            parts.append("  %s 「%s」" % (hm, line[:60]))
    if material:
        parts.append("- 仅作背景，按原说话人和日期理解，不要追问已有答案的事：" + material.get("text", ""))
    if extra:
        parts.append(extra)
    return "\n".join(parts)
