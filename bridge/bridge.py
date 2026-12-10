# -*- coding: utf-8 -*-
"""dsh-bridge：给聊天机器人用的本地任务桥（阶段一：只读）。

HTTP（只监听 127.0.0.1）：
  POST /run      {"text": "...", "user_id": "..."} -> {"ok":true,"job_id":"..."}
  GET  /job/<id> -> {"status":"queued|running|done|error","text":"...","ms":123,"error":""}
  POST /cancel/<id>
  GET  /jobs?n=10
  GET  /health   -> {"ok":true,"queue":0}

任务串行执行（一次只跑一个 DSH），避免抢内存；结果写 audit.jsonl。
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


def _audit(rec):
    try:
        with open(AUDIT, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _worker():
    while True:
        job_id = _q.get()
        with _lock:
            job = _jobs.get(job_id)
        if not job or job.get("status") == "cancelled":
            continue
        job["status"] = "running"
        job["started"] = time.time()
        try:
            res = runner.run_task(job["text"], timeout=180, approved=bool(job.get("approved")))
        except Exception as exc:
            res = {"ok": False, "text": "", "ms": 0, "usage": {}, "error": "worker:%s" % exc, "backup": ""}
        with _lock:
            job.update({
                "status": "done" if res.get("ok") else "error",
                "text": runner.tidy(res.get("text", "")),
                "ms": res.get("ms", 0),
                "error": res.get("error", ""),
                "usage": res.get("usage", {}),
                "backup": res.get("backup", ""),
                "finished": time.time(),
            })
            snap = dict(job)
        try:
            runner.append_note(job.get("text", ""), snap.get("text", ""), snap["status"] == "done")
        except Exception:
            pass
        _audit({"ts": int(time.time()), "job_id": job_id, "user": job.get("user", ""),
                "text": job.get("text", ""), "ok": snap["status"] == "done",
                "ms": snap["ms"], "error": snap.get("error", ""),
                "approved": snap.get("approved", False), "backup": snap.get("backup", ""),
                "result": (snap.get("text") or "")[:300]})


class Handler(BaseHTTPRequestHandler):
    server_version = "dsh-bridge/0.1"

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
                                                     "text": (j.get("text") or "")[:60]} for j in items]})
        if p.startswith("/job/"):
            jid = p[5:]
            with _lock:
                job = _jobs.get(jid)
            if not job:
                return self._send({"ok": False, "error": "not_found"}, 404)
            return self._send({"ok": True, "status": job["status"], "text": job.get("text", ""),
                               "ms": job.get("ms", 0), "error": job.get("error", "")})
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
                _jobs[jid] = {"id": jid, "text": text, "user": str(b.get("user_id") or ""), "approved": bool(b.get("approved")),
                              "status": "queued", "created": time.time(), "text_out": "", "ms": 0, "error": ""}
                if len(_jobs) > 200:
                    for k in [k for k, v in _jobs.items() if v.get("status") in ("done", "error")][:80]:
                        _jobs.pop(k, None)
            _q.put(jid)
            return self._send({"ok": True, "job_id": jid})
        if p.startswith("/cancel/"):
            jid = p[8:]
            with _lock:
                job = _jobs.get(jid)
                if job and job.get("status") in ("queued", "running"):
                    job["status"] = "cancelled"
            return self._send({"ok": True})
        return self._send({"ok": False, "error": "bad_path"}, 404)


def main():
    threading.Thread(target=_worker, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print("dsh-bridge listening on 127.0.0.1:%d" % PORT, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
