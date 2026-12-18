# 小鲸 · XiaoJing

An AI companion for QQ that keeps long-term memory, speaks in short human sentences, and occasionally comes to you on its own.

> 中文版 / Chinese version: [README.zh-CN.md](README.zh-CN.md)
> Install guides under `docs/` are written in Chinese.

> **Status: v0.2.1.** This is the version I use every day while I keep fixing it.
> The first stable release is planned for **mid-2027**. File layout, config keys and plugin
> behaviour can change before then — read it, run it, but do not treat it as production-ready.
> The previous generation (v0.1.0) is **archived as-is** under [`V0.1.0/`](V0.1.0) for reference.

**What this repo is — and what it is not.** Except for the vendored Live2D interface source under `live2d/` (third-party, see [THIRD-PARTY.md](THIRD-PARTY.md)), everything in this repository is our own work: a rewritten memory core, five small QQ-side plugins, a Live2D desktop motion workbench source, a tool layer that lets her read and write files on this machine, the language filter, and the watchdog scripts. It *depends on* two upstream projects that are **not bundled and not re-distributed here**:

- **[AstrBot](https://github.com/AstrBotDevs/AstrBot)** — the chat runtime (upstream, **AGPL-3.0**, actively developed)
- **NapCat** — the OneBot v11 bridge between QQ and AstrBot (upstream **has stopped maintenance** and publishes **no license**; see [docs/napcat.md](docs/napcat.md) for its current status and how to obtain it yourself)

You install both yourself, under their own terms. This repository contains **no upstream binaries, no QQ client, no model files, no Live2D Cubism Core and no upstream AstrBot/NapCat source dumps** — only our code, our patches, our documentation, and the vendored Live2D interface source under `live2d/`.

**The core of this project is the layer we wrote ourselves** — the memory core, the mood and proactive engines, the tool bridge, the language filter — running *on top of* AstrBot and NapCat. Those two give it a host and a connection; everything that makes it behave like a particular someone, and lets it touch your machine, is ours.

**What this is.** XiaoJing is not a boxed application you double-click. It is a reproducible engineering setup: a chat brain that keeps long-term memory and speaks in short, human sentences, plus a small army of watchdog scripts that keep the whole chain alive. Everything that took weeks of trial and error — the memory pipeline, the language hygiene rules, the port wiring, the version guards, the approval gates on file operations — is written down here as code and documentation.

**Why it feels different.** Most "AI companion" projects stop at a system prompt. This one treats memory as a first-class subsystem: writes are filtered first (noise, duplicates and the model's own asides never get in), then kept in three layers (diary / digest / raw), retrieved with a BM25F + Chinese-embedding hybrid and injected under a character budget. When something is not in the record she says she does not remember instead of inventing a version. Mood is not a sentence in the prompt either — it is an event-driven state (direction, intensity, decay) that only shows up in tone.

**What is actually new here.** (1) Layered memory with a budgeted injection — fixed slots (names, dates, diary) plus semantic recall, so the context never blows up. (2) A cue ladder for proactive messages — unfinished business first, then time, then mood — behind a probability gate and quiet hours, so she is neither clingy nor a timer. (3) A three-gate tool layer: the model only emits a JSON plan, the executor owns the allow-list, protected system directories and human approval, and deletions are refused by default.

**Why it is convenient.** Every port is fixed and documented (6099 NapCat, 6185 AstrBot, 6199 reverse WebSocket), one script starts the whole stack in order, one VBS entry point makes it run at login without a console window, and every watchdog knows how to bring its own piece back from the dead. No cloud service, no proprietary API beyond a normal OpenAI-compatible endpoint, no data leaving your machine.

**Deploying it with an agent.** The documentation was written to be executed, not just read: clone the repository, open it in a coding agent such as DeepSeek Harness, Claude Code or Codex CLI, and ask it to deploy the project. The agent can follow ``docs/quickstart.md`` step by step — install Python dependencies, drop the plugins into AstrBot, wire NapCat's reverse WebSocket, edit ``scripts/_config.ps1`` to match your paths, and run ``start-stack.ps1 -DryRun`` to check the result. You still have to log in to QQ once and plug in your own LLM key.

---

## Architecture

```
                    +------------------------------+
   QQ client ------>|  NapCat (OneBot v11)         |
   (QQNT)          +--------------+---------------+
                                  | reverse WebSocket :6199
                                  v
   +------------------------------------------------+
   |  AstrBot (Python)                              |
   |   +- astrbot_plugin_memories   memory / diary / mood / proactive |
   |   +- astrbot_plugin_dsh_bridge tool bridge: screen, files        |
   |   +- astrbot_plugin_forward    message forwarding                |
   |   +- astrbot_plugin_ocr        image text into the chat          |
   |   +- astrbot_plugin_video_bridge  video understanding            |
   +------------------------------------------------+
                                  | HTTP
                                  v
   +------------------------------------------------+
   |  bridge/  executor (router / runner / peek)    |
   |   model emits a JSON plan; allow-list, caps,   |
   |   protected dirs and approval live here        |
   +------------------------------------------------+
```

- **AstrBot** — the chat brain on the QQ side (upstream, **AGPL-3.0**, not bundled)
- **NapCat** — turns QQ into an OneBot v11 endpoint (upstream, **maintenance stopped, no license published**; obtain it yourself, see [docs/napcat.md](docs/napcat.md))
- **astrbot_plugin_memories** — the plugin we rewrote most: event memory, layered retention, diary, hybrid retrieval, mood state, proactive messages, language filtering
- **astrbot_plugin_dsh_bridge** + **bridge/** — the tool layer (plan → validate → approve → execute)
- **live2d/** — Live2D desktop motion workbench source (model assets and Cubism Core are not included; see [live2d/README.md](live2d/README.md))
- **scripts/** — keepers and guards (restart AstrBot when it dies, pin the QQ version when QQ tries to auto-upgrade)

---

## What she can do

- Private and group chats, short and colloquial; personality comes from your own persona — the plugins only make sure she does not sound like an AI
- Long-term memory: daily diary (that day only, first person, covering the whole day), weekly reports, people cards, preferred forms of address
- Ask "what did we do last night" and she can answer — the diary is injected into the system prompt, it is not left to retrieval luck
- No fabrication: if it is not in the record she says she does not remember; she never pretends to have gone to school or taken exams
- Reply tone adapts to explicit feedback and decays over time.
- Proactive messages: a short line when there is a reason, silence when there is not; cues ranked by importance, behind a probability gate and quiet hours
- Tools: can look at the screen, read / move / rewrite files; writes need your approval and deletions are refused by default
- Language filter: two layers that strip stock bot phrases before and after generation
- Live2D: the desktop motion workbench source lives in `live2d/`; bring your own model assets and Cubism Core

---

## Voice (optional)

Voice replies are not synthesised locally — they use the **Breeze Blue** TTS service with the official **DaFeiYu** voice:

- **Voice source**: the official DaFeiYu voices on Breeze Blue; we use two — 机灵 `YOUR_VOICE_ID_1` and 晕乎 `YOUR_VOICE_ID_2`
- **API you need**: **Breeze Blue** — site <https://breezeblue.ai>, API endpoint `https://api.breeze.blue`
- **How to enable**: register on Breeze Blue, create an API key (`brz_...`) and claim the daily credits on the site; usage is billed per character
- **How it is wired**: a small separate plugin (`astrbot_plugin_dafeiyu_voice`) splits a reply into short lines, picks a voice, adds a style instruction, then calls `POST https://api.breeze.blue/v1/text-to-speech/{voice_id}?output_format=mp3` and sends the clip as a private message. The plugin is not in this repository yet — this section only documents the service it depends on
- **Note**: everything works without this key, just without voice; the audio and the text are two renderings of the same reply

---

## Quick start

> Full steps in ``docs/quickstart.md``. This is just the map.

0. **The lazy way**: hand the repository to a coding agent (DeepSeek Harness / Claude Code / Codex CLI) and say "deploy this following docs/quickstart.md". You only need to log in to QQ and fill in your model key.
1. Install dependencies: Python 3.10+, QQ (QQNT)
2. Install AstrBot yourself (upstream, AGPL-3.0) as described in ``docs/astrbot.md``, then copy ``astrbot/plugins/*`` into ``AstrBot/data/plugins/``
3. Get an OneBot v11 bridge — we used **NapCat**, whose upstream has stopped and ships no license, so the repo explains how to obtain it yourself and how to verify the file: see ``docs/napcat.md`` and ``napcat/CHECKSUMS.txt``. Point its reverse WebSocket at ``ws://127.0.0.1:6199/ws``
4. The persona is not included — write your own and paste it into AstrBot's persona page.
   To keep her from sounding like an AI, copy the banned-phrase list from ``astrbot/persona/banned-phrases.md``
5. Want the tool layer (screen / files)? Install a `deepseek-harness` binary, keep `bridge/` running, and the plugin takes over
6. Follow ``docs/autostart.md`` to set up the keeper scripts; after that they keep themselves alive

---

## Repository layout

```
.
+- README.md                  English (this file)
+- README.zh-CN.md            Chinese
+- CHANGELOG.md               what changed in this release
+- VERSION                    v0.2.1
+- LICENSE                    our own code (MIT)
+- THIRD-PARTY.md             upstream projects and their licenses
+- docs/                      install, configuration, troubleshooting
+- astrbot/
|  +- plugins/                memory / tool bridge / forwarding / OCR / video bridge
|  +- persona/banned-phrases.md   language constraints only, no identity
|  +- config.example.json     key AstrBot settings
+- bridge/                    tool layer executor (router / runner / peek / bridge)
+- live2d/                    Live2D desktop motion workbench source (no model assets)
+- napcat/                    QQ version guard + OneBot config sample
+- scripts/                   keeper scripts (PowerShell + VBS)
+- V0.1.0/                    previous generation, archived as-is
```

---

## What you have to provide

- A working LLM API (any OpenAI-compatible endpoint) configured as an AstrBot provider
- A QQ account for the bot (a spare one is recommended) plus a NapCat login
- (Optional) a Breeze Blue API key — only needed for voice replies; see the Voice section above
- Optional: a Live2D model of your own, if you want her to have a face on your desktop. This repository includes the Live2D interface source under `live2d/`, but no model files, textures or Cubism Core.

---

## Notes

- This grew out of one person using it daily and fixing it on the fly: the parameters are tuned for a very specific personal setup, not general optima. Swap the model or the persona and you will have to re-tune.
- Configure the assistant’s identity and relationship in your local AstrBot persona. The public defaults cover language filters, tone, memory, scheduling and tool use. The included V0.1.0 source directory also uses neutral examples.
- Proactive messages use desktop activity categories only when the local proactive state explicitly sets `peek_enabled` to `true`. Explicit desktop queries through the optional bridge are separate.
- Except the Live2D interface source vendored under `live2d/` (see [live2d/THIRD-PARTY.txt](live2d/THIRD-PARTY.txt)), third-party parts are provided as patches and notes only; fetch them yourself under their own licences.
- **No binaries are hosted here**: no NapCat, no QQ client, no AstrBot source, no Live2D models.
- Commit messages follow `<type>: <one line>`, see [docs/commit-style.md](docs/commit-style.md) and `scripts/commit.ps1`.

---

## Credits

Except the vendored Live2D interface source under `live2d/`, this repository does not re-distribute any third-party project; borrowed pieces are listed file by file in [THIRD-PARTY.md](THIRD-PARTY.md).

- **astrbot_plugin_memories** — original plugin by **若剑清**, MIT, v0.5.1. This copy is a heavy rewrite: each `.py` starts with a three-line provenance note, `metadata.yaml` names 若剑清 as the original author and XiaoJing contributors as the modifier, and the original `LICENSE` is kept.
- **AstrBot / NapCat / QQNT** — runtime dependencies, obtained by the user, not bundled here.
- **Borrowed ideas** (code written by us): the pre-send self check comes from [`astrbot_plugin_fish_heart`](https://github.com/Vivy33/astrbot_plugin_fish_heart) by Vivy33 (MIT, v0.5.6); the QQ version guard and OneBot reverse WS follow NapCat's own docs.
- **The voice model** — the official DaFeiYu voices are served by **Breeze Blue** (<https://breezeblue.ai>, API `https://api.breeze.blue`). This repository ships no voice model files or weights, only the voice IDs and the call shape used.
- **The Live2D model linked in the docs** — art by @神宫凉子, rigging by @霓虹猫_NeonNeko, edit by @泣零7ero; not in this repo, governed by its own usage notice.
- **live2d/** — **Jingyu Live2D Agent 1.4.0-beta.3** by [InariNGT-Ofiicial](https://github.com/InariNGT-Ofiicial/jingyu-live2d-agent), MIT. Only its source, docs, examples and tests are included; character models are not included.
