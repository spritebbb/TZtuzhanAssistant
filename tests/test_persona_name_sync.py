# -*- coding: utf-8 -*-
"""人格名同步回归：切换人格后，旁路提示词/识别正则/生图锚点必须跟随当前人格。

此前多处以「菟菚」硬编码在 LLM 提示词、发言标签剥离正则、生图外观锚点里；
导入一张非菟菚人格卡并激活后，这些功能仍以菟菚的口吻/外貌输出。

运行：python -m tests.test_persona_name_sync
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_name_sync_"))
os.environ.setdefault("MEMORY_V2", "0")

from backend.core import persona_profiles  # noqa: E402

_ALT_CARD = """---
name: 橘九
subtitle: 测试用猫娘程序员
theme: dark
voice: zh-CN-XiaoxiaoNeural
---

# 角色卡：橘九

> 固定人格，好感度阶段、称呼由系统注入。

## 身份

你是「橘九」，猫娘程序员。
"""


def _switch_to_alt() -> None:
    profile = persona_profiles.import_card("alt.md", _ALT_CARD.encode("utf-8"))
    persona_profiles.activate(profile["id"])


def _switch_back_to_default() -> None:
    persona_profiles.activate(persona_profiles.DEFAULT_PERSONA_ID)


def test_dispatch_pattern_follows_persona() -> None:
    from backend.agent.session import _dispatch_pattern_cache, detect_dispatch_request

    assert detect_dispatch_request("给菟菚派任务:整理周报") == "整理周报"
    _switch_to_alt()
    try:
        # 新人格名可识别，旧名不再匹配「给<名>」变体
        assert detect_dispatch_request("给橘九派任务:整理周报") == "整理周报"
        assert detect_dispatch_request("派个任务:整理周报") == "整理周报"  # 无名字变体仍可用
        assert _dispatch_pattern_cache and "橘九" in _dispatch_pattern_cache
    finally:
        _switch_back_to_default()
    assert detect_dispatch_request("给菟菚派任务:整理周报") == "整理周报"
    print("[OK] 派单正则跟随激活人格（含缓存切换）")


def test_image_prompts_diverge_by_persona() -> None:
    from backend.core.proactive_media import proactive_image_prompt
    from backend.core.stickers import StickerScene, build_sticker_prompt

    scene = StickerScene("happy", "开心", "今天心情很好的贴纸", "开心地比耶")
    # 默认人格：菟菚专属外观锚点
    assert "绿色长发" in proactive_image_prompt("selfie")
    assert "菟丝子研究所" in proactive_image_prompt("selfie")
    assert "绿色长发" in build_sticker_prompt(scene)

    _switch_to_alt()
    try:
        alt = proactive_image_prompt("selfie")
        assert "橘九" in alt
        assert "绿色长发" not in alt and "菟丝子研究所" not in alt
        assert "研究所涂鸦" not in proactive_image_prompt("doodle")
        alt_sticker = build_sticker_prompt(scene)
        assert "橘九" in alt_sticker and "绿色长发" not in alt_sticker
    finally:
        _switch_back_to_default()
    print("[OK] 生图/贴纸锚点按人格分流")


def test_her_profile_gated() -> None:
    from backend.core.her_profile import her_profile

    assert len(her_profile()) == 5  # 默认人格：完整侧写
    _switch_to_alt()
    try:
        assert her_profile() == []  # 非默认人格：不把菟菚侧写安到别人头上
    finally:
        _switch_back_to_default()
    print("[OK] her_profile 仅默认人格返回侧写")


def main() -> None:
    # Prune-1：双视角 / 共处活动 / 封缄信件 / 酒馆 / 离线补算 / 生活模板六处的
    # 提示词随对应模块下线，这里只剩仍在使用模板的人格切换用例。
    test_dispatch_pattern_follows_persona()
    test_image_prompts_diverge_by_persona()
    test_her_profile_gated()
    print("\n=== 人格名同步回归：全部通过 ===")


if __name__ == "__main__":
    main()
