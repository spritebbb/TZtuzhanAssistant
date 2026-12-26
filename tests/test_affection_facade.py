# -*- coding: utf-8 -*-
"""Slice A（状态机重塑）门面回归：affection.py 瘦身取证 + 文本判定口径 + 同源派生。

三条验收锚点：

1. **门面形状是硬约束**：``affection.py`` ≤ 340 行、AST 里零 ``mood`` 导入（含函数内），
   且历史死代码（脏字根展开表、内存刷屏态、单日扣分累计）不再作为模块属性存在；
2. **文本判定口径与旧实现对齐**：辱骂命中「你这个傻逼 / 你是不是傻逼啊 / 去死吧」，
   但「傻逼领导（骂别人）/ 垃圾分类（易误伤）」不命中；
3. **派生同源**：``describe`` 与 ``display`` 都读 ``dimensions_of`` 的 min(trust, intimacy)，
   ``apply_abuse_penalty`` 不再读心情，且跟随 ``patch("...affection.check_abuse")``。

为什么行数与 AST 要写进用例：``affection.py`` 曾是 816 行的杂物间（常量 + 文本判定 +
刷屏内存态 + 心情倍率 + 阶段派生混在一起）。行数是「干净度没被一点点啃回去」的廉价
哨兵；``mood`` 导入是「关系数值不再被心情倍率隐式缩放」的结构证据——两者都读文件，
毫秒级、无副作用。
"""
from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
AFFECTION = ROOT / "backend" / "core" / "affection.py"
LEGACY = ROOT / "backend" / "core" / "_affection_legacy.py"

#: Slice A 的行数上限：门面只留「二维入账 + 派生 + 时间维度 + 钩子登记」。
MAX_LINES = 340

#: 必须从 affection 消失的历史符号（脏字根展开 / 刷屏内存态 / 单日扣分累计 / 聊天加分）。
REMOVED_SYMBOLS = (
    "_ABUSE_ROOTS", "_ABUSE_SUFFIXES", "_ABUSE_ALIASES", "_PINYIN_ALIASES",
    "_expand_abuse_words", "_ABUSE_EXPANDED", "_abuse_set", "_ABUSE_EN_WORDS",
    "_SPAM_WINDOW_SECONDS", "_SPAM_MAX_COUNT", "_timestamps", "_spam_triggered",
    "_spam_hit", "_cleanup_timestamps", "SPAM_PENALTY",
    "_daily_penalty_total", "_penalty_ok", "DAILY_PENALTY_LIMIT",
    "DAY_FIRST_BONUS", "DAILY_COMPANION",
)

#: 调用方/测试按 ``patch("backend.core.affection.<name>")`` 打桩，名字消失即静默失效。
PATCHABLE_NAMES = (
    "schedule", "check_abuse", "check_sharing", "check_bad_address",
    "check_early_confession", "check_care", "check_apology", "check_compliment",
    "check_nickname_used", "try_daily_bonus", "apply_relationship_event", "dimensions_of",
)


def _mood_imports(path: Path) -> list[str]:
    """列出文件里指向 ``mood`` 的 import（模块级 + 函数内，``from . import mood`` 也算）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            hits += [a.name for a in node.names if a.name.split(".")[-1] == "mood"]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.split(".")[-1] == "mood":
                hits.append(f"from {module} import ...")
            elif not module and any(a.name == "mood" for a in node.names):
                hits.append(f"from . import ... mood（line {node.lineno}）")
    return hits


def test_affection_facade_stays_slim_and_mood_free() -> None:
    """affection.py ≤ 340 行；affection / legacy 都零 mood 导入。"""
    lines = len(AFFECTION.read_text(encoding="utf-8").splitlines())
    assert lines <= MAX_LINES, (
        f"affection.py 已涨到 {lines} 行（上限 {MAX_LINES}）：它是二维关系门面，"
        f"文本判定/legacy 留痕应放 _affection_legacy，心情相关逻辑根本不该进来。"
    )
    assert _mood_imports(AFFECTION) == [], (
        f"affection.py 不得导入 mood：{[_mood_imports(AFFECTION)]}。心情只由 pipeline 的 "
        f"apply_impulse 驱动，关系数值不再被心情倍率隐式缩放（Slice A）。"
    )
    assert _mood_imports(LEGACY) == [], (
        f"_affection_legacy.py 不得导入 mood：{[_mood_imports(LEGACY)]}。"
    )


def test_dead_state_and_abuse_expansion_tables_are_gone() -> None:
    """脏字根展开表 / 刷屏内存态 / 单日扣分累计 / 聊天加分常量不得回流。"""
    from backend.core import _affection_legacy as legacy
    from backend.core import affection

    leaked = [name for name in REMOVED_SYMBOLS if hasattr(affection, name)]
    assert not leaked, f"affection.py 仍有历史死代码：{leaked}"
    legacy_leaked = [name for name in ("_ABUSE_ROOTS", "_expand_abuse_words", "_abuse_set",
                                       "_ABUSE_EXPANDED", "_PINYIN_ALIASES")
                     if hasattr(legacy, name)]
    assert not legacy_leaked, f"legacy 里也不许留运行时脏字展开表：{legacy_leaked}"


def test_reexports_and_patch_targets_resolve() -> None:
    """``__all__`` 里每个名字都得真存在，patch 目标必须是本模块自己的属性。"""
    from backend.core import affection

    missing = [name for name in affection.__all__ if not hasattr(affection, name)]
    assert not missing, f"__all__ 声明了不存在的符号：{missing}"
    absent = [name for name in PATCHABLE_NAMES if name not in vars(affection)]
    assert not absent, (
        f"这些名字必须是 affection 模块自身的属性，否则 patch(...) 静默失效：{absent}"
    )


def test_check_abuse_hits_abuse_and_spares_benign_text() -> None:
    """正反例：直接辱骂命中；骂别人 / 易误伤词不命中。"""
    from backend.core import affection

    for text in ("你这个傻逼", "你是不是傻逼啊", "去死吧"):
        assert affection.check_abuse(text) is True, f"应判为辱骂：{text}"
    for text in ("傻逼领导", "垃圾分类", "傻逼同事", "今天天气不错"):
        assert affection.check_abuse(text) is False, f"不应判为辱骂：{text}"


def test_describe_and_display_share_dimensions_source() -> None:
    """``describe`` 与 ``display`` 必须同源读 ``dimensions_of``（主维 = min 两维）。"""
    from backend.core import affection
    from backend.core.userdb import db

    uid = "facade-same-source"
    db.ensure_user(uid)
    with patch.object(affection, "dimensions_of", return_value=(12, 40)):
        view = affection.display(uid)
        text = affection.describe(uid)

    assert (view["trust"], view["intimacy"]) == (12, 40)
    assert view["value"] == 12 and view["fill"] == 12, "双门槛主维必须是 min(trust, intimacy)"
    assert view["stage"] == affection.stage_of(12)
    assert "好感度 12" in text, f"describe 未按 min 维读数：{text}"
    assert affection.stage_of(12) in text, f"describe 阶段与 display 不一致：{text}"


def test_apply_abuse_penalty_never_reads_mood() -> None:
    """辱骂兜底只写一条 legacy 留痕，不碰心情（命中打桩即失败）。"""
    from backend.core import affection, mood
    from backend.core.userdb import db

    uid = "facade-abuse"
    db.ensure_user(uid)
    calls: list[tuple[str, int, str]] = []

    def boom(*_args, **_kwargs):
        raise AssertionError("apply_abuse_penalty 不得再读心情（Slice A 已下线倍率缩放）")

    def spy_aff(user_id: str, delta: int, reason: str) -> None:
        calls.append((user_id, delta, reason))

    with patch.object(db, "update_affection", new=spy_aff), \
            patch.object(mood, "idle_decay_if_due", new=boom), \
            patch.object(mood, "mood_bonus_multiplier", new=boom):
        assert affection.apply_abuse_penalty(uid, "你是不是傻逼啊") is True
        assert calls == [(uid, -5, "辱骂")], f"应写一条 legacy 留痕：{calls}"
        assert affection.apply_abuse_penalty(uid, "今天天气不错") is False

    assert len(calls) == 1, f"未命中不应留痕：{calls}"


def test_apply_abuse_penalty_follows_patched_check_abuse() -> None:
    """``patch("backend.core.affection.check_abuse")`` 必须真的改变兜底行为。

    这是「薄包装而不是直接转发 _affection_legacy.apply_abuse_penalty」的验收点：
    转发版本里 legacy 用自己的 ``check_abuse`` 引用，patch 会静默失效。
    """
    from backend.core import affection
    from backend.core.userdb import db

    uid = "facade-abuse-patch"
    db.ensure_user(uid)
    with patch.object(db, "update_affection", new=lambda *a, **k: None), \
            patch("backend.core.affection.check_abuse", return_value=True):
        assert affection.apply_abuse_penalty(uid, "完全无害的一句话") is True
