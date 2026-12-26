# -*- coding: utf-8 -*-
"""Slice B 情绪单一真相源回归：离散情绪 → mood 0-100 的单向投影。

背景（状态机重塑 Slice B）：情绪的唯一权威来源是离散情绪（``state:emotions``）。
``users.mood_value`` 降级为**只读镜像**，心情值必须由
``project_mood_value(离散情绪, energy=…, tension=…)`` 现算。此前 ``load_state``
和 ``mood.current_mood`` 都是"读镜像 + 漂移写库"，于是离散情绪按半衰期归零之后
心情会卡死在最后一次写入的历史值上（永远好不起来），而且"读心情"本身是写库动作。

覆盖：
1. 四处同源：apply_emotion 之后 load_state / mood.current_mood / /api/meta /
   visual_state 四处的口径完全一致；
2. 自然回归：离散情绪消退归零后心情自动回到冷静基准，绝不卡死在历史镜像值；
3. 重复冲击单调递增 + 精力边界（35 / 91）冷静基准稳落 54..63（慵懒档）；
4. ``mood.current_mood`` 零 SQLite 写副作用（users.mood_value / mood_log 不变）；
5. ``impulse_to_emotion(0, "")`` 返回 None（道歉 delta=0 不误写新情绪）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tz_ets_"))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.api.meta import router as meta_router  # noqa: E402
from backend.core import mood, presence, state  # noqa: E402
from backend.core.emotion_state import (  # noqa: E402
    KV_EMOTIONS,
    apply_emotion,
    impulse_to_emotion,
    load_emotions,
    project_mood_value,
)
from backend.core.userdb import db, kv_del  # noqa: E402


def _seed(uid: str) -> None:
    """干净起点：有用户行、没有任何离散情绪。"""
    db.ensure_user(uid)
    kv_del(uid, KV_EMOTIONS)


def _pin_energy(monkeypatch, energy: int) -> None:
    """把精力推导钉成常量。

    投影里的精力维度若跟着真实钟点走，断言会随执行时刻漂移
    （``_derive_base_energy`` 走昼夜节律折线 + 天气偏移）。
    """
    monkeypatch.setattr(
        state, "_derive_energy_details",
        lambda user_id, updated: (energy, False, None),
    )


def _mood_log_rows(uid: str) -> int:
    row = db.conn.execute(
        "SELECT COUNT(*) AS n FROM mood_log WHERE user_id = ?", (uid,)
    ).fetchone()
    return int(row["n"])


# --------------------------------------------------------------------------- #
# 1) 四处同源
# --------------------------------------------------------------------------- #
def test_four_way_single_source(monkeypatch) -> None:
    uid = "ets-four-way"
    _seed(uid)
    _pin_energy(monkeypatch, 60)

    apply_emotion(uid, "anger", 0.7)

    st = state.load_state(uid)
    expected = project_mood_value(load_emotions(uid), energy=st.energy, tension=st.tension)
    assert st.emotion == expected
    assert expected < 45, f"anger 0.7 不应落在冷静基准：{expected}"

    mood_value, mood_label = mood.current_mood(uid)
    assert (mood_value, mood_label) == (expected, st.emotion_name), (
        "mood.current_mood 与 load_state 口径必须一致",
        mood_value, mood_label, expected, st.emotion_name,
    )

    view = presence.visual_state(uid)
    assert view["mood_label"] == st.emotion_name

    app = FastAPI()
    app.include_router(meta_router)
    with patch("backend.api.meta.active_user_id", return_value=uid), TestClient(app) as client:
        payload = client.get("/api/meta").json()

    assert payload["mood"]["value"] == expected, payload["mood"]
    assert payload["mood"]["label"] == st.emotion_name
    assert payload["visual_state"]["mood_label"] == st.emotion_name
    # negative_mood 也来自同一份离散情绪（anger 0.7 → 在生气 / high）
    assert payload["negative_mood"]["active"] is True
    assert payload["negative_mood"]["kind"] == "在生气"


# --------------------------------------------------------------------------- #
# 2) 自然回归：离散情绪归零 → 回到冷静基准，不卡在历史镜像
# --------------------------------------------------------------------------- #
def test_decay_returns_to_calm_baseline(monkeypatch) -> None:
    uid = "ets-decay"
    _seed(uid)
    _pin_energy(monkeypatch, 60)

    stale_mirror = 88
    db.set_mood(uid, stale_mirror)  # 历史镜像：故意写成"心情很好"
    assert db.get_mood(uid)[0] == stale_mirror

    # 两天前种下的 anger：半衰期 4h → 12 个半衰期后强度远低于 0.05，必然移除
    apply_emotion(uid, "anger", 0.9, now=datetime.now() - timedelta(hours=48))
    assert load_emotions(uid) == [], "48h 后 anger 应已消退归零"

    calm = project_mood_value([], energy=60, tension=0)
    assert calm == 58, f"精力 60 的冷静基准应为 58：{calm}"

    st = state.load_state(uid)
    assert st.emotion == calm, f"应回到冷静基准，实际 {st.emotion}"
    assert st.emotion != stale_mirror, "心情不得卡死在历史 db.set_mood 镜像值"
    assert mood.current_mood(uid)[0] == calm


# --------------------------------------------------------------------------- #
# 3) 重复冲击单调递增 + 精力边界
# --------------------------------------------------------------------------- #
def test_repeat_impulse_monotonic_and_energy_bounds(monkeypatch) -> None:
    for energy in (35, 91):
        uid = f"ets-energy-{energy}"
        _seed(uid)
        _pin_energy(monkeypatch, energy)

        # 全天候精力边界：冷静基准稳落慵懒档 45–64（实测 54..63）
        base = project_mood_value([], energy=energy, tension=0)
        assert 54 <= base <= 63, f"精力 {energy} 的冷静基准越界：{base}"
        assert mood.mood_label(base)[0] == "慵懒", (energy, base)
        assert state.load_state(uid).emotion == base, "无离散情绪时心情=冷静基准"

        first = state.apply_impulse(
            uid, emotion_delta=10, emotional_hit="被夸了", emotional_weight=0.9,
            text="你今天真好看",
        )
        assert first.emotion > 60, f"精力 {energy} 首次 +10 后应回到 60 以上：{first.emotion}"

        # 同一句原文再来一次：DF-8 只挡记忆类写入，情绪本体仍按步长递增
        second = state.apply_impulse(
            uid, emotion_delta=10, emotional_hit="被夸了", emotional_weight=0.9,
            text="你今天真好看",
        )
        assert second.emotion > first.emotion, (
            "同情绪连续冲击必须严格单调递增", first.emotion, second.emotion,
        )
        assert len(state.recall_event_memory(uid)) == 1, "DF-8 去重仍然保留"


# --------------------------------------------------------------------------- #
# 4) 读心情零写库
# --------------------------------------------------------------------------- #
def test_current_mood_has_no_write_side_effects(monkeypatch) -> None:
    uid = "ets-readonly"
    _seed(uid)
    _pin_energy(monkeypatch, 60)
    apply_emotion(uid, "joy", 0.6)

    mirror_before = db.get_mood(uid)
    rows_before = _mood_log_rows(uid)

    first = mood.current_mood(uid)
    second = mood.current_mood(uid)

    assert first == second, (first, second)
    assert first[0] == project_mood_value(load_emotions(uid), energy=60, tension=0)
    assert db.get_mood(uid) == mirror_before, "current_mood 不得改写 users.mood_value"
    assert _mood_log_rows(uid) == rows_before, "current_mood 不得新增 mood_log 趋势点"


# --------------------------------------------------------------------------- #
# 5) 冲量映射：delta=0 且无 hit → None
# --------------------------------------------------------------------------- #
def test_impulse_to_emotion_zero_delta_without_hit() -> None:
    assert impulse_to_emotion(0, "") is None
    assert impulse_to_emotion(0, "   ") is None, "纯空白 hit 等同于没有 hit"

    # 反向对照：有关键词或非零 delta 时必须给出映射（防空转实现）
    assert impulse_to_emotion(0, "被冒犯了")[0] == "anger"
    assert impulse_to_emotion(-3, "")[0] == "sadness"
    assert impulse_to_emotion(-12, "")[0] == "hurt"
    assert impulse_to_emotion(10, "")[0] == "joy"
    assert impulse_to_emotion(5, "你被感动了")[0] == "tenderness"
    name, intensity = impulse_to_emotion(10, "")
    assert 0.25 <= intensity <= 0.95
