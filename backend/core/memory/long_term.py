"""长期记忆检索：双路融合（Chroma 向量 + TF-IDF 稀疏）。

替代原 memory.py 的 recall/recall_facts：
- 写入侧：每条 long_memory/facts 同时落 SQLite（保持既有接口）+ Chroma 向量
- 检索侧：疑似回忆时做 LLM 查询扩展，然后
  ① Chroma 向量语义召回（BGE-M3 本地，主路）
  ② TF-IDF 字符二元组稀疏召回（原逻辑保留，作兜底）
  两者融合去重，按相关度排序返回 top_k 文本片段。

Phase 0 Slice 0.3 移除了原第三路「Mem0 管理记忆召回」：该通道 2026-09-30
对比实验全面落后自研，且其 chroma_mem0 独立库无 SQLite 权威源（备份/迁移/
导出均不覆盖），已随 memory_manager 一并删除。
"""
import asyncio
import json
import math
import os
import re
from collections import Counter

import httpx

from ..config import config
from ..llm import chat
from ..log import logger
from ..userdb import db

# 召回条数。原值是写死的常量 3：问「我说过哪些关于工作的事」这类需要铺开的查询时，
# 第 4 条之后的记忆永远进不了上下文——三路融合取完候选最后还是被 [:3] 砍掉。
# 改成可配置（默认 6）。注意：这是经验默认值，没有做过「注入 n 条后提示词预算是多少」
# 的压力测试；觉得吵就调小，觉得不够就调大。
LONG_TERM_TOP_K = max(1, int(os.environ.get("TZT_LONG_TERM_TOP_K", "6")))

#: 在线 rerank 的单次请求超时（秒）。重排只决定「同样这几条谁排前面」，
#: 慢过这个时间不如直接按原融合顺序返回。
_RERANK_TIMEOUT = 10.0

# 疑似回忆触发词：命中才做 LLM 查询扩展（省一次 LLM 调用）
_RECALL_HINTS = (
    "上次", "之前", "以前", "还记得", "记得吗", "那天", "昨天", "刚才",
    "我说过", "你答应", "我们说好", "你不是说", "你不是答应", "老地方", "那个",
)


def looks_like_recall(text: str) -> bool:
    """判断这句是否在翻旧账/回忆以前的事（决定要不要做语义扩展）。"""
    return any(w in text for w in _RECALL_HINTS)


async def expand_query(user_id: str, query: str, *, mock: bool = False) -> list[str]:
    """把用户问题扩展成几个检索关键词/短语（语义检索的召回来源）。

    只取 2-6 个实体词（人名/物品/地点/事件/喜好），不保留疑问词和口语虚词。
    mock=True 或 LLM 失败时退化为原句，保证功能可用。
    """
    if not config.memory_semantic:
        return [query]
    if mock:
        return [query]
    prompt = (
        "你是记忆检索助手。用户问了一个问题（可能是在回忆以前聊过的事）。"
        "请提取 2-6 个最适合去聊天记录里检索的『关键词/短语』，要具体（人名、物品、地点、事件、喜好、约定等），"
        "不要疑问词、不要语气词、不要整句复述。尤其注意：把问题里的『核心实体词』抽出来"
        "（比如『你还记得我上次说喜欢什么天气吗』→『下雨天』『晴天』，而不是『什么天气』），"
        "去掉『什么/怎么/哪/记得/上次/说』这类虚词和疑问词。只输出 JSON 数组字符串，"
        "如 [\"养猫\",\"猫粮\",\"布偶\"]，不要其他文字。\n"
        f"用户的问题：{query}"
    )
    try:
        resp = await chat(
            [{"role": "system", "content": "只输出 JSON 数组，不要任何解释。"}, {"role": "user", "content": prompt}],
            temperature=0.2,
            max_tokens=200,
            thinking=False,  # 小预算：思考段会吃光 max_tokens 致正文空
        )
        cleaned = resp.strip().strip("`").strip()
        if cleaned.startswith("json"):
            cleaned = cleaned[4:].strip()
        terms = json.loads(cleaned)
        if isinstance(terms, list) and terms:
            return [str(t) for t in terms if str(t).strip()]
    except Exception:
        logger.warning("[记忆] 查询扩展失败，退化为原句检索：{}", query)
    return [query]


# ---- TF-IDF 稀疏向量检索（真向量召回，替代纯 bigram 重叠打分）----
# 中文没有空格分词，这里用「字符二元组」做特征（对中文记忆检索够用且无依赖）。


def _tokenize(text: str) -> list[str]:
    """把文本切成字符二元组特征。"""
    t = re.sub(r"\s+", "", text)
    if len(t) < 2:
        return list(t)
    return [t[i : i + 2] for i in range(len(t) - 1)]


def _tfidf_candidates(
    query_terms: list[str],
    docs: list[str],
    top_k: int,
) -> list[tuple[float, str]]:
    """对候选文档做 TF-IDF 余弦相似度排序，返回 (score, doc) 列表。"""
    if not query_terms:
        return []
    doc_tf: list[Counter] = [Counter(_tokenize(d)) for d in docs]
    df: Counter = Counter()
    for tf in doc_tf:
        for term in tf:
            df[term] += 1
    n_docs = max(1, len(docs))
    idf = {term: math.log((1 + n_docs) / (1 + df[term])) + 1 for term in df}

    q_tf = Counter(query_terms)
    q_vec = {t: (q_tf[t] * idf.get(t, 1)) for t in q_tf}
    q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1

    scored: list[tuple[float, str]] = []
    for doc, tf in zip(docs, doc_tf):
        if not tf:
            continue
        d_norm = math.sqrt(sum((cnt * idf.get(term, 1)) ** 2 for term, cnt in tf.items())) or 1
        dot = sum(q_tf[term] * idf.get(term, 1) * tf[term] for term in q_tf if term in tf)
        cos = dot / (q_norm * d_norm)
        length_penalty = 1.0 if len(doc) >= 4 else 0.6
        scored.append((cos * length_penalty, doc))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[:top_k]


def rerank_docs(query: str, docs: list[str], top_k: int) -> list[str]:
    """可选在线重排：把融合后的候选按「与 query 的相关度」重新排序后取 top_k。

    兼容 SiliconFlow / Jina / Cohere 的 ``POST {base_url}/rerank`` 协议。设计取舍：

    - **未配置即不生效**：``MEMORY_RERANK_BASE_URL`` 与 ``MEMORY_RERANK_MODEL``
      都非空才发请求，否则直接返回 ``docs[:top_k]``（既有离线行为一字不改）；
    - **fail-open**：任何异常、超时、响应格式不符都退回原顺序 ``docs[:top_k]``
      并记 warning——重排是锦上添花，绝不因为第三方端点抖动把召回打空；
    - 用 ``index`` 回指原文而不是拿响应里的 ``document`` 字符串对回去：部分服务商
      会截断/改写回传文本，按 index 取原文才保证返回的仍是库里的原句。
    """
    top_k = max(1, int(top_k))
    base_url = str(getattr(config, "memory_rerank_base_url", "") or "").strip()
    model = str(getattr(config, "memory_rerank_model", "") or "").strip()
    if not base_url or not model or len(docs) <= 1:
        return docs[:top_k]
    key = (
        str(getattr(config, "memory_rerank_api_key", "") or "").strip()
        or str(getattr(config, "memory_embed_api_key", "") or "").strip()
        or str(getattr(config, "llm_api_key", "") or "").strip()
    )
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        resp = httpx.post(
            f"{base_url.rstrip('/')}/rerank",
            headers=headers,
            json={"model": model, "query": query, "documents": list(docs), "top_n": top_k},
            timeout=_RERANK_TIMEOUT,
        )
        resp.raise_for_status()
        results = (resp.json() or {}).get("results") or []
        ordered: list[str] = []
        for item in sorted(
            (r for r in results if isinstance(r, dict)),
            key=lambda r: float(r.get("relevance_score", 0.0) or 0.0),
            reverse=True,
        ):
            idx = int(item.get("index", -1))
            if 0 <= idx < len(docs) and docs[idx] not in ordered:
                ordered.append(docs[idx])
            if len(ordered) >= top_k:
                break
        if not ordered:
            raise ValueError("重排结果为空或 index 全部越界")
        return ordered
    except Exception as e:  # noqa: BLE001 - fail-open，重排失败不影响召回
        logger.warning("[记忆] 在线重排失败，保持原融合顺序：{}", str(e)[:120])
        return docs[:top_k]


def verified_hits(user_id: str, kind: str, hits: list) -> tuple[list, list[int]]:
    """向量仅用于排序。按人格和分区回表读取当前正文，旧缓存即使同 ID 也不能直接返回。"""
    from copy import copy
    from ...storage.db_gateway import gateway

    if not hits or kind not in ("facts", "lm"):
        return [], []
    ids = [h.record_id for h in hits]
    table = "facts" if kind == "facts" else "long_memory"
    try:
        with gateway.read() as conn:
            allowed = (db.recallable_fact_ids(user_id, ids) if kind == "facts"
                       else db.recallable_long_memory_ids(user_id, ids))
            if not allowed:
                return [], ids
            marks = ",".join("?" for _ in allowed)
            current = dict(conn.execute(
                f"SELECT id,content FROM {table} WHERE user_id=? AND id IN ({marks})",
                (user_id, *allowed),
            ))
    except Exception:
        # 数据库不可读时既不能放行索引正文，也不能据此判定孤儿并清空索引。
        return [], []
    result = []
    for hit in hits:
        if hit.record_id in current:
            safe = copy(hit)
            safe.text = current[hit.record_id]
            result.append(safe)
    return result, [rid for rid in ids if rid not in current]


def _cleanup_orphans(user_id: str, kind: str, orphans: list[int]) -> None:
    """惰性清理闸门判定出的孤儿向量（尽力而为，失败不影响召回）。"""
    if not orphans:
        return
    try:
        import backend.core.memory.vector_store as vec

        removed = vec.delete_many(user_id, kind, orphans)
        if removed:
            logger.info("[记忆] 闸门清理 {} 条 {} 孤儿向量：{}", removed, kind, orphans[:5])
    except Exception:
        pass


async def _with_expansion(
    user_id: str,
    query: str,
    *,
    kind: str,
    mock: bool = False,
) -> list[str]:
    """三路融合检索的实现（kind: 'lm' 长记忆原文 / 'facts' 事实）。"""
    from ..fact_sources import epoch
    stamp = epoch(user_id)
    terms = await expand_query(user_id, query, mock=mock)
    # 原句始终参与检索：扩展词可能抽不准（含虚词/未命中实体），原句 bigram 是可靠兜底
    if query.strip() and query.strip() not in terms:
        terms = [query.strip()] + terms
    query_terms = _tokenize(query) + [t for t in terms if len(t) > 1]

    # ① TF-IDF 稀疏召回（候选放宽到 20 再重排）
    if kind == "lm":
        all_rows = db.search_long_memory_multi(user_id, terms, 20)
    else:
        candidates_all: list[str] = []
        for t in terms:
            for h in db.search_facts(user_id, t, 10):
                if h["content"] not in candidates_all:
                    candidates_all.append(h["content"])
        all_rows = [{"content": c} for c in candidates_all]
    candidates = [h["content"] for h in all_rows]
    scored = _tfidf_candidates(query_terms, candidates, LONG_TERM_TOP_K * 2) if candidates else []
    tfidf_result = [doc for _, doc in scored]

    # ② Chroma 向量语义召回（主路，质量优先）
    vec_docs: list[str] = []
    if config.memory_v2:
        try:
            import backend.core.memory.vector_store as vec

            vector_limit = LONG_TERM_TOP_K * 4 if kind == "facts" else LONG_TERM_TOP_K
            hits = await asyncio.to_thread(vec.search, user_id, query, vector_limit, kind)
            alive, orphans = verified_hits(user_id, kind, hits)
            _cleanup_orphans(user_id, kind, orphans)
            for h in alive:
                if h.text and h.text not in vec_docs:
                    vec_docs.append(h.text)
        except Exception:
            logger.warning("[记忆] 向量检索失败，仅用 TF-IDF")

    # ③ 融合：向量在前（语义），TF-IDF 补充（去重）
    fused: list[str] = []
    seen: set[str] = set()
    for doc in vec_docs + tfidf_result:
        if doc not in seen:
            seen.add(doc)
            fused.append(doc)
    # ④ 可选在线重排（未配置时是纯切片，行为与旧版一致）；mock 轮不联网
    if not mock:
        fused = await asyncio.to_thread(rerank_docs, query, fused, LONG_TERM_TOP_K)
    return fused[:LONG_TERM_TOP_K] if stamp == epoch(user_id) else []


async def recall(user_id: str, query: str, *, mock: bool = False) -> list[str]:
    """长期记忆检索（对话原文片段）。接口签名与旧版一致。"""
    if looks_like_recall(query):
        return await _with_expansion(user_id, query, kind="lm", mock=mock)
    # 非疑似回忆：先 TF-IDF 快查，再补向量
    from ..fact_sources import epoch
    stamp = epoch(user_id)
    base = [h["content"] for h in db.search_long_memory(user_id, query, LONG_TERM_TOP_K)]
    if config.memory_v2:
        try:
            import backend.core.memory.vector_store as vec

            hits = await asyncio.to_thread(vec.search, user_id, query, LONG_TERM_TOP_K, "lm")
            alive, orphans = verified_hits(user_id, "lm", hits)
            _cleanup_orphans(user_id, "lm", orphans)
            for h in alive:
                if h.text and h.text not in base:
                    base.append(h.text)
        except Exception:
            pass
    if not mock:
        base = await asyncio.to_thread(rerank_docs, query, base, LONG_TERM_TOP_K)
    return base[:LONG_TERM_TOP_K] if stamp == epoch(user_id) else []


async def recall_facts(user_id: str, query: str, *, mock: bool = False) -> list[str]:
    """检索 LLM 提炼的长期事实（用户喜好/约定等）。"""
    if looks_like_recall(query):
        return await _with_expansion(user_id, query, kind="facts", mock=mock)
    from ..fact_sources import epoch
    stamp = epoch(user_id)
    base = [h["content"] for h in db.search_facts(user_id, query, LONG_TERM_TOP_K)]
    if config.memory_v2:
        try:
            import backend.core.memory.vector_store as vec

            hits = await asyncio.to_thread(
                vec.search, user_id, query, LONG_TERM_TOP_K * 4, "facts"
            )
            alive, _ = verified_hits(user_id, "facts", hits)
            for h in alive:
                if h.text and h.text not in base:
                    base.append(h.text)
        except Exception:
            pass
    if not mock:
        base = await asyncio.to_thread(rerank_docs, query, base, LONG_TERM_TOP_K)
    return base[:LONG_TERM_TOP_K] if stamp == epoch(user_id) else []
