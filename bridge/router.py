# -*- coding: utf-8 -*-
"""意图路由：判断"这句话是让机器人去做事"，还是只是在聊天。

阶段一规则：
  run     —— 明确的指派 + 可执行对象（文件/目录/代码/报错/日志/网页/这台电脑…）
  confirm —— 明确指派，但内容涉及写/删/装/改（阶段一不执行，只回一句等确认）
  danger  —— 删/卸载/注册表/格式化（拒绝执行）
  ask     —— 有"帮我/你去…"的指派口气，但缺动作词也缺对象（"帮我弄一下"）→ 先问一句
  chat    —— 其余全部当聊天，绝不打扰

用法：
    python router.py "帮我看看工作区最近改了什么"
    python router.py --test corpus.jsonl
"""
import json
import re
import sys

# —— 强指派（她被人明确使唤）——
_ASSIGN = re.compile(r"(帮我|给我|替我|麻烦你|你帮|你去|你去看|你去查|你看一下|你查一下|能不能帮我|可不可以帮我)")

# —— 动作词 ——
_ACT_READ = re.compile(r"(查|看|读|找|搜|翻|统计|列|整理|对比|检查|确认|打开|定位|分析|算|数一数|看一看|看一下|查一下|查查|读一下|搜一下)")
_ACT_WRITE = re.compile(r"(删|删除|清空|改一?下|改个?名字|改名|重命名|修改|改成|改成|替换|覆盖|写入|写进|写一?个|保存到|新建|创建|移动|复制到|安装|卸载|装一下|运行|执行|跑一下|跑个|重启|关闭|结束进程|kill|改配置|注册表|格式化)")

# —— 可执行对象 ——
_OBJ = re.compile(r"(文件|目录|文件夹|工作区|代码|脚本|报错|错误|日志|网页|网站|链接|这台|电脑|机器|磁盘|硬盘|内存|cpu|进程|端口|服务|配置|环境|依赖|包|仓库|项目|数据库|excel|word|pdf|图片|表格|ppt|文档|路径|文件大小|最后修改|多少行|桌面|快捷方式|\.exe|程序|软件|压缩包|截图|下载)")

# —— 明确不是任务（情绪/闲聊/关系）——
_EMO = re.compile(r"(想你|爱你|喜欢我|抱抱|亲亲|呜呜|好累|好烦|难过|委屈|开心|生气|吃醋|撒娇|陪我|哄我|讨厌|分手|做梦|梦到)")

# —— 以"我"为主语的自述（她自己会做/在说状态）——
_SELF = re.compile(r"^(我|我们)(今天|刚才|刚刚|昨晚|明天|这两天)?(在|有|要|准备|打算|已经|刚)")

# —— 祈使句（不带"帮我"也算使唤）——
_IMPERATIVE = re.compile(r"^(看看|看一下|查一下|查查|读一下|读读|搜一下|找一下|统计一下|列一下|整理一下|运行一下|跑一下|试试看|数一数|打开一下|把.{0,70}(运行|跑|执行|打开|读|看|查|改|删|新建|创建|写入|保存|移动|重命名|复制))")

# —— 危险词（删除/卸载/注册表/格式化：即使批准也不做）——
_DANGER = re.compile(r"(删除|删掉|删了|清空回收站|卸载|格式化|改注册表|注册表|删除表|drop\s+table)", re.I)
_PATH = re.compile(r"([A-Za-z]:[\\/]|\\\\|/[A-Za-z0-9_.-]+/|\.(txt|cpp|cc|py|json|md|log|exe|bat|ini|ya?ml)\b)", re.I)

# —— 时间/系统事实类（直接查，不靠模型猜）——
_TIME = re.compile(r"(现在几点|几点了|现在几号|今天几号|今天几月几号|今天星期几|星期几了|现在什么时间)")

# —— 虚拟语气（"你要是能…就好了"不是指令）——
_SUBJ = re.compile(r"(要是|如果|假如|若能|要是能|如果可以).{0,24}(就好了|该多好|多好)")

RECEIPTS = [
    "我去翻翻，稍等呀。",
    "好，我去看看。",
    "等我一下下，我瞄一眼就回来。",
    "嗯，我去查查。",
]


def _norm(text):
    t = (text or "").strip()
    t = re.sub(r"^\s*(机器人|助手)[，,：:\s]*", "", t)
    t = re.sub(r"^@\S+\s*", "", t)
    return t.strip()


# 回顾/反问句：问的是"过去做过没有"，不是命令
_RETRO = re.compile(r"(不是.{0,8}(吗|么|嘛)|了吗|了没|过了|改过|弄过|动过|查过|看过|找过|"
                    r"刚才|刚刚|上回|上次|之前|当时|后来|已经|早就|记得|那次|那时候)")
# 明确的"现在就做"信号，出现时不算回顾
_COMMANDY = re.compile(r"(一下|帮我.{0,6}(下手|动手|弄|搞)|现在|马上|立刻|赶紧|尽快|麻烦你|请你)")

# 明确的"去把这些东西找/看/读出来"——即使带着"刚才/上次"也算命令
_FINDCMD = re.compile(r"(找一下|找找|翻一下|翻翻|查一下|查查|看一下|看看|读一下|读读|列一下|列列)"
                      r".{0,14}?(文件|文件夹|目录|内容|代码|txt|docx|doc|pdf|csv|zip|压缩包|桌面|下载)")

def route(raw):
    """返回 dict(act, task, reason)。act ∈ {run, confirm, danger, ask, chat}"""
    text = _norm(raw)
    # 回顾/反问句（"你不是帮我改了文件了吗"）问的是过去，不该触发文件操作
    if _RETRO.search(text) and not _COMMANDY.search(text) and not _FINDCMD.search(text):
        return {"act": "chat", "task": "", "reason": "retrospective"}
    if len(text) < 4:
        return {"act": "chat", "task": "", "reason": "too_short"}
    if _SUBJ.search(text):
        return {"act": "chat", "task": "", "reason": "subjunctive"}
    if _EMO.search(text) and not _ACT_READ.search(text):
        return {"act": "chat", "task": "", "reason": "emotion"}
    if _SELF.match(text) and not _ASSIGN.search(text):
        return {"act": "chat", "task": "", "reason": "self_statement"}

    if _TIME.search(text):
        return {"act": "run", "task": text, "reason": "time_query"}
    assigned = bool(_ASSIGN.search(text) or _IMPERATIVE.search(text) or _FINDCMD.search(text))
    act_word = bool(_ACT_READ.search(text))
    obj = bool(_OBJ.search(text))
    write = bool(_ACT_WRITE.search(text))

    path_like = bool(_PATH.search(text))
    if _DANGER.search(text) and (path_like or obj or assigned):
        return {"act": "danger", "task": text, "reason": "danger"}
    if write and (assigned or path_like):
        return {"act": "confirm", "task": text, "reason": "write_intent"}
    # PET3:gray2 有动作词但完全没说对象、句子又很短（"帮我看看"）→ 先问一句
    if assigned and act_word and not obj and not path_like and len(text) <= 8:
        return {"act": "ask", "task": text, "reason": "vague_target"}
    if not (assigned and (act_word or obj)):
        if assigned:
            # PET3:gray 只有"使唤的口气"，看不出要查还是改、也没说对象 → 先问一句，不要装没听见
            return {"act": "ask", "task": text, "reason": "vague_assign"}
        return {"act": "chat", "task": "", "reason": "not_assigned"}
    return {"act": "run", "task": text, "reason": "assigned_read"}


def _main(argv):
    if len(argv) >= 2 and argv[0] == "--test":
        rows = [json.loads(l) for l in open(argv[1], encoding="utf-8") if l.strip()]
        ok = 0
        bad = []
        for r in rows:
            got = route(r["text"])["act"]
            want = r["want"]
            if got == want:
                ok += 1
            else:
                bad.append((r["text"], want, got, route(r["text"])["reason"]))
        print("准确率 %d/%d = %.1f%%" % (ok, len(rows), 100.0 * ok / max(1, len(rows))))
        for t, w, g, why in bad[:20]:
            print("  ✗ %-40s want=%-8s got=%-8s (%s)" % (t[:40], w, g, why))
        return 0
    text = " ".join(argv)
    print(json.dumps(route(text), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
