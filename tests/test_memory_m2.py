# -*- coding: utf-8 -*-
"""Slice M-2 回归：在线 embedding / 在线 rerank / 单轮实时事实写入 / 配置字段。

覆盖四件事（对应升级规范第五节）：
1. 在线 OpenAI 兼容 embedding：解析 + 按 index 排序 + L2 归一化 + 缓存 + 失败冷却回退哈希；
2. 在线 rerank：重排顺序生效 + 异常/格式不符 fail-open 回退原顺序；
3. ``has_fact_signal`` 正反例与 ``capture_realtime_facts`` 的写入 + ``superseded`` 覆盖；
4. ``/api/config`` GET/POST 读写 6 个新字段（密钥脱敏），且**真实 .env 一个字节都不动**。

运行：python -m pytest tests/test_memory_m2.py -q
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import config_api
from backend.core.config import config
from backend.core.memory import embedding, long_term, realtime_facts
from backend.core.userdb import db

_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


class _FakeResponse:
    """最小 httpx 响应替身：只实现生产者真正用到的三个成员。"""

    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._payload


# ---------------------------------------------------------------------------
# 一、在线 embedding
# ---------------------------------------------------------------------------


def _online_embedding(monkeypatch) -> None:
    """把 embedding 钉成「在线可用、本地模型不可用、缓存已清」。"""
    monkeypatch.setattr(config, "memory_embed_force", False)
    monkeypatch.setattr(config, "memory_embed_base_url", "https://api.example.com/v1/")
    monkeypatch.setattr(config, "memory_embed_model", "test-embed")
    monkeypatch.setattr(config, "memory_embed_api_key", "sk-embed")
    monkeypatch.setattr(config, "llm_api_key", "sk-llm")
    # 本地模型一律不可用：本用例只验在线 → 哈希这条降级链，绝不触发 1~2GB 下载
    monkeypatch.setattr(embedding, "_load_model", lambda: None)
    monkeypatch.setattr(embedding, "_model", None)
    embedding.reset_cache()


def test_online_embedding_parses_sorts_and_normalizes(monkeypatch) -> None:
    _online_embedding(monkeypatch)
    calls: list[dict] = []

    def fake_post(url: str, **kwargs):
        calls.append({"url": url, **kwargs})
        texts = kwargs["json"]["input"]
        # 故意倒序返回：生产者必须按 index 还原成输入顺序
        data = [
            {"index": index, "embedding": [float(index + 1), 1.0]}
            for index in range(len(texts))
        ]
        return _FakeResponse({"data": list(reversed(data))})

    monkeypatch.setattr(embedding.httpx, "post", fake_post)

    assert embedding.mode() == "api:test-embed"
    assert embedding.is_loaded() is True  # 在线可用也算「能产出真向量」

    vecs = embedding.embed_batch(["第一句", "第二句"])
    assert len(vecs) == 2
    # index=0 → [1,1] 归一化；index=1 → [2,1] 归一化：第一维必须递增（顺序没被打乱）
    assert vecs[0][0] < vecs[1][0]
    assert calls[0]["url"].endswith("/embeddings")
    assert calls[0]["json"]["model"] == "test-embed"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-embed"

    # 缓存：同一批文本再算一次不再发请求
    sent = len(calls)
    assert embedding.embed_batch(["第一句", "第二句"]) == vecs
    assert len(calls) == sent


def test_online_embedding_failure_cools_down_and_falls_back_to_hash(monkeypatch) -> None:
    _online_embedding(monkeypatch)
    calls: list[str] = []

    def boom(url: str, **kwargs):
        calls.append(url)
        raise RuntimeError("connect timeout")

    monkeypatch.setattr(embedding.httpx, "post", boom)
    assert embedding.api_ready() is True  # 冷却前仍认为在线可用

    vec = embedding.embed("我喜欢下雨天")
    assert vec is not None and len(vec) == embedding._HASH_DIM
    assert vec == embedding._hash_vec("我喜欢下雨天")  # 与纯哈希模式逐位一致
    assert len(calls) == 1

    # 冷却期内：mode 降级为 hash，且不再打网络（哪怕端点「已经好了」）
    assert embedding.api_ready() is False
    assert embedding.mode() == "hash"
    monkeypatch.setattr(embedding.httpx, "post", lambda *a, **k: _FakeResponse({"data": []}))
    assert embedding.embed("另一句完全不同的话") is not None
    assert len(calls) == 1

    # reset_cache 清掉冷却与缓存后，立刻恢复在线
    embedding.reset_cache()
    assert embedding.api_ready() is True
    assert embedding.mode() == "api:test-embed"


def test_embedding_without_base_url_never_calls_network(monkeypatch) -> None:
    _online_embedding(monkeypatch)
    monkeypatch.setattr(config, "memory_embed_base_url", "")
    monkeypatch.setattr(embedding.httpx, "post", lambda *a, **k: pytest.fail("未配端点不应联网"))
    assert embedding.api_ready() is False
    assert embedding.mode() == "hash"
    assert len(embedding.embed("随便一句话")) == embedding._HASH_DIM


# ---------------------------------------------------------------------------
# 二、在线 rerank
# ---------------------------------------------------------------------------


def _online_rerank(monkeypatch) -> None:
    monkeypatch.setattr(config, "memory_rerank_base_url", "https://api.example.com/v1")
    monkeypatch.setattr(config, "memory_rerank_model", "bge-reranker-v2-m3")
    monkeypatch.setattr(config, "memory_rerank_api_key", "")
    monkeypatch.setattr(config, "memory_embed_api_key", "sk-embed")


def test_rerank_reorders_by_relevance_score(monkeypatch) -> None:
    _online_rerank(monkeypatch)
    seen: dict = {}

    def fake_post(url: str, **kwargs):
        seen["url"] = url
        seen["body"] = kwargs["json"]
        seen["headers"] = kwargs["headers"]
        return _FakeResponse(
            {
                "results": [
                    {"index": 0, "relevance_score": 0.12},
                    {"index": 1, "relevance_score": 0.91},
                ]
            }
        )

    monkeypatch.setattr(long_term.httpx, "post", fake_post)
    docs = ["弱相关片段", "强相关片段"]
    assert long_term.rerank_docs("问题", docs, 2) == ["强相关片段", "弱相关片段"]
    assert seen["url"].endswith("/rerank")
    assert seen["body"]["top_n"] == 2
    assert seen["body"]["query"] == "问题"
    assert seen["body"]["model"] == "bge-reranker-v2-m3"
    # key 回退链：rerank key 空 → embed key
    assert seen["headers"]["Authorization"] == "Bearer sk-embed"


def test_rerank_fails_open_to_original_order(monkeypatch) -> None:
    _online_rerank(monkeypatch)
    docs = ["甲片段", "乙片段"]

    def boom(url: str, **kwargs):
        raise RuntimeError("502 Bad Gateway")

    monkeypatch.setattr(long_term.httpx, "post", boom)
    assert long_term.rerank_docs("问题", docs, 2) == docs

    # 响应格式不符（index 越界）同样回退原顺序
    monkeypatch.setattr(
        long_term.httpx,
        "post",
        lambda *a, **k: _FakeResponse({"results": [{"index": 99, "relevance_score": 1.0}]}),
    )
    assert long_term.rerank_docs("问题", docs, 2) == docs

    # 未配置端点/模型：连网络都不发，直接切片
    monkeypatch.setattr(config, "memory_rerank_base_url", "")
    monkeypatch.setattr(long_term.httpx, "post", lambda *a, **k: pytest.fail("未配置不应联网"))
    assert long_term.rerank_docs("问题", docs, 1) == docs[:1]


# ---------------------------------------------------------------------------
# 三、实时事实写入
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "以后叫我小陆",
        "我喜欢下雨天",
        "我对花生过敏",
        "记住我不喝冰的",
        "其实我住在杭州",
        "我叫阿肆，以后叫我阿肆好吗？",
    ],
)
def test_has_fact_signal_hits(text: str) -> None:
    assert realtime_facts.has_fact_signal(text) is True


@pytest.mark.parametrize(
    "text",
    ["哈哈", "今天好累", "在吗", "我叫什么名字？", "你还记得我喜欢什么吗", "晚安，做个好梦"],
)
def test_has_fact_signal_skips_chitchat_and_questions(text: str) -> None:
    assert realtime_facts.has_fact_signal(text) is False


def test_capture_realtime_facts_writes_and_supersedes(monkeypatch) -> None:
    monkeypatch.setattr(config, "memory_v2", False)  # 本用例只验 SQLite，不碰向量库
    deleted: list[tuple] = []
    monkeypatch.setattr(
        realtime_facts, "vec_delete",
        lambda user_id, kind, fact_id: deleted.append((user_id, kind, fact_id)) or True,
    )
    user_id = "m2-realtime"
    old_id = db.add_fact(user_id, "用户喜欢下雨天")
    assert old_id is not None

    calls: list[list[dict]] = []

    async def fake_chat(messages, **kwargs):
        calls.append(messages)
        payload = {"facts": ["用户不喜欢下雨天了"], "supersede_ids": [old_id, 999999]}
        return "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"

    monkeypatch.setattr(realtime_facts, "chat", fake_chat)
    added = asyncio.run(
        realtime_facts.capture_realtime_facts(user_id, "以后我不喜欢下雨天了")
    )

    assert len(calls) == 1, "命中信号应只发一次轻量抽取"
    assert len(added) == 1
    listed = {row["content"]: int(row["id"]) for row in db.list_facts(user_id)}
    assert "用户不喜欢下雨天了" in listed
    assert "用户喜欢下雨天" not in listed, "被覆盖的旧事实不应再出现在记忆列表"
    assert db.recallable_fact_ids(user_id, [old_id]) == set(), "被覆盖的旧事实不应再被召回"
    assert db.supersede_fact(user_id, old_id) is False, "已 superseded 的行不应被重复计数"
    assert added[0] != old_id
    # 旧事实的向量清理只对「真的被顶掉的那条」执行（幻觉 id 999999 不认）
    assert deleted == [(user_id, "facts", old_id)]


def test_capture_realtime_facts_skips_without_signal(monkeypatch) -> None:
    async def explode(*args, **kwargs):
        raise AssertionError("不该走到 LLM 抽取")

    monkeypatch.setattr(realtime_facts, "chat", explode)
    assert asyncio.run(realtime_facts.capture_realtime_facts("m2-skip", "今天好累")) == []
    assert asyncio.run(realtime_facts.capture_realtime_facts("m2-skip", "我喜欢下雨天", mock=True)) == []


def test_capture_realtime_facts_never_raises(monkeypatch) -> None:
    async def bad_json(*args, **kwargs):
        return "这不是 JSON"

    monkeypatch.setattr(realtime_facts, "chat", bad_json)
    assert asyncio.run(realtime_facts.capture_realtime_facts("m2-bad", "我喜欢下雨天")) == []


def test_realtime_facts_module_stays_small() -> None:
    """规范要求这个模块精简单一职责：控制在 160 行内（超了就是又在往里塞东西）。"""
    source = Path(realtime_facts.__file__).read_text(encoding="utf-8")
    assert len(source.splitlines()) <= 160


def test_post_turn_committer_dispatches_realtime_facts(monkeypatch) -> None:
    """接线回归：轮后提交必须把实时事实作为一个后台任务派发出去（与向量化并列）。

    只验接线（谁被派发），不验抽取质量——抽取由上面的用例覆盖。派发器被打桩成
    「收集协程对象」，因此这里既不开真后台任务、也不会碰真实 LLM/向量库。
    """
    from backend.core.effect_ledger import EffectLedger
    from backend.orchestration.post_turn_committer import PostTurnCommitter

    class _Turn:
        user_id = "m2-commit"
        text = "以后叫我小陆"
        reply = "记住啦，小陆。"
        mock = False
        persona_name = "菟菚"
        turn_id = "t-m2"
        fetched = None
        gathered = {"context_selection": None}
        ledger = EffectLedger("turn")
        effects_ledger = None

    committer = PostTurnCommitter()
    dispatched: list = []
    monkeypatch.setattr(committer, "spawn_memory_task", dispatched.append)
    asyncio.run(committer._persist_and_settle(_Turn()))
    names = []
    try:
        for coro in dispatched:
            code = getattr(coro, "cr_code", None) or getattr(coro, "gi_code", None)
            names.append(getattr(code, "co_name", ""))
    finally:
        for coro in dispatched:
            coro.close()  # 协程不关闭会打 RuntimeWarning，且后台任务一个都不该真跑

    assert "_vectorize_memory_async" in names, "原有向量化任务不能被顶掉"
    assert "capture_realtime_facts" in names, "实时事实必须作为并列后台任务派发"


# ---------------------------------------------------------------------------
# 四、/api/config 的 6 个新字段
# ---------------------------------------------------------------------------

_MEMORY_FIELDS = (
    "memory_embed_base_url",
    "memory_embed_model",
    "memory_embed_api_key_masked",
    "memory_rerank_base_url",
    "memory_rerank_model",
    "memory_rerank_api_key_masked",
)


def test_config_api_reads_and_writes_memory_backend_fields(monkeypatch) -> None:
    """GET/POST 读写新字段 + 密钥脱敏，且**绝不写真实 .env**（写盘函数被打桩）。"""
    env_before = _ENV_FILE.read_text(encoding="utf-8") if _ENV_FILE.is_file() else None

    store: dict[str, str] = {}

    def fake_update_env(updates: dict[str, str]) -> list[str]:
        store.update(updates)
        return list(updates)

    def fake_reload() -> None:
        for key, value in store.items():
            setattr(config, key.lower(), value)

    monkeypatch.setattr(config_api, "update_env_file", fake_update_env)
    # 打在类上而不是实例上：恢复时还原的是原来的函数，不会给实例留一个假方法
    monkeypatch.setattr(type(config), "reload", lambda _self: fake_reload())
    for name in ("memory_embed_base_url", "memory_embed_api_key",
                 "memory_rerank_base_url", "memory_rerank_model", "memory_rerank_api_key"):
        monkeypatch.setattr(config, name, "")
    monkeypatch.setattr(config, "memory_embed_model", "BAAI/bge-m3")

    app = FastAPI()
    app.include_router(config_api.router)
    with TestClient(app) as client:
        visible = client.get("/api/config").json()["config"]
        for name in _MEMORY_FIELDS:
            assert name in visible, f"GET /api/config 应返回 {name}"
        assert visible["memory_embed_model"] == "BAAI/bge-m3"

        posted = client.post(
            "/api/config",
            json={
                "memory_embed_base_url": "https://api.siliconflow.cn/v1",
                "memory_embed_model": "BAAI/bge-m3",
                "memory_embed_api_key": "sk-embed-1234567890",
                "memory_rerank_base_url": "https://api.siliconflow.cn/v1",
                "memory_rerank_model": "BAAI/bge-reranker-v2-m3",
                "memory_rerank_api_key": "sk-rerank-1234567890",
            },
        )
        assert posted.status_code == 200, posted.text
        assert posted.json()["ok"] is True
        updated = set(posted.json()["updated"])
        assert {
            "MEMORY_EMBED_BASE_URL",
            "MEMORY_EMBED_MODEL",
            "MEMORY_EMBED_API_KEY",
            "MEMORY_RERANK_BASE_URL",
            "MEMORY_RERANK_MODEL",
            "MEMORY_RERANK_API_KEY",
        } <= updated

        after = client.get("/api/config").json()["config"]
        assert after["memory_embed_base_url"] == "https://api.siliconflow.cn/v1"
        assert after["memory_rerank_model"] == "BAAI/bge-reranker-v2-m3"
        assert after["memory_embed_api_key_masked"] == "sk-emb****7890"
        assert after["memory_rerank_api_key_masked"] == "sk-rer****7890"
        assert "sk-embed-1234567890" not in json.dumps(after, ensure_ascii=False)

        # 前端把脱敏值原样回传：不得把掩码写进配置
        masked = client.post(
            "/api/config", json={"memory_embed_api_key": after["memory_embed_api_key_masked"]}
        )
        assert masked.status_code == 200
        assert "MEMORY_EMBED_API_KEY" not in masked.json()["updated"]

    env_after = _ENV_FILE.read_text(encoding="utf-8") if _ENV_FILE.is_file() else None
    assert env_after == env_before, "本用例必须完全不碰真实 .env"
