# 第三方组件、出处与署名

下面这些运行时上游项目**不整包转发**，只提供我们自己的代码与说明；`live2d/` 目录收录了第三方 Live2D 接口源码（见第四节）。使用前请按各自协议自行获取。
下面把「哪些是我们的、哪些是别人的、别人是谁」逐项写清。

## 一、运行时依赖（本仓库不含其源码）

| 组件 | 用途 | 上游 | 协议 |
| --- | --- | --- | --- |
| AstrBot | QQ 侧对话框架 / 插件宿主 | <https://github.com/AstrBotDevs/AstrBot> | **AGPL-3.0**（上游 LICENSE，2026-11 核实） |
| NapCat | QQ ↔ OneBot v11 适配 | <https://github.com/NapNeko/NapCatQQ> | **无许可证**（上游未发布 LICENSE，默认保留所有权利；仓库 README 现为 `## Ending`，Releases 已清空，Docker 镜像已下架） |
| QQNT | 被 NapCat 注入的 QQ 客户端 | 腾讯 | 腾讯软件许可 |

插件在需要时还会导入以下开源运行时包（本仓库不分发它们）：`numpy`（BSD-3-Clause）、`onnxruntime`（MIT）、`tokenizers`（Apache-2.0）、`quart`（MIT，AstrBot 通常已包含）、`Pillow`（HPND/MIT-CMU）、`websocket-client`（Apache-2.0）。具体版本与使用条款以各自上游发行页为准。

> 因为 NapCat 无许可证、且其本地整合包内附带腾讯 QQ 客户端，本仓库**不分发、不转发、不镜像**它的任何文件，
> 也不转售、不打包 QQ。`docs/napcat.md` 只提供「如何自己获取 + 如何校验 + 如何接入 + 有哪些风险」。
> 校验值见 `napcat/CHECKSUMS.txt`（对的是我们自测跑通的版本，不是官方承诺）。


## 二、`astrbot/plugins/astrbot_plugin_memories/`（**上游 MIT 插件的大幅修改版**）

- 原始插件名：`astrbot_plugin_memories`（"她自己的小回忆"）
- **原作者：若剑清**
- 原始版本：v0.5.1（`metadata.yaml` 保留原 `version` 字段；`author` 保留原作者并补充修改者）
- 协议：MIT（原插件目录内的 `LICENSE` 一并保留）
- 上游仓库地址：原作者未在插件元数据中填写（`repo: ""`），请按插件名在该作者的发布页查找；本项目不对上游地址做猜测。
- 修改者：XiaoJing contributors
- 当前插件的 14 个 `.py` 文件头部都有三行出处声明；其中本项目新增的 `absdate.py`、`companion.py`、`continuity.py`、`life_events.py`、`listening.py`、`proactive_intent.py`、`stories.py` 标明为 XiaoJing contributors 原创（MIT），其余 7 个上游文件的声明写明原作者「若剑清」与修改者「XiaoJing contributors」。`metadata.yaml` 的 `author` 写成「若剑清（原作者） / XiaoJing contributors（修改）」。

我们在这个插件上做的修改（按主题）：

| 文件 | 我们改了什么 |
| --- | --- |
| `main.py` | 记忆注入链路重写（四路召回、昨日日记、最近两天日记、称呼规则）；每日总结「只写当天 / 覆盖整天 / 第一人称」；主动消息改造（30 字上限、不许由头、没话题不发、`plain` 兜底）；语言后处理（`_strip_aitics` 与 `_YUBAGU_*` 禁句表、心理咨询腔、自我抹淡、"守着"族） |
| `store.py` | 稀有词门槛与 `_name_terms`（人名可检索）、`pinned` 免疫遗忘、蛋糕衰减 |
| `settings.py` | 注入/遗忘/整合/语义等阈值项 |
| `vec.py` | 保持上游实现，仅调常量与注释 |
| `people.py` / `tools.py` / `conv_state.py` | 示例数据脱敏、工具返回值与状态块沿用上游结构 |
| `pages/memories-panel/` | 管理面板页（上游 HTML/JS），仅脱敏示例 |
| `README.md` | 上游插件文档，仅脱敏示例 |

## 三、借鉴的第三方思路

| 出处 | 借鉴了什么 | 落在哪 |
| --- | --- | --- |
| [`astrbot_plugin_fish_heart`](https://github.com/Vivy33/astrbot_plugin_fish_heart) v0.5.6（AstrBot 插件，作者 Vivy33，MIT，Copyright (c) 2026 LLL、Vivy33） | 「发送前自检」的思路 | `astrbot/plugins/astrbot_plugin_memories/main.py` 的 `PET3:scenegurd` —— 我们把它做成了确定性正则（0 token），只拦「她描述自己的身体/物理场景」 |
| NapCat 官方文档 | QQ 更新守卫（锁 `hotUpdate`）、OneBot 反向 WS 接法 | `napcat/qq-update-guard.ps1`、`napcat/onebot11.example.json`、`docs/napcat.md` |
| AstrBot 官方文档 | 插件目录结构、`metadata.yaml` 字段、WebUI 端口约定 | `docs/astrbot.md`、`astrbot/config.example.json` |

以上借鉴均为**思路层面**，代码为本项目自行编写；如原作者认为署名方式需要调整，欢迎提 issue。

## 四、模型与素材

本仓库不含任何角色模型、贴图、表情、Cubism Core 或个人模型配置。`live2d/` 收录了第三方 Live2D 接口源码：Jingyu Live2D Agent 1.4.0-beta.3（MIT），上游见 <https://github.com/InariNGT-Ofiicial/jingyu-live2d-agent>；上游许可与第三方许可快照见 `live2d/LICENSE`、`live2d/THIRD-PARTY.txt` 与 `live2d/licenses/`。其贡献者与版权信息保留在 `live2d/README.md` 等原文件中。

模型素材（不随本仓库分发）的署名为：原画与拆分 神宫凉子、Live2D 建模 霓虹猫_NeonNeko、编辑 @泣零7ero；授权说明见 `live2d/README.md` 与上游发布页。`live2d/web/vendor/` 中的压缩产物（如 `cubism4.min.js`、`cubism4.colors.min.js`）开头未保留行内版权头，其版权与许可归属以 `live2d/licenses/` 与 `live2d/THIRD-PARTY.txt` 为准。

本仓库不包含也不分发任何角色模型、贴图或 Cubism Core；如需 Live2D 桌宠，请使用你有权使用的模型并遵守其授权。

## 五、本仓库原创部分

除 `live2d/` 收录的第三方代码外，`astrbot/plugins/` 下除 `astrbot_plugin_memories` 之外的插件（`astrbot_plugin_dsh_bridge`、`astrbot_plugin_forward`、`astrbot_plugin_ocr`、`astrbot_plugin_video_bridge`）、`astrbot/persona/banned-phrases.md`、`scripts/`、`docs/`、根目录的 README 与示例配置，均为 **XiaoJing contributors** 原创，按本仓库 `LICENSE`（MIT）发布。

如果你要转发、改编，保留本文件与各文件头部的出处声明即可。

## 六、外部服务（运行时可选，代码与模型都不在本仓库）

| 服务 | 用途 | 地址 | 说明 |
| --- | --- | --- | --- |
| **Breeze Blue** | 语音合成（TTS） | 网站 <https://breezeblue.ai> · 接口 `https://api.breeze.blue` | 我们用的**语音模型来源**：平台上的「**大肥鱼**」官方音色（机灵 `YOUR_VOICE_ID_1`、晕乎 `YOUR_VOICE_ID_2`）。本仓库**不含任何语音模型文件或权重**，只记录音色 ID、调用方式（`POST /v1/text-to-speech/{voice_id}`）。需要自己注册并申请 API Key（`brz_` 开头），按字符计费，额度每天在网站上领取 |
| **DeepSeek Harness** | 工具层的执行端 | 自备 CLI/二进制 | `bridge/` 把「看屏幕、读改文件」的活交给它执行；模型只产出 JSON 计划，执行器负责白名单与批准。可选，不装就只是没有工具能力 |
| 任意 OpenAI 兼容 LLM | 对话模型 | 自行选择 | 在 AstrBot 里配 provider，本仓库不绑定任何一家 |

> 以上均为**外部服务**，不由本仓库分发、代理或转售；密钥与用量由使用者自己承担。
