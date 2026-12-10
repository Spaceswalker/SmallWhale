# -*- coding: utf-8 -*-
"""PET3:absdate —— 把回忆里的相对时间换成具体日期。

库里存的是原话（「我明天后天都要考试」）。注入时若原样送出，模型会把「明天」
当成今天说出口的那句里的明天 —— 于是三周前的考试变成「明天考试」。

做法：按这条记忆自己的时间戳，把「明天/后天/下周X…」改写成
「明天（11月28日）」这种「原词 + 具体日期」，既保留原话语气，又不会错位。
纯标准库，独立成文件以便离线单测。
"""
import datetime as _dt
import re

# 星期中文 → 0=周一 … 6=周日
_WEEK = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6, "七": 6}

# 已经被标注过（后面紧跟「（8月3日）」）就不再重复标注
_ALREADY = "（[0-9]{1,2}月[0-9]{1,2}日(?:、[0-9]{1,2}日)?）"
_NEXT_WEEK_RE = re.compile(r"(下|下下)?(?:个)?(?:周|星期|礼拜)([一二三四五六日天七])")
_WEEKEND_RE = re.compile(r"这个?周末|本周末|周末")


def _tag(d: _dt.date) -> str:
    return "（%d月%d日）" % (d.month, d.day)


def _sub_fixed(text: str, word: str, delta_days: int, base: _dt.date) -> str:
    """把 word 换成 word（M月D日）；已标注过的不动。"""
    out = []
    i = 0
    while True:
        j = text.find(word, i)
        if j < 0:
            out.append(text[i:])
            break
        out.append(text[i:j])
        out.append(word)
        after = text[j + len(word):]
        if re.match(_ALREADY, after):
            pass                      # 已经有日期，原样跳过
        else:
            out.append(_tag(base + _dt.timedelta(days=delta_days)))
        i = j + len(word)
    return "".join(out)


def _week_target(base: _dt.date, prefix: str, wd: int) -> _dt.date:
    """按「本周/下周/下下周」算目标日期。"""
    monday = base - _dt.timedelta(days=base.weekday())
    if prefix == "下下":
        return monday + _dt.timedelta(days=14 + wd)
    if prefix == "下":
        return monday + _dt.timedelta(days=7 + wd)
    # 本周：若这天已经过了，就顺延到下周（口语「周三」多指未来的周三）
    d = monday + _dt.timedelta(days=wd)
    if d < base:
        d += _dt.timedelta(days=7)
    return d


def absolutize(text: str, ts: float) -> str:
    """把 text 里的相对时间按 ts（这条记忆发生的时刻）换成具体日期。"""
    s = str(text or "")
    if not s:
        return s
    try:
        base_dt = _dt.datetime.fromtimestamp(float(ts))
    except Exception:
        return s
    base = base_dt.date()

    # 先处理带「周/星期/礼拜」的（「下周三」「这周四」），避免被后面的单词规则打断
    def _wk(m):
        prefix = m.group(1) or ""
        wd = _WEEK.get(m.group(2), 0)
        d = _week_target(base, prefix, wd)
        return m.group(0) + _tag(d)

    s = re.sub(_NEXT_WEEK_RE.pattern, lambda m: m.group(0) if re.match(_ALREADY, s[m.end():]) else _wk(m), s)

    def _weekend(m):
        # 最近的周六
        d = base + _dt.timedelta(days=(5 - base.weekday()) % 7)
        return m.group(0) + _tag(d)

    s = re.sub(_WEEKEND_RE.pattern, lambda m: m.group(0) if re.match(_ALREADY, s[m.end():]) else _weekend(m), s)

    # 「明后天」= 明天+后天，要一次标两个日期，否则会变成「明后天（D+2）」
    def _ming_hou_tian(text: str) -> str:
        out, i = [], 0
        word = "明后天"
        while True:
            j = text.find(word, i)
            if j < 0:
                out.append(text[i:])
                break
            out.append(text[i:j])
            out.append(word)
            after = text[j + len(word):]
            if not re.match(_ALREADY, after):
                d1 = base + _dt.timedelta(days=1)
                d2 = base + _dt.timedelta(days=2)
                out.append("（%d月%d日、%d日）" % (d1.month, d1.day, d2.day))
            i = j + len(word)
        return "".join(out)

    # 「明后天」先藏起来（用占位符），避免被下面的「后天」先吃掉一半
    _MH = "\x00MHT\x00"
    s = s.replace("明后天", _MH)

    # 再按长度从长到短替换固定词（避免「大后天」被「后天」先吃掉）
    for word, delta in (("大后天", 3), ("后天", 2), ("明天", 1), ("明早", 1), ("明晚", 1),
                        ("昨天", -1), ("前天", -2)):
        s = _sub_fixed(s, word, delta, base)

    return _ming_hou_tian(s.replace(_MH, "明后天"))
