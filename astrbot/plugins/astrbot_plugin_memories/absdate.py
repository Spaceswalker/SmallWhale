# -*- coding: utf-8 -*-
# 出处：本项目新增文件（XiaoJing contributors 原创，MIT License，见仓库根目录 LICENSE）
# 随 astrbot_plugin_memories 插件发布；原插件为 若剑清 v0.5.1（MIT，许可见同目录 LICENSE）。
# 转发或改编请保留本声明与出处；第三方思路见 THIRD-PARTY.md。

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
_NEXT_WEEK_RE = re.compile(r"(下下|下|上|本|这)?(?:个)?(?:周|星期|礼拜)([一二三四五六日天七])")
_WEEKEND_RE = re.compile(r"(下下|下|上|这|本)?个?周末")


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
    if prefix in ("上", "本", "这"):
        return monday + _dt.timedelta(days=wd - (7 if prefix == "上" else 0))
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
                        ("大前天", -3), ("昨天", -1), ("昨晚", -1), ("前天", -2),
                        ("今天", 0), ("今晚", 0)):
        s = _sub_fixed(s, word, delta, base)

    return _ming_hou_tian(s.replace(_MH, "明后天"))

# PET3:eventat —— 三个时间要分开：created_at（他什么时候说的）/ event_at（这事什么时候发生的）。
# 老问题：他说「吃的不是上海菜，吃的是俄罗斯菜」，系统只记 12-11 00:03 说过，
# 她就把「说的时间」当成「事发生的时间」，说成「昨天的俄罗斯菜」。
_EV_DAY = dict(大前天=-3, 前天=-2, 昨晚=-1, 昨天=-1, 今天=0, 今晚=0,
               刚才=0, 刚刚=0, 明早=1, 明晚=1, 明天=1, 后天=2, 大后天=3)
_EV_DATE = re.compile("|".join(sorted(_EV_DAY, key=len, reverse=True)) +
                      r"|(?:下下|下|上|本|这)?个?(?:周|星期|礼拜)[一二三四五六日天七]|(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]")

_DIGITS = {c: n for n,c in enumerate("零一二三四五六七八九")}
_DIGITS.update({"两": 2, "〇": 0})
_NUMBER = r"(?:[0-9]{1,2}|[〇零一二两三四五六七八九十]{1,3})"
_CLOCK = re.compile(
    r"(?<![0-9零一二两三四五六七八九十])"
    r"(?P<period>凌晨|半夜|清早|早晨|早上|上午|中午|下午|傍晚|晚上|夜里|今晚|昨晚|明晚|明早)?\s*"
    rf"(?P<hour>{_NUMBER})\s*(?:(?:点|时)(?!候|间|区|长|钟后|差|代|光|尚|事|刻表)"
    rf"(?:\s*(?P<minute>半|一刻|三刻|{_NUMBER})(?:分)?)?|[:：](?P<digits>[0-9]{{2}}))"
    r"(?![0-9])")
_EVENING = ("晚上","今晚","明晚","昨晚","夜里")
_PERIODS = {"凌晨":2,"半夜":1,"清早":7,"早晨":8,"早上":8,"明早":8,"上午":10,
            "中午":12,"下午":15,"傍晚":18,"晚上":20,"今晚":20,"明晚":20,"昨晚":20,"夜里":22}
_WEEK_RANGE = re.compile(r"(下下|下|本|这|上)?个?周末|(?:下下|下|本|这|上)个?(?:周|星期|礼拜)(?![一二三四五六日天七末])")


def cn_num(s):
    s = str(s or "").strip()
    if s.isdigit():
        return int(s)
    try:
        if "十" in s:
            hi,lo = s.split("十")
            return (1 if not hi else _DIGITS[hi])*10 + (_DIGITS[lo] if lo else 0)
        return int("".join(str(_DIGITS[ch]) for ch in s))
    except (ValueError, KeyError):
        return -1


def _clock(match, text):
    h = cn_num(match["hour"])
    minute = match["minute"] or match["digits"] or "0"
    m = {"半":30, "一刻":15, "三刻":45}.get(minute, cn_num(minute))
    if not 0 <= h <= 24 or not 0 <= m <= 59 or (h == 24 and m):
        raise ValueError("invalid clock")
    # 「有一点累」「好一点了」「早一点睡」里的「一点」是数量/程度，不是 1 点。
    if match["hour"] == "一" and not match["minute"] and not match["digits"]:
        before = text[:match.start("hour")]
        after = text[match.end():]
        if re.match(r"也|都|儿|点|累|困|冷|热|疼|钱|水|菜|东西|意思|时间|不|没|睡不着|睡不醒", after.lstrip()):
            raise ValueError("degree, not clock")
        if before.rstrip().endswith("提前"):
            raise ValueError("relative amount, not clock")
        if not match["period"] and re.search(r"有|好|快|慢|早|晚|多|少|不|差|这|那|稍微", before[-1:]):
            raise ValueError("quantity, not clock")
    period = match["period"]
    if not period:
        # “明天下午有个五点的面试”一类不紧邻时钟的时段。
        # “今晚上”同时命中“今晚”和“晚上”，两者表示同一个时段。
        candidates = list(dict.fromkeys(
            "晚上" if p in _EVENING else p for p in _PERIODS if p in text[:match.start("hour")]))
        if len(candidates) == 1:
            period = candidates[0]
    if h == 24:
        return 0, m, 1
    if period in _EVENING:
        # 口语里的「今晚十二点」「今晚一点」指今晚之后的凌晨，日期要进一天。
        # 晚上六点到十一点仍是当天 18:00–23:00。
        if h == 0 or h == 12:
            return 0, m, 1
        if 1 <= h <= 4:
            return h, m, 1
        if 5 <= h < 12:
            h += 12
        return h, m, 0
    if period in ("凌晨","半夜","清早","早晨","早上","上午","明早"):
        if h > 12:
            raise ValueError("conflicting morning hour")
        if h == 12 and period in ("凌晨","半夜"):
            h = 0
        # 「今晚半夜十二点」「今晚凌晨一点」里的今晚/明晚/昨晚指夜晚，过了零点要进一天。
        if period in ("凌晨","半夜") and re.search(
                r"(?:今晚|明晚|昨晚)[^，。；！？\n]{0,3}$", text[:match.start()]):
            if h <= 4:
                return h, m, 1
    elif period in _EVENING + ("下午","傍晚","中午"):
        if 1 <= h < 12:
            h += 12
    elif not period and not match["digits"]:
        if h == 12 and re.search("睡觉|睡了|上床|就寝", text) and "午睡" not in text:
            return 0,m,1
        if 1 <= h <= 6 and not match["hour"].startswith("0"):
            h += 12  # 保留原约定解析的口语习惯
    return h,m,0


def _calendar_day(word, base, future):
    if word in _EV_DAY:
        return base + _dt.timedelta(days=_EV_DAY[word])
    if "月" in word:
        nums = [int(v) for v in re.findall(r"\d+", word)]
        if len(nums) == 3:
            return _dt.date(*nums)
        options = []
        for y in range(base.year-1,base.year+2):
            try:
                options.append(_dt.date(y,*nums))
            except ValueError:
                continue
        if future:
            return min(day for day in options if day >= base)
        return min(options,key=lambda day:abs((day-base).days))
    prefix = re.match(r"下下|上|下|本|这", word)
    return _week_target(base,prefix[0] if prefix else "",_WEEK[word[-1]])


_REL_MONTH = re.compile(
    r"(?P<rel>下下|下|上|本|这)个?月(?:的)?(?:(?P<num>[0-9]{1,2}|[一二两三四五六七八九十]{1,3})[日号]|(?P<edge>底|末|初))?"
    r"|(?P<bare>月底|月末|月初)")
_YEAR_WORD = re.compile(r"前年|去年|今年|明年|后年")


def _month_start(base, offset):
    year, month = divmod(base.year * 12 + base.month - 1 + offset, 12)
    return _dt.date(year, month + 1, 1)


def date_word(text):
    s = re.sub(_ALREADY, "", text)
    m = _REL_MONTH.search(s) or _EV_DATE.search(s) or _WEEK_RANGE.search(s)
    return m[0] if m else ""


def parse_when(text, ts, *, appointment=False, default_ts=0):
    """共用日期与时钟。范围不指定时刻，多个时间不合并成一个。"""
    raw = str(text or "")
    s = re.sub(_ALREADY, "", raw)
    try:
        base = _dt.datetime.fromtimestamp(float(ts)).date()
        words = [x[0] for x in _EV_DATE.finditer(s)]
        spans = list(_WEEK_RANGE.finditer(s))
        months = list(_REL_MONTH.finditer(s))
        year = _YEAR_WORD.search(s)
        if appointment and re.search(r"去年|前年|上个月|上月|上次|那次|当时|以前|曾经|已经.{0,6}完了", s):
            return None
        if year and (len(words) != 1 or "月" not in words[0] or "年" in words[0]):
            return None
        if months and (len(months) != 1 or words or spans):
            return None
        if "明后天" in s or len(spans)>1 or (spans and words):
            return None
        if spans:
            if appointment:
                return None
            token = spans[0][0]
            weekend = token.endswith("末")
            weeks = 2 if token.startswith("下下") else 1 if token.startswith("下") else -1 if token.startswith("上") else 0
            monday = base + _dt.timedelta(days=7*weeks-base.weekday())
            start = monday + _dt.timedelta(days=5 if weekend else 0)
            end = monday + _dt.timedelta(days=7)
            return dict(ts=_dt.datetime.combine(start,_dt.time()).timestamp(),
                        end=_dt.datetime.combine(end,_dt.time()).timestamp(),
                        precision="range", explicit_date=True, match_end=0)
        if months:
            token = months[0]
            shift = {"下下":2, "下":1, "上":-1}.get(token["rel"],0)
            first = _month_start(base, shift)
            if not token["num"]:
                if appointment:
                    return None
                end = _month_start(first, 1)
                # 月底和月初只表示范围，不虚构具体日程。
                edge = token["edge"] or token["bare"] or ""
                if edge.endswith(("底","末")):
                    first = end - _dt.timedelta(days=7)
                elif edge.endswith("初"):
                    end = first + _dt.timedelta(days=7)
                return dict(ts=_dt.datetime.combine(first,_dt.time()).timestamp(),
                            end=_dt.datetime.combine(end,_dt.time()).timestamp(),
                            precision="range", explicit_date=True, match_end=0)
            dates = {first.replace(day=cn_num(token["num"]))}
        elif year:
            y = base.year + {"前年":-2,"去年":-1,"今年":0,"明年":1,"后年":2}[year[0]]
            dates = {_calendar_day(str(y)+"年"+words[0],base,False)}
        else:
            # 缺少完整日期的“15号”“三月份”不允许降级成今天的时刻。
            if not words and re.search(r"(?:[0-9一二三四五六七八九十]+(?:月|号|日|年)|下旬|中旬|上旬)",s):
                return None
            # 只有无年份的明确安排才取未来日期，历史叙述和未定语境沿用原规则。
            scheduled = re.search(
                r"提醒我|叫我|喊我|面试|考试|开会|会议|比赛|答辩|见面|复诊|预约|计划|准备|改到|推迟到|"
                r"去|来|回|到|参加|举行|举办|聚餐|吃饭|看电影|电影|演出|旅游|旅行|玩|买|订|约|安排|"
                r"开学|放假|上课|上班|生日|活动",s)
            context = re.sub(r"(取消|改期|延期|推迟)了",r"\1",s)
            past = re.search(
                r"上次|那次|当时|曾经|以前|过去|回忆|过了|去过|来过|回过|吃过|看过|玩过|买过|考过|面过|"
                r"(?:考试|面试|开会|比赛|提醒)(?:完|过|了)|"
                r"已经.{0,6}(?:考|面|开|比|吃|去|到|看)(?:完|过|了)|"
                r"[完了过的]\s*[。！？!，,]?$|结束|考完|面完",context)
            # 改期或取消时即使省略钟点，也按同一个日历年匹配原安排。
            future = bool(words and (scheduled or default_ts) and not past)
            dates = {_calendar_day(w,base,future) for w in words}
        def real_clocks(value):
            for found in _CLOCK.finditer(value):
                if found[0].strip()=="一点" and value[:found.start()].rstrip().endswith("提前"):
                    continue
                yield found
        matches = list(real_clocks(s))
        if not matches and re.search(r"\d[:：]\d", s):
            return None
        if len(dates)>1 or len(matches)>1 or (not dates and not matches):
            return None
        day = next(iter(dates)) if dates else (_dt.datetime.fromtimestamp(default_ts).date() if default_ts else base)
        if matches:
            h,m,carry = _clock(matches[0],s)
            day += _dt.timedelta(days=carry)
            precision = "clock"
        else:
            if appointment:
                return None
            periods = {h for p,h in _PERIODS.items() if p in s}
            if len(periods)>1:
                return None
            h,m = next(iter(periods),0),0
            precision = "period" if periods else "day"
        value = _dt.datetime.combine(day,_dt.time(h,m))
        # 提取提醒正文使用原句中的下标，不能套用去掉括号日期后的下标。
        clock = next(real_clocks(raw),None) if matches else None
        return dict(ts=value.timestamp(), precision=precision, explicit_date=bool(dates),
                    match_end=clock.end() if clock else 0)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def time_tag(body, precision):
    """日期版本与原文绑定。编辑过的旧行重新解析，无需批量迁移。"""
    import hashlib
    checksum = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    return f"when3:{precision}:{checksum}"


def archived_when(row, clause, ts, single):
    if single:
        value = row.get("event_at")
        if isinstance(value, (float,int)) and 0 < value < 32503680000:
            for tag in row.get("tags") or ():
                if not isinstance(tag,str) or not tag.startswith("when3:"):
                    continue
                precision = tag.split(":")[1]
                if precision in ("clock","day","period") and tag == time_tag(row["body"],precision):
                    return dict(ts=value, precision=precision)
    return parse_when(clause, ts)


def event_ts(text, ts):
    parsed = parse_when(text, ts)
    # 不把只知道哪一周的计划写成确定的日历时间。
    return parsed["ts"] if parsed and parsed["precision"] != "range" else None

def event_label(ts):
    """epoch -> 「12月10日晚上」这种可直接说出口的写法。"""
    try:
        d = _dt.datetime.fromtimestamp(float(ts))
    except Exception:
        return ""
    if d.hour == 0:
        return "%d月%d日" % (d.month, d.day)
    h = d.hour
    if h < 5:
        part = '凌晨'
    elif h < 9:
        part = '早上'
    elif h < 12:
        part = '上午'
    elif h < 14:
        part = '中午'
    elif h < 18:
        part = '下午'
    elif h < 21:
        part = '晚上'
    else:
        part = '夜里'
    return '%d月%d日%s' % (d.month, d.day, part)
