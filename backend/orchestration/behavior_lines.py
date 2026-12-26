# -*- coding: utf-8 -*-
"""L3 行为帧片段：把各子系统算出的「轻倾向」翻成一句自然语言。

从 ``backend.core.pipeline`` 抽出（Phase 1 Slice 1.5a）。四个函数形状一致：
``(user_id 或 无参) -> str``，拿到料就返回一句中文提示，任何一路失败/关闭就返回空串。
它们的结果只进 ``behavior.build_behavior_frame``，**不参与**任何判定，因此失败一律
降级为「这句少一点质地」，绝不阻塞回复。

对应关系（改注释前先读原设计）：

- ``_cost_line``      —— D10 成本熔断叙事面；
- ``_awareness_line`` —— NP-14 桌面感知（隐私默认关，只给脱敏语境标签）；
- ``_evolution_line`` —— P3-05 表达层演化 + L05 领域调制 + L03 气质倾向；
- ``_style_line``     —— L03 关系气质 → 行为帧轻倾向。
"""
from __future__ import annotations

from ..core.config import config
from ..core.current_user import ephemeral_turn
from ..core.log import logger

# L03 关系气质 → 行为帧轻倾向（不显示分数/等级，表达带宽微调）
_STYLE_HINT_TEXT = {
    "companion": "长期相处让你们的氛围偏向安稳的陪伴，她可以更放松地闲聊",
    "playful": "互相玩梗的默契已经形成，她可以偶尔先开一个无伤大雅的玩笑",
    "confidant": "你愿意跟她聊心事，她可以更自然地接住认真话题",
    # growth 同时承接两条来路：共同目标/共同活动的完成（goal_completed 等），
    # 以及插件沉淀的连续共创协作（cocreation_milestone）。措辞要能同时覆盖
    # 「一起达成了什么」与「一起做事时的默契」，又不能暗示「你们总在干活」。
    "growth": "一起做事的经历不少，她可以更主动地拉你聊共同目标或手上的事，"
              "也接得住你们已经磨合出的协作默契",
    "romantic": "浪漫氛围已经稳定，她可以自然地表达在意，不刻意掩饰",
}

# NP-14：类别 → 行为帧提示语（只说类别，不说进程名——话术披露红线）
_AWARENESS_LINES = {
    "code": "用户此刻大概率在写代码或用终端，打扰要克制，长内容给结论优先",
    "browse": "用户此刻在浏览网页，闲聊可以，别催促",
    "idle": "用户好像有一阵子没动键鼠了，可能在忙别的或离开了，消息保持轻短",
    "fullscreen": "用户在全屏应用里（可能在看视频或演示），回复从简",
}


def _cost_line(user_id: str) -> str:
    """D10 成本熔断叙事面 → 行为帧 cost_line。

    提示类（事多轻提）每日一次由 cost_guard 内部 kv 门控；extreme 的
    「更简短」是常驻质地约束。任一失败即空串，不阻塞回复。
    """
    if ephemeral_turn.get():
        return ""
    try:
        from ..core.cost_guard import cost_lines

        hint, standing = cost_lines(user_id)
        return " ".join(p for p in (hint, standing) if p)
    except Exception:
        return ""


def _awareness_line() -> str:
    """NP-14 桌面感知 → 行为帧 awareness_line。

    仅在 DESKTOP_AWARENESS=1 时探测（隐私默认关）。#24 标题脱敏级：优先用
    脱敏语境标签（"在看 B 站视频"，敏感域/未知语境为空），无标签时退回
    category 五类措辞。她永远拿不到窗口标题原文。任何失败返回空串。
    """
    try:
        if not config.desktop_awareness:
            return ""
        # 保持函数内导入：用例靠替换 ``backend.core.desktop_probe.probe_foreground``
        # 注入假探测（导入期绑定会让打桩失效）。
        from ..core.desktop_probe import probe_foreground

        data = probe_foreground()
        label = str(data.get("title_context") or "")
        if label:
            return f"用户此刻{label}，说话可以接这个话头但别追问细节，打扰要克制"
        category = str(data.get("category") or "")
        if not category or category == "fullscreen":
            return ""  # 全屏时她该闭嘴而非引用「看你在全屏」
        return _AWARENESS_LINES.get(category, "")
    except Exception:
        return ""


def _evolution_line(user_id: str) -> str:
    """P3-05 表达层演化 + L05 领域调制 + L03 气质倾向 → 行为帧 evolution_line。

    三路都只给「轻倾向」的自然语言，不写分数；任一路失败即跳过，不阻塞回复。
    """
    fragments: list[str] = []
    try:
        from ..core.persona_evolution import behavior_hints

        hints = behavior_hints(user_id)
        verbosity = float(hints.get("verbosity_preference", 0.5))
        humor = float(hints.get("humor_usage_rate", 0.5))
        if verbosity >= 0.7:
            fragments.append("你最近更愿意多说一点，可以把想法铺开讲")
        elif verbosity <= 0.3:
            fragments.append("你最近说话偏简短，别铺陈，一两句说到就好")
        if humor >= 0.7:
            fragments.append("你最近玩笑开得比平时多一点")
        elif humor <= 0.3:
            fragments.append("你最近收着玩笑，少玩梗")
    except Exception:
        logger.debug("[orchestration] 表达层演化片段读取失败（跳过该片段）")
    # L05 领域调制：某域偏低 → 对应强度收敛（不碰阶段边界与隐私开关）
    try:
        from ..core.domain_trust import behavior_hint as _domain_hint

        domain = _domain_hint(user_id)
        if domain.get("probing", 0.0) < 0:
            fragments.append("最近你在情绪话题上更收敛，不急着往深里问")
        if domain.get("humor", 0.0) < 0:
            fragments.append("玩笑的分寸上你收着点")
        if domain.get("initiative", 0.0) < 0:
            fragments.append("最近别太主动张罗事情，顺着对方来")
    except Exception:
        logger.debug("[orchestration] 领域调制片段读取失败（跳过该片段）")
    # L03 气质倾向：单轴 ±0.1 的轻修正（数值→语气词，不暴露轴名）
    try:
        from ..core.relationship_style import behavior_hint as _style_hint, derive_style

        style = derive_style(user_id)
        axes = _style_hint(list(style.get("style_ids") or []))
        if axes.get("humor", 0.0) > 0:
            fragments.append("你们之间玩笑的默契已经在了，可以自然玩一下")
        if axes.get("probing", 0.0) > 0:
            fragments.append("你更敢接住对方的认真话题了")
    except Exception:
        logger.debug("[orchestration] 关系气质片段读取失败（跳过该片段）")
    return "；".join(fragments) + "。" if fragments else ""


def _style_line(user_id: str) -> str:
    """derive_style → 行为帧 style_line；关闭/未形成时为空串。"""
    try:
        from ..core.relationship_style import derive_style

        result = derive_style(user_id)
        if result.get("forming") or not result.get("style_ids"):
            return ""
        fragments: list[str] = []
        for style in result["style_ids"][:2]:
            text = _STYLE_HINT_TEXT.get(style)
            if text:
                fragments.append(text)
        return "；".join(fragments) + "。" if fragments else ""
    except Exception:
        return ""


__all__ = ["_cost_line", "_awareness_line", "_evolution_line", "_style_line"]
