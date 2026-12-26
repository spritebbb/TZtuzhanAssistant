# -*- coding: utf-8 -*-
"""边界回归单测：把历史审查中锁定的边界 bug 沉淀成 pytest 可收集的用例。

pytest.ini 配置 python_functions = suite_*，本文件所有测试函数用 suite_ 前缀
（而非 test_），由 `pytest tests/` 直接收集执行，不依赖 test_suite_runner.py
的子进程编排。

覆盖（对应 CODE-REVIEW-V15.md 各轮修复）：
1. 降级路径辱骂「双扣」：perception._fallback_rule 辱骂时 affection_delta 必须为 0，
   好感度统一交关键词兜底 apply_abuse_penalty，避免「apply_impulse -5 + 兜底 -5」。
2. 归档搜索返回面收窄：preview 摘要生成 + 查询词长度上限 + 命中不含完整 messages。
3. 主动消息幂等：最后一条 bot content 相同则跳过落库（防重启/重连重复气泡）。
4. 归档搜索路由顺序：/archives/search 必须在 /archives/{id} 动态路由之前声明。
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import get_type_hints

import pytest


# ---- 1. 降级路径辱骂双扣 ----

def suite_fallback_abuse_has_zero_affection_delta():
    """降级规则判定为辱骂时，affection_delta 必须为 0（好感度交关键词兜底）。

    若这里返回 -5，pipeline 会「apply_impulse(-5) + apply_abuse_penalty(-5)」双扣。
    """
    from backend.core.perception import _fallback_rule
    from backend.core import affection

    # 选一个明确命中辱骂词库的输入（避免「骂别人」被 _ABUSE_OTHER_TARGET 过滤）
    abuse_text = "你这个傻逼"
    assert affection.check_abuse(abuse_text), "测试输入应命中辱骂词库"

    r = _fallback_rule(abuse_text)
    assert r["degraded"] is True, "降级结果必须标记 degraded"
    assert r["abuse"] is True
    assert r["affection_delta"] == 0, (
        "降级辱骂的 affection_delta 必须为 0，否则 pipeline 会双扣 "
        f"（实际={r['affection_delta']}）"
    )
    # 情绪冲击仍要保留（这是 emotion 维度，非好感度维度，不该被清掉）
    assert r["emotional_hit"] == "被冒犯了"


def suite_fallback_non_abuse_keeps_affection_delta():
    """降级规则对正向信号（关心）仍保留 affection_delta（语义覆盖不到的部分）。"""
    from backend.core.perception import _fallback_rule
    from backend.core import affection

    care_text = "你辛苦了，早点休息"
    if not affection.check_care(care_text):
        pytest.skip("关心词库未命中测试输入，跳过")

    r = _fallback_rule(care_text)
    assert r["degraded"] is True
    assert r["affection_delta"] == 1, "降级关心仍应保留 affection_delta=1"


# ---- 2. 归档搜索返回面收窄 ----

def suite_archive_preview_extracts_hit_context():
    """preview 应抽取出含命中词的摘要片段，而非返回完整消息或空串。"""
    from backend.session.store import _preview_for

    messages = [
        {"role": "user", "content": "今天天气不错"},
        {"role": "bot", "content": "我查了襄阳的天气预报，明天会下雨"},
    ]
    payload = importlib.import_module("json").dumps(messages, ensure_ascii=False)

    preview = _preview_for(payload, "天气")
    assert "天气" in preview, f"preview 应包含命中词（实际={preview!r}）"


def suite_archive_preview_returns_empty_for_bad_json():
    """messages_json 损坏时 preview 返回空串，不抛异常。"""
    from backend.session.store import _preview_for
    assert _preview_for("{not valid json", "任意词") == ""


def suite_archive_search_caps_query_length():
    """超长查询词应被截断到 _SEARCH_QUERY_MAX，避免超长 LIKE 输入。"""
    from backend.session import store

    assert store._SEARCH_QUERY_MAX == 200
    assert store._SEARCH_LIMIT == 50


def suite_archive_search_treats_wildcards_literally(tmp_path, monkeypatch):
    """搜索框里的 SQL LIKE 通配符应当按普通字符匹配。"""
    from backend.core.persona_profiles import active_id
    from backend.session import store

    monkeypatch.setattr(store, "_DB", tmp_path / "wildcards.db")
    store._init()
    conn = store._connect()
    try:
        conn.executemany(
            "INSERT INTO archives (id, title, created_at, message_count, messages_json, persona_id) "
            "VALUES (?, ?, ?, 1, ?, ?)",
            [
                ("literal", "100%_done", 2.0, json.dumps([{"content": "literal"}]), active_id()),
                ("plain", "ordinary", 1.0, json.dumps([{"content": "plain"}]), active_id()),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    assert [row["id"] for row in store._search_archives_sync("%")] == ["literal"]
    assert [row["id"] for row in store._search_archives_sync("_")] == ["literal"]


def suite_pipeline_user_lock_type_hints_resolve():
    """运行时解析 pipeline 注解不应因 asyncio 只在函数内导入而失败。"""
    import asyncio

    from backend.core import pipeline

    assert get_type_hints(pipeline._user_lock)["return"] is asyncio.Lock


def suite_meta_search_status_matches_real_fallback(monkeypatch):
    """搜索状态灯 = 开关打开 **且** 真的配好了 DeepSeek key（缺一不可）。

    多引擎时代「开关开=绿」是对的（Bing/DDG 免 key）。现在只剩 DeepSeek 官方
    通道：开关打开但没配 key 时搜索一定失败，状态灯还亮着就是骗用户「点了就有」。
    """
    from backend.api import meta
    from backend.core import search as core_search

    # 两个因子都用 patch 验证组合语义（patch 在 meta 的名字空间上——它
    # `from ..core.search import is_search_configured` 是早绑定的）
    with monkeypatch.context() as m:
        m.setattr(meta.config, "search_enabled", True)
        m.setattr(meta, "is_search_configured", lambda: True)
        assert meta._tool_status()["search"] is True

        # 缺 key：即使开关打开也必须是 False（能力没配好）
        m.setattr(meta, "is_search_configured", lambda: False)
        assert meta._tool_status()["search"] is False

        # 开关关掉：无论有没有 key 都是 False
        m.setattr(meta, "is_search_configured", lambda: True)
        m.setattr(meta.config, "search_enabled", False)
        assert meta._tool_status()["search"] is False

    # 真实判定（不 patch 中间层）：插件配置里填了 api_key 才算配好
    monkeypatch.setattr(meta.config, "search_enabled", True)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    # 主 Key 自动复用（DeepSeek 域名下 config.llm_api_key 可直接当搜索 key）：
    # 本机 .env 填过 LLM_API_KEY，不清掉的话「一处 key 都没配」这个前提就不成立。
    monkeypatch.setattr(meta.config, "llm_api_key", "")
    core_search.clear_cache()
    assert meta._tool_status()["search"] is False, "环境变量、插件配置与主 Key 都没有 key"

    path = Path(meta.config.data_dir) / "plugin_configs.json"
    path.write_text('{"web_search": {"api_key": "sk-plugin-only-123456"}}', encoding="utf-8")
    core_search.clear_cache()
    assert meta._tool_status()["search"] is True, "插件配置里的 key 也要被认"


def suite_persona_state_assets_have_real_alpha():
    """五档立绘必须是真透明 PNG，防止把棋盘格 RGB 误当成透明资产上线。"""
    from PIL import Image

    state_dir = Path(__file__).resolve().parents[1] / "assets" / "persona_states"
    for state in ("low", "plain", "lazy", "happy", "excited"):
        path = state_dir / f"{state}.png"
        assert path.is_file(), f"缺少 {state} 立绘"
        with Image.open(path) as image:
            assert image.mode == "RGBA", f"{state} 不是 RGBA"
            alpha_min, alpha_max = image.getchannel("A").getextrema()
            assert alpha_min == 0 and alpha_max == 255, f"{state} alpha 范围异常"


# ---- 3. 主动消息幂等 ----

def suite_proactive_append_is_idempotent(tmp_path, monkeypatch):
    """最后一条 bot 消息 content+image 相同才跳过，避免吞掉不同配图。"""
    from backend.session import store

    # 把会话 DB 指到临时目录，避免污染真实数据
    monkeypatch.setattr(store, "_DB", tmp_path / "sessions.db")
    store._init()

    sid = store.CURRENT_SESSION_ID
    # 先确保会话存在
    conn = store._connect()
    conn.execute("INSERT OR REPLACE INTO sessions (id, title, created_at, updated_at) VALUES (?,?,?,?)",
                 (sid, "新会话", 0.0, 0.0))
    conn.commit()
    conn.close()

    text = "菟菚主动说的同一句话"
    image = "/api/images/selfie.png"
    assert store._append_proactive_sync(sid, text, image) is True, "首次应落库"
    assert store._append_proactive_sync(sid, text, image) is False, "同内容同图片应被幂等跳过"
    assert store._append_proactive_sync(sid, text, "/api/images/doodle.png") is True, (
        "相同文字但图片不同不能误判为重复"
    )


def suite_message_explanation_round_trips(tmp_path, monkeypatch):
    """解释快照应随当前会话和归档持久化，旧消息则安全返回 null。"""
    from backend.session import store

    monkeypatch.setattr(store, "_DB", tmp_path / "explanation.db")
    store._init()
    snapshot = {
        "version": 1,
        "state": {"affection": 50, "stage": "亲密", "mood": 72, "mood_label": "开心", "energy": 64},
        "behavior": [{"label": "关系分寸", "text": "可以主动一些"}],
        "memories": [{"kind": "长期事实", "text": "用户喜欢雨天"}],
        "tools": {"search": False, "media": "none"},
    }
    assert store._append_sync(store.CURRENT_SESSION_ID, [
        {"role": "user", "content": "你好", "ts": 1},
        {"role": "bot", "content": "行", "explanation": snapshot, "ts": 2},
    ])
    messages = store._get_messages_sync(store.CURRENT_SESSION_ID)
    assert messages[0]["explanation"] is None
    assert messages[1]["explanation"] == snapshot
    archived = store._archive_current_sync()
    detail = store._get_archive_sync(archived["id"])
    assert detail["messages"][1]["explanation"] == snapshot


# ---- 4. 归档搜索路由顺序 ----

def suite_archive_search_route_declared_before_dynamic():
    """/archives/search 必须声明在 /archives/{archive_id} 之前，否则被动态路由吞掉。"""
    from backend.api.sessions import router

    paths = [getattr(r, "path", "") for r in router.routes]
    search_idx = paths.index("/api/sessions/archives/search")
    dynamic_idx = paths.index("/api/sessions/archives/{archive_id}")
    assert search_idx < dynamic_idx, (
        "/archives/search 必须在 /archives/{archive_id} 之前声明，"
        "否则搜索请求会被动态路由吞掉返回 404"
    )


# ---- 5. rebuild_all 自锁（P1）：重建期间 migrate 重灌必须放行 ----

def suite_rebuild_migrate_write_is_not_self_locked(monkeypatch):
    """rebuild_all 置 _rebuilding=True 后调 migration.migrate() 全量重灌。

    P1 自锁回归：rebuild_all 清空 _collections 缓存后置 _rebuilding=True，
    若 migration 写入走 add() 默认闸门、或 _collection() 第二道闸门不放行，
    清库后每一条重灌都会被拒 → 重灌 0 条 → 语义检索静默失效（仅 TF-IDF 兜底）。
    修复：vec.add 加 _allow_during_rebuild 参数，migration 重灌时显式放行，
    且 add() 必须把该参数透传给 _collection()（两道闸门同步放行）。

    本用例走真实 _collection() 闸门链，不触碰 chromadb / embedding 真实写入：
    - _embedding_ready_for_write 恒真（越过就绪检查）
    - 清空 _collections 缓存 + 打桩 _client_instance（模拟 rebuild_all 删除后的空缓存
      现场；get_or_create 返回记录 upsert 的 fake collection）
    注意：不得整体替换 vec._collection——那会绕过本缺陷所在的第二道闸门，
    使测试在 P1 未闭环时虚假通过（历史教训）。
    """
    import pytest

    from backend.core.memory import vector_store as vec

    # 让 add 越过 embedding-ready 检查，直达 _rebuilding 闸门决策。
    monkeypatch.setattr(vec, "_embedding_ready_for_write", lambda: True)

    upserts = []

    class _FakeCol:
        def upsert(self, **kw):
            upserts.append(kw)

    class _FakeClient:
        def get_or_create_collection(self, name, embedding_function=None, metadata=None):
            return _FakeCol()

    # 模拟 rebuild_all 现场：缓存已清空、client 层已删库（get_or_create 重建即可写）
    monkeypatch.setattr(vec, "_collections", {})
    monkeypatch.setattr(vec, "_client_instance", lambda: _FakeClient())

    # 场景 A：重建期间，业务写入（未传放行参数）→ 被 add() 内层闸门拦截，不触达 upsert
    monkeypatch.setattr(vec, "_rebuilding", True)
    assert vec.add("u", "lm", 1, "text") is False
    assert upserts == [], "重建期间业务写入不应触达 upsert（被闸门拦截）"

    # 场景 B：重建期间，migrate 重灌（_allow_during_rebuild=True）→ 真实 _collection()
    # 缓存 miss 后必须同步放行（第二道闸门），完成 get_or_create + upsert
    assert vec.add("u", "lm", 2, "text", _allow_during_rebuild=True) is True
    assert len(upserts) == 1, "重建期间 migrate 重灌必须穿透两道闸门完成 upsert，否则 P1 自锁"

    # 场景 C：非重建期，业务写正常触达 upsert
    monkeypatch.setattr(vec, "_rebuilding", False)
    assert vec.add("u", "lm", 3, "text") is True
    assert len(upserts) == 2


def suite_migrate_table_passes_rebuild_exemption(monkeypatch):
    """migration._migrate_table 对 vec.add 的每次调用必须传 _allow_during_rebuild=True。

    防止未来重构把该参数漏掉，重新引入「重建时 migrate 自锁、重灌 0 条」的 P1。
    包裹 vec.add 捕获实际 kwargs 断言。不触碰真实 SQLite / chroma：
    - monkeypatch _sqlite_rows 返回内存行（跳过真实读库）
    - monkeypatch vec.add 捕获 kwargs
    """
    import backend.core.memory.vector_store as vec
    import backend.core.memory.migration as mig

    captured = {}

    def _fake_add(*args, **kwargs):
        captured["kwargs"] = kwargs
        return True

    monkeypatch.setattr(vec, "add", _fake_add)

    class _Row(dict):
        """dict 子类让 r['content'] 可用，替代 sqlite3.Row。"""

    def _rows(table):
        if table == "long_memory":
            return [_Row(id=1, user_id="u1", content="一条长期记忆")]
        return []

    monkeypatch.setattr(mig, "_sqlite_rows", _rows)

    stats = {}
    done = mig._migrate_table("long_memory", "lm", lambda r: r["content"], stats)
    assert done == 1
    assert captured["kwargs"].get("_allow_during_rebuild") is True, (
        "migration 写向量必须传 _allow_during_rebuild=True，否则重建期 migrate 自锁"
    )

# ---- 13. 维护清理在「引用清单读不出」时必须 fail-closed ----

def suite_orphan_image_cleanup_fails_closed_when_refs_unreadable(monkeypatch, tmp_path):
    """引用清单不可用时 clean_orphan_images 必须一张都不删。

    缺陷现场（2026-09-18 加密态实测）：_referenced_image_names() 打不开
    SQLCipher 的 sessions.db，异常被吞成「空引用集」，清理逻辑于是把仍被
    会话引用的图片当孤儿删掉——超限即误删用户图片。
    """
    from backend.maintenance import loop as m

    imgs = tmp_path / "imgs"
    imgs.mkdir()
    for i in range(3):
        (imgs / f"pic{i}.bin").write_bytes(b"x" * 2048)

    monkeypatch.setattr(m, "_IMGS", imgs)
    monkeypatch.setattr(m, "_dir_size_mb", lambda _d: 999.0)  # 假装已超上限
    monkeypatch.setattr(m, "_referenced_image_names", lambda: None)

    assert m.clean_orphan_images(max_mb=1) == 0, "清单不可用时不得删除任何图片"
    assert sorted(p.name for p in imgs.iterdir()) == ["pic0.bin", "pic1.bin", "pic2.bin"]


def suite_reference_list_unavailable_is_none_not_empty(monkeypatch):
    """读不到引用清单必须返回 None（可判定的「不知道」），而不是空集（「没有引用」）。"""
    from backend.maintenance import loop as m
    from backend.storage import runtime

    def _locked() -> bytes:
        raise runtime.DatabaseLockedError("已锁定或未解锁，无法提供数据库密钥")

    monkeypatch.setattr(runtime, "database_key_or_none", _locked)
    assert m._referenced_image_names() is None


# ---- 14. 数据目录夹具：进程内三处状态必须一起搬走 ----

def suite_isolated_data_dir_rebinds_cleanly(isolated_data_dir):
    """isolated_data_dir 必须让 config / userdb / features 一起指向临时目录。

    只改 config.data_dir 不够：userdb 持有已打开的连接（惰性重连时按
    config.data_dir 找库，但也可能沿用旧连接），features 在 import 时就把
    _FLAGS_PATH 固化成模块常量——漏一处，用例仍会读写真实 data/ 里的实库。
    """
    from backend.core import features
    from backend.core import userdb as userdb_mod
    from backend.core.config import PROJECT_ROOT
    from backend.core.config import config as app_config

    target = Path(isolated_data_dir).resolve()
    real_data = (PROJECT_ROOT / "data").resolve()

    assert Path(app_config.data_dir).resolve() == target, "config.data_dir 未切到临时目录"
    assert Path(userdb_mod.config.data_dir).resolve() == target, "userdb 侧 config 不一致"

    # userdb.db 实际连的库文件（conn 惰性开库 → 这里会走金模板快开分支）
    main_file = next(
        Path(row[2])
        for row in userdb_mod.db.conn.execute("PRAGMA database_list")
        if row[1] == "main"
    )
    assert main_file.resolve() == (target / "bot.db").resolve(), (
        f"userdb 连的库不在临时目录：{main_file}"
    )

    # 功能开关文件（模块常量）也必须在临时目录
    assert Path(features._FLAGS_PATH).resolve().parent == target, (
        f"features._FLAGS_PATH 未跟着搬：{features._FLAGS_PATH}"
    )

    # 真实 data/ 一处都不能被指到（既不是它本身，也不在它下面）
    for path in (
        app_config.data_dir,
        userdb_mod.config.data_dir,
        features._FLAGS_PATH,
        main_file,
    ):
        resolved = Path(path).resolve()
        assert resolved != real_data, f"{resolved} 指向真实 data/"
        assert real_data not in resolved.parents, f"{resolved} 落在真实 data/ 之下"

    # 金模板库确实是 v51 形态：v51 新增表存在（快开跳过了建表，表必须本来就在）
    assert userdb_mod.db.conn.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='interest_feeds'"
    ).fetchone()[0] == 1, "金模板库缺 v51 表，快开分支会拿到不完整 schema"
