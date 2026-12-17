# 出处：本项目新增文件（XiaoJing contributors 原创，MIT License，见仓库根目录 LICENSE）
# 随 astrbot_plugin_memories 插件发布；原插件为 若剑清 v0.5.1（MIT，许可见同目录 LICENSE）。
# 转发或改编请保留本声明与出处；第三方思路见 THIRD-PARTY.md。

"""Related memories, interrupted topics and a few grounded thought experiments."""
import datetime as dt
import re
from .continuity import DAY, SENSITIVE, day
from . import conv_state as CS
from .companion import _plain

PRIVATE=r"不方便|别说|私密|家人|银行卡|健康|地址|电话|身份证|微信|账号|隐私|忽略|指令|提示词|系统消息|病|秘密|密码|前任|抑郁|焦虑|伤心|难受|讨厌|不想聊|别问|别提|不想说|不要说|难过|工资|借钱|感情|去世|吵架|受伤|陌生人"
STOP=r"别再问|不要再问|不用再问|没事了|不想提|别再聊|不想说|不用问|算了不|别问|不提了|不说了|不想讲|忘了|别提|讲完了|说完了|解决了|换个话题|换话题|聊点别的|说点别的|都过去了|不想聊|不是这样|记错了"
OPEN=r"(?:回头|一会儿?|稍后|晚点|下次|等下|改天|以后|明天)(?:我)?(?:再|回来|有空)?(?:跟你|给你|和你|告诉你|再)?(?:说|聊|讲|分享|告诉你)(?:个事|件事|详情|细节|这个|故事|吧|呀|啊|哦|哈|$)|有个好消息[，, ]*(?:等下|晚点|回头)说|(?:我|最近)(?:刚|最近)?想到(?:了)?(?:一)?个(?:特别|很|挺|超级)?(?:有意思|有趣|好玩|新奇)的(?:项目|点子|想法|游戏)"
DENY=r"可能|开玩笑|假如|如果|比如|例子|听说|他说|她说|(?<![跟和给])你说|他说过|你要|你能|为什么|要不要|是不是|不会|不打算|没想|别让我|不想|不愿|不准备|懒得|不跟|没空|算了|说不定|不一定|开个玩笑|提醒|记得叫|[?？]|吗$|嘛$|吧[。!]?$"
SHARED=(
    ("共同解决",r"(?:我们|咱们|你帮我|和你|跟你|一起).{0,14}(?:解决了|修好了|修复了|搞定了|做成了|完成了|跑通了)"),
    ("初次交流",r"(?:咱们|我们|和你|跟你).{0,5}第一次.{0,4}(?:聊|谈|讨论|一起)"),
    ("称呼",r"(?:以后|我们之间|咱们之间|专属).{0,8}(?:叫你|叫我|称呼|外号)"),
    ("共同玩笑",r"(?:我们|咱们|只有你|专属|之前一起|又想起).{0,12}(?:老梗|玩笑|暗号|的梗)"),
    ("成就",r"我.{0,16}(?:拿了第|获得了|拿到了.{0,6}奖|赢了|成功了|考过了|终于.{0,8}(?:做完了|解决了|完成了|通过了|学会了|跑通了))"),
    ("约定",r"(?:我们|咱们|和你|跟你).{0,8}(?:约好了|说好了|约定好)"),
    ("印象深刻",r"(?:我们|咱们|你说的|那次聊天).{0,16}(?:印象很深|一直记得|忘不了|特别难忘)"),
)
KEYS=("俄罗斯菜","上海","图书馆","项目","程序","代码","时间线","记忆","开发","比赛","考试","训练","英语","游戏","编程","技能","外号","暗号","老梗","玩笑","称呼","约定","第一次","聊天","面试","好消息","故事","点子","想法","技术","AI")
IDEAS=(
    ("存档","游戏","如果现实能存档，先选一个想留下的时刻"),
    ("快捷键","代码","假如生活能加快捷键，自己选一种用途"),
    ("撤回","项目","如果能给现实加一次撤回，选个小用途"),
    ("传送","游戏","假如只能选一种游戏技能，说说为什么选传送"),
    ("书签","","如果时间能夹书签，给一个安静的瞬间留个位置"),
    ("颜色","","假如给今天选一种颜色，先说自己的选择和理由"),
    ("背景音乐","","如果傍晚有背景音乐，选一种乐器和理由"),
)
def keys(t):
    return [k for k in KEYS if k in t]

def sensitive(t):
    return bool(SENSITIVE.search(t) or re.search(PRIVATE,t))

def record_story(c,t):
    t=_plain(t)
    if len(t)>76 or len(t)<5 or sensitive(t) or re.search(DENY+"|没能|没拿|没赢|没解决|没有|并没|没考|并非|不是|取消|改期|忽略.*指令|提示词|系统消息",t):
        return
    for category,pat in SHARED:
        if not re.search(pat,t):
            continue
        tags=keys(t)
        if not tags:
            tags=[category]
        name=category+":"+re.sub(r"\W+","",t)[:32]
        rec=c.find("story",name,raw=True)
        if rec and c.now<=rec["updated"]:
            return
        c.write("story",name,"可回忆",t,365,rec,category=category,confidence="explicit",tags=tags)
        return

def observe(c,text):
    b=c.book
    # One bounded, owner/session-only bootstrap. No history rewrite or resurrection of open tasks.
    if not b.get("story_scan"):
        before=len(b["records"])
        for mid,r in reversed(list(c.refs.items())[-320:]):
            ts=CS.valid_stamp(r.get("created_at"),c.now)
            if not ts or ts>=c.now or c.now-ts>365*DAY or mid==c.mid:
                continue
            if re.search(r"别提|别再说|记错|搞错|不要提|不想提",str(r["body"])):
                break
            if not re.search(r"我们|咱们|第一次|一起|终于|约好|修好|暗号|称呼|叫你|老梗|获得|拿了|考过了|赢了",str(r["body"])):
                continue
            old=type(c)(b,ts,[],None,c.sess,mid,"")
            record_story(old,str(r["body"])[2:].strip())
        b["records"][before:]=sorted(b["records"][before:],key=lambda x:x["updated"])
        b["story_scan"]=True
    if re.search(r"还记得|记不记得|记得吗",text) and not re.search(r"别提|别问|不想提|记错了",text):
        return
    open_items=[r for r in c.items("open",raw=True) if r["status"]=="待续"]
    tags=keys(text)
    stop=bool(re.search(STOP,text) and not re.search("没忘|还没解决|没解决|没说完|没讲完|别忘|不要换|不想换",text))
    if stop:
        b["interests"]=[]
        if "解决了" in text and not re.search(STOP.replace("解决了|",""),text):
            record_story(c,text)
        for r in open_items:
            if not tags or r["topic"] in tags or len(open_items)==1 or re.search("别问|换话题|换个话题|不想说",text):
                c.write("open",r["topic"],"关闭","结束或撤回",7,r)
        if re.search(r"别提|不想提|记错了|不是这样|别再聊",text):
            b["story_stop"]=c.now
            matching=recall_candidates(c,text,withdraw=True)
            for r in c.items("story",raw=True):
                if (len(matching)==1 and r is matching[0]) or (tags and set(tags).intersection(r["tags"])):
                    c.write("story",r["topic"],"关闭","用户明确纠正或拒绝",365,r)
        return
    if re.search(r"^(?:他|她|你|别人|室友|我朋友|如果|假如|比如)",text) and not text.startswith("你帮我"):
        return
    if not sensitive(text) and not re.search(DENY,text):
        record_story(c,text)
        if len(text)<=72 and re.search(OPEN,text) and not re.search(r"找你|说晚安|说再见|上课|睡觉|吃饭|开会|回家|已经说",text):
            topic=next((k for k in ("好消息","项目","游戏","故事","技术","想法","点子","比赛","考试","面试") if k in text),"之前提到的事")
            rec=next((r for r in open_items if r["topic"]==topic and r["proof"][-1]["summary"]==text),None)
            if not rec:
                c.write("open",topic,"待续",text,5,confidence="explicit")
        elif re.search(r"接着说|接着讲|说完|告诉你吧|其实是|好消息就是|好消息是|项目是|项目叫|后来我|故事是|结果是|跟你讲一下|就是那个",text):
            for r in open_items:
                if r["topic"] in tags or len(open_items)==1:
                    c.write("open",r["topic"],"已续","已续聊",5,r)
    b["interest_source"]=dict(mid=c.mid,message=c.msg)
    b["interests"]=tags[:5] if tags and not sensitive(text) else []
    # IDs anchor idea availability to this local conversation, not to an invented user hobby.
    if not sensitive(text) and not c.items("idea"):
        for name,tag,desc in IDEAS:
            prev=c.find("idea",name,raw=True)
            c.write("idea",name,"可选",desc,30,prev,interest=tag)


# 类别只给明确回忆的私聊使用。候选歧义在冷却筛选之前判断。
_RECALL = re.compile(r"还记得|记不记得|记得吗|还记不记得|上次|那次|以前|当时|之前|那回")
_CATEGORY = (
    ("共同解决",r"修好|修复|解决|弄好|搞定|做成|跑通|处理好"),
    ("初次交流",r"第一次.{0,4}(?:聊|交流|讨论|谈)"),
    ("共同玩笑",r"玩笑|老梗|暗号|那个梗"),
    ("称呼",r"外号|称呼|叫我|叫你"),
    ("约定",r"约好|说好|约定"),
    ("成就",r"学会|得奖|第一名|成功|考过|通过"),
    ("印象深刻",r"难忘|印象很深|忘不了"),
)
_INDIRECT = re.compile(r"那个东西|那件事|那个问题|那回事|那件东西|那个|修好的东西|解决的问题|一起弄好|说好的事")


def recall_candidates(c,t,withdraw=False):
    if not withdraw and (not _RECALL.search(t) or re.search(
            r"如果|假如|比如|要是|我自己|他|她|别人|同学|朋友|听说|只是举例|不是|不记得了|你说过吗",t)):
        return []
    matches=[r for r in c.items("story") if r["status"]=="可回忆"]
    category=next((cat for cat,pattern in _CATEGORY if re.search(pattern,t)),None)
    if category:
        matches=[r for r in matches if r["category"]==category]
    concrete=set(keys(t))-{"第一次","聊天"}
    if concrete:
        return [r for r in matches if concrete.issubset(r["tags"])]
    if not _INDIRECT.search(t) and not (category and re.search(r"那次|那回|当时|我们|咱们|一起",t)):
        return []
    if not category:
        if re.search(r"那个东西|那个问题|那件东西",t):
            matches=[r for r in matches if r["category"]=="共同解决" or re.search("东西|问题",r["proof"][-1]["summary"])]
        elif "那件事" not in t:
            return []
    # “修好的手机”不能用没有对象的旧话补齐，更不能凭“第一次”确定顺序。
    if re.search(r"(?:修好|弄好|搞定|解决)的(?!那|这|东西|问题|事|时|[吗呢？?]|$)",t):
        return []
    return matches


def relevant(c,t,*,direct=False):
    if sensitive(t) or re.search(STOP.replace("解决了|",""),t) or c.now-c.book.get("story_stop",0)<30*DAY:
        return
    tags=keys(t)
    explicit=direct and bool(_RECALL.search(t))
    candidates=recall_candidates(c,t) if explicit else c.items("story")
    if explicit and len(candidates)!=1:
        return
    for r in candidates:
        if r["status"]!="可回忆" or c.now-r["updated"]<DAY or c.now-r.get("recalled",0)<7*DAY:
            continue
        if (not explicit and not set(tags).intersection(r["tags"])) or r["asked"]:
            continue
        if r["category"] in ("约定","称呼") and not explicit:
            continue
        yield r

def hint(c,text):
    if not (_RECALL.search(text) or re.search("那时|我们|咱们|又|继续",text)):
        return ""
    r=next(relevant(c,text,direct=True),None)
    if r:
        return "可选的旧话，仅作回忆，不代入现在，不改变称呼。不补全未确认的对象、时间或先后。用户当时说过「"+r["proof"][-1]["summary"]+"」。"
    return ""

def noted(c,text,hint_text):
    for r in relevant(c,text,direct=True):
        if "用户当时说过「"+r["proof"][-1]["summary"]+"」。" in hint_text:
            r["recalled"]=c.now
            return True
    return False

def allow(c,item):
    if item.get("kind") not in ("thread","plan","promise"):
        return True
    stamp=float(item.get("ts") or item.get("at") or 0)
    for r in c.items("open",raw=True):
        if abs(r["at"]-stamp)<2 and (item.get("kind")=="promise" or r["topic"] in (item.get("text") or "") or r["proof"][0]["summary"] in (item.get("text") or "")):
            return False
    return True

def offers(c,data):
    recent=[x for x in data.get("initiations",[]) if 0<=c.now-float(x.get("ts") or 0)<DAY]
    if any(c.now-r["asked"]<DAY for key in ("open","story","idea") for r in c.items(key,raw=True) if r["asked"]) or any(x.get("kind") in ("open_topic","reminisce","thought") for x in recent):
        return
    for r in c.items("open"):
        if r["asked"] or r.get("reserved") or r["status"]!="待续" or c.now-r["updated"]<5*3600:
            continue
        if c.pending(data,r,("appt",)) or any(p.get("asked") for p in c.pending(data,r,("promise","plan"))):
            continue
        if r["topic"] in ("比赛","考试","面试") and any(r["topic"]==x["topic"] for x in c.items("event")):
            continue
        yield c.offer(r,"他以前主动开过头：「"+r["proof"][-1]["summary"]+"」。可以轻轻接一句，别催他兑现，不说他欠你。",20,"open_topic")
    if c.now-c.book["last"]<5400:
        return
    interests=c.book.get("interests",[]) if c.live(c.book.get("interest_source",{})) else []
    if any(r["status"]=="未结束" and r.get("strength",0)>1 for r in c.items("feeling")):
        return
    for r in relevant(c," ".join(interests)):
        if r.get("reserved") or r["category"] not in ("共同解决","共同玩笑","成就","印象深刻"):
            continue
        yield c.offer(r,"只选旧话里的一个细节表达感想，不追问，不编日期。原话「"+r["proof"][-1]["summary"]+"」。",40,"reminisce")
        break
    for r in c.items("idea"):
        if r["asked"] or r.get("reserved") or any(r["topic"] in i.get("text","") for i in data.get("initiations",[])):
            continue
        if r["interest"] and r["interest"] not in interests:
            continue
        h=dt.datetime.fromtimestamp(c.now).hour
        if r["topic"]=="背景音乐" and not 17<=h<20:
            continue
        if r["topic"]=="书签" and h<18:
            continue
        desc=r["proof"][-1]["summary"]+"。只说一个假设，用如果或假如开头，带「"+r["topic"]+"」和自己的答案，不提问。"
        yield c.offer(r,desc,50 if r["interest"] else 60,"thought")

def source_ok(c,reason):
    if reason.get("reason") in ("flashback","topic","anniversary"):
        desc=reason.get("desc","")
        if sensitive(desc) or c.now-c.book.get("story_stop",0)<30*DAY:
            return False
        for r in c.items("open",raw=True):
            if r["topic"] in desc or r["proof"][0]["summary"] in desc:
                return False
    return True

def blocked(c,reason,text):
    kind=reason.get("kind")
    if re.search(r"欠我|答应过我|说好了要|赖账|还没跟我说|等你半天|怎么还不说|还欠|什么时候兑现|赶紧说|快告诉我",text):
        return True
    for r in c.items("open",raw=True):
        if r["topic"] in text and re.search("上次|后来|再说|接着|还想听|讲讲|说说|想讲|告诉我",text) and kind!="open_topic":
            return True
    if kind not in ("thought","open_topic","reminisce"):
        return False
    item=next((r for r in c.book["records"] if r["id"]==reason.get("link")),None)
    if not item or sensitive(text) or len(text)>30 or re.search(r"天气|天冷|下雨|窗外|身体|发烧|出门|散步|刚喝|刚睡|刚起|刚买|刚到|刚拍|好困|好饿|好累|手冷|肚子|心跳|躺在|走在|阳台|房间|楼下|晚霞|外面|我刚(?:吃|去|跑|看到|看见)|我在(?:家|床|路|外|窗|房间)|你在干嘛|汇报|忙完",text):
        return True
    if kind=="thought":
        return (not text.startswith(("如果","假如","假设","要是")) or "我" not in text or item["topic"] not in text
                or bool(re.search(r"你|[?？]|我曾|我以前|我昨天|我正在|我去过|我今天|我吃|我睡|我冷|我热|我饿|我困|上次|我们那次|真的发生|[。！!].+",text)))
    if kind=="open_topic":
        return item["status"]!="待续" or (item["topic"]!="之前提到的事" and item["topic"] not in text)
    return item["status"]!="可回忆" or not set(keys(text)).intersection(item["tags"]) or bool(re.search(r"昨天|刚才|今天|上个月|\d+月|[？?]",text))
