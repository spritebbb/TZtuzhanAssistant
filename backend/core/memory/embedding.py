"""embedding 层：在线 OpenAI 兼容 API 优先，本地 sentence-transformers 兜底，哈希兜底。

设计（Slice M-2 起的优先链）：
1. **在线 API**（``MEMORY_EMBED_BASE_URL`` 非空且不在冷却期）：标准
   ``POST {base_url}/embeddings``。响应按 ``index`` 排序后做 L2 归一化——
   部分服务商返回未归一化向量，不归一会让 Chroma 的 cosine 距离失真。
2. 本地 ``sentence-transformers``：默认 BAAI/bge-m3（多语言，1024 维），
   加载失败回退 bge-small-zh-v1.5（约 100MB，中文友好）。
3. 纯字符二元组哈希向量（零依赖，保证系统永不因 embedding 故障而中断）。

三条不变的限制：
- ``MEMORY_EMBED_FORCE=1`` 时**跳过**在线 API 与本地模型，直接哈希（调试/单测）；
- 任何一层失败都只记 warning 并平滑降级到下一层，绝不向调用方抛异常；
- 缓存按 ``(模式, 向量)`` 隔离：向量是「哪一层实际产出」的，模式必须与之一致，
  否则哈希向量会以 model 模式命中缓存，与 1024 维 collection 混写。

环境变量：
- MEMORY_EMBED_MODEL：模型名（在线 API 与本地模型共用同一个名字）
- MEMORY_EMBED_BASE_URL / MEMORY_EMBED_API_KEY：在线 embedding 端点与密钥
- MEMORY_EMBED_FORCE：'1' 时跳过在线/本地，强制用回退哈希向量（调试用）
"""
import hashlib
import re
import threading
import time

import httpx

from ..config import config
from ..log import logger

# 默认模型（按优先级）
_PRIMARY_MODEL = "BAAI/bge-m3"
_FALLBACK_MODEL = "BAAI/bge-small-zh-v1.5"
_HASH_DIM = 768  # 哈希回退向量维度

# 在线 API：单次请求超时与失败后的冷却窗口（秒）。冷却期内一律走本地/哈希，
# 避免「端点挂了但每条文本都先等 15 秒超时」把每条消息拖成秒级延迟。
_API_TIMEOUT = 15.0
_API_COOLDOWN = 60.0

_lock = threading.RLock()
_model = None          # SentenceTransformer 实例
_model_name: str | None = None
_emb_cache: dict[str, tuple[str, list[float]]] = {}  # text -> (mode, vec)
_EMB_CACHE_MAX = 4000
_last_load_fail_ts = 0.0
_last_api_fail_ts = 0.0
_LOAD_COOLDOWN = 600.0  # 模型加载失败后冷却 10 分钟，避免每条文本都重试下载


def _strip(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def enabled() -> bool:
    """本地 embedding 是否可用（能加载模型或有哈希回退，恒为 True）。"""
    return True


# ---------------- 在线 OpenAI 兼容 embedding ----------------


def _api_model_name() -> str:
    """在线请求体里的 model 名（与本地模型名共用一个配置项）。"""
    return str(getattr(config, "memory_embed_model", "") or _PRIMARY_MODEL).strip() or _PRIMARY_MODEL


def _api_key() -> str:
    """API Key：专门的 MEMORY_EMBED_API_KEY 优先，留空复用 LLM_API_KEY。"""
    return (
        str(getattr(config, "memory_embed_api_key", "") or "").strip()
        or str(getattr(config, "llm_api_key", "") or "").strip()
    )


def api_ready() -> bool:
    """在线 embedding 当前是否可尝试（配了端点、未强制哈希、不在冷却期）。

    不联网、不抛异常：只做配置与冷却期的确定性判断，供 mode() 与状态查询复用。
    """
    if getattr(config, "memory_embed_force", False):
        return False
    if not str(getattr(config, "memory_embed_base_url", "") or "").strip():
        return False
    return (time.monotonic() - _last_api_fail_ts) >= _API_COOLDOWN


def _l2_normalize(vec: list[float]) -> list[float]:
    """L2 归一化（部分服务商返回未归一化向量，会让 cosine 距离失真）。"""
    norm = sum(x * x for x in vec) ** 0.5
    if not norm:
        return vec
    return [x / norm for x in vec]


_PROXY_BYPASS = frozenset({"off", "direct", "none", "no"})


def _proxy_setting() -> str:
    """``config.llm_proxy`` 的有效代理地址；off/direct/none/no 视为直连。"""
    proxy = str(getattr(config, "llm_proxy", "") or "").strip()
    return "" if proxy.lower() in _PROXY_BYPASS else proxy


def _api_embed(texts: list[str]) -> list[list[float]] | None:
    """调在线 /embeddings；成功返回按 index 排序并归一化的向量，失败返回 None。

    失败即进入 ``_API_COOLDOWN`` 冷却并打 warning——调用方据此回退本地/哈希，
    绝不把异常抛给对话主流程。
    """
    global _last_api_fail_ts
    base_url = str(getattr(config, "memory_embed_base_url", "") or "").strip()
    headers = {"Content-Type": "application/json"}
    key = _api_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    model = _api_model_name()
    kwargs: dict = {
        "headers": headers,
        "json": {"model": model, "input": list(texts)},
        "timeout": _API_TIMEOUT,
        "trust_env": False,
    }
    proxy = _proxy_setting()
    if proxy:
        kwargs["proxy"] = proxy
    try:
        resp = httpx.post(f"{base_url.rstrip('/')}/embeddings", **kwargs)
        resp.raise_for_status()
        data = (resp.json() or {}).get("data") or []
        ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
        vecs = [_l2_normalize([float(x) for x in item["embedding"]]) for item in ordered]
        if len(vecs) != len(texts):
            raise ValueError(f"返回 {len(vecs)} 条向量，与输入 {len(texts)} 条不符")
        return vecs
    except Exception as e:  # noqa: BLE001 - 任何异常都只降级，绝不外抛
        _last_api_fail_ts = time.monotonic()
        logger.warning(
            "[记忆] 在线 embedding 调用失败，{} 秒内不再尝试，回退本地/哈希向量：{}",
            int(_API_COOLDOWN), str(e)[:120],
        )
        return None


def reset_cache() -> None:
    """清空 embedding 缓存与在线 API 冷却标记（配置热重载后由调用方触发）。

    不清冷却标记的话，用户刚把「端点是错的」改成「端点是对的」，也要再等
    60 秒才生效；不清向量缓存的话，改了模型/端点后旧向量会继续被命中。
    """
    global _last_api_fail_ts
    with _lock:
        _emb_cache.clear()
        _last_api_fail_ts = 0.0


def mode() -> str:
    """当前 embedding 生效模式：'api:<模型>' / 'model:<名称>' / 'hash'。

    在线可用时优先报 api（本地模型此时**不会被触发加载**，避免白下载 1~2GB）。
    冷却期内/未配端点时退回本地模型的判定，再退回哈希。
    """
    if api_ready():
        return f"api:{_api_model_name()}"
    _load_model()
    return f"model:{_model_name}" if _model is not None else "hash"


def is_loaded() -> bool:
    """当前能否产出「真向量」（不触发加载，供状态查询与向量写入闸门使用）。

    在线 API 可用时同样算就绪：此时维度由服务商模型决定但**逐次稳定**，不会出现
    「哈希 768 维抢锁 collection」的老问题；若只认本地模型，配了在线 embedding
    的用户会因为向量写入闸门恒为 False 而一条向量都写不进去（静默退化为 TF-IDF）。
    """
    return _model is not None or api_ready()


def current_model() -> str | None:
    """当前已加载的模型名（未加载返回 None，不触发加载）。"""
    return _model_name


def _load_model():
    """加载本地模型（带回退链），返回当前生效的模型名。"""
    global _model, _model_name, _last_load_fail_ts
    if not _lock.acquire(blocking=False):
        # 另一个线程正在加载/预热模型：不排队等待（下载可能数分钟），
        # 本次调用直接走哈希回退，避免把调用方线程卡在模型下载上
        return None
    try:
        if _model is not None:
            return _model_name
        now = time.monotonic()
        if now - _last_load_fail_ts < _LOAD_COOLDOWN:
            return None  # 冷却期内不重试，走哈希回退
        forced = config.memory_embed_force
        candidates: list[str] = []
        if not forced:
            candidates.append(config.memory_embed_model or _PRIMARY_MODEL)
            if candidates[0] != _FALLBACK_MODEL:
                candidates.append(_FALLBACK_MODEL)
        for name in candidates:
            try:
                from sentence_transformers import SentenceTransformer

                logger.info("[记忆] 加载 embedding 模型：{}（首次会下载，约 1~2GB）", name)
                m = SentenceTransformer(name, device="cpu")
                _model = m
                _model_name = name
                return name
            except Exception as e:
                logger.warning("[记忆] 模型 {} 加载失败：{}，尝试下一个", name, str(e)[:120])
        _model_name = None  # 全部失败 → 走哈希回退
        _last_load_fail_ts = time.monotonic()
        logger.warning(
            "[记忆] embedding 模型加载失败，{} 分钟内不再重试，降级为哈希向量"
            "（对话不受影响，语义检索质量下降）", int(_LOAD_COOLDOWN // 60)
        )
        return None
    finally:
        _lock.release()


def warmup() -> str:
    """服务启动预热：尝试加载本地 embedding 模型（下载可能很慢，调用方应放后台线程）。

    返回生效模式：'api:<模型>' / 'model:<名称>' / 'hash'。失败/冷却期不会抛异常，
    通过返回值与日志明确告知降级状态，避免静默退化。在线模式不加载本地模型
    （否则会白下载 1~2GB），只报一次「走在线端点」。
    """
    try:
        m = mode()
    except Exception as e:
        logger.warning("[记忆] embedding 预热失败，降级为哈希向量：{}", str(e)[:120])
        return "hash"
    if m.startswith("api:"):
        logger.info("[记忆] embedding 预热完成：走在线 API {}（本地模型未加载）", m)
        return m
    if _model is None:
        logger.warning(
            "[记忆] embedding 预热未就绪（模型不可用/冷却中），已降级为哈希向量；"
            "对话不受影响，语义检索质量下降"
        )
    else:
        logger.info("[记忆] embedding 预热完成：{}", m)
    return m


def embed(text: str) -> list[float] | None:
    """文本 → 向量（在线 API / 1024 维 bge-m3 / 768 维哈希）。

    永不抛异常；失败返回 None。带文本缓存（省重复推理与重复计费）。
    """
    text = _strip(text)
    if not text:
        return None
    cur_mode = mode()
    cached = _emb_cache.get(text)
    if cached is not None and cached[0] == cur_mode:
        return cached[1]

    vecs, actual_mode = _compute_many([text])
    _remember(text, actual_mode, vecs[0])
    return vecs[0]


def _remember(text: str, mode_name: str, vec: list[float]) -> None:
    """写缓存条目：mode 必须是「实际产出该向量的那一层」，否则会混写维度。"""
    if len(_emb_cache) >= _EMB_CACHE_MAX:
        _emb_cache.clear()
    _emb_cache[text] = (mode_name, vec)


def _compute_many(texts: list[str]) -> tuple[list[list[float]], str]:
    """按「在线 API → 本地模型 → 哈希」算向量，返回 (向量列表, 实际生效模式)。

    优先链顺序即失败降级顺序；任何一层抛异常都只记 warning 并落到下一层。
    """
    if api_ready():
        vecs = _api_embed(texts)
        if vecs:
            return vecs, f"api:{_api_model_name()}"
    try:
        _load_model()
        if _model is not None:
            encoded = _model.encode(
                texts, normalize_embeddings=True, show_progress_bar=False
            )
            return (
                [[float(x) for x in row.tolist()] for row in encoded],
                f"model:{_model_name}",
            )
    except Exception as e:  # noqa: BLE001 - 推理失败只降级
        logger.warning("[记忆] embedding 推理失败，走哈希回退：{}", str(e)[:100])
    return [_hash_vec(t) for t in texts], "hash"


def _hash_vec(text: str) -> list[float]:
    """零依赖回退：字符二元组 + 哈希投影成定长向量（无语义，仅词面相似兜底）。

    保证系统在无模型 / 无网络时仍有"向量接口"可用（调用方会与 TF-IDF 融合）。
    """
    bigrams = [text[i : i + 2] for i in range(max(0, len(text) - 1))]
    if not bigrams:
        bigrams = [text]
    vec = [0.0] * _HASH_DIM
    for g in bigrams:
        h = int(hashlib.md5(g.encode("utf-8")).hexdigest()[:8], 16)
        idx = h % _HASH_DIM
        sign = 1.0 if (h >> 8) & 1 else -1.0
        vec[idx] += sign
    norm = sum(x * x for x in vec) ** 0.5 or 1.0
    return [x / norm for x in vec]


def embed_batch(texts: list[str]) -> list[list[float]] | None:
    """批量 embedding（比逐条快，在线模式下也只用一次 HTTP 请求）。失败返回 None。"""
    clean = [_strip(t) for t in texts]
    if not clean:
        return []
    cur_mode = mode()
    missing = [t for t in clean if t and (t not in _emb_cache or _emb_cache[t][0] != cur_mode)]
    if missing:
        vecs, actual_mode = _compute_many(missing)
        for t, v in zip(missing, vecs):
            _remember(t, actual_mode, v)
    out = []
    for t in clean:
        if not t:
            out.append(_hash_vec(""))
            continue
        entry = _emb_cache.get(t)
        if entry is None or entry[0] != cur_mode:
            # 回退哈希向量同样按 "hash" 模式缓存（与单条 embed 的行为一致）
            entry = ("hash", _hash_vec(t))
            _emb_cache[t] = entry
        out.append(entry[1])
    return out


def dim() -> int:
    """当前向量维度（用于 Chroma collection 声明）。"""
    try:
        v = embed("维度探测")
        if v:
            return len(v)
    except Exception:
        pass
    return _HASH_DIM
