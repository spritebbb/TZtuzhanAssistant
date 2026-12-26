# -*- coding: utf-8 -*-
"""主动消息通用生成层：prompt 构造、变体冷却登记、图片生成、文案生成。

从 core/initiative.py 抽出（刀 2）。

## 为什么内部调用写 `ini.xxx`

原实现里这些函数引用的 `chat` / `build_system_prompt` / `load_state` /
`_last_chat_ts` / `stage_of` / `_message` / `_PROACTIVE_VARIANT_KEY`,以及本层三个
互相调用的函数，都是**模块全局名字查找**，所以 `patch.object(initiative, "xxx", ...)`
与 `patch("backend.core.initiative.xxx")` 在原代码里能生效。搬迁后若直接调本模块的
同名符号，这些补丁会静默失效。因此一律写成 `ini.xxx`，读取门面**当前**属性。

`db` / `config` 也一律经门面（`ini.db` / `ini.config`）。原文这两个名字同样是**模块全局
查找**，走门面才能保住「整体替换门面绑定」的原语义；只调 `patch.object(db, "get_user")`
这种改共享实例属性的做法，本地 import 同一对象也能命中，但那就把两种补丁语义混在一起了。
代价：门面必须保留 `config` / `db` 的 import 当兼容接口（门面自己也在用，见门面注释）。

`logger` / `time` / `datetime` / `random` / `Path` / `asyncio` 仍直接引用：它们是单例日志对象
或 stdlib 模块对象，测试打的是**共享模块对象的属性**（`patch("backend.core.initiative.asyncio
.to_thread")` 改的是 asyncio 模块对象本身，本模块 `import asyncio` 拿到同一对象），换模块不影响
补丁生效。⚠️ 绝不可写成 `from asyncio import to_thread`——那会在导入时留下旧引用。
⚠️ 但整体替换门面绑定（`patch.object(initiative, "asyncio"/"time")`）不会传到本模块——
当前没有这种补丁，属于本刀明确接受的边界（GPT 审查已记录）。

`_facade()` 只在函数调用时执行，模块加载期不触发，避免循环导入。

## 状态所有权

`_PROACTIVE_VARIANT_KEY`（dict）**留在门面**，本模块经 `ini._PROACTIVE_VARIANT_KEY`
原地读写。测试会 `ini._PROACTIVE_VARIANT_KEY.clear()` 与直接下标赋值——若在本模块
另建一份，门面那份永远是空的，变体冷却与"无变体写空串"的契约同时失效。

## 绝不能顺手改的行为（迁移前实测锁定，改任一条都会变行为）

1. `generate_proactive_content` **先生成图片、再用 `has_image=bool(image)` 构造 prompt**。
   顺序反了 LLM 会拿到错误提示（无图却说"我做了张图"）。
2. `_build_proactive_prompt` 内含同步 Chroma 检索（`collect_offline_context`），
   **必须经 `asyncio.to_thread`**，两个调用点各一处；直接调用会阻塞事件循环。
3. 图片全链失败（决策拒绝 / 生成返回空 / 文件名为空 / 任一异常）一律退化纯文字，
   不外抛、不因图片失败整条不发。
4. 文案截断 200 字。`generate_proactive_message` 写 `text.strip()[:200] or None`，
   `generate_proactive_content` 写 `text.strip()[:200]` 再用 `if text`——**两种写法
   不同，不要统一**（前者把纯空白变 None 并靠 `or` 兜底，后者的 None 由末尾
   `if text else None` 给出）。
5. `_PROACTIVE_VARIANT_KEY[user_id]` 在 prompt 构造时**总会写入**（无变体写空串）；
   `_mark_proactive_variant_used` 用 `pop` 清键、空串不登记下游、登记异常吞掉。
6. 变体冷却只在**生成成功**后登记：`chat` 抛异常或返回纯空白时都不登记。
7. `_build_proactive_prompt` 的顺序是：`build_system_prompt` → 状态帧（try 吞异常）
   → 时段文案 → `narrative_hint`（try；dream 模式在初识/熟悉阶段降级为 research）
   → `image_hint` → `avoid_facts`（用户禁提记忆，取前 20 条）→ `material_hint`
   （try，受 `features.flag("greeting_material_enabled")` 控制）→ **最后**写变体键。
   三段素材的 import 都在 try 内、函数内，不要提到函数顶部——否则改变异常边界。
8. `chat` 参数固定 `max_tokens=100, temperature=0.85, thinking=False`（小预算，
   思考会吃光预算）。
9. `_generate_proactive_image` 的 `decide_proactive_image` 9 个入参顺序与
   `roll=random.randrange(100)` 原样保留；返回 `f"/api/images/{filename}"`。
"""
from __future__ import annotations

import asyncio
import datetime
import random
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .deferred import module as _deferred_module
from .log import logger

if TYPE_CHECKING:  # 仅类型注解用：from __future__ import annotations 使注解不求值，
    # 因此本模块**加载期不依赖 initiative_delivery**，不给「门面↔实现」新增模块级依赖边。
    from .initiative_delivery import ProactiveMessage


def _facade():
    """运行时取门面模块；只在函数调用时执行，不在模块加载时执行。

    Slice 1.5b-1：门面 ``initiative.py`` 在导入期就把本模块拉起来，本模块若反向
    ``from . import initiative`` 就是「门面 ↔ 实现」的 2-环。这里按名惰性取：
    运行时解析、跟着 ``patch.object(initiative, ...)`` 走，静态图里不留这条边。
    """
    return _deferred_module("initiative")


def _build_proactive_prompt(user_id: str, *, has_image: bool = False) -> list[dict] | None:
    """拼主动消息的 prompt（含状态帧），失败返回 None。"""
    ini = _facade()
    user = ini.db.get_user(user_id)
    if not user:
        return None
    affection_val = user["affection"] or 0
    sys_prompt = ini.build_system_prompt(
        stage=ini.stage_of(affection_val),
        address=user["nickname_pref"] or "",
        lover_confirm=bool(user["lover_confirm"]),
        first_chat=False,
        affection=affection_val,
        user_id=user_id,
    )
    # 注入当前状态帧，让主动消息也符合她此刻的心情
    try:
        from .behavior import build_behavior_frame
        from .seasons import current_season

        _state = ini.load_state(user_id)
        frame = build_behavior_frame(_state, season_line=current_season(user_id, _state)["line"])
        sys_prompt += "\n\n## 此刻状态\n" + frame.compose()
    except Exception:
        pass

    now = datetime.datetime.now()
    h = now.hour
    period = "上午" if h < 12 else "下午" if h < 18 else "晚上"
    narrative_hint = ""
    last_chat = ini._last_chat_ts(user_id)
    if last_chat is not None:
        gap_hours = max(0.0, (time.time() - last_chat) / 3600)
        try:
            from .offline_narrative import collect_offline_context

            narrative = collect_offline_context(user_id, gap_hours, now=now)
            if narrative.mode == "dream" and ini.stage_of(affection_val) in {"初识", "熟悉"}:
                narrative = type(narrative)(
                    mode="research",
                    gap_hours=narrative.gap_hours,
                    recent_lines=narrative.recent_lines,
                    triple_lines=narrative.triple_lines,
                )
            narrative_hint = "\n\n" + narrative.prompt_hint(ini.stage_of(affection_val))
        except Exception as e:
            logger.warning("[主动性] 离线叙事素材整理失败: {}", e)
    image_hint = (
        "\n\n你已经随手做了一张自己的图片准备一起发给对方。"
        "正文只要自然提一句让对方看看，别说提示词、模型、路径或生成过程，也别逐项描述图片。"
        if has_image else ""
    )
    avoid_facts = ini.db.facts_not_for_proactive(user_id)
    avoid_hint = (
        "\n\n用户明确要求这些记忆不要由你主动提起：\n"
        + "\n".join(f"- {fact}" for fact in avoid_facts[:20])
        + "\n不得引用、暗示或围绕它们开启话题；只有用户先提起时才能回应。"
        if avoid_facts else ""
    )
    # F01：主动消息复用问候变体池的素材/方向逻辑（B 普通归来 / D 无素材），
    # 投递仍走 _arbited_proactive 与共享额度；失败静默退回原提示。
    material_hint = ""
    variant = None
    from .features import flag as _flag

    if _flag("greeting_material_enabled"):
        try:
            from .greeting_material import (
                build_material_hint,
                build_variant_hint,
                choose_greeting_variant,
                collect_greeting_material,
            )

            material = collect_greeting_material(user_id, now)
            variant = choose_greeting_variant(user_id, {"material": material}, now=now)
            material_hint = build_material_hint(material) + build_variant_hint(variant)
        except Exception as e:
            logger.warning("[主动性] 问候素材准备失败: {}", e)
            material_hint = ""
            variant = None
    ini._PROACTIVE_VARIANT_KEY[user_id] = variant.id if variant is not None else ""
    return [
        {"role": "system", "content": sys_prompt},
        {
            "role": "user",
            "content": (
                f"现在是{now.month}月{now.day}日{period}，对方有一阵子没来找你了。"
                "你主动想找他一下。别生硬地问「在干嘛」，就像朋友想起对方一样自然地开个头："
                "可以分享一件小事、说一句你刚想到的话、或者轻轻关心一句。"
                "一两句就够，别长篇大论，别解释，别加括号动作。"
                "语气符合你此刻的心情和你们的熟悉程度，别装熟也别太生分。"
                f"{narrative_hint}"
                f"{avoid_hint}"
                f"{image_hint}"
                f"{material_hint}"
            ),
        },
    ]


def _mark_proactive_variant_used(user_id: str) -> None:
    """登记主动消息用到的变体冷却（生成成功才调用；失败静默不占冷却）。

    从 _build_proactive_prompt 留存的进程内键位取出本次选中的变体 id；无变体
    或登记失败都不影响消息本身，只意味着本次不占用 7 天冷却。
    """
    ini = _facade()
    variant_id = ini._PROACTIVE_VARIANT_KEY.pop(user_id, "")
    if not variant_id:
        return
    try:
        from .greeting_material import mark_variant_used

        mark_variant_used(user_id, variant_id)
    except Exception as e:
        logger.warning("[主动性] 变体冷却登记失败: {}", e)


async def generate_proactive_message(user_id: str) -> str | None:
    """为某用户生成一条主动消息。返回文本或 None（失败静默）。"""
    ini = _facade()
    # _build_proactive_prompt 内部含同步 Chroma 检索（collect_offline_context），
    # 放线程池执行，避免慢查询阻塞事件循环
    msgs = await asyncio.to_thread(ini._build_proactive_prompt, user_id)
    if not msgs:
        return None
    try:
        text = await ini.chat(msgs, max_tokens=100, temperature=0.85,
                          thinking=False)  # 小预算：思考会吃光预算
        text = text.strip()[:200] or None
    except Exception as e:
        logger.warning("[主动性] LLM 生成失败: {}", e)
        return None
    if text:
        ini._mark_proactive_variant_used(user_id)
    return text


async def _generate_proactive_image(user_id: str) -> str | None:
    """按关系与状态低频生成自拍/涂鸦，返回前端可访问的 /api/images URL。"""
    try:
        # 取门面放在 try 内：原文整个函数主体都受这个 except 保护，
        # 放到 try 外等于新增一个异常出口（GPT 审查意见）。
        ini = _facade()
        from . import imagegen
        from .proactive_media import decide_proactive_image, proactive_image_prompt

        state = ini.load_state(user_id)
        last_chat = ini._last_chat_ts(user_id)
        gap_hours = max(0.0, (time.time() - last_chat) / 3600) if last_chat else 0.0
        decision = decide_proactive_image(
            stage=state.stage,
            emotion=state.emotion,
            energy=state.energy,
            gap_hours=gap_hours,
            enabled=ini.config.proactive_image_enabled,
            image_service_enabled=imagegen.enabled(),
            chance_percent=ini.config.proactive_image_chance_percent,
            min_mood=ini.config.proactive_image_min_mood,
            roll=random.randrange(100),
        )
        if not decision.create:
            return None
        local_path = await imagegen.generate(proactive_image_prompt(decision.mode))
        if not local_path:
            return None
        filename = Path(local_path).name
        if not filename:
            return None
        return f"/api/images/{filename}"
    except Exception as e:
        logger.warning("[主动性] 主动发图失败，退化为文字: {}", e)
        return None


async def generate_proactive_content(user_id: str) -> ProactiveMessage | None:
    """生成一条完整主动消息；图片失败时自动退化为纯文字。"""
    ini = _facade()
    image = await ini._generate_proactive_image(user_id)
    # _build_proactive_prompt 内部含同步 Chroma 检索，放线程池避免阻塞事件循环
    msgs = await asyncio.to_thread(ini._build_proactive_prompt, user_id, has_image=bool(image))
    if not msgs:
        return None
    try:
        text = await ini.chat(msgs, max_tokens=100, temperature=0.85,
                          thinking=False)  # 小预算：思考会吃光预算
        text = text.strip()[:200]
    except Exception as e:
        logger.warning("[主动性] LLM 生成失败: {}", e)
        return None
    if text:
        ini._mark_proactive_variant_used(user_id)
    return ini._message(text, image) if text else None
