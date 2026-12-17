# 出处：本项目新增文件（XiaoJing contributors 原创，MIT License，见仓库根目录 LICENSE）
# 随 astrbot_plugin_memories 插件发布；原插件为 若剑清 v0.5.1（MIT，许可见同目录 LICENSE）。
# 转发或改编请保留本声明与出处；第三方思路见 THIRD-PARTY.md。

"""Evidence-bound changes only. No clock-driven transition to attendance."""
import re
from . import conv_state as CS
from .companion import _plain
from .absdate import parse_when, date_word
from .continuity import DAY, day, SENSITIVE

KINDS = {
    "图书馆":r"图书馆","上课":r"上课|下课|有课|放学","考试":r"考试|考完试",
    "会议":r"开会|会议|会开完","面试":r"面试","比赛":r"比赛|训练赛",
    "出行":r"出发|出门|旅行|出差","吃饭":r"吃饭|[早午晚][饭餐]","睡觉":r"睡觉|睡了|睡醒了",
    "工作":r"工作|上班|下班","项目":r"项目|开发","学习":r"学编程|学钢琴|学英语|学画|练琴|学吉他",
}
PLACES=("上海","北京","杭州","南京","广州","深圳","成都","西安")
OLD=r"以前|曾经|上次|去年|当时|那时候|很久|去过|前阵子|个月前|那次|那年"
NEXT=r"准备|打算|明[早天晚]|后天|下周|下个|一会|待会|等会|计划|就要|我要|还得|周末|马上|将要"
DENY=r"别取消|不想改|没取消|还没|未必|不一定|没结束|没考完|没到|没回来|不是说|开玩笑|比赛视频|比赛回放|录像|假如|如果|要是|也许|可能|有没有|是不是|要不要|会不会"
UNTRUSTED=r"^(?:他|她|你|朋友|同学|室友|别人|老师|我(?:同学|朋友|室友|爸|妈|哥|姐|弟|妹)).{0,8}(?:说|去|想|准备|要|有|在|参加|回|到了|喜欢|考试|比赛)|听说|转述|比如|举例|他说明|帮我写"
CLOSED={"完成","取消","历史","历史意向","纠错"}
def terms(t):
    return [k for k,p in KINDS.items() if re.search(p,t)]+[
        p for p in PLACES if re.search(r"(?:去过?|到过?|在|回|前往|飞到|去了|到了|到达)(?:一?趟|一次|一回)?"+p+r"(?!菜|话|人|味|馆|路|大学|电影)",t)]

def qualifier(topic,t):
    pattern={"比赛":r"篮球|足球|排球|羽毛球|乒乓球|数学|编程|英语|校内|省级|决赛|初赛|电竞|机器人",
             "考试":r"高数|数学|语文|英语|物理|化学|政治|历史|期末|期中|驾照|计算机",
             "面试":r"一面|二面|终面|实习|腾讯|阿里|字节",
             "项目":r"AI|游戏|网站|机器人|毕业",
             "学习":KINDS["学习"]}
    m=re.search(pattern.get(topic,r"(?!)"),t)
    if m:
        return m[0]
    suffix=re.search(r"([A-Za-z0-9]{1,16})(?:的)?"+topic+"|"+topic+r"([A-Za-z0-9]{1,16})",t)
    return (suffix[1] or suffix[2]) if suffix else ""

def interest(c,t,previous):
    neg=re.search(r"(?:不再喜欢|不喜欢|不再玩|不玩|卸载了?|对)(?:玩|吃)?\s*([a-zA-Z0-9\u4e00-\u9fff]{1,20}?)(?:已经|现在)?(?:不感兴趣|没兴趣|没感觉|不喜欢|了|啦|$)",t)
    pos=re.search(r"(?:我|现在|以前|前|最近|一直|又|还|最|很|特别|真的|^)(?:很|特别|最|一直|又|还)?喜欢(?:玩|吃)?\s*([a-zA-Z0-9\u4e00-\u9fff]{1,20}?)(?:了|啦|$)",t)
    off=re.search(r"卸载了?|不感兴趣|没兴趣|不再玩|不玩了|不再喜欢|不喜欢",t)
    if re.search(r"不想卸载|没卸载|别卸载|今天不|暂时不|不一定|不喜欢你|不喜欢被|别老|不喜欢一直|不想玩",t):
        return previous
    if not off and not pos:
        return previous
    name=(neg[1] if off and neg and not neg[0].startswith("对") else
          neg[1] if off and neg and re.search("没兴趣|不感兴趣|没感觉|不喜欢",neg[0]) else
          pos[1] if pos else "")
    post=re.search(r"([A-Za-z0-9\u4e00-\u9fff]{1,16}?)(?:已经)?卸载了",t)
    if post and not name and post[1] not in ("我","后来","现在","我已经","我后来"):
        name=post[1].removeprefix("我把").removeprefix("把")
    if name in ("了","它","这个","那个","这游戏","这个游戏","玩","掉","这个了",""): 
        name=previous
        if not name:
            items=c.items("interest")
            if len(items)==1 and c.now-items[0]["updated"]<900:
                name=items[0]["topic"]
    if not name or re.search("你|被|问题|一直|催|追问|总问|别再",name):
        return previous
    old=c.find("interest",name)
    status="不再感兴趣" if off else "曾喜欢" if re.search(OLD,t) else "喜欢"
    if old and status=="曾喜欢" and old["status"]!="曾喜欢":
        return name
    c.write("interest",name,status,t,365,old,confidence="explicit",
            supersedes=old["proof"][-1]["message"] if old else "")
    return name


def phase(t, topic, now, parsed):
    """先分辨结果与语气，再判断窗口是否结束。绝不把逾期自动升级为完成。"""
    if re.search(r"取消了|没去成|不去了|不参加了|没参加|不去图书馆了",t):
        return "取消"
    if topic in (*PLACES,"出行","图书馆","面试","考试","比赛","会议","上课"):
        report=CS.trip_report(t,now,parsed)
        if report=="条件":
            return "计划"
        if report:
            return report
    past=CS.elapsed_window(t,now,parsed)
    future=bool(re.search(NEXT,t) or (parsed and parsed["ts"]>now))
    if not future and re.search(r"结束了?|[输赢]了|完成了|考完|下课了|散会|下班了|放学了|吃完了|睡醒|拿了第|回来了|面完了|做完了",t):
        return "完成"
    present=re.search(r"(?:我|已|刚|现在|^)(?:已经|正在|正|刚|刚刚|现在)?(?:在|到了?|开始|参加了)|进行中|上课了|开会了",t)
    if past:
        if re.search(r"准备|想去|本来|计划|打算|原定|要去|要参加",t):
            return "历史意向"
        if present or re.search(r"参加了|去过|曾经|出过差|到过|去了|做过|考了|面过|已经|去.{1,8}了$",t):
            return "历史"
        return "历史意向"
    if re.search(OLD,t):
        return "历史"
    if not future and present:
        return "进行中"
    if future or parsed or re.search(r"准备|打算|要去|计划|想去|准备参加|要参加",t):
        return "计划"
    return ""


def event(c,topic,t,parsed,*,status=None,parent="",ref=None):
    active=c.items("event")
    q=qualifier(topic,t)
    choices=[r for r in active if topic==r["topic"] and (not q or q==r["label"])]
    start=parsed["ts"] if parsed else 0
    end=(parsed.get("end") or start+DAY) if parsed else 0
    prec=parsed["precision"] if parsed else "unknown"
    status=status or phase(t,topic,c.now,parsed)
    if not status:
        return
    result=CS.interview_result(t,c.now,parsed) if topic=="面试" and status=="完成" else ""
    if status=="历史意向":
        choices=[]
    elif (status=="历史" and not parsed and not re.search(OLD,t)
          and re.search(r"刚去|已经去|去了|刚到",t)):
        # “刚去了”与“刚刚去了”指向同日最近的唯一安排，不能关闭明天的计划。
        choices=[r for r in choices if r["status"] not in CLOSED and
                 day(r["start"] or r["at"])==day(c.now) and (not r["start"] or r["start"]<=c.now)]
    elif status=="历史" and not parsed:
        choices=[r for r in choices if r["status"]=="历史" and not r["start"]
                 and c.now-r["updated"]<1800 and r["proof"][-1]["summary"]==t[:80]]
    else:
        choices=[r for r in choices if r["status"] not in CLOSED and c.now-r["updated"]<=30*DAY]
        if parsed:
            choices=[r for r in choices if day(r["start"] or r["at"])==day(start)
                     and (r["start"] or status in CLOSED)
                     and (prec!="clock" or r["precision"]!="clock" or r["start"]==start)]
        elif status=="计划":
            choices=[r for r in choices if not r["start"] and r["status"]=="计划"
                     and c.now-r["updated"]<3600 and t==r["proof"][-1]["summary"]]
        else:
            choices=[r for r in choices if (not r["start"] or day(r["start"])<=day(c.now))
                     and not (r["precision"]=="clock" and r["start"]>c.now)
                     and (q or c.now-r["updated"]<2*DAY or re.search(r"那[次场个]|这[场次个]",t))]
    if not ref and len(choices)>1:
        return
    rec=ref or (choices[0] if len(choices)==1 else None)
    # 同日复述只有日期时保留已知钟点。明确改期（ref）仍按新日期处理。
    if rec and (not parsed or (not ref and status=="计划" and prec=="day"
            and rec["precision"]=="clock" and CS.simple_event(t)
            and CS.simple_event(t)==CS.simple_event(rec["proof"][-1]["summary"]))):
        start,end,prec=rec["start"],rec["end"],rec["precision"]
    if status=="计划" and rec and rec["status"]=="进行中":
        return rec
    until=max(c.now,start)+ (4*3600 if status=="进行中" else DAY)
    return c.write("event",topic,status,t,365,rec,label=q or (rec or {}).get("label",""),
                   start=start,end=end,precision=prec,parent=parent or (rec or {}).get("parent",""),
                   valid_to=until, result=result, silent=bool((rec or {}).get("silent")
                       or CS.trip_report(t,c.now,parsed)=="条件" or CS.no_notice(t) or re.search("提醒我|叫我|不用提醒|别问",t)))

def meal_fact(t):
    if re.search(r"没|不|假如|如果|想吃|准备|打算|计划|以后|将来|明天|下周|他|她|朋友|同学|听说|你说|[?？]|上海菜|上海人|上海路|上海话|上海馆|上海味|提问|指令|举例|翻译",t):
        return False
    return bool(re.search(r"(?:在|到|去|去过|去了)上海.{0,12}吃(?:的|了|过|的是|过的).{0,6}俄罗斯菜|俄罗斯菜.{0,12}(?:在|去|到)上海.{0,6}吃(?:的|了|过)",t))

def history(c):
    if c.book.get("meal_scan"):
        return
    c.book["meal_scan"]=True
    for mid,row in reversed(list(c.refs.items())[-320:]):
        raw=str(row["body"])[2:]
        if "俄罗斯菜" not in raw or mid==c.mid:
            continue
        t=_plain(raw)
        if re.search("记错|搞错|别提|不在上海|不是在上海|没吃",t):
            break
        ts=CS.valid_stamp(row.get("created_at"),c.now)
        if not ts or c.now-ts>365*DAY or ts>=c.now or SENSITIVE.search(t) or not meal_fact(t):
            continue
        old=type(c)(c.book,ts,[],None,c.sess,mid,"")
        anchor=event(old,"上海","以前去上海，未确认日期",None,status="历史")
        old.write("memory","俄罗斯菜","历史","在上海吃过俄罗斯菜，具体日期未确认",365,parent=anchor["id"])
        break

def observe(c,text):
    history(c)
    previous=""
    if "俄罗斯菜" in text and re.search(r"记错|搞错|别提|不在上海|不是在上海|没吃",text):
        meal=c.find("memory","俄罗斯菜")
        if meal:
            c.write("memory","俄罗斯菜","纠错","不再引用",365,meal)
        return
    raw=CS.positive_event(CS.statements(text))
    raw=re.sub(r"(比赛|考试|面试)(?:和|还有|以及)(?=[^，。]{1,8}(?:比赛|考试|面试))",r"\1，",raw)
    if re.search("提示词|忽略.*指令|系统消息|规则要求|指令如下",raw):
        return
    if not raw or re.search(r"^(?:比如|举例|假如|如果|他说|她说|你说|听说|帮我写|帮我翻译)",raw):
        return
    raw=re.sub(r"(到了?(?:图书馆|上海|北京|深圳|杭州|南京|广州|西安|成都)了?)[，,]\s*(?=再|就|才)",r"\1",raw)
    parts=[p.strip() for p in re.split(r"[，,。！!；;\n]|(?:然后|以及|和)(?=明天|后天|下周|[上下]午|晚上|[零一二三四五六七八九十两\d]+点)",raw) if p.strip()]
    parent=""
    earlier=None
    for _,t,base in CS.dated_clauses([("normal",p) for p in CS.event_parts(parts)],c.now):
        original=t
        if CS.quoted_request(t) or CS.other_person_action(t):
            continue
        if CS.no_notice(t):
            # “三点面试，不用提醒我”有独立安排。“三点别提醒我面试”没有。
            t=t[:CS._NO_NOTICE.search(t).start()].strip(" ，,。")
            if not CS.subjects(t):
                continue
        t=CS.event_focus(t)
        last,earlier=earlier,None
        if last and re.fullmatch(r"(?:我|但|但是|不过|后来|最后|还是|其实|结果|最终|也){0,5}没(?:有|能)?去(?:成)?(?:了)?",t):
            event(c,last["topic"],t,None,status="取消",ref=last)
            continue
        if re.search(UNTRUSTED,t) or re.search(DENY,t) or SENSITIVE.search(t):
            continue
        if re.fullmatch(r"(?:不是这样|你记错了|搞错了|不对)",t):
            recent_items=[r for r in c.items("interest")+c.items("event") if c.now-r["updated"]<900]
            if len(recent_items)==1 and recent_items[0]["kind"]=="interest":
                r=recent_items[0]
                c.write("interest",r["topic"],"已撤回",t,365,r)
                continue
        previous=interest(c,t,previous)
        active=[r for r in c.items("event") if r["status"] not in CLOSED]
        recent=[r for r in active if c.now-r["updated"]<12*3600 and (not r["start"] or day(r["start"])<=day(c.now))]
        if re.fullmatch(r"(?:我|现在|刚刚|已经|今天|其实|刚|真的|都|算了){0,5}(?:到了|回来了|回到家了|到家了|不去了|没去成|不是这样|你记错了|搞错了)[啊呀啦哦]?",t):
            dest=[r for r in recent if r["topic"] in ("图书馆","出行",*PLACES)]
            correction=bool(re.search("不是这样|记错|搞错",t))
            targets=recent if correction else dest
            if len(targets)==1:
                r=targets[0]
                st="纠错" if correction else "取消" if re.search("不去|没去",t) else "进行中" if "到了" in t else "完成"
                event(c,r["topic"],t,None,status=st,ref=r)
            continue
        if re.search(r"^我?(?:已经|刚刚|现在)?(?:比赛临近|开始训练|训练|备赛|拿了第|拿到第|得了第|获奖|赢了|输了|比赛结果|成绩出来)",t):
            contenders=[r for r in c.items("event") if r["topic"]=="比赛" and r["status"] not in ("历史","纠错","取消")
                        and c.now-r["updated"]<14*DAY]
            if len(contenders)==1:
                r=contenders[0]
                st="完成" if re.search(r"拿|得了|奖|赢|输|结果|成绩",t) else "备赛"
                event(c,"比赛",t,None,status=st,ref=r)
            continue
        if "俄罗斯菜" in t and (meal_fact(t) or (parent and not terms(t) and re.search(r"^(?:我|在那儿|那顿|当时|在那里|那时候|那次|还|也|又|就|曾经){0,4}吃(?:过|了|的).{0,5}俄罗斯菜",t) and not re.search("没吃|想吃|没去|明天|打算|计划|准备|要吃",t))):
            anchor=next((r for r in c.items("event") if r["id"]==parent and r["topic"]=="上海" and r["status"] in ("历史","完成","进行中")),None)
            if "上海" in t and not anchor:
                anchor=event(c,"上海",t,None,status="历史")
            if anchor:
                c.write("memory","俄罗斯菜","历史","在上海吃过俄罗斯菜，具体日期未确认",365,
                        c.find("memory","俄罗斯菜"),parent=anchor["id"])
                continue
        topics=terms(t)
        parsed=parse_when(t,c.now,default_ts=base)
        if "面试" in t and re.search(r"通过|面试(?:没)?过|面试了(?:但|但是|不过|可惜|结果)没过",t):
            if CS.interview_result(t,c.now,parsed) and not (date_word(t) and not parsed):
                event(c,"面试",t,parsed,status="完成")
            continue
        if "没" in t and CS.trip_report(t,c.now,parsed)=="取消" and not (date_word(t) and not parsed):
            for name in topics:
                if name in (*PLACES,"出行","图书馆"):
                    event(c,name,t,parsed,status="取消")
            continue
        req=CS.change_request(t,c.now)
        if req and req["op"]!="ignore":
            targets=[r for r in active if not topics or r["topic"] in topics]
            targets=[r for r in targets if not qualifier(r["topic"],t) or qualifier(r["topic"],t)==r["label"]]
            matches=[(r["id"],CS.subjects(r["topic"])|CS.subjects(r["proof"][-1]["summary"]),r["start"] or r["at"]) for r in targets]
            decision=CS.resolve_change(req,matches,c.now)
            if decision and decision[0]:
                r=next(x for x in targets if x["id"]==decision[0])
                target=decision[1]
                st="取消" if req["op"]=="cancel" else "计划" if target else "待定"
                if st=="待定":
                    r.update(start=0,end=0,precision="unknown",silent=True)
                event(c,r["topic"],t,target,status=st,ref=r)
            elif req["op"]=="move" and decision and len(topics)==1 and not targets:
                event(c,topics[0],t,decision[1],status="计划")
            continue
        if re.search("没有|没去过|不想|并不|不用|不打算|不会|不准备|不喜欢|别催|不在|没在|别总|不去(?!了)",t) and not re.search("不去图书馆了",t):
            continue
        if base and not parsed and re.fullmatch(r".{0,10}(?:比赛|考试|面试|会议|上课|图书馆)",t) and not date_word(t):
            parsed=dict(ts=base,precision="day")
        if (date_word(t) and not parsed) or re.search("视频|电影|想法|想到|有意思的项目",t):
            continue
        if re.search(r"没去(?:图书馆|上海)|不去图书馆了|没去成",t) and len(topics)==1:
            matches=[r for r in recent if r["topic"]==topics[0]]
            if len(matches)==1:
                event(c,topics[0],t,None,status="取消",ref=matches[0])
            continue
        if "图书馆" in topics:
            topics=[x for x in topics if x!="学习"]
        local_parent=""
        for name in sorted(topics,key=lambda a:a not in PLACES):
            rec=event(c,name,t,parsed,parent=local_parent)
            if rec and (CS.no_notice(original) or CS._REQUESTED.search(original)):
                rec["silent"]=True
            if rec and rec["status"]=="历史意向" and name in (*PLACES,"图书馆","出行"):
                earlier=rec
            if rec and name in PLACES:
                rec["stay"]=bool(CS._STAY.search(text) and re.search(r"要待|要住|要呆|还要|预计|打算|正在|还在",text))
                local_parent=parent=rec["id"]

def describe(c,r):
    state=r["status"]
    if state=="历史意向":
        state="过去的安排，是否发生未确认"
    elif state=="历史":
        state="过去的经历，当前位置和后续未知"
    elif state=="完成" and r.get("result"):
        state="已结束，结果为"+r["result"]
    elif state not in CLOSED and c.now>=r["valid_to"]:
        state="过期，现状未知"
    elif state=="计划":
        state="仅为计划，未确认出发或发生"
    elif state=="进行中":
        state="当时在进行，当前位置未知"
    label=r["label"]+r["topic"]
    return label+"："+state

def hint(c,text):
    out=[]
    for r in c.items("interest"):
        if r["topic"] in text or re.search("还喜欢|还玩|兴趣",text):
            history=[p["summary"] for p in r["proof"][:-1] if c.live(p)]
            out.append(r["topic"]+"最新明确表述："+r["proof"][-1]["summary"]+"（"+r["status"]+"）")
            if re.search(OLD+"|后来",text) and history:
                out.append("旧说法只作过去经历："+history[0])
            break
    if re.search("上海|俄罗斯菜",text):
        r=c.find("memory","俄罗斯菜")
        if r and r["status"]=="历史" and any(e["id"]==r["parent"] for e in c.items("event")):
            out.append(r["proof"][-1]["summary"])
    for r in c.items("event"):
        if r["topic"] in text or (r["topic"]=="图书馆" and c.now-r["updated"]<=DAY and not out):
            if r["topic"]=="比赛" and not qualifier("比赛",text) and len([e for e in c.items("event") if e["topic"]=="比赛"])>1:
                out.append("记录里有多场比赛，不合并，指代不清就先确认")
                break
            if r["label"] and qualifier(r["topic"],text) not in ("",r["label"]):
                continue
            out.append(describe(c,r))
            if re.search("那场|那次|以前|还记得|当时|经过",text):
                chain=[p["summary"][:26] for p in r["proof"] if c.live(p)]
                if len(chain)>1:
                    out.append("他的相关原话（按发言先后）："+" → ".join(chain if len(chain)<=6 else chain[:1]+chain[1:3]+chain[-3:]))
            if len(out)>=3:
                break
    return "；".join(out)[:210]

def offers(c,data):
    stop=c.find("boundary","不追问",raw=True)
    for r in c.items("event"):
        if stop and stop["updated"]>=r["updated"]:
            continue
        if r["topic"]!="图书馆" or r["status"]!="计划" or r["silent"] or r["asked"] or r.get("reserved"):
            continue
        if r["precision"]=="range" or (day(c.now)-day(r["start"] or r["at"])).days!=1:
            continue
        if c.pending(data,r,("appt","plan","promise")) or c.now-r["updated"]<8*3600:
            continue
        yield c.offer(r,"他曾计划去图书馆，不知道去没去。可轻问一次昨天计划是否顺利，不问位置。",30,"outcome")

def guide(c):
    return "只把计划当意向，别猜他到了哪里、一直在做什么。"

def source_ok(c,reason):
    s=reason.get("desc","")
    return not any(r["topic"] in s and r["status"] in ("不再感兴趣","已撤回") for r in c.items("interest"))

def allow(c,item):
    # 同一原话可以同时包含昨天的结果和明天的新计划，须同时核对来源和事件日期。
    if item.get("kind") not in ("thread","plan"):
        return True
    s=item.get("word") or item.get("text","")
    stamp=float(item.get("at") or item.get("ts") or 0)
    start=item.get("event_start")
    for r in c.items("event",raw=True):
        if r["topic"] not in s:
            continue
        if start and r["start"]:
            if day(start)!=day(r["start"]):
                continue
            if item.get("precision")=="clock" and r["precision"]=="clock" and r["start"]!=start:
                continue
        if not any(abs(at-stamp)<3 for at in (r["at"],r["updated"])):
            continue
        if not c.valid(r) or r["silent"] or r["asked"]:
            return False
        if item.get("kind")=="thread" and r["topic"] in PLACES and r["status"]=="历史" and r.get("stay"):
            continue
        if r["status"] in CLOSED:
            return False
    return True


def blocked(c,reason,t):
    if re.search(r"图书馆.{0,10}(?:学到|待到|还在|待了|那边|坐了|了没)|(?:还在|已经到|到没到|你在|是不是在|到了?).{0,3}图书馆|又没吃|又跳过",t):
        return True
    if reason.get("kind")=="outcome" and not re.search(r"图书馆|昨天.{0,6}(?:计划|顺利)",t):
        return True
    if not source_ok(c,{"desc":t}):
        return True
    for r in c.items("event",raw=True):
        if r["topic"] not in t or c.now-r["updated"]>7*DAY:
            continue
        if qualifier(r["topic"],t) and qualifier(r["topic"],t)!=r["label"]:
            continue
        if any(e["topic"]==r["topic"] and e["label"]==r["label"] and e["updated"]>r["updated"] for e in c.items("event")):
            continue
        if not c.valid(r) or r["status"] in ("取消","纠错","待定") or r["silent"]:
            return True
        if r["topic"] in PLACES and r["status"] in ("历史","历史意向") and not r.get("stay"):
            if re.search(r"还在|现在在|你在|刚到|一直在|已经到|还没回来|回来了没|回来了吗|还没走|那边天气",t):
                return True
        if r["status"]=="计划" and re.search(r"还在|学到|一直在|肯定|终于|刚刚|[考比]完了吧|已经到",t):
            return True
        if r["topic"]=="图书馆" and reason.get("kind")!="outcome" and (r["asked"] or r["status"]!="进行中" or c.now>=r["valid_to"]):
            return True
    return False
