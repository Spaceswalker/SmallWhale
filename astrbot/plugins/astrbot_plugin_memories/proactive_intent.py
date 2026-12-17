# -*- coding: utf-8 -*-
# 出处：本项目新增文件（XiaoJing contributors 原创，MIT License，见仓库根目录 LICENSE）
# 随 astrbot_plugin_memories 插件发布；原插件为 若剑清 v0.5.1（MIT，许可见同目录 LICENSE）。
# 转发或改编请保留本声明与出处；第三方思路见 THIRD-PARTY.md。

"""PET3:intent —— 主动开口的「心跳 + 掷骰」概率引擎。

纯函数、零依赖、可离线模拟。设计目标：
  · 冷却每次重抽（不是固定钟点），冷却之后的每一次心跳按概率决定发不发；
  · 概率由「关系底盘 / 当前情绪 / 期待值 / 沉默时长 / 疲惫」共同决定；
  · 生气（v 明显为负）时反而更想说，但又累又烦时会收敛。

调用方只需要两组函数：
    next_cooldown(rng)                     -> 秒（本次冷却）
    compute_p(now, last_chat, v, i, expect)-> (p, terms)
    miss_ok(last_miss, now)                -> bool（「想你」8 小时内只许一次）
"""
from __future__ import annotations
import random

TICK_SECONDS = 8 * 60          # 心跳粒度：没过冷却每 8 分钟掷一次
COOLDOWN_BASE = 60 * 60        # 「60 分钟左右」的基准
COOLDOWN_LO = 0.65             # 39 分钟
COOLDOWN_HI = 1.15             # 69 分钟
MISS_GAP = 8 * 3600
P_CAP = 0.92
P_FLOOR = 0.05


def next_cooldown(rng: random.Random | None = None) -> int:
    """本次冷却：60 分钟 × U(0.65, 1.15) = 39～69 分钟。"""
    r = rng or random
    return int(COOLDOWN_BASE * r.uniform(COOLDOWN_LO, COOLDOWN_HI))


def compute_p(now_ts: float, last_chat: float, v: float = 0.0, i: float = 0.0,
              expect: float = 0.0, in_period: bool = False):
    """返回 (p, terms)。terms 只用于日志，方便调参。"""
    terms = {}
    terms["base"] = 0.68
    # 情绪：v ∈ [-1,1] 归一化后给 0～0.25
    vn = max(-1.0, min(1.0, float(v or 0.0)))
    terms["mood"] = round(0.25 * ((vn + 1.0) / 2.0), 3)
    # 期待：她上次开口后他一直没回（20 分钟以上），她会更想再问一句
    if expect and (now_ts - float(expect)) > 20 * 60:
        terms["expect"] = 0.15
    else:
        terms["expect"] = 0.0
    # 沉默：6 小时起抬升，12 小时更强
    _sil = (now_ts - float(last_chat or 0)) / 3600.0 if last_chat else 99.0
    if _sil > 12.0:
        terms["silence"] = 0.20
    elif _sil > 6.0:
        terms["silence"] = 0.10
    else:
        terms["silence"] = 0.0
    p = sum(terms.values())
    # 又累又烦（i 高、v 负）：收敛，别烦人
    if float(i or 0.0) >= 0.5 and vn < -0.1:
        p *= 0.6
        terms["tired_x"] = 0.6
    # 不开心/酸：更想说一句（冷着问）
    if vn <= -0.35:
        p *= 1.4
        terms["upset_x"] = 1.4
    if in_period:
        p *= 0.7
        terms["period_x"] = 0.7
    p = max(P_FLOOR, min(P_CAP, p))
    return round(p, 3), terms


def miss_ok(last_miss: float, now_ts: float) -> bool:
    """「想你」这类话：两次至少隔 8 小时。"""
    return (now_ts - float(last_miss or 0.0)) >= MISS_GAP


def pick_motive(now_ts: float, last_chat: float, v: float = 0.0,
                expect: float = 0.0, has_thread: bool = False) -> str:
    """决定这次「为什么开口」——只影响由头和语气，不影响发不发。"""
    v = float(v or 0.0)
    sil_h = (now_ts - float(last_chat or 0)) / 3600.0 if last_chat else 99.0
    if v <= -0.35:
        return "angry"
    if expect and (now_ts - float(expect)) > 20 * 60:
        return "waiting"
    if has_thread:
        return "whim"
    if sil_h >= 6.0:
        return "longing"
    if v >= 0.35:
        return "company"
    return "whisper"