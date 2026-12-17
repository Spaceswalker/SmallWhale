# -*- coding: utf-8 -*-
"""把一条任务交给 headless DSH 执行。

两档：
  * 只读档（默认）：提示词 + 写意图拦截 + read-only 权限，物理上不能写。
  * 写档（approved=True）：两段式 —— 先让 DSH 出"要动哪些文件"的计划（只读），
    桥这边把已存在的文件逐个备份到 _backup/auto/<时间戳>/，再用 workspace-write 执行。
永久拒绝：注册表 / 服务 / 计划任务 / 装卸载 / 磁盘操作 / 任何删除。
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DSH_EXE = r"D:\DeepSeekHarness\DeepSeek Harness.exe"
DSH_CLI = r"D:\DeepSeekHarness\resources\app.asar\dsh\node_modules\@deepseek-ai\dsh-desktop-host\lib\cli.js"
CRED = os.path.expanduser(r"~\.dsh\.credentials.yaml")
RUN_ROOT = os.environ.get("XIAOJING_HOME", os.getcwd())
NOTES = os.path.join(HERE, "notes.md")

# 整台电脑：所有盘都能读写（仍受下面 SYSTEM_DENY 与 DANGER 限制）
ALLOWED_ROOTS = [a + ":\\" for a in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(a + ":\\")]
SYSTEM_DENY = [
    r"C:\Windows",
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    r"C:\ProgramData",
    r"C:\$Recycle.Bin",
    r"C:\System Volume Information",
    r"C:\Recovery",
    r"C:\Boot",
    r"D:\$Recycle.Bin",
]
BACKUP_ROOT = os.path.join(os.environ.get("XIAOJING_HOME", os.getcwd()), "_backup", "auto")
MAX_FILES = 80
MAX_BYTES = 200 * 1024 * 1024

DANGER = re.compile(
    r"(删除|删掉|删了|清空|移入回收站|rm\s+-rf|remove-item|\bdel\s|rd\s+/s|rmdir|"
    r"reg\s+(add|delete|import)|regedit|sc\s+(create|delete|config)|schtasks|"
    r"winget\s+(install|uninstall)|msiexec|uninstall|format\s+[a-z]:|diskpart|"
    r"shutdown|bcdedit|net\s+user|takeown|icacls|wmic\s+.*(delete|call))",
    re.I,
)
WRITE_HINT = re.compile(
    r"(新建|创建|写入|写进|保存到|存到|生成文件|修改|改掉|改成|替换|覆盖|追加|"
    r"移动|重命名|改名|复制到|下载到|解压到)",
    re.I,
)

NOTES_BLOCK = """【你最近做过的查询记录】
{notes}
（这次如果和上面重复，就别重做，直接说明已有的结论。）
"""

PROMPT_READ = r"""你是替用户查这台 Windows 电脑信息的只读助手。

硬性规则：
1. 只读：不许新建、修改、删除任何文件；不许安装程序、改配置、碰注册表和计划任务。
2. 必须真的用工具去查，不许凭印象编；查不到就直说没查到，并说清是哪一步失败（如权限被拒）。
3. 回复用简体中文，两三句话讲完结论；不要罗列命令、不要 Markdown、不要"好的"开头。
4. 路径写完整路径；数字给出具体值。

用户要查的：{task}
"""

PROMPT_PLAN = r"""你是一个"动手前的计划员"。用户同意让助手执行下面这项修改操作，但助手必须先列清楚要动哪些文件，用来备份。

任务：{task}

只做一件事：用只读工具查看现状，然后**只输出一个 JSON**，格式：
{{"summary": "一句话说明你要做什么", "paths": ["要新建或修改的文件的绝对路径", "移动/重命名要写源和目标的绝对路径"]}}

要求：
- 只列真正会被写入的绝对路径，不要列只读查看的；
- 不许执行任何写操作（现在还是只读阶段）；
- 允许的盘：{roots}；但 C:/Windows、C:/Program Files、C:/ProgramData 这些系统目录绝对不许写。
- 不确定就先查；确实查不到就输出 {{"summary": "无法定位目标文件", "paths": []}}。
"""

PROMPT_WRITE = r"""你在账号主的电脑上执行一个已经批准的文件操作。任务：{task}

要动手的文件清单（**可能包含尚不存在的新路径**：新建文件、改名后的目标名，本来就不存在，这是正常的）：
{paths}

规则：
1. 直接在清单里的路径上把这件事做完（改名就用 mv/ren，新建就直接写，修改就改内容）；
2. 不要因为"目标不存在""两处都对不上"就停下——你看到的是操作前状态；
3. 不许碰清单之外的任何文件，不许删除任何东西；
4. 做完用一两句中文说清：动了哪个文件、变成什么；不要贴代码、不要解释过程。
"""


def recent_notes(n=10):
    try:
        lines = [l.rstrip("\n") for l in open(NOTES, encoding="utf-8") if l.strip()]
    except FileNotFoundError:
        return []
    return lines[-n:]


def append_note(task, result, ok=True):
    _t = time.localtime()
    mark = "查" if ok else "没查成"
    task1 = re.sub(r"\s+", " ", (task or "")).strip()
    if len(task1) > 36:
        task1 = task1[:36].rstrip("，,、。 ；;") + "…"
    res1 = re.sub(r"\s+", " ", (result or "")).strip()
    m = min(len(task1), len(res1))
    k = 0
    while k < m and task1[k] == res1[k]:
        k += 1
    if k >= 8:
        res1 = res1[k:].lstrip("，,：:。；;、-—~～ 的")
    res1 = re.sub(r"^(我(已经)?(查过了|看了|确认过|确认了|数了)[，,：:]?|这里是?|结果(是)?[，,：:]?|答案(是)?[，,：:]?)\s*", "", res1)
    if not res1:
        res1 = (result or "")[:90]
    if len(res1) > 90:
        res1 = res1[:90].rstrip("，,、。 ；;") + "…"
    line = "%s | %s：%s → %s\n" % (time.strftime("%m-%d %H:%M", _t), mark, task1, res1)
    try:
        with open(NOTES, "a", encoding="utf-8") as f:
            f.write(line)
        _trim_notes()
    except Exception:
        pass


def _trim_notes(keep=120):
    try:
        lines = [l for l in open(NOTES, encoding="utf-8").read().splitlines() if l.strip()]
        if len(lines) > keep:
            with open(NOTES, "w", encoding="utf-8") as f:
                f.write("\n".join(lines[-keep:]) + "\n")
    except Exception:
        pass


def api_key():
    try:
        for line in open(CRED, encoding="utf-8"):
            if "DEEPSEEK_API_KEY" in line:
                return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return os.environ.get("DEEPSEEK_API_KEY", "")


def is_write(task):
    return bool(WRITE_HINT.search(task or ""))


def is_danger(task):
    return bool(DANGER.search(task or ""))


def _norm(p):
    return os.path.normcase(os.path.abspath(p)).rstrip("\\")


def under_denied(path):
    p = _norm(path)
    for d in SYSTEM_DENY:
        dd = _norm(d)
        if p == dd or p.startswith(dd + "\\"):
            return True
    return False


def under_allowed(path):
    p = _norm(path)
    if under_denied(p):
        return False
    for r in ALLOWED_ROOTS:
        rr = _norm(r)
        if p == rr or p.startswith(rr + "\\"):
            return True
    return False


def _dsh(prompt, mode, timeout, cwd=RUN_ROOT):
    """跑一次 headless DSH，返回 (final_text, usage, err, ms)。"""
    with tempfile.TemporaryDirectory() as td:
        of = os.path.join(td, "out.jsonl")
        ef = os.path.join(td, "err.txt")
        env = dict(os.environ)
        env["DEEPSEEK_API_KEY"] = api_key()
        env["ELECTRON_RUN_AS_NODE"] = "1"
        env["DSH_PERMISSION_MODE"] = mode
        t0 = time.time()
        try:
            with open(of, "wb") as fo, open(ef, "wb") as fe:
                subprocess.run(
                    [DSH_EXE, "--expose-internals", DSH_CLI, "headless", "--json", "-"],
                    input=prompt.encode("utf-8"), stdout=fo, stderr=fe,
                    timeout=timeout, env=env, cwd=cwd,
                )
        except subprocess.TimeoutExpired:
            return "", {}, "timeout", int((time.time() - t0) * 1000)
        except Exception as exc:
            return "", {}, "spawn:%s" % exc, int((time.time() - t0) * 1000)
        ms = int((time.time() - t0) * 1000)
        final, usage = "", {}
        try:
            for line in open(of, encoding="utf-8", errors="replace"):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if obj.get("type") == "final":
                    final = obj.get("text") or ""
                elif obj.get("type") == "status" and obj.get("usage"):
                    usage = obj.get("usage") or {}
        except FileNotFoundError:
            pass
        err = ""
        try:
            err = open(ef, encoding="utf-8", errors="replace").read()[-400:]
        except Exception:
            pass
        return final.strip(), usage, err.strip(), ms


FULLWIDTH = {"，": ",", "：": ":", "；": ";", "。": ".", "\u201c": '"', "\u201d": '"',
             "\uff08": "(", "\uff09": ")", "\u3001": ","}


def _parse_plan(text):
    """从模型输出里抠出 {"summary":..., "paths":[...]}；容忍全角标点与松散格式。"""
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    raw = m.group(0) if m else text
    fw = {"，": ",", "：": ":", "；": ";", "。": ".", "\u201c": '"', "\u201d": '"',
          "\uff08": "(", "\uff09": ")", "\u3001": ","}
    obj = None
    for cand in (raw, "".join(fw.get(ch, ch) for ch in raw)):
        try:
            obj = json.loads(cand)
            break
        except Exception:
            obj = None
    if isinstance(obj, dict):
        paths = [str(p).strip() for p in (obj.get("paths") or []) if str(p).strip()]
        if paths:
            return {"summary": str(obj.get("summary") or ""), "paths": paths}
    # 兜底：从文本里直接抠 Windows 路径
    cands = re.findall(r"[A-Za-z]:[\\/][^\s\"'<>|]+", text)
    out = []
    for c in cands:
        c = c.strip().rstrip(".,;:)]}\\")
        if len(c) > 3 and c not in out:
            out.append(c)
    if out:
        return {"summary": "", "paths": out}
    return None


def _backup(paths):
    """把已存在的目标文件复制到 BACKUP_ROOT/<ts>/ 下，返回 (ticket, backed, newfiles, err)。"""
    ts = time.strftime("%Y%m%d-%H%M%S")
    root = os.path.join(BACKUP_ROOT, ts)
    os.makedirs(root, exist_ok=True)
    backed, newfiles, total = [], [], 0
    for p in paths:
        ap = os.path.abspath(p)
        if not under_allowed(ap):
            return ts, backed, newfiles, "path_not_allowed:%s" % ap
        if not os.path.exists(ap):
            newfiles.append(ap)
            continue
        if os.path.isfile(ap):
            size = os.path.getsize(ap)
            total += size
            if total > MAX_BYTES:
                return ts, backed, newfiles, "too_big"
            dst = os.path.join(root, ap.replace(":", "").lstrip("\\"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(ap, dst)
            backed.append(ap)
        elif os.path.isdir(ap):
            for dirpath, _dn, fn in os.walk(ap):
                for f in fn:
                    src = os.path.join(dirpath, f)
                    size = os.path.getsize(src)
                    total += size
                    if total > MAX_BYTES:
                        return ts, backed, newfiles, "too_big"
                    rel = os.path.relpath(src, os.path.dirname(ap))
                    dst = os.path.join(root, os.path.abspath(ap).replace(":", "").lstrip("\\"), rel)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, dst)
                    backed.append(src)
        if len(backed) > MAX_FILES:
            return ts, backed, newfiles, "too_many_files"
    manifest = os.path.join(root, "_manifest.json")
    try:
        with open(manifest, "w", encoding="utf-8") as f:
            json.dump({"time": ts, "paths": paths, "backed": backed, "new": newfiles},
                      f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return ts, backed, newfiles, ""


def run_task(task, timeout=180, approved=False):
    """返回 dict(ok, text, ms, usage, error, backup)"""
    task = (task or "").strip()
    if not task:
        return {"ok": False, "text": "", "ms": 0, "usage": {}, "error": "empty_task", "backup": ""}
    if is_danger(task):
        return {"ok": False, "text": "", "ms": 0, "usage": {}, "error": "danger_refused", "backup": ""}
    notes = recent_notes(10)
    pre = NOTES_BLOCK.format(notes="\n".join(notes)) if notes else ""

    if not approved or not is_write(task):
        final, usage, err, ms = _dsh(pre + PROMPT_READ.format(task=task), "read-only", timeout)
        if not final:
            return {"ok": False, "text": "", "ms": ms, "usage": usage,
                    "error": "empty:" + err[-200:], "backup": ""}
        return {"ok": True, "text": final, "ms": ms, "usage": usage, "error": "", "backup": ""}

    roots = "、".join(ALLOWED_ROOTS)
    plan_txt, _, plan_err, ms1 = _dsh(PROMPT_PLAN.format(task=task, roots=roots), "read-only", timeout)
    plan = _parse_plan(plan_txt)
    if not plan or not plan.get("paths"):
        return {"ok": False, "text": "", "ms": ms1, "usage": {},
                "error": "plan_failed:" + ((plan_txt or plan_err or "")[-200:]), "backup": ""}
    ts, backed, newfiles, berr = _backup(plan["paths"])
    if berr:
        return {"ok": False, "text": "", "ms": ms1, "usage": {},
                "error": "backup_failed:%s" % berr, "backup": ts}
    p2 = PROMPT_WRITE.format(paths="\n".join(plan["paths"]), task=task)
    final, usage, err, ms2 = _dsh(p2, "danger-full-access", timeout)
    if not final:
        return {"ok": False, "text": "", "ms": ms1 + ms2, "usage": usage,
                "error": "empty:" + err[-200:], "backup": ts}
    tail = "（已备份 %d 个文件到 _backup/auto/%s）" % (len(backed), ts) if backed else ""
    return {"ok": True, "text": final + ("\n" + tail if tail else ""),
            "ms": ms1 + ms2, "usage": usage, "error": "", "backup": ts}


def tidy(text):
    t = (text or "").strip()
    t = re.sub(r"^(好的|好|收到)[，,。!！\s]*", "", t)
    t = re.sub(r"(我已完成|任务完成|以下是结果|综上|希望对你有帮助)[：:，,]?\s*", "", t)
    t = re.sub(r"\*\*|`", "", t)
    t = re.sub(r"\n{2,}", "\n", t).strip()
    return t
