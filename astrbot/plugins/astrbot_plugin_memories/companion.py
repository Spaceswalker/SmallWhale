# 出处：本项目新增文件（XiaoJing contributors 原创，MIT License，见仓库根目录 LICENSE）
# 随 astrbot_plugin_memories 插件发布；原插件为 若剑清 v0.5.1（MIT，许可见同目录 LICENSE）。
# 转发或改编请保留本声明与出处；第三方思路见 THIRD-PARTY.md。

"""仅处理账号主的私聊。主动静默计时由宿主保存，陪聊轮数仅在内存中。"""
import datetime as dt
import re


def _plain(text):
    t = re.sub(r"<(system_reminder|Quoted Message)>.*?</\1>", "", str(text or ""), flags=re.S | re.I)
    t = re.sub(r'「[^」]*」|“[^”]*”|"[^"]*"', "", t).strip()
    if t.startswith(("/", "[CronJob]", "[系统]", "系统提示", "Output your last task result")):
        return ""
    return t[:800]


_CHAT = re.compile(
    r"陪我(?:聊|说说话|待一会|玩一会)|陪陪我|跟我聊聊天|想(?:跟|和)你(?:多)?聊|想多和你待"
    r"|(?:你|帮我|给我)?(?:来|先)?(?:找|挑|开|起|换)(?:一)?个话题|不知道(?:该)?(?:聊|说)什么"
    r"|(?:我|有点|好|真|太|很)无聊|^无聊[啊呀呢。！]*$|不想(?:自己|一个人)(?:待|呆)|聊一会我就睡")
_STOP = re.compile(
    r"(?:不用|不要|别|不想|不需要)(?:你)?(?:再)?(?:陪|聊|说话|找话题)|不聊了|先这样|回头聊"
    r"|(?:我要|我先|我去|先去|准备|该)(?:去)?(?:上课|开会|忙|睡觉|睡了)|^(?:我先走了|我睡了|去睡了|先睡了|睡了|睡觉了|晚安|再见|拜拜)[啊呀啦！。~～]*$")
_QUIET = re.compile(
    r"^(?:我)?(?:今天|今晚|现在|这会儿)?(?:我)?(?:只想|想)?(?:自己|一个人)?(?:安静|静静|静一静|待一会儿|待会儿)"
    r"(?:一会儿?|一下)?(?:吧|啦|了)?$|^(?:请|你|今天|今晚|先|暂时|现在)*(?:别|不要|不用)(?:再|主动)?(?:打扰我|找我|给我发消息|发消息给我)(?:了|吧)?$")
_QUIET_MORE = re.compile(
    r"^(?:"
    r"(?:我)?(?:现在|今天|今晚|暂时|先)?(?:不太想|不想|不太要|不想要|不再)(?:再)?(?:聊(?:天)?|说话)(?:了|啦|吧)?"
    r"|(?:不用|不要|别|不想|不需要)(?:再)?陪我(?:聊(?:了|啦|吧)?)?(?:了|啦|吧)?"
    r"|(?:我)?(?:先|要|该|准备|去)?(?:去)?睡(?:觉)?(?:了|啦|吧|去了)(?:哦|呀)?"
    r"|(?:我)?(?:先)?(?:说)?晚安(?:啦|了|呀|哦)?"
    r")$")
_BUSY = re.compile(
    r"^(?:我)?(?:现在|这会儿|马上|先|快|快要|要|该|准备|开始|正|还|正在)?"
    r"(?:在)?(?:去)?(?:上课|开会|考试|自习|做实验|写作业|忙着|忙)"
    r"(?:去了|去|了|中|着)?(?:呢|呐|啊|呀|啦|喽)?$")
_SAD = re.compile(
    r"^(?:我|最近|今天|现在|感觉|心里|觉得|真的|有点|好|很|特别|太|突然|好像|还是|真|比赛|考试|大学|打完|考完|输了|失利|挺|这次|其实|总觉得|反而|更|有些|有一点|有点点|[. …]){0,12}"
    r"(?:很难过|难过|难受|孤独|委屈|失落|沮丧|失望|孤单|伤心|焦虑|空虚|心情不好|不开心|压力很大|想哭|好累|累了|累|撑不住|烦躁|好烦|崩溃|打得很差|考得很差)")

def _clauses(t):
    return [s.strip() for s in re.split(r"[，,。！!；;\n]+", t) if s.strip()]


_DIRECT_STOP = re.compile(
    r"^(?:我|今天|今晚|现在|暂时|这会儿|先|请|你){0,5}"
    r"(?:(?:不太想|不想|不要|不愿意|不想再|不想继续|别|别再|不要再|不用|不想要)"
    r"(?:再|继续)?(?:和|跟|同)(?:我|你)|(?:别|不要|不用)(?:再)?找我)"
    r"(?:再|继续)?(?:聊天|聊|说话|讲话)(?:了|啦|吧|呀|啊|哦)?$"
)
_SLEEP_AFTER_REASON = re.compile(
    r"^(?:因为)?(?:我)?(?:明天|明早|明儿)(?:我)?(?:还|得|要|得要|还得|还要|需要)?"
    r"(?:早起|起早|上课|考试|上班|赶车|出门)(?:所以|那|就)?"
    r"((?:我)?(?:要|先|得|准备)?(?:去)?睡(?:觉)?(?:去了|了|啦)(?:哦|呀|啊|哈)?)$"
)


def _quiet(part):
    # 兼容“今天我…”与“我今天…”，并区分别去打扰和主动要求换话题。
    part = re.sub(r"^(今天|今晚|现在|暂时)我",r"我\1",part).rstrip("~～")
    part = re.sub(r"^(我?(?:今天|今晚|现在|暂时))先",r"\1",part)
    return bool(_QUIET.fullmatch(part) or _QUIET_MORE.fullmatch(part) or _DIRECT_STOP.fullmatch(part)
                or re.fullmatch(r"(?:我|今天|今晚|现在|先|暂时){0,4}(?:不想聊了|不聊了|别再说了|不要再聊了|不想说话了)",part)
                or re.fullmatch(r"(?:我|今天|今晚|先|你){0,4}(?:不用|不要|不想|不需要|别)(?:你)?(?:再)?陪我(?:聊(?:天)?)?(?:了|啦|吧)?",part))


def _intent(text):
    """同一个分句判定同时给私聊引导和免打扰使用。仅明确邀请可以提前恢复主动消息。"""
    invite = change = stop = resume = busy = False
    quiet = set()
    for p in _clauses(text):
        if re.search(r"(?:他|她|别人|同学)(?:说|在|想|让|叫)|(?:没|没有|不是)(?:说|让|叫|要|想)|你为什么|你怎么不|假如|如果", p):
            continue
        # “明天要早起我先睡了”中的明天修饰早起，睡觉是当下意图。
        sleep = _SLEEP_AFTER_REASON.fullmatch(p.rstrip("~～"))
        if sleep:
            p = sleep[1]
        if re.search(r"明[天早晚]|后天|下周|昨天|刚才|上次|以前",p):
            continue
        quiet_part = re.sub(r"(?<=了)[啊呀哦啦]$","",p)
        if _quiet(quiet_part) or re.fullmatch(
                r"(?:我|今天|今晚|现在|暂时|先|请){0,5}(?:不聊|不聊天|让我静静|让我静一静|让我安静(?:一下|一会儿?)|想一个人待一会儿?)(?:了|吧|啦)?",quiet_part):
            quiet.add("sleep" if re.search("睡|晚安",p) else "today" if re.search("今天|今晚",p) else "short")
            stop,invite,change,resume = True,False,False,False
            continue
        if _BUSY.fullmatch(p):
            busy = True
            continue
        if re.fullmatch(r"(?:现在|你|已经|那|我){0,3}(?:可以(?:再)?(?:来)?找我|可以打扰我|可以发消息|可以(?:继续)?聊(?:天)?|继续聊|来聊天|不用安静|来聊|想聊)(?:了|吧|啦|呀|啊|哦)?",p):
            resume,stop,quiet = True,False,set()
            continue
        switch = bool(re.search(r"换一?个话题|聊点别的|说点别的",p)) and not re.search(r"别换|不要换|不用换|不想换",p)
        if re.fullmatch(r"(?:今天|现在|我|暂时|先){0,4}(?:不想|别|不要)(?:再)?(?:(?:和|跟)你)?(?:再)?聊(?:这个|这件事|这事)(?:话题)?(?:了|啦|吧)?",p):
            change,invite,stop=True,True,False
            continue
        if _STOP.search(p) and not switch:
            stop,invite,change = True,False,False
            continue
        if re.search(r"(?:你|他|她)(?:是不是|也|很|好|真)?无聊|(?:不用|不要|别|不想|不必|不需要)(?:你)?(?:再)?(?:找|换|挑|开|陪)|不陪我聊|不想和你聊|不想跟你聊",p):
            continue
        if switch or _CHAT.search(p):
            change,invite,stop = switch,True,False
            if switch or re.search(r"陪我聊|陪陪我|找个话题|想和你聊|想跟你聊|跟我聊",p):
                resume,quiet = True,set()
    return invite, change, stop or (busy and not invite), resume, quiet


def observe(bot, text, now):
    """只落已有运行状态文件的时间与忙碌分类，不落原话。"""
    from . import conv_state as CS
    t = _plain(text)
    if not t:
        return
    _, _, stop, resume, quiet = _intent(t)
    if quiet:
        local = dt.datetime.fromtimestamp(now)
        midnight = dt.datetime.combine(local.date() + dt.timedelta(days=1), dt.time())
        until = midnight.timestamp() if "today" in quiet else now + 7200
        if "sleep" in quiet and (local.hour >= 18 or local.hour < 8):
            wake = local.replace(hour=8,minute=0,second=0,microsecond=0)
            until = max(until, (wake if wake>local else wake+dt.timedelta(days=1)).timestamp())
        bot.state["quiet_until"] = max(float(bot.state.get("quiet_until") or 0),until)
    elif resume:
        bot.state.pop("quiet_until",None)
    if stop:
        bot._chat_session = None
    CS.update_busy(bot.state, t, now)
    note_topics(bot, t, now, owner=True)


_IDEAS = (
    "假如今天能给生活加一个快捷键，先讲你的选择和理由",
    "用一句话开一个有悬念的小故事，留一点空间让他接",
    "想一个有趣的二选一，先说自己站哪边",
    "把生活中的一件小事设计成游戏技能，举一个例子",
    "挑个轻松的小谜题，给第一条线索",
    "想象能给未来寄一件普通物品，说说你会选什么",
)


def idea(now, offset):
    return _IDEAS[(int(now // 3600) + offset) % len(_IDEAS)]


def reply_hint(bot, text, session, now, offset):
    """返回本轮临时提示。不保存原文，不主动续发消息。"""
    t = _plain(text)
    if not t:
        return ""
    parts = _clauses(t)
    invite, change, stop, _, _ = _intent(t)
    if stop:
        bot._chat_session = None
        return "尊重他要暂停或离开的意思，简短回应，不挽留、不要求报到。" if not re.search("别说话|别回复", t) else ""
    if re.search(r"帮我(?:写|改|查|算|翻译)|分析一下|提醒我|帮我设置|解释一下", t):
        bot._chat_session = None
        return ""
    if invite:
        bot._chat_session = (session, now + 15 * 60, 5)
    active = getattr(bot, "_chat_session", None)
    if active and (active[0] != session or now >= active[1] or active[2] <= 0):
        active = bot._chat_session = None
    sad = any(_SAD.match(p) and not re.search(r"不(?:再)?难过|不觉得|没那么|不怎么|不算|不累|吗[?？]?$", p) for p in parts)
    if sad:
        hint = "先回应他亲口表达的感受，联系具体经历，不猜动机、不抢着给建议或揣测动机。若他明确求助就给实际帮助。"
        if invite:
            hint += "他也想有人陪聊，顺着他的意愿说一点轻松的内容，不逼他解释。"
        return hint
    if not active:
        return ""
    if not invite:
        bot._chat_session = (session, active[1], active[2] - 1)
        return "先答当前问题，沿着刚才的话题补一个细节或自己的想法。他换话题就跟着换，别催他休息或每句都反问。"
    index = getattr(bot, "_idea_index", 0)
    bot._idea_index = (index + 1) % len(_IDEAS)
    lead = "尊重他换话题的要求，直接说点新的，例如" if change else "他想聊一会儿。已有话题就接着说，否则你先给出具体内容，例如"
    return (lead + idea(now, offset + index)
            + "。不用他先选题，不催睡，不承诺稍后自动发消息。")


def pause_reason(bot, recent, last_chat, now):
    """普通主动消息按本地自然日计数。到点提醒由调用方单独放行。"""
    if now < float(bot.state.get("quiet_until") or 0):
        return "quiet"
    if now < float(bot.state.get("busy_until") or 0):
        return "busy"
    if now < getattr(bot, "_retry_conversation_at", 0):
        return "cooldown"
    start = dt.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    sent = [float(i.get("ts") or 0) for i in recent
            if "appt" not in (i.get("kind"), i.get("tag"), i.get("reason"))
            and start <= float(i.get("ts") or 0) <= now and float(i.get("ts") or 0) > last_chat]
    if len(sent) >= 6:
        return "unanswered"
    if len(sent) == 2 and now - max(sent) < 3 * 3600:
        return "slow"
    return ""


def question(text):
    t = str(text or "")
    if re.search(r"[？?]", t):
        return True
    if re.search(
        r"(?:吗|嘛|了没|没呀|没啊|没呢|没啦|有没有|怎么样|在干嘛|忙不忙|吃啥|在哪儿|"
        r"你呢|谁呢|什么呢|怎么了|哪里呢|几点呢|好不好|睡没睡|吃没吃|下课没|吃饭没|上完课没|课上完没)"
        r"(?:呀|啊|啦|哦|呢)?(?=$|[，,。！!~～\s])", t):
        return True
    return bool(re.search(
        r"(?:有|吃饭|吃早饭|吃午饭|吃晚饭|吃|喝|课上完|上完课|睡|醒|回来|回家|到家|下课|放学|上课|忙完|做完|写完|考完|开完|结束|去|来|看|听|洗|买|准备|到)(?:了|过)?没有"
        r"(?:呀|啊|啦|哦|呢)?(?=$|[，,。！!~～\s])", t))



# 只用于主动消息。分类和时刻留在实例内，不把问句补写进记忆或运行状态。
_CARE = {
    "warm": r"多穿|加(?:一)?件(?:衣|外套|厚|薄|毛衣|吧|呀|哦|[。！]|$)|穿(?:得|的)?(?:够|厚|暖|多|太少|那么少|这么少)|衣服穿(?:够|厚|暖|多)|裹紧|穿上.{0,3}(?:外套|棉衣|羽绒服)|穿没穿|衣服.{0,4}(?:够|厚|暖|多)|添衣|加衣|保暖|别(?:着凉|冻|穿太少|穿那么少)|小心着凉|冻着|冷不冷|冷吗|带.{0,4}(?:外套|衣服|围巾|伞)|披.{0,3}外套",
    "water": r"喝(?:点|口|杯|了|过|够|些|热|温|白开|一杯|一口|多点){0,3}水|补(?:点|充)?水",
    "rest": r"歇(?:会|一|歇|下)|休息(?:会|一|下|了|吧|呀|哦|啦)|(?:记得|早点|注意|该|快去)休息|别(?:太累|累着|硬撑)",
    "road": r"路上.{0,5}(?:小心|安全|慢点|注意|当心)|注意安全|走慢点|慢点走|开车小心",
    "arrival": r"(?:^|[你，,。！？\s]|现在|已经|还没|快)到[^，。！？?]{0,8}(?:了没|了吗|了嘛|了吧|没有|了[？?])|到了(?:记得|跟我|给我)?(?:说一声|吱一声|报(?:个)?平安|告诉我|发个消息)|到没到|到哪[了儿]|还在路上|还在(?:图书馆|学校|外面|外边)|回来了[吗没]|回去了吗",
}
_WEATHER = re.compile(r"(?:天(?:气)?|外[面头边]|夜里|早上|今晚|今天|你那[里边])(?:还|好|很|真|这么|太|挺|有点|变|转|越来越|又|可|在|开始|要|会|特别|比较|已经|现在|儿){0,3}(?:冷(?!笑话|知识|门|静)|热(?!门|闹|搜|爱)|凉|下雨|下雪|刮风)|降温了|风(?:好|很|真|太)大")
_OUT = re.compile(r"出门|出发前|出去了[吗没]|要出去|出去(?:的?时候|记得|别忘|注意)|在外面|在外头")
_MEAL = re.compile(r"吃(?:了|过|完|饱|饭|东西)(?:了|过)?(?:没|吗|嘛|吧|呀|呢|么|[?？]|$)|吃没吃|吃点(?:饭|东西)|该吃饭|[早午晚][餐饭]|别饿|记得吃|饿了没|饿不饿")
_WINDOWS = {"warm":8, "road":3, "arrival":3, "home":4, "water":3, "rest":4,
            "sleep":6, "class-end":3, "class-start":3, "meal-早":5, "meal-午":5, "meal-晚":5}


def _meal(t, hour):
    meal = re.search(r"([早午晚])[餐饭]", t)
    return "meal-" + (meal[1] if meal else "早" if hour < 11 else "午" if hour < 16 else "晚")


def _owner_signals(text, ts):
    keys = set()
    hour = dt.datetime.fromtimestamp(ts).hour
    deferred = False
    for part in re.findall(r"[^，,。！!；;\n]+|[。！!；;\n]", _plain(text)):
        if part in "。！!；;\n":
            deferred = False
            continue
        t = re.sub(r"\s+", "", part)
        t = re.sub(r"（\d{1,2}月\d{1,2}日）", "", t)
        t = re.sub(r"^(现在|这会儿?|今晚|等下|一会儿?|马上)我", r"我\1", t)
        if re.search(r"^(?:我)?(?:现在|这会儿?|刚刚|已经|刚到|刚回)", t):
            deferred = False
        if re.search(r"昨天|上次|以前|明天|明早|明晚|后天|下周|周末|过几天|下个月|下星期|下礼拜|那天|[0-9一二三四五六七八九十两]+点(?:钟|半|出门|再|去|要|才|[，,]|$)|\d[:：]\d|如果|假如|要是|比如|他说|她说|你说", t):
            deferred = True
        if not t or deferred or re.search(r"[?？]|吗$|么$|要不要|提醒|他要|几点|的话|出门没|出去没", t):
            continue
        if re.search(r"^(?:我|已经|刚|刚刚|今天|刚才|嗯|都|早就|早|才|也|早饭|午饭|晚饭|早餐|午餐|晚餐){0,5}(?:吃完|吃过|吃饱|吃了)(?:[早午晚]?[饭餐])?(?:啦|了|啊|呀|哦|呢|哈|！|~|。|$)", t):
            keys.add(_meal(t, hour))
        if re.search(r"^(?:我)?(?:刚|已经|早就)?(?:喝过水|喝了水|水喝了|喝水了)", t):
            keys.add("water")
        if re.search(r"^(?:我)?(?:已经|刚|早就)?(?:下课了|放学了|课上完了|上完课了)", t):
            keys.add("class-end")
        if re.search(r"^(?:我)?(?:今晚|现在|还是|已经|刚刚|刚才|刚|先|早就|决定|又|后来){0,4}(?:到家|到宿舍|回到家|回来|在家了|到寝室|到了|到图书馆|到学校|到公司|到教室|到目的地|回家了|刚回家|不(?:想|打算|准备)?(?:出门|出去|去了|走了|出发)|取消出行|改天再去|算了)", t):
            move = "stop"
            if re.search(r"到家|宿舍|回来|在家|寝室|回家", t):
                keys.add("home")
        elif re.search(r"^(?:我)?(?:正在|已经|现在|还|就|刚刚|刚|正|在){0,4}(?:(?:回家|回去|去.{1,8})?的?路上|刚出门|出门了|出发了|要走了|走了|在外面|往回走|赶路)", t):
            move = "moving"
        elif re.search(r"^(?:我)?(?:现在|马上|一会儿?|这就|等下|等会儿?|待会儿?|就|正|还|得|要|准备|打算|今晚|这会儿?){0,6}(?:出门|出去|出发|去趟|去一趟|去图书馆|去买|去拿快递|去接人)(?!了没|吗|么|过|的话|玩游戏|时|前|是|不|得|会|应该|要不要|了吗)", t):
            move = "leaving"
        else:
            continue
        keys.difference_update(("stop","moving","leaving"))
        keys.add(move)
    return keys


def note_topics(bot, text, ts, *, owner):
    keys = _owner_signals(text, ts) if owner else topics(text, ts) & _WINDOWS.keys()
    if keys:
        marks = getattr(bot, "_care_marks", None)
        if marks is None:
            marks = bot._care_marks = {}
        marks.update(dict.fromkeys(keys, ts))


def care_context(bot, rows, recent, now):
    """rows 仅传账号主私聊。用说话时间，不用句子里的计划日期。"""
    marks = dict(getattr(bot, "_care_marks", {}))

    def merge(stamp, text, owner):
        try:
            ts = float(stamp or 0)
        except (ValueError, TypeError):
            return
        if not 0 <= now - ts < 8 * 3600:
            return
        keys = _owner_signals(text, ts) if owner else topics(text, ts)
        for k in keys:
            marks[k] = max(marks.get(k, 0), ts)

    for r in rows:
        if r.get("origin") != "archive" or r.get("kind") != "对话":
            continue
        body = str(r.get("body") or "")
        if body.startswith(("我：", "她：")):
            merge(r.get("happened_at") or r.get("created_at"), body[2:], body.startswith("我："))
    for x in recent:
        merge(x.get("ts"), x.get("text"), False)
    return {k:v for k,v in marks.items() if 0 <= now-v < 8*3600}


def _trip(marks, now):
    start = marks.get("leaving", 0)
    road = marks.get("moving", 0)
    if marks.get("stop", 0) >= max(start, road):
        return ""
    if road >= start:
        return "moving" if now-road < 60*60 else ""
    return "leaving" if now-start < 90*60 else ""


def _period(now):
    h = dt.datetime.fromtimestamp(now).hour
    if h < 8:
        return "", "静默"
    if h < 11:
        return "meal-早", "早上，可以聊今天的期待，不猜他刚醒"
    if h < 14:
        return "meal-午", "中午，聊点轻松的午间话题"
    if h < 17:
        return "", "下午，可以聊兴趣或学习中的小发现，不催睡"
    if h < 20:
        return "meal-晚", "傍晚，可以分享一天里的小想法"
    if h < 22:
        return "", "晚上，轻松聊聊兴趣，不追问行程"
    return "", "夜深了，只留一句温柔的分享或晚安，不催回复、不追问行程"


def care_block(text, marks, now):
    t = re.sub(r"\s+", "", str(text or ""))
    hour = dt.datetime.fromtimestamp(now).hour
    if hour < 8:
        return "quiet-hours"
    if t.upper().strip("。!！.") in ("NO", "N"):
        return "declined"
    if _WEATHER.search(t):
        return "unverified-weather"
    keys = topics(t, now)
    trip = _trip(marks, now)
    if ("warm" in keys or _OUT.search(t)) and trip != "leaving":
        return "no-departure"
    if ("road" in keys or re.search(r"回家路上|回去的路上", t)) and not trip:
        return "no-trip"
    if "arrival" in keys or ("home" in keys and (question(t) or re.search(r"了吧|报平安|说一声|告诉我",t))):
        return "check-in"
    if hour >= 20 and not trip and re.search(r"还在(?:公司|教室|宿舍|学校|外头|车站|食堂|车上|办公室|自习室|咖啡店|路上)|(?:图书馆|学校|教室|公司)那边", t):
        return "assumed-location"
    if hour < 20 and "sleep" in keys:
        return "early-sleep"
    if hour >= 22 and ("busy" in keys or re.search(r"怎么还没睡|还不睡|该睡了|赶紧睡|还没睡[吗呀啊？?]", t)):
        return "late-nag"
    for k in keys:
        if k.startswith("meal-") and k != _period(now)[0]:
            return "meal-time"
        if k in _WINDOWS and k in marks and now-marks[k] < _WINDOWS[k]*3600:
            return "recent-" + k
    return ""


def care_hint(marks, now):
    meal, hint = _period(now)
    trip = _trip(marks, now)
    hint += "。不能凭月份断言天气。"
    if trip == "leaving":
        hint += "他近期提到要外出，不推断他已出发。"
    elif trip == "moving":
        hint += "他提过在路上，别再叮嘱出门穿衣。"
    else:
        hint += "没有新鲜出行依据，不谈出门穿衣、路上安全，不猜位置或问到了没。"
    if not meal or (meal in marks and now-marks[meal] < _WINDOWS[meal]*3600):
        hint += "不问吃饭。"
    labels = {"warm":"穿衣保暖", "water":"喝水", "rest":"休息", "sleep":"睡觉",
              "home":"到家", "road":"路上安全", "arrival":"到达", "class-end":"下课", "class-start":"上课"}
    seen = [v for k,v in labels.items() if k in marks and now-marks[k] < _WINDOWS[k]*3600]
    if seen:
        hint += "最近聊过" + "、".join(seen) + "，不要重复。"
    return hint + "没有合适内容就只输出 NO。"


def topics(text, when):
    t = re.sub(r"\s+", "", str(text or ""))
    keys = set()
    if re.search(r"下课|放学|课上完|上完课|老师.{0,3}放人|课.{0,4}结束|还在上课", t):
        keys.add("class-end")
    if re.search(r"到教室|上课了没|开始上课", t):
        keys.add("class-start")
    if re.search(r"忙完|忙好了|还在忙|在忙吗|忙不忙|在干嘛|在做什么|在干什么|有空了[没吗]|有空吗", t):
        keys.add("busy")
    if _MEAL.search(t):
        keys.add(_meal(t, dt.datetime.fromtimestamp(when).hour))
    keys.update(k for k,pattern in _CARE.items() if re.search(pattern, t))
    if re.search(r"晚安|快睡|早点睡|别熬夜|该睡|睡了没|还没睡|去睡|睡觉了|收个尾", t):
        keys.add("sleep")
    if re.search(r"到家|回家了没|回宿舍了没|到宿舍", t):
        keys.add("home")
    return keys


def repeat_reason(text, recent, last_chat, now):
    if re.search(r"说好.{0,6}(?:告诉|找|回)我|(?:怎么|为什么).{0,5}(?:还不回|不理我)|等你等到|(?:还|一直|怎么|都|那边).{0,5}没(?:个|什么|有)?动静|还是没声", text):
        return "pressure"
    keys = topics(text, now)
    if keys:
        for item in recent:
            ts = float(item.get("ts") or 0)
            if 0 <= now - ts < 12 * 3600 and ts > last_chat and keys & topics(item.get("text"), ts):
                return "repeat-topic"
    return ""


def prompt_hint(reason, now, offset):
    tag = reason.get("reason")
    if tag == "appt":
        return ""
    hint = "不用他解释没回消息的原因，不催回复或报到。别把已说过的关心换个问法再问。"
    if tag in ("plain", "time"):
        hint += "这一条分享一个具体的新想法，可用这个方向：" + idea(now, offset) + "。不要问忙不忙或吃了没。"
    if tag in ("flashback", "anniversary", "topic"):
        hint += "只从有记录的内容中挑一个细节说自己的感想，别编经历，不问进展。"
    return hint + "\n"
