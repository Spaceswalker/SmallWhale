# 小鲸 · XiaoJing

> English version: [README.md](README.md)
> `docs/` 里的安装文档同样是中文的。

> **当前版本：v0.2.1。** 这是我自己每天在用、也还在不停改的版本，**第一个稳定版计划在 2027 年中期发布**。
> 在那之前，目录结构、配置项和插件行为都还可能变；可以读、可以跑，但别当生产环境用。
> 上一代工程（v0.1.0）**原样存档在 [`V0.1.0/`](V0.1.0)**，方便对照我们改了什么。

**这个仓库是什么、不是什么。** 除了 `live2d/` 下收录的第三方 Live2D 接口源码（见 [THIRD-PARTY.md](THIRD-PARTY.md)）之外，仓库里是我们自己写的东西：一个重写过的记忆内核、五个 QQ 侧小插件、一个 Live2D 桌面动作工作台源码、一层让角色能读写本机文件的工具桥、双层语言过滤，以及一圈守护脚本。它**依赖**两个上游项目，而这两个上游**不在本仓库里、也不由本仓库转发**：

- **[AstrBot](https://github.com/AstrBotDevs/AstrBot)** —— QQ 侧的对话运行时（上游，**AGPL-3.0**，仍在活跃开发）
- **NapCat** —— 把 QQ 接成 OneBot v11 的桥（上游**已停止维护、且没有发布任何许可证**；当前状态与获取方式见 [docs/napcat.md](docs/napcat.md)）

这两个都由你自己按它们的条款去装。本仓库**不含任何上游二进制、不含 QQ 客户端、不含模型文件、不含 Live2D Cubism Core，也不含上游 AstrBot/NapCat 整包源码**——只有我们的代码、我们的补丁、我们的文档，以及 `live2d/` 下收录的 Live2D 接口源码。

**这个项目的核心，是我们自己写的那一层。** 记忆内核、情绪与主动消息引擎、工具桥、语言过滤——它们**跑在 AstrBot 和 NapCat 之上**：那两个给了它宿主和一条连接，而「它像谁、怎么说话、记得什么、能不能帮你动电脑」全是我们的。

**这是什么。** 小鲸不是一个双击就能装好的软件，而是一套**能被复现的工程**：一个会记事、说话自然的 QQ 聊天机器人，加上一圈让它不容易死掉的守护脚本。我们踩过的坑、调过的参数——记忆管线、语言卫生、端口接线、版本守卫、文件操作的闸门——都以代码和文档的形式留在这里。

**为什么它不太一样。** 大多数「AI 陪伴」项目止步于一段系统提示词，这里把记忆当成一个真正的子系统：写入先过滤（噪声、重复、模型自述都进不来），再分三层留存（日记 / 摘要 / 原文），检索用 BM25F 与中文向量混合、按字数预算注入；记不清的时候就明说记不清，而不是编一个版本。情绪也不是一句「你现在很难过」，而是由事件驱动的一个状态（强弱、方向、衰减），只从语气和句子里透出来。

**真正的创新点。** 一是**记忆分层与预算注入**——固定位（人名、日期、日记）保底，语义召回补位，谁都不会把上下文撑爆；二是**主动开口的由头阶梯**——从"没说完的事"到"时间到点"再到"心情变了"排序取一，再叠概率门槛与静默时段，所以它既不粘人也不像定时器；三是**工具层的三闸门**——模型只产出一份 JSON 计划，执行器负责路径白名单、系统目录保护与人工批准，删除默认拒绝。

**便捷性。** 端口全部固定并写进文档（NapCat、AstrBot、反向 WS），一个脚本按顺序拉起整条链，一个 VBS 入口让它在开机时无声启动，每个守护脚本都知道怎么把自己那一段救回来。除了一个 OpenAI 兼容的模型接口，不需要任何云服务，数据不出本机。

**用 Agent 直接部署。** 这套文档是**写给执行者看的**：把仓库 clone 下来，用 DeepSeek Harness、Claude Code 或 Codex CLI 打开，直接说「帮我部署这个项目」，它就能照着 `docs/quickstart.md` 一步步做——装 Python 依赖、把插件拷进 AstrBot、配好 NapCat 的反向 WebSocket、改 `scripts/_config.ps1` 里的路径、最后跑一次 `start-stack.ps1 -DryRun` 自检。你需要亲手做的只有两件：登录一次 QQ、填自己的模型 key。

---

## 它由哪几块组成

```
                    ┌──────────────────────────────┐
   QQ 客户端 ──────▶ │  NapCat（OneBot v11 实现）    │
   （QQNT）          └──────────────┬───────────────┘
                                    │ 反向 WebSocket :6199
                                    ▼
   ┌────────────────────────────────────────────────┐
   │  AstrBot（Python）                              │
   │   ├─ astrbot_plugin_memories   记忆 / 日记 / 情绪 / 主动找人 │
   │   ├─ astrbot_plugin_dsh_bridge 工具桥：看屏幕、读文件、改文件 │
   │   ├─ astrbot_plugin_forward    转发                │
   │   ├─ astrbot_plugin_ocr        图片文字进对话       │
   │   └─ astrbot_plugin_video_bridge 视频理解          │
   └────────────────────────────────────────────────┘
                                    │ HTTP
                                    ▼
   ┌────────────────────────────────────────────────┐
   │  bridge/  执行器（router / runner / peek）       │
   │   模型只给 JSON 计划，这里管白名单、上限与批准     │
   └────────────────────────────────────────────────┘
```

- **AstrBot**：QQ 侧的对话大脑（上游，**AGPL-3.0**，不在本仓库）
- **NapCat**：把 QQ 变成 OneBot v11 接口（上游**已停止维护、无许可证**；需自备，见 [docs/napcat.md](docs/napcat.md)）
- **astrbot_plugin_memories**：本仓库改动最多的插件——事件记忆、分层留存、日记、混合检索、情绪状态、主动消息、语言过滤
- **astrbot_plugin_dsh_bridge** + **bridge/**：让角色能读写本机文件的工具层（计划 → 校验 → 批准 → 执行）
- **live2d/**：桌面 Live2D 动作工作台源码（模型资产与 Cubism Core 不随仓库分发，见 [live2d/README.md](live2d/README.md)）
- **scripts/**：守护与守卫（AstrBot 挂了自动拉起、QQ 偷偷升级时把版本锁回去）

---

## 她能做什么（功能清单）

- 私聊 / 群聊，短句口语化；性格由你自己配置的提示词决定，插件只保证说话不像 AI
- 长期记忆：写日记（只写当天、第一人称、覆盖整天）、周报、人物卡、称呼偏好
- 问「昨晚我们干嘛了」能答上来——日记直接进系统提示词，不靠检索碰运气
- 不编造：记录里没有的事就说记不清，不会假装上过学、考过试、吃过饭
- 对话语气随明确反馈调整，影响会逐渐减弱。
- 主动开口：有事说一句，没事不发；由头按重要性排序，加上概率门槛与静默时段
- 工具：能看屏幕、读/改/移动文件；写操作要你点头，删除默认拒绝
- 语言过滤：输出前后各拦一次，把一眼假的套话挡在外面
- Live2D：桌面 Live2D 动作工作台源码在 `live2d/`，模型资产和 Cubism Core 需要自己准备

---

## 语音（可选）

聊天里的语音不是本地合成，用的是**大肥鱼（Breeze Blue 官方音色）**的 TTS 服务：

- **音色来源**：Breeze Blue 平台上的「大肥鱼」官方音色，我们用了两条 —— 机灵（`YOUR_VOICE_ID_1`）与晕乎（`YOUR_VOICE_ID_2`）
- **需要的 API**：**Breeze Blue** —— 网站 <https://breezeblue.ai>，接口地址 `https://api.breeze.blue`
- **怎么开**：在 Breeze Blue 注册后申请 API Key（`brz_` 开头），每天可以在网站上领一次额度；按字符计费
- **怎么接**：一个独立小插件（`astrbot_plugin_dafeiyu_voice`）负责把回复拆成短句、挑音色、加语气指令，再调 `POST https://api.breeze.blue/v1/text-to-speech/{voice_id}?output_format=mp3` 合成后私聊发出去。本仓库暂未收录该插件，这里只说明它依赖哪一家的服务
- **说明**：不配这个 Key 也完全能用，只是没有语音；语音和文字是同一条回复的两份，不会各说各的

---

## 快速开始

> 完整步骤见 `docs/quickstart.md`。这里只给路径。

0. **省事的方法**：把仓库交给一个 coding agent（DeepSeek Harness / Claude Code / Codex CLI），说一句「照着 docs/quickstart.md 帮我部署」，剩下的步骤让它跑；你只需要登录 QQ、填模型 key。
1. 装依赖：Python 3.10+、QQ（QQNT）
2. 自己装 AstrBot（上游，AGPL-3.0），按 `docs/astrbot.md` 走，然后把 `astrbot/plugins/*` 拷进 `AstrBot/data/plugins/`
3. 自己准备一个 OneBot v11 桥——我们用的是 **NapCat**，但它的上游已停止维护、也没有许可证，所以仓库只讲「怎么自己拿到、怎么校验」，见 `docs/napcat.md` 与 `napcat/CHECKSUMS.txt`。把它的反向 WS 指向 `ws://127.0.0.1:6199/ws`
4. 人设/性格本仓库不提供——自己写一段贴进 AstrBot 的「人格」（WebUI → 人格）。
   如果想让她的说话方式别太像 AI，把 `astrbot/persona/banned-phrases.md` 里那份禁句表抄进去就行
5. 想用工具层（看屏幕 / 改文件）：装一个 `deepseek-harness` 可执行文件，让 `bridge/` 常驻，插件会自动接管
6. 按 `docs/autostart.md` 配好守护脚本，之后它们会自己活着

---

## 目录结构

```
.
├─ README.md
├─ README.zh-CN.md
├─ CHANGELOG.md              这版改了什么
├─ VERSION                   v0.2.1
├─ LICENSE                   本仓库自己的代码（MIT）
├─ THIRD-PARTY.md            上游项目与协议
├─ docs/                     安装、配置、排错
├─ astrbot/
│  ├─ plugins/               记忆 / 工具桥 / 转发 / OCR / 视频桥
│  ├─ persona/banned-phrases.md  只要语言约束、不要身份设定时用这份
│  └─ config.example.json     AstrBot 关键配置样例
├─ bridge/                   工具层执行器（router / runner / peek / bridge）
├─ live2d/                   桌面 Live2D 动作工作台源码（不含模型资产）
├─ napcat/                   QQ 版本守卫 + OneBot 配置样例
├─ scripts/                  守护脚本（PowerShell + VBS）
└─ V0.1.0/                   上一代工程（原样存档，不再维护）
```

---

## 你需要自己准备

- 一个能用的 LLM API（OpenAI 兼容接口即可）：在 AstrBot 里配 provider
- 一个 QQ 号给小鲸（建议小号），以及 NapCat 的登录
- （可选）Breeze Blue 的 API Key —— 想让她发语音才需要，见上面「语音（可选）」
- 一个 Live2D 模型 —— 如果你也想让她有张脸，请自备你有权使用的模型。本仓库收录了 `live2d/` 下的 Live2D 接口源码，但不含模型文件、贴图或 Cubism Core。

---

## 说明

- 这套东西是「一个人自用 + 边用边改」长出来的：参数是按非常具体的个人使用场景调的，不是通用最优值，换模型/换提示词要重新试。
- 角色身份、称呼与双方关系由部署者在 AstrBot 本地配置。公开版提供语言过滤、语气调节、记忆、日程和工具使用说明。随附的 V0.1.0 目录也采用了中性示例。
- 主动问候默认不读取桌面活动。仅当本地主动消息状态中的 `peek_enabled` 明确设为 `true` 时才会使用窗口类别。用户主动发起的桌面查询由可选桥接插件单独处理。
- 除 `live2d/` 收录的 Live2D 接口源码（见 [live2d/THIRD-PARTY.txt](live2d/THIRD-PARTY.txt)）外，涉及第三方上游的部分只给补丁与说明，不整包转发，请按各自协议自行获取。
- **本仓库不托管任何二进制**：不分发 NapCat、QQ 客户端、AstrBot 源码、Live2D 模型。所有下载都在你自己选定的上游或镜像完成，文件对不对由你核（清单见 `napcat/CHECKSUMS.txt`）。
- 提交说明统一写成 `<type>: <一句话>`，见 [docs/commit-style.md](docs/commit-style.md) 和 `scripts/commit.ps1`。

---

## 出处与署名

除 `live2d/` 下收录的 Live2D 接口源码外，本仓库不整包转发任何第三方项目；所有借用的部分在 [THIRD-PARTY.md](THIRD-PARTY.md) 里逐文件列明。

- **astrbot_plugin_memories** —— 原插件作者 **若剑清**，MIT，v0.5.1。这里的副本是大幅重写版：每个 `.py` 文件头部都有三行出处声明，`metadata.yaml` 把若剑清标为原作者、XiaoJing contributors 标为修改者，原 `LICENSE` 一并保留。
- **AstrBot / NapCat / QQNT** —— 运行依赖，由使用者自行获取，本仓库不打包。
- **借鉴的思路**（代码为本项目自写）：「发送前自检」来自 [`astrbot_plugin_fish_heart`](https://github.com/Vivy33/astrbot_plugin_fish_heart)（作者 Vivy33，MIT，v0.5.6）的思路；QQ 版本守卫与 OneBot 反向 WS 来自 NapCat 官方文档。
- **语音模型** —— 「大肥鱼」官方音色由 **Breeze Blue**（<https://breezeblue.ai>，API `https://api.breeze.blue`）提供；本仓库不含任何语音模型文件或权重，只记录用到的音色 ID 与调用方式。
- **文档推荐的 Live2D 模型** —— 美术 @神宫凉子、绑定 @霓虹猫_NeonNeko、剪辑 @泣零7ero；不在本仓库内，按它自己的使用须知授权。
- **live2d/** —— **Jingyu Live2D Agent 1.4.0-beta.3**（[InariNGT-Ofiicial](https://github.com/InariNGT-Ofiicial/jingyu-live2d-agent)，MIT）；只收录源码、文档、示例与测试，不含角色模型。
