# -*- coding: utf-8 -*-
"""dsh-bridge：给聊天机器人用的本地任务桥（阶段一：只读）。

HTTP（只监听 127.0.0.1）：
  POST /run      {"text": "...", "user_id": "..."} -> {"ok":true,"job_id":"..."}
  GET  /job/<id> -> {"status":"queued|running|cancelling|done|error|cancelled","text":"...","result":"...","request":"...","ms":123,"error":"","finished":0,"cancel_requested":false}
  POST /cancel/<id>
  GET  /jobs?n=10
  GET  /health   -> {"ok":true,"queue":0}

任务串行执行（一次只跑一个 DSH），避免抢内存；结果写 audit.jsonl。
请求与结果分开保存：request 是原文，result/text 是结果，text 仅为兼容旧插件保留。
"""
import json
import os
import queue
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import runner

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 62950
AUDIT = os.path.join(HERE, "audit.jsonl")

_jobs = {}
_lock = threading.Lock()
_q = queue.Queue()
TERMINAL = ("done", "error", "cancelled")


def _audit(rec):
    try:
        try:
            if os.path.exists(AUDIT):
                st = os.stat(AUDIT)
                day = time.strftime("%Y%m%d", time.localtime(st.st_mtime))
                today = time.strftime("%Y%m%d")
                if day != today or st.st_size >= 2 * 1024 * 1024:
                    dst = AUDIT + "." + day
                    if os.path.exists(dst):
                        dst = dst + time.strftime("%H%M%S", time.localtime(st.st_mtime))
                    os.replace(AUDIT, dst)
        except Exception:
            pass
        with open(AUDIT, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _h_short(v):
    try:
        import hashlib
        return "u" + hashlib.sha1(str(v or "").encode("utf-8")).hexdigest()[:10]
    except Exception:
        return "u"


def _public(job):
    return {
        "ok": True,
        "id": job.get("id", ""),
        "status": job.get("status", ""),
        "request": job.get("request", ""),
        "text": job.get("result", ""),
        "result": job.get("result", ""),
        "ms": job.get("ms", 0),
        "error": job.get("error", ""),
        "approved": bool(job.get("approved")),
        "backup": job.get("backup", ""),
        "created": job.get("created", 0),
        "started": job.get("started", 0),
        "finished": job.get("finished", 0),
        "cancel_requested": bool(job.get("cancel_requested")),
        "cancel_requested_at": job.get("cancel_requested_at", 0),
        "outcome": job.get("outcome", ""),
    }


def _finish_job_locked(job, res):
    """任务结束后写回真实结果。取消请求只作为标记保留，不覆盖已经发生的执行结果。"""
    result = runner.tidy(res.get("text", ""))
    err = str(res.get("error", "") or "")
    was_cancel_req = bool(job.get("cancel_requested"))
    cancelled = bool(res.get("cancelled")) or err.strip().lower() in ("cancelled", "canceled")
    job.update({
        "result": result,
        "text": result,
        "ms": res.get("ms", 0),
        "error": err,
        "usage": res.get("usage", {}),
        "backup": res.get("backup", ""),
    })
    if cancelled:
        job["status"] = "cancelled"
        job["outcome"] = "cancelled_while_running" if was_cancel_req else "cancelled"
    else:
        job["status"] = "done" if res.get("ok") else "error"
        job["outcome"] = "completed_after_cancel_request" if was_cancel_req else ("ok" if res.get("ok") else "error")
    job["finished"] = time.time()


def _request_cancel(jid):
    """返回 (http_code, payload)。排队中直接取消；执行中只标记请求取消，等真实结果。"""
    with _lock:
        job = _jobs.get(jid)
        if not job:
            return 404, {"ok": False, "error": "not_found"}
        st = job.get("status")
        if st in TERMINAL:
            return 200, {"ok": True, "job_id": jid, "status": st, "changed": False}
        now = time.time()
        job["cancel_requested"] = True
        if not job.get("cancel_requested_at"):
            job["cancel_requested_at"] = now
        if st == "queued":
            job["status"] = "cancelled"
            job["outcome"] = "cancelled_before_start"
            job["finished"] = job.get("finished") or now
            return 200, {"ok": True, "job_id": jid, "status": "cancelled", "changed": True}
        if st == "cancelling":
            return 200, {"ok": True, "job_id": jid, "status": "cancelling", "changed": False}
        job["status"] = "cancelling"
        return 200, {"ok": True, "job_id": jid, "status": "cancelling", "changed": True}


def _process_job(job_id):
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        if job.get("status") != "queued":
            return None
        if job.get("cancel_requested"):
            job["status"] = "cancelled"
            job["outcome"] = "cancelled_before_start"
            job["finished"] = job.get("finished") or time.time()
            return _public(job)
        job["status"] = "running"
        job["started"] = time.time()
        request = job.get("request") or ""
        approved = bool(job.get("approved"))
    try:
        res = runner.run_task(request, timeout=180, approved=approved)
    except Exception as exc:
        res = {"ok": False, "text": "", "ms": 0, "usage": {}, "error": "worker:%s" % exc, "backup": ""}
    with _lock:
        job = _jobs.get(job_id) or {}
        _finish_job_locked(job, res)
        snap = _public(job)
    try:
        runner.append_note(request, snap.get("result", ""), snap["status"] == "done")
    except Exception:
        pass
    _audit({"ts": int(time.time()), "job_id": job_id, "user_hash": _h_short(job.get("user", "")),
            "request_len": len(request or ""), "ok": snap["status"] == "done",
            "status": snap["status"], "ms": snap.get("ms"), "error": snap.get("error", ""),
            "approved": snap.get("approved", False), "backup": snap.get("backup", ""),
            "result_len": len(snap.get("result") or "")})
    return snap


def _worker():
    while True:
        job_id = _q.get()
        try:
            _process_job(job_id)
        except Exception:
            pass


class Handler(BaseHTTPRequestHandler):
    server_version = "dsh-bridge/0.2"

    def log_message(self, fmt, *args):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/health":
            return self._send({"ok": True, "queue": _q.qsize(), "jobs": len(_jobs)})
        if p == "/jobs":
            with _lock:
                items = sorted(_jobs.values(), key=lambda j: j.get("created", 0), reverse=True)[:10]
            return self._send({"ok": True, "items": [{"id": j["id"], "status": j["status"],
                                                     "request": (j.get("request") or "")[:60],
                                                     "text": (j.get("result") or "")[:60]} for j in items]})
        if p.startswith("/job/"):
            jid = p[5:]
            with _lock:
                job = _jobs.get(jid)
                snap = _public(job) if job else None
            if not snap:
                return self._send({"ok": False, "error": "not_found"}, 404)
            return self._send(snap)
        if p == "/peek":
            # PET3:peekask —— 她"看一眼"用：只给前台窗口名/键鼠空闲，不涉及内容
            try:
                from peek import peek_hint
                info = peek_hint()
            except Exception as exc:
                return self._send({"ok": False, "error": str(exc)[:120]}, 500)
            out = {"ok": True}
            out.update(info or {})
            return self._send(out)
        return self._send({"ok": False, "error": "bad_path"}, 404)

    def do_POST(self):
        p = self.path.split("?")[0]
        if p == "/run":
            b = self._body()
            text = (b.get("text") or "").strip()
            if len(text) < 3:
                return self._send({"ok": False, "error": "empty"}, 400)
            jid = uuid.uuid4().hex[:12]
            with _lock:
                _jobs[jid] = {"id": jid, "request": text, "text": "", "result": "",
                              "user": str(b.get("user_id") or ""), "approved": bool(b.get("approved")),
                              "status": "queued", "created": time.time(), "ms": 0, "error": "",
                              "started": 0, "finished": 0, "cancel_requested": False}
                if len(_jobs) > 200:
                    for k in [k for k, v in _jobs.items() if v.get("status") in TERMINAL][:80]:
                        _jobs.pop(k, None)
            _q.put(jid)
            return self._send({"ok": True, "job_id": jid})
        if p.startswith("/cancel/"):
            jid = p[8:]
            code, payload = _request_cancel(jid)
            return self._send(payload, code)
        return self._send({"ok": False, "error": "bad_path"}, 404)


def main():
    threading.Thread(target=_worker, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print("dsh-bridge listening on 127.0.0.1:%d" % PORT, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
