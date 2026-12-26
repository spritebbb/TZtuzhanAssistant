# -*- coding: utf-8 -*-
"""P1-02 语境注册表回归：生命周期（sticky/cooldown）、源失效重验、幂等提交与人格隔离。

Prune-1（2026-10 极简地基）：共同清单（``core.colists``）整片下线，注册表不再有
colists provider，本文件改用**测试自带的 provider**（``register_provider`` 是公开
注册入口）来验证注册表本身的契约——选择、渲染、sticky/cooldown、源重验、幂等提交
与人格作用域隔离。这样「注册表怎么管语境」仍有回归，且不依赖已删功能。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_ctxreg_"))

QUERY = "最近在听什么歌？给我推荐几首"
IDLE_QUERY = "今天好累啊，什么都不想干"

#: 测试 provider 的「源」：source_id → 文本。refresh 重验时按它判断源还在不在。
_SOURCES: dict[str, dict[str, str]] = {}


def _make_provider():
    """一个最小 provider：话题命中（含「歌」）时产出当前用户登记的那条语境。"""
    from backend.core.context_registry import ContextCandidate, ContextEntry, ContextProvider

    class _ProbeProvider(ContextProvider):
        def __init__(self) -> None:
            self.entry = ContextEntry(
                id="probe", namespace="test/probe", source_type="probe_item",
                priority=50.0,
            )

        def _candidate(self, source_id: str, text: str, version: str = "1") -> ContextCandidate:
            return ContextCandidate(
                entry_id=self.entry.id,
                source_id=source_id,
                source_version=version,
                text=text,
                token_count=len(text),
                source_namespace=self.entry.namespace,
                priority=self.entry.priority,
                relevance=1.0,
            )

        def collect(self, user_id, query, state, turn_id):
            if "歌" not in query:
                return []
            items = _SOURCES.get(user_id) or {}
            return [self._candidate(sid, text) for sid, text in items.items()]

        def refresh(self, user_id, source_id):
            items = _SOURCES.get(user_id) or {}
            text = items.get(source_id)
            return None if text is None else self._candidate(source_id, text)

        def render(self, candidates):
            return "你们攒过的歌单：\n" + "\n".join(c.text for c in candidates)

    return _ProbeProvider()


def _setup(uid: str, source_id: str = "1", text: str = "深夜歌单：夜航星、慢速公路") -> None:
    from backend.core.context_registry import register_provider
    from backend.core.userdb import db

    db.ensure_user(uid)
    register_provider(_make_provider())
    _SOURCES[uid] = {source_id: text}


def test_provider_collect_and_render() -> int:
    from backend.core.context_registry import collect_context

    uid = "ctxreg-parity"
    _setup(uid)

    # 无关聊天：零注入
    sel_idle = collect_context(uid, IDLE_QUERY, turn_id=1)
    assert not sel_idle.items and sel_idle.assemble() == "", "无关聊天必须零注入"

    # 话题命中：渲染文本由 provider 决定，来源属性完整
    sel = collect_context(uid, QUERY, turn_id=2)
    assert sel.items and "夜航星" in sel.assemble(), "命中话题应注入语境正文"
    assert sel.items[0].source_id == "1"
    assert sel.items[0].fresh and sel.fresh_entry_keys == {"probe:1"}
    assert sel.explain()[0]["reasons"] == ["topic_match"]
    print("[OK] provider 收集/渲染与来源属性（含无关聊天零注入）")
    return 0


def test_lifecycle_sticky_and_cooldown() -> int:
    from backend.core.context_registry import collect_context, commit_context_turn
    from backend.core.userdb import db

    uid = "ctxreg-lifecycle"
    _setup(uid)

    # turn 1：话题命中并成功提交 → sticky_until=3, cooldown_until=7
    sel1 = collect_context(uid, QUERY, turn_id=1)
    commit_context_turn(uid, 1, sel1.fresh_entry_keys)
    row = db.conn.execute(
        "SELECT * FROM context_lifecycle WHERE user_id=? AND entry_id=?",
        (uid, "probe:1"),
    ).fetchone()
    assert row is not None and row["sticky_until_turn"] == 3 and row["cooldown_until_turn"] == 7

    # turn 2：话题没接上（普通轮）→ sticky 注入，但不刷新生命周期
    sel2 = collect_context(uid, IDLE_QUERY, turn_id=2)
    assert len(sel2.items) == 1 and not sel2.items[0].fresh, "粘性窗口内应延续注入"
    assert not sel2.fresh_entry_keys, "非命中轮不产生 fresh（不续 sticky）"
    commit_context_turn(uid, 2, sel2.fresh_entry_keys)  # 空集合 no-op
    row2 = db.conn.execute(
        "SELECT last_committed_turn FROM context_lifecycle WHERE user_id=? AND entry_id=?",
        (uid, "probe:1"),
    ).fetchone()
    assert row2["last_committed_turn"] == 1, "非命中轮不得刷新生命周期"

    # turn 3：粘性窗口内（sticky_until=3）仍延续
    sel3 = collect_context(uid, IDLE_QUERY, turn_id=3)
    assert len(sel3.items) == 1 and not sel3.items[0].fresh

    # turn 4：粘性已过、处于冷却（cooldown_until=7）→ 静默
    sel4 = collect_context(uid, IDLE_QUERY, turn_id=4)
    assert not sel4.items, "冷却期内不得冷启动注入"

    # 冷却期内 fresh 命中不受限（用户明确聊到就给）
    sel5 = collect_context(uid, QUERY, turn_id=5)
    assert sel5.items and sel5.items[0].fresh

    # turn 8：冷却结束后的普通轮也静默（无 sticky 可续）
    sel8 = collect_context(uid, IDLE_QUERY, turn_id=8)
    assert not sel8.items
    print("[OK] sticky=2 / cooldown=4 生命周期（非命中不续、fresh 不受限）")
    return 0


def test_source_invalidation_beats_sticky() -> int:
    from backend.core.context_registry import collect_context, commit_context_turn

    uid = "ctxreg-invalidate"
    _setup(uid)
    sel1 = collect_context(uid, QUERY, turn_id=1)
    commit_context_turn(uid, 1, sel1.fresh_entry_keys)

    # 源消失（取消/删除）：sticky 轮重验失败 → 静默退场
    _SOURCES[uid] = {}
    sel2 = collect_context(uid, IDLE_QUERY, turn_id=2)
    assert not sel2.items, "源关闭/取消必须优先于 sticky"
    print("[OK] 源失效优先于 sticky（每轮重验）")
    return 0


def test_idempotent_commit_and_persona_isolation() -> int:
    from backend.core.context_registry import collect_context, commit_context_turn
    from backend.core.userdb import db

    uid = "ctxreg-idem"
    _setup(uid)
    sel1 = collect_context(uid, QUERY, turn_id=10)
    commit_context_turn(uid, 10, sel1.fresh_entry_keys)
    commit_context_turn(uid, 10, sel1.fresh_entry_keys)  # 重试同一轮
    rows = db.conn.execute(
        "SELECT COUNT(*) AS n FROM context_lifecycle WHERE user_id=?", (uid,)
    ).fetchone()
    assert rows["n"] == 1, "同一轮重复提交不多扣"

    # 人格隔离：另一 user_id（persona scope 后缀）互不可见
    uid2 = "ctxreg-idem::persona::other"
    sel2 = collect_context(uid2, QUERY, turn_id=11)
    assert not sel2.items, "其它人格作用域没有这份语境源"
    print("[OK] 幂等提交 + 人格作用域隔离")
    return 0


def test_flag_default_on_and_reset_table() -> int:
    from backend.core.features import flag
    from backend.core.userdb import db

    # 2026-09-08 拍板：开关接入设置页面板后默认开启（体验收口迭代）。
    assert flag("context_registry_enabled") is True, "开关默认开启（设置页可关闭）"
    db.conn.execute("DELETE FROM context_lifecycle")
    db.conn.commit()
    print("[OK] 开关默认开 + 生命周期表可清理（已入 reset 清单）")
    return 0


def main() -> int:
    failed = (
        test_provider_collect_and_render()
        + test_lifecycle_sticky_and_cooldown()
        + test_source_invalidation_beats_sticky()
        + test_idempotent_commit_and_persona_isolation()
        + test_flag_default_on_and_reset_table()
    )
    if failed:
        print(f"\n=== P1-02 语境注册表：{failed} 项失败 ===")
        return 1
    print("\n=== P1-02 语境注册表：全部通过 ===")
    return 0


def test_main() -> None:
    """原生入口：语境注册表的收集/渲染、生命周期、源重验与幂等提交。"""
    main()


if __name__ == "__main__":
    raise SystemExit(main())
