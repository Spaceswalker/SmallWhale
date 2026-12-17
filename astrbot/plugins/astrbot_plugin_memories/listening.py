# 出处：本项目新增文件（XiaoJing contributors 原创，MIT License，见仓库根目录 LICENSE）
# 随 astrbot_plugin_memories 插件发布；原插件为 若剑清 v0.5.1（MIT，许可见同目录 LICENSE）。
# 转发或改编请保留本声明与出处；第三方思路见 THIRD-PARTY.md。

"""Explicit boundaries and one-shot emotional care. No implicit preference scoring."""
import datetime as dt
import re
from .continuity import DAY, SENSITIVE, day
from .absdate import parse_when
from . import companion as CP

CLOSE=r"没事了|没什么事了|缓过来了|已经好了|我好了|都过去了|想开了|不难过了|别问了|别提了|不要再提|不想说了|别再问|不用安慰|不是这样|你记错了"
SHIFT=r"换(?:个|一个)?(?:话题|轻松的)|聊点别的|说点别的|转移(?:下|一下)?注意|逗我开心|不想聊这个"
HELP=r"怎么办|怎么做|怎么处理|帮我(?:想|分析|解决)|给(?:我)?(?:点|个|一些)?(?:办法|建议)|求助|有什么办法|想听听办法|详细(?:说|讲|分析|解释)|具体(?:说说|讲讲|解释|分析)|展开(?:说|讲)|分步骤"
VENT=r"想倾诉|想吐槽|听我说|听我讲|让我说|只想说|别给建议|别讲道理|不用给.*建议|不需要建议"
EMO=r"焦虑|难过|难受|委屈|伤心|害怕|失望|沮丧|崩溃|想哭|烦死|心烦|有点烦|好烦|很烦|特别烦|很累|压力好大|不开心|低落|紧张|比赛输了"
JOKE=r"开玩笑|逗你的|哈哈|笑死|闹着玩|狗头|玩梗"
FALSE=r"不是我|没(?:有)?(?:那么|觉得)?(?:难过|难受|焦虑|委屈|伤心|紧张)|并不|不怎么|不觉得|如果|假如|举例|比如|(?<![和跟给])你说|他说|她说|(?:朋友|同学|室友|别人).{0,5}(?:难受|难过|焦虑|委屈|输了)|^(?:她|他|你)(?!们好)"
FEEL_ASK=r"缓过来|好点了|好些了|还.{0,5}(?:难过|难受|委屈|焦虑|伤心|失落|沮丧|想哭|烦吗)|心情.{0,6}(?:怎么样|好点|好些)|比赛输了|那场失利"
PRESSURE=r"不理我|不回我|怎么.{0,8}(?:没回|不回|不理|不说话|没消息)|等你.{0,5}(?:这么久|好久|半天)|是不是.{0,4}(?:讨厌我|嫌我|不爱我|不想理)|不许赖账|说好.{0,6}(?:告诉|找|回)我|再不回|没良心|不回.{0,8}(?:委屈|伤心|难过)|不许不回"
RULES={
    "催睡":(r"催.{0,5}(?:睡|休息|上床)|提醒我.{0,4}(?:睡觉|休息)|让我早点睡",r"该睡|早点(?:休息|睡|歇)|快睡|睡了没|还没睡|去睡|该休息|快去休息|别熬夜|收个尾|快上床|不早了"),
    "问饭":(r"(?:问|催|提醒).{0,10}(?:吃|[早午晚][饭餐])",r"吃(?:饭|了|没|过|饱|点)|[早午晚][饭餐]|饿不饿|别饿"),
    "追问":(r"追问|问个不停|问东问西|一直问|反复问|老是问",r"在干嘛|在忙吗|弄完|进展|结果|后来呢|到哪儿|怎么样|说说看"),
}


# 对话层和主动层共用 companion 已判定的意图。睡觉沿用原睡眠时段。
_TIMED = re.compile(
    r"^(?:请|你|我|今天|今晚|现在|先|暂时|就|只){0,6}"
    r"(?:别打扰我|不要打扰我|别找我|不要找我|想静静|想安静|让我静静|想一个人待)"
    r"(?:一直)?到(?:早上|上午|中午|下午|今[晚早]|晚上|夜里|凌晨)?[零一二两三四五六七八九十\d]+(?:点|[:：])")


def intent(text):
    t=re.sub(r"\s+","",CP._plain(text))
    invite,change,_,resume,quiet=CP._intent(t)
    timed=next((p for p in CP._clauses(t) if _TIMED.match(p) and not re.search(r"[?？吗]",p)),"")
    if change:
        return "转移",resume,""
    if quiet-{"sleep"} or (timed and not resume):
        return "安静",False,timed
    return "",resume,""


def mode(text):
    text=CP._plain(text)
    scene,_,_=intent(text)
    if scene:
        return scene
    if re.search(r"假如|如果|比如|(?<![和跟给])你说|他说|她说|什么意思|别换|不要换|不想换|不是想|不是不|不想静|不想安静",text):
        return ""
    if re.search(SHIFT,text):
        return "转移"
    if re.search(VENT,text):
        return "倾诉"
    if re.search(HELP,text):
        return "求助"
    if re.search(FALSE,text):
        return ""
    if re.search(r"吐槽一下|有点烦|真无语|烦死|好烦|真烦|无语了|累死|"+JOKE,text):
        return "轻诉"
    return "倾诉" if re.search(EMO,text) else ""

def observe(c,text):
    now=c.now
    count=c.book.setdefault("recent",[])
    c.book["recent"]=([x for x in count if now-3600<=x<=now]+[now])[-32:]
    t=re.sub(r"\s+","",CP._plain(text))
    if not t:
        return
    if re.search(r"^(?:如果|假如|比如|听说|(?<![和跟给])你说|他说|她说|朋友说|举例)|是什么意思|别换|不要换|不想换|不要别|并不想静",t):
        return
    quiet=c.find("boundary","安静",raw=True)
    scene,resume,timed=intent(t)
    if scene=="安静":
        until=now+7*DAY
        parsed=parse_when(timed,now) if timed else None
        if parsed and parsed["precision"]=="clock" and parsed["ts"]>now:
            until=parsed["ts"]
        elif "today" in CP._intent(t)[4] or (timed and re.search("今天|今晚",timed)):
            until=dt.datetime.combine(day(now)+dt.timedelta(days=1),dt.time()).timestamp()
        elif timed:
            until=now+2*3600
        c.write("boundary","安静","暂停","尊重安静要求",max(1,until-now)/DAY,quiet,
                explicit=until<now+7*DAY)
    elif quiet and (resume or (not quiet.get("explicit") and len(t)>=3 and not re.search(
            r"^(嗯|哦|好|没事|别|不要|不可以|先别)|不想聊|不想和你聊|不想跟你聊|还不想|不是说|不要找|别打扰|别找我",t))):
        c.write("boundary","安静","恢复","重新来聊",1,quiet)
    if re.search(r"(?:不说了|先走了|我要走了|我先去忙|先这样|先不聊)",t):
        c.write("boundary","离开","暂停","刚告别",1/24,c.find("boundary","离开",raw=True))
    elif resume or t=="我回来了":
        leave=c.find("boundary","离开",raw=True)
        if leave:
            c.write("boundary","离开","恢复","已回来",1/24,leave)
    for part in re.split(r"[，,。；;！!\n]",t):
        if not part or re.search(r"^(?:他|她|我朋友)|要不要|是不是|[?？]|吗$|别忘了",part):
            continue
        reverse=re.search(r"可以(?:再|继续)?|允许|撤销|恢复|不介意|不讨厌|不是不喜欢|不用再遵守|不反对|随时可以|不再介意",part)
        reject=re.search(r"别|不要|不希望|不喜欢|讨厌|不爱|不想让你|不用|不需要|不准|不许",part)
        if reverse and reject and not re.search(r"不是不喜欢|撤销|不用再遵守|不再介意",part):
            reverse=None
        if not reverse and not reject:
            continue
        for topic,(pattern,_) in RULES.items():
            if not re.search(pattern,part):
                continue
            rec=c.find("rule",topic,raw=True)
            if reverse and not rec:
                continue
            short=bool(re.search("今天|现在先|这次|今晚|暂时",part))
            if short and rec and not reverse and rec["status"]=="避免":
                continue
            end=dt.datetime.combine(day(now)+dt.timedelta(days=1),dt.time()).timestamp()
            c.write("rule",topic,"允许" if reverse else "避免",part,(end-now)/DAY if short else 365,rec,confidence="explicit")
    resolved=bool((scene in ("转移","安静") or re.search(CLOSE+"|"+SHIFT,t))
                  and not re.search("还没好|不是没事了|还没事了|不是不想",t))
    if resolved:
        for r in c.items("feeling",raw=True):
            if r["status"]=="未结束":
                c.write("feeling",r["topic"],"关闭","本人已明确结束或换题",3,r)
        c.write("boundary","不追问","关闭","停止本次追问",2,c.find("boundary","不追问",raw=True))
        return
    if re.search(FALSE,t) or re.search(JOKE,t) or not re.search(EMO,t) or re.search("之前|上次|昨天|不难过|没有很|并没有",t):
        if re.search(EMO,t):
            c.write("signal","忽略"+c.msg[-12:],"跳过","非本人明确情绪",2)
        return
    if re.search(r"^(?:昨天|上次|之前|那天|以前)|你.{0,5}(?:难过|难受|委屈|伤心)吗",t):
        return
    cause=next((x for x in ("比赛","考试","面试","工作","项目","学习","训练","开会","上课") if x in t),"心情")
    if cause=="比赛" and re.search("输|没赢|失利",t):
        cause="比赛失利"
    strength=3 if re.search("特别|非常|崩溃|极度|非常|很难过|很委屈|好想哭|很焦虑",t) else (1 if mode(t)=="轻诉" else 2)
    if SENSITIVE.search(t):
        cause="心情"
        strength=1
    current=c.find("feeling",cause,raw=True)
    if current and (current["status"]!="未结束" or now-current["updated"]>DAY):
        current=None
    c.write("feeling",cause,"未结束",cause+"，"+re.search(EMO,t)[0],2,current,strength=strength)

def avoids(c,topic):
    r=c.find("rule",topic,raw=True)
    return r and r["status"]=="避免"

def guide(c):
    disabled=[t for t in RULES if avoids(c,t)]
    s=("避免"+"、".join(disabled)+"。" if disabled else "")
    if c.find("boundary","不追问",raw=True):
        s+="他已结束之前的话题，不再跟进。"
    return s

def hint(c,text):
    scene=mode(text)
    direction={"安静":"尊重暂停，简短收尾，不挽留。","倾诉":"接住具体感受，先听完，不急着分析或建议。",
               "轻诉":"轻轻接一句吐槽或玩笑，不放大、不盘问。","求助":"先给能实行的一步，必要时只确认一个关键信息。",
               "转移":"立即换个轻松话题，不追问原来的事。"}.get(scene,"")
    return direction+guide(c)

def pause(c,recent,last_chat):
    if any(r["status"]=="暂停" for r in c.items("boundary",raw=True)):
        return True
    if len([t for t in c.book.get("recent",[]) if t>c.now-3600])>=12 and c.now-last_chat<3600:
        return True
    unanswered=[x["ts"] for x in recent if x.get("ts",0)>last_chat and x.get("kind")!="appt" and x.get("tag")!="appt"]
    return bool(unanswered and c.now-max(unanswered)<(5400 if len(unanswered)==1 else 10800))

def linked(c,task):
    stamp=float(task.get("at") or 0)
    return next((r for r in c.items("feeling",raw=True) if any(abs(e["at"]-stamp)<3 for e in r["proof"])),None)

def allow(c,item):
    kind=item.get("kind")
    if kind=="appt":
        return True
    if avoids(c,"追问") and kind in ("care","emo","promise","thread","plan"):
        return False
    if kind not in ("care","emo"):
        stop=c.find("boundary","不追问",raw=True)
        when=float(item.get("ts") or item.get("at") or 0)
        return not (kind in ("promise","thread","plan") and stop and when<=stop["updated"])
    r=linked(c,item)
    when=float(item.get("at") or 0)
    if item.get("tone")=="joke" or any(abs(s["at"]-when)<3 for s in c.items("signal",raw=True)):
        return False
    stop=c.find("boundary","不追问",raw=True)
    if stop and when<=stop["updated"]:
        return False
    return not r or (c.valid(r) and r["status"]=="未结束" and r["strength"]>1 and not r["asked"] and not r.get("reserved"))

def source_ok(c,reason):
    stop=c.find("boundary","不追问",raw=True)
    if stop and reason.get("kind") in ("open_topic","outcome","empathy") and reason.get("link_at",0)<=stop["updated"]:
        return False
    if reason.get("tag")=="slot:night" and avoids(c,"催睡"):
        return False
    if reason.get("kind") in ("empathy","open_topic","outcome","care","emo","thread","promise") and avoids(c,"追问"):
        return False
    if reason.get("reason") in ("topic","flashback","anniversary"):
        if re.search(FEEL_ASK+"|"+EMO,reason.get("desc","")):
            return False
    return True

def offers(c,data):
    if avoids(c,"追问"):
        return
    for r in c.items("feeling"):
        if r["status"]!="未结束" or r["asked"] or r.get("reserved") or r["strength"]<2:
            continue
        if (day(c.now)-day(r["at"])).days!=1 or c.now-r["updated"]<8*3600:
            continue
        old=c.pending(data,r,("care","emo","appt"))
        if any(p.get("asked") or p.get("kind")=="appt" or p.get("expire_at",p.get("due_at",0)+1800)>c.now for p in old):
            continue
        yield c.offer(r,"昨天他提过"+r["topic"]+"，轻轻问一次有没有好些。不假定还难受，不索求回复。",10,"empathy")

def sent(c,reason):
    task=reason.get("item") or {}
    if task.get("kind") not in ("care","emo"):
        return False
    r=linked(c,task)
    if r:
        r["asked"]=c.now
        return True
    return False

def blocked(c,reason,t):
    if re.search(PRESSURE,t) or not source_ok(c,reason):
        return True
    for name,(_,pat) in RULES.items():
        if avoids(c,name) and re.search(pat,t):
            return True
    if reason.get("kind")=="empathy" and not re.search(r"好些|好点|好一|心情|缓过|难过|难受|还好",t):
        return True
    if re.search(FEEL_ASK,t) and reason.get("kind") not in ("empathy","care","emo"):
        return True
    if c.find("boundary","不追问",raw=True) and re.search(FEEL_ASK,t):
        return True
    return False
