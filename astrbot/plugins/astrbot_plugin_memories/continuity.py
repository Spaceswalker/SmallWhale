# 出处：本项目新增文件（XiaoJing contributors 原创，MIT License，见仓库根目录 LICENSE）
# 随 astrbot_plugin_memories 插件发布；原插件为 若剑清 v0.5.1（MIT，许可见同目录 LICENSE）。
# 转发或改编请保留本声明与出处；第三方思路见 THIRD-PARTY.md。

"""Bounded, per-instance derivatives of owner private messages. No scheduler or model."""
from __future__ import annotations
import datetime as dt
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid

from . import companion as CP

FEATURES = ["life_events","listening","stories"]
DAY = 86400
LIMIT = 512 * 1024
CAP = {"event":48, "interest":24, "memory":24, "feeling":6, "rule":10,
       "boundary":6, "story":24, "open":6, "idea":12, "signal":10}
SENSITIVE = re.compile(r"隐私|保密|秘密|不想提|不能说|别提|别问|密码|验证码|身份证|住址|银行卡|医院|病历|前任|前女友|分手|自残|自杀|转账|生理期|https?://|\d{6,}")
LOW = {"plain","mood","time","topic","state","anniversary","flashback","idle","miss","peek"}


def key(value):
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def day(ts):
    return dt.date.fromtimestamp(ts)


def number(n):
    return isinstance(n,(int,float)) and math.isfinite(n) and 0 <= n < 32503680000


def message_id(event):
    raw = getattr(getattr(event, "message_obj", None), "message_id", None)
    return str(raw or getattr(event, "message_id", "") or "")[:96]


class Context:
    def __init__(self, book, now, rows, owner, sess, mid="", msg=""):
        self.book, self.now, self.mid, self.msg = book, now, mid, msg
        self.sess = sess
        self.refs = {str(r.get("id")):r for r in rows if r.get("owner")==owner
                     and r.get("origin")=="archive" and r.get("kind")=="对话"
                     and str(r.get("body","")).startswith("我：") and r.get("id")
                     and "s:"+sess in (r.get("tags") or [])
                     and (not book.get("platform") or book["platform"] in r["tags"]
                          or not {"webchat","qq","aiocqhttp","onebot","onebot11"}.intersection(r["tags"]))}

    def live(self, proof):
        return bool(proof.get("message") or proof.get("mid")) and (
            not proof.get("mid") or proof["mid"] in self.refs)

    def valid(self, rec):
        return rec["until"]>self.now>=rec["updated"] and self.live(rec["proof"][-1])

    def items(self, kind, *, raw=False):
        return [r for r in reversed(self.book["records"]) if r["kind"]==kind
                and r["until"]>self.now>=r["updated"] and (raw or self.valid(r))]

    def find(self, kind, topic, **kw):
        return next((r for r in self.items(kind,**kw) if r["topic"]==topic),None)

    def write(self, kind, topic, status, summary, days, rec=None, **fields):
        rows=self.book["records"]
        if rec is None:
            rec=dict(id=uuid.uuid4().hex,kind=kind,topic=topic[:48],at=self.now,proof=[],asked=0)
        else:
            rows.remove(rec)
        rec.update(status=status,updated=self.now,until=self.now+days*DAY,**fields)
        proof=dict(at=self.now,mid=self.mid,message=self.msg,status=status,summary=summary[:80])
        rec["proof"]=(rec["proof"]+[proof])[-10:]
        rows.append(rec)
        return rec

    def offer(self, rec, desc, priority, tag):
        return dict(reason="continuation",kind=tag,tag=tag,desc=desc,link=rec["id"],
                    link_at=rec["updated"],priority=priority,mid=rec["proof"][-1]["mid"])

    def pending(self, data, rec, kinds):
        return [p for p in data.get("pending",[]) if p.get("kind") in kinds
                and (abs(float(p.get("at") or 0)-rec["at"])<2 or
                     rec["topic"] in str(p.get("text") or "") and
                     rec["at"]-60 <= float(p.get("at") or 0) <= rec["updated"]+60)]


class Continuity:
    """All hook calls are synchronous. A per-instance lock serializes commits."""
    def __init__(self, folder, owner, store, features=FEATURES):
        self.path=Path(folder)/"companion_links.json"
        self.owner,self.store=owner,store
        self.lock=threading.RLock()
        self.features=[importlib.import_module("."+name,__package__) for name in features]
        self.data={"version":1,"books":{},"active":""}
        self.fault=False
        self.dirty=False
        if self.path.exists():
            try:
                if self.path.stat().st_size>LIMIT:
                    raise ValueError()
                obj=json.loads(self.path.read_bytes())
                if obj["version"]!=1 or len(obj["books"])>4 or not isinstance(obj["active"],str):
                    raise ValueError()
                for b in obj["books"].values():
                    if not isinstance(b["session"],str) or not number(b["last"]) or len(b["records"])>sum(CAP.values()):
                        raise ValueError()
                    if not isinstance(b["seen"],list) or len(b["seen"])>96:
                        raise ValueError()
                    for r in b["records"]:
                        if r["kind"] not in CAP or not all(isinstance(r[k],str) for k in ("id","topic","status")):
                            raise ValueError()
                        if not all(number(r[k]) for k in ("at","updated","until","asked")) or not 0<len(r["proof"])<=10:
                            raise ValueError()
                        if r["kind"]=="event" and (not all(number(r[k]) for k in ("valid_to","start","end"))
                                or not all(isinstance(r[k],str) for k in ("label","precision","parent"))
                                or not isinstance(r["silent"],bool)):
                            raise ValueError()
                        if r["kind"]=="feeling" and r["strength"] not in (1,2,3):
                            raise ValueError()
                        if r["kind"]=="story" and (not isinstance(r["category"],str) or not isinstance(r["tags"],list)
                                or not all(isinstance(t,str) for t in r["tags"])):
                            raise ValueError()
                        if r["kind"]=="idea" and not isinstance(r["interest"],str):
                            raise ValueError()
                        if not all(number(r.get(k,0)) for k in ("reserved","recalled")):
                            raise ValueError()
                        for e in r["proof"]:
                            if not number(e["at"]) or not all(isinstance(e[k],str) for k in ("mid","message","summary","status")):
                                raise ValueError()
                self.data=obj
            except Exception:
                self.fault=True  # Leave an unreadable or newer state intact.

    def save(self):
        self.dirty=True
        temp=None
        try:
            raw=json.dumps(self.data,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
            while len(raw)>LIMIT:
                oldest=min((r["updated"],k,i) for k,b in self.data["books"].items()
                           for i,r in enumerate(b["records"]) if r["kind"] not in ("boundary","rule"))
                self.data["books"][oldest[1]]["records"].pop(oldest[2])
                raw=json.dumps(self.data,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
            with tempfile.NamedTemporaryFile(dir=self.path.parent,delete=False,prefix=".links-") as stream:
                temp=Path(stream.name)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp,self.path)
            self.dirty=False
            return True
        except Exception:
            return False
        finally:
            if temp:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def observe(self, platform, sess, event, text, now, memory):
        if not sess or self.fault or not number(now):
            return
        with self.lock:
            try:
                text=CP._plain(text)
                scope=key(platform+"|"+sess)
                books=self.data["books"]
                b=books.setdefault(scope,dict(session=sess,platform=platform,last=0,records=[],seen=[]))
                mid=str((memory or {}).get("id") or "")
                msg=message_id(event)
                uid=key(msg) if msg else ""
                if now < b["last"] or (uid and uid in b["seen"]):
                    return
                if uid:
                    b["seen"]=(b["seen"]+[uid])[-96:]
                b["last"]=now
                b["revision"]=uuid.uuid4().hex
                if platform in ("aiocqhttp","qq","onebot","onebot11"):
                    self.data["active"]=scope
                while len(books)>4:
                    oldest=min((v["last"],k) for k,v in books.items() if k!=scope)
                    del books[oldest[1]]
                b["records"]=[r for r in b["records"] if r["until"]>now]
                ctx=Context(b,now,self.store.all(),self.owner,sess,mid,msg)
                for mod in self.features:
                    if text and (msg or mid):
                        mod.observe(ctx,text)
                counts={}
                keep=[]
                for r in reversed(b["records"]):
                    group=r["kind"]
                    counts[group]=counts.get(group,0)+1
                    if counts[group]<=CAP[group]:
                        keep.append(r)
                b["records"]=keep[::-1]
                self.save()
            except Exception:
                self.fault=True

    def context(self, now, scope=None, rows=None):
        if self.fault:
            return
        b=self.data["books"].get(self.data["active"] if scope is None else scope)
        if b and b["last"]<=now:
            return Context(b,now,self.store.all() if rows is None else rows,self.owner,b["session"])

    def needs_room(self, text):
        """只依据当轮意图解除字数限制。偏好和普通回忆本身不改变短句概率。"""
        if self.fault:
            return False
        return any(hasattr(m,"mode") and m.mode(text) in ("求助","倾诉","转移","安静")
                   for m in self.features)

    def reply(self, platform, sess, text, now, default):
        extra=self.hint(platform,sess,text,now)
        if not extra:
            return default
        for m in self.features:
            if hasattr(m,"mode") and m.mode(text) in ("求助","轻诉","转移","安静"):
                return extra
        return (extra+" "+default).strip()

    def hint(self, platform, sess, text, now):
        try:
            ctx=self.context(now,key(platform+"|"+sess))
            if not ctx:
                return ""
            return " ".join(x for mod in self.features if (x:=mod.hint(ctx,text)))[:480]
        except Exception:
            return ""

    def noted(self, platform, sess, text, hint_text, now):
        if "用户当时说过「" not in hint_text:
            return
        with self.lock:
            try:
                ctx=self.context(now,key(platform+"|"+sess))
                if ctx and any(hasattr(m,"noted") and m.noted(ctx,text,hint_text) for m in self.features):
                    self.save()
            except Exception:
                return

    def pause(self, now, recent, last_chat):
        try:
            ctx=self.context(now,rows=[])
            return bool(ctx and any(hasattr(m,"pause") and m.pause(ctx,recent,last_chat) for m in self.features))
        except Exception:
            return False

    def checker(self, now, rows):
        try:
            ctx=self.context(now,rows=rows)
            if not ctx:
                return lambda item: True
            return lambda item: self.allow(item,now,ctx)
        except Exception:
            return lambda item: False

    def allow(self, item, now, ctx=None):
        try:
            ctx=ctx or self.context(now)
            return not ctx or all(not hasattr(m,"allow") or m.allow(ctx,item) for m in self.features)
        except Exception:
            return False

    def choose(self, reason, data, now, rows):
        if not reason or reason.get("reason")=="appt":
            return reason
        try:
            ctx=self.context(now,rows=rows)
            if not ctx:
                return reason
            if reason.get("reason") in LOW and not self.dirty and 9<=dt.datetime.fromtimestamp(now).hour<22:
                offers=[o for m in self.features for o in m.offers(ctx,data)
                        if o["kind"]!="thought" or reason.get("reason") in ("mood","time")]
                if offers:
                    reason=min(offers,key=lambda o:o["priority"])
            if not all(
                not hasattr(m,"source_ok") or m.source_ok(ctx,reason) for m in self.features):
                return None
            if (reason.get("item") or {}).get("kind") in ("care","emo"):
                for m in self.features:
                    if hasattr(m,"linked"):
                        r=m.linked(ctx,reason["item"])
                        if r:
                            reason=dict(reason,desc="他之前提过"+r["topic"]+"。可以轻声问是否好些，别假定还难受。",link=r["id"],link_at=r["updated"])
            extra=" ".join(m.guide(ctx) for m in self.features if hasattr(m,"guide"))
            return dict(reason,revision=ctx.book.get("revision"),desc=str(reason.get("desc",""))+(" "+extra[:240] if extra.strip() else ""))
        except Exception:
            return reason

    def blocked(self, reason, text, now):
        if reason.get("reason")=="appt":
            return ""
        try:
            ctx=self.context(now)
            if not ctx:
                return "stale-link" if reason.get("link") else ""
            if reason.get("revision") and reason["revision"]!=ctx.book.get("revision"):
                return "stale-turn"
            if any(hasattr(m,"pause") and m.pause(ctx,[],0) for m in self.features):
                return "quiet-boundary"
            if reason.get("link"):
                hit=next((r for r in ctx.book["records"] if r["id"]==reason["link"]),None)
                if (not hit or not ctx.valid(hit) or hit["asked"] or hit.get("reserved")
                    or hit["updated"]!=reason["link_at"] or self.dirty):
                    return "stale-link"
            for m in self.features:
                if m.blocked(ctx,reason,text):
                    return m.__name__.split(".")[-1]
        except Exception:
            return "link-error"
        return ""

    def reserve(self, reason, now):
        if not reason.get("link"):
            return True
        with self.lock:
            try:
                ctx=self.context(now)
                if self.dirty or reason.get("revision")!=ctx.book.get("revision"):
                    return False
                for r in ctx.book["records"]:
                    if (r["id"]==reason["link"] and ctx.valid(r) and not r["asked"]
                        and not r.get("reserved") and r["updated"]==reason["link_at"]):
                        r["reserved"]=now
                        if self.save():
                            return True
                        # 预留落盘失败时没有发送，不能把内存中的占位留到下次保存。
                        r.pop("reserved",None)
                        return False
            except Exception:
                pass
            return False

    def result(self, reason, outcome, now, *, receipt=None):
        """只在确认未发送时释放重试资格。状态文件写失败不能证明 QQ 发送失败。"""
        if outcome not in ("sent","unknown","failed"):
            qr=receipt if isinstance(receipt,dict) else {}
            if qr.get("ok") or qr.get("status")=="sent":
                outcome="sent"
            elif qr.get("status") in ("failed","permanent"):
                outcome="failed"
            else:
                outcome="unknown"
        if not reason.get("link") and reason.get("kind") not in ("care","emo","thread","promise","plan"):
            return
        with self.lock:
            try:
                scope=None
                if reason.get("link"):
                    # await 期间可能切换了活动会话，只结算来源会话。
                    scope=next((k for k,b in self.data["books"].items()
                                if any(r["id"]==reason["link"] for r in b["records"])),None)
                    if scope is None:
                        return
                ctx=self.context(now,scope,rows=[])
                if not ctx:
                    return
                changed=False
                for r in ctx.book["records"]:
                    if r["id"]==reason.get("link"):
                        if outcome in ("sent","unknown"):
                            r["asked"]=now
                        r.pop("reserved",None)
                        changed=True
                if outcome in ("sent","unknown"):
                    for m in self.features:
                        if hasattr(m,"sent"):
                            changed=m.sent(ctx,reason) or changed
                if changed:
                    self.save()
            except Exception:
                self.fault=True
