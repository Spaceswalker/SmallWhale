# -*- coding: utf-8 -*-
"""偷看一眼他在干什么（只读、只看当前窗口标题与进程名，不读历史/不看 cookie）。

产出一份"人话级别"的快照，供上层决定要不要关心/催睡。
"""
import re
import subprocess
import time

PS = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "SilentlyContinue"
Add-Type -AssemblyName System.Windows.Forms
$sig = @"
using System;
using System.Runtime.InteropServices;
public class W {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, System.Text.StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool GetLastInputInfo(ref LASTINPUTINFO l);
  [StructLayout(LayoutKind.Sequential)] public struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
}
"@
Add-Type -TypeDefinition $sig
$h = [W]::GetForegroundWindow()
$sb = New-Object System.Text.StringBuilder 512
[void][W]::GetWindowText($h, $sb, 512)
$fg = $sb.ToString()
$li = New-Object W+LASTINPUTINFO
$li.cbSize = [System.Runtime.InteropServices.Marshal]::SizeOf($li)
[void][W]::GetLastInputInfo([ref]$li)
$idle = [int]((([Environment]::TickCount - [int64]$li.dwTime) / 1000) % 2147483)
$procs = Get-Process | Where-Object { $_.MainWindowTitle -ne "" } |
  Select-Object -First 40 ProcessName, MainWindowTitle |
  ForEach-Object { "$($_.ProcessName):::$($_.MainWindowTitle)" }
"FOREGROUND:::$fg"
"IDLE:::$idle"
$procs | ForEach-Object { "PROC:::$_" }
"""


def _ps():
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", PS],
                         capture_output=True, timeout=25)
    raw = out.stdout or b""
    for enc in ("utf-8", "gbk"):
        try:
            cand = raw.decode(enc)
        except Exception:
            continue
        if "FOREGROUND:::" in cand:
            return cand
    return raw.decode("utf-8", errors="replace")


# —— 归类 ——
GAME = re.compile(r"(原神|Genshin|崩坏|星穹|鸣潮|Wuthering|英雄联盟|LeagueClient|LOL|Steam|steamwebhelper|"
                  r"永劫|Elden|黑神话|Minecraft|我的世界|CSGO|cs2|Valorant|Apex|幻兽帕鲁|Palworld|"
                  r"燕云|逆水寒|剑网|FFXIV|最终幻想|巫师|赛博朋克|Cyberpunk|DOTA|dota2|炉石|Hearthstone|"
                  r"星露谷|Stardew|泰拉瑞亚|Terraria|守望先锋|Overwatch|三角洲|孤岛|使命召唤|Call of Duty)", re.I)
VIDEO = re.compile(r"(哔哩哔哩|bilibili|YouTube|抖音|douyin|爱奇艺|优酷|腾讯视频|Netflix|直播|斗鱼|虎牙|"
                   r"西瓜视频|快手|Twitch)", re.I)
WORK = re.compile(r"(Visual Studio|Code|PyCharm|IntelliJ|IDEA|CLion|Goland|WebStorm|Cursor|"
                  r"Word|Excel|PowerPoint|WPS|Typora|Obsidian|Notepad|记事本|"
                  r"WindowsTerminal|powershell|cmd\.exe|终端|Terminal|"
                  r"DeepSeek Harness|Chrome.*DevTools|Jupyter|Vivado|MATLAB|Keil|Altium)", re.I)
SOCIAL = re.compile(r"(QQ|微信|WeChat|Telegram|Discord|飞书|钉钉|Slack)", re.I)


def snapshot():
    txt = _ps()
    fg, idle, procs = "", -1, []
    for line in txt.splitlines():
        if line.startswith("FOREGROUND:::"):
            fg = line[len("FOREGROUND:::"):].strip()
        elif line.startswith("IDLE:::"):
            try:
                idle = int(line[len("IDLE:::"):].strip())
            except Exception:
                idle = -1
        elif line.startswith("PROC:::"):
            body = line[len("PROC:::"):]
            name, _, title = body.partition(":::")
            procs.append({"app": name.strip(), "title": title.strip()})
    return {"fg": fg, "idle": idle, "procs": procs, "ts": time.time()}


BROWSER = re.compile(r"(Edge|Chrome|Firefox|Brave|Opera|Safari)", re.I)


def classify(snap):
    """返回 (kind, human, detail)。kind ∈ gaming/video/browsing/work/social/idle/away"""
    fg = snap.get("fg") or ""
    idle = snap.get("idle", -1)
    procs = snap.get("procs") or []
    fg_proc = None
    for p in procs:
        if p.get("title") and (p["title"] == fg or fg.endswith(p["title"])):
            fg_proc = p
            break
    app = (fg_proc or {}).get("app", "")
    head = (app + " " + fg)[:200]

    if idle >= 15 * 60:
        return "away", "好像人不在电脑前", "空闲超过 15 分钟"
    if idle >= 5 * 60:
        return "idle", "好像没在动电脑", "空闲 %d 分钟" % (idle // 60)

    m = GAME.search(head)
    if m:
        return "gaming", "在玩游戏", "游戏：%s" % m.group(0)
    if BROWSER.search(fg):
        m = VIDEO.search(fg)
        if m:
            return "video", "在看视频", "视频站：%s" % m.group(0)
        return "browsing", "在刷网页", "浏览器：%s" % fg.split(" - ")[0][:36]
    m = WORK.search(head)
    if m:
        return "work", "在忙正事", "前台应用：%s" % m.group(0)
    if SOCIAL.search(head):
        return "social", "在跟人聊天", "前台：%s" % fg[:40]
    return "idle", "在电脑前但没干什么特别的", "前台：%s" % (fg[:40] or "桌面")


# —— PET3:peekhint 一句"我看到你在…"的人话，供关心/催睡用 ——
def peek_hint(snap=None):
    """返回 dict(kind, human, detail, line)。line 是可直接塞进提示词的一句话。"""
    s = snap if snap is not None else snapshot()
    kind, human, detail = classify(s)
    lines = {
        "gaming": "他现在正开着游戏，屏幕上就是游戏的画面。",
        "video": "他现在正看视频（屏幕上是视频站），估计在看视频。",
        "browsing": "他现在在浏览器里刷网页。",
        "work": "他现在在忙正事（工作/代码/文档），不是闲着。",
        "social": "他现在在跟别人聊天。",
        "idle": "他人在电脑前，但没在干什么。",
        "away": "他好像离开电脑了，鼠标键盘很久没动。",
    }
    return {"kind": kind, "human": human, "detail": detail, "line": lines.get(kind, "")}


if __name__ == "__main__":
    import json
    s = snapshot()
    print(json.dumps({"classify": classify(s), "fg": s["fg"], "idle": s["idle"],
                      "top": [p["title"][:40] for p in s["procs"][:8]]}, ensure_ascii=False, indent=1))
