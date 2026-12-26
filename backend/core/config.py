"""配置加载：从项目根目录 .env 读取，提供全局 Config 对象。"""
import os
import re
from pathlib import Path

from dotenv import load_dotenv

from .netenv import force_direct_network

PROJECT_ROOT = Path(__file__).resolve().parents[2]  # backend/core/config.py → 项目根
load_dotenv(PROJECT_ROOT / ".env")


def _env_float(name: str, default: float) -> float:
    """读环境变量为 float；缺失/非数字/空串一律用默认值（保证启动不崩）。"""
    raw = os.getenv(name, "")
    if not raw:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    """读环境变量为 int；缺失/非数字/空串一律用默认值。"""
    raw = os.getenv(name, "")
    if not raw:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    """读环境变量为 bool；兼容 0/1 与 true/false 字面量，避免 'False' 被判真。"""
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


class Config:
    def __init__(self) -> None:
        self._read()

    def _read(self) -> None:
        """从进程环境变量（.env 已 load）读取全部配置。供 reload 复用。"""
        self.llm_base_url: str = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
        self.llm_api_key: str = os.getenv("LLM_API_KEY", "")
        self.llm_model: str = os.getenv("LLM_MODEL", "deepseek-chat")
        # 强模型路由（D5）：写作/代码/长文类请求可走更强的模型。留空=全部走主模型。
        self.llm_model_strong: str = os.getenv("LLM_MODEL_STRONG", "").strip()
        # 成本面板价格（元 / 百万 tokens），DeepSeek-chat 参考价：入 2 / 出 8
        self.llm_price_input_per_mtok: float = _env_float("LLM_PRICE_INPUT_PER_MTOK", 2.0)
        self.llm_price_output_per_mtok: float = _env_float("LLM_PRICE_OUTPUT_PER_MTOK", 8.0)
        self.llm_temperature: float = _env_float("LLM_TEMPERATURE", 0.8)
        self.llm_max_tokens: int = _env_int("LLM_MAX_TOKENS", 500)
        # 流式逃生开关：某些端点不支持 stream 时退回整句返回（1=关流式，0=开）
        self.llm_stream_disable: bool = os.getenv("LLM_STREAM_DISABLE", "0") != "0"
        # 主 LLM 单次请求超时（秒）。网络不稳时调小，让失败更快暴露、更快重试；
        # 默认 45。max_tokens 配得很大时需适当调大，否则会误杀正常长生成。
        self.llm_timeout: int = _env_int("LLM_TIMEOUT", 45)

        # LLM 请求代理（逃生门）。默认空 = 无代理直连（全局策略见 core/netenv.py，
        # 进程启动即清代理环境变量，openai SDK 不再读系统代理）。
        # 确需经代理出网时设为具体地址（http://host:port）；off/direct/none 同直连。
        self.llm_proxy: str = os.getenv("LLM_PROXY", "").strip()

        # 感知层独立小模型：语义感知（perception）是高频轻量调用（每条消息一次），
        # 用它专属的模型/端点可显著降低延迟与成本。留空则复用主 LLM。
        self.llm_perception_model: str = os.getenv("LLM_PERCEPTION_MODEL", "").strip()
        self.llm_perception_base_url: str = os.getenv("LLM_PERCEPTION_BASE_URL", "").strip()
        self.llm_perception_api_key: str = os.getenv("LLM_PERCEPTION_API_KEY", "").strip()
        # 感知层超时（秒）。感知已后台化不阻塞回复，且硅基流动 Qwen3-8B 单条实测
        # 10-35s，超时过小(30s)会频繁触发 APITimeoutError 重试、刷"LLM 连接失败"
        # 假警报。放宽到 60s 覆盖正常慢响应（后台跑，无碍回复首字）。
        self.llm_perception_timeout: int = _env_int("LLM_PERCEPTION_TIMEOUT", 60)
        # P0-04 任务路由使用 MODEL_ROUTE_<TASK>_* 环境变量；具体解析延迟到
        # model_routes，确保热重载后每个请求拿到一份完整快照。
        self.model_route_tasks: tuple[str, ...] = (
            "chat_routine", "chat_deep", "tool", "batch_diary",
            "batch_other", "extract", "judge", "vision",
        )

        persona = os.getenv("PERSONA_FILE", "persona-菟菚.md")
        p = Path(persona)
        self.persona_file: Path = p if p.is_absolute() else (PROJECT_ROOT / p)

        data_dir = os.getenv("TZTUZHAN_DATA_DIR", "").strip()
        data_path = Path(data_dir) if data_dir else (PROJECT_ROOT / "data")
        self.data_dir: Path = data_path if data_path.is_absolute() else (PROJECT_ROOT / data_path)
        # Q3 本地可观测性：只保留最小字段事件与日聚合，默认 30 天。
        self.telemetry_retention_days: int = max(
            1, min(365, _env_int("TELEMETRY_RETENTION_DAYS", 30))
        )
        self.telemetry_event_retention_days: int = max(
            1, min(30, _env_int("TELEMETRY_EVENT_RETENTION_DAYS", 7))
        )
        self.search_enabled: bool = _env_bool("SEARCH_ENABLED", True)
        # NP-14 桌面感知：默认关闭；开启后她可感知前台应用类别（不看窗口内容）
        self.desktop_awareness: bool = _env_bool("DESKTOP_AWARENESS", False)
        # 搜索引擎只剩 DeepSeek 官方搜索一条通道（Bing/DDG/博查/Tavily 已删除）。
        # 该属性保留只为兼容 ConfigSnapshot 与旧前端字段，不参与任何分支。
        self.search_engine: str = os.getenv("SEARCH_ENGINE", "deepseek").lower()
        # 旧「博查 key」字段仅为 /api/config 的脱敏展示兼容而保留：搜索链路
        # 已不再读取它（见 core/search.py 的参数解析顺序）。
        self.search_api_key: str = os.getenv("SEARCH_API_KEY", "").strip()
        # ---- DeepSeek 官方联网搜索（唯一搜索通道）----
        # key：环境变量 DEEPSEEK_API_KEY，或「扩展 → 联网搜索与网页抓取」插件配置；
        # 两处都没配时 web_search 直接返回明确错误，不发请求、不造假结果。
        self.deepseek_api_key: str = os.getenv("DEEPSEEK_API_KEY", "").strip()
        self.deepseek_search_base_url: str = os.getenv("DEEPSEEK_SEARCH_BASE_URL", "").strip()
        self.deepseek_search_model: str = os.getenv("DEEPSEEK_SEARCH_MODEL", "").strip()
        self.deepseek_search_timeout: int = max(
            5, min(120, _env_int("DEEPSEEK_SEARCH_TIMEOUT", 20))
        )

        # 记忆语义检索：用户疑似回忆（上次/之前/还记得…）时，先用 LLM 把问题
        # 扩展成多个检索词再查长期记忆，提升召回；关闭则退回 v1 关键词检索
        self.memory_semantic: bool = _env_bool("MEMORY_SEMANTIC", True)

        # 记忆重构（v2）：本地 embedding 模型（BGE-M3 默认，可换 bge-small-zh-v1.5 等）
        self.memory_embed_model: str = os.getenv("MEMORY_EMBED_MODEL", "BAAI/bge-m3").strip()
        # Slice M-2：在线 OpenAI 兼容 Embedding（留空 = 完全走本地模型/哈希回退，
        # 不改变任何既有离线行为）。配了 base_url 才启用；失败自动回退且冷却 60s。
        self.memory_embed_base_url: str = os.getenv("MEMORY_EMBED_BASE_URL", "").strip()
        # 留空则复用 LLM_API_KEY（同一批服务商常常共用一把 Key）
        self.memory_embed_api_key: str = os.getenv("MEMORY_EMBED_API_KEY", "").strip()
        # Slice M-2：可选在线 Rerank 重排（兼容 SiliconFlow / Jina / Cohere 的 /rerank）。
        # base_url 与 model 都非空才启用；任何异常都 fail-open 回退原顺序。
        self.memory_rerank_base_url: str = os.getenv("MEMORY_RERANK_BASE_URL", "").strip()
        self.memory_rerank_api_key: str = os.getenv("MEMORY_RERANK_API_KEY", "").strip()
        self.memory_rerank_model: str = os.getenv("MEMORY_RERANK_MODEL", "").strip()
        # 强制跳过本地模型、只用哈希回退向量（调试用）
        self.memory_embed_force: bool = os.getenv("MEMORY_EMBED_FORCE", "0") != "0"
        # HuggingFace 下载镜像：国内直连 huggingface.co 常超时（WinError 10060），
        # 默认走 hf-mirror.com 镜像下载 embedding 模型；有代理/海外环境可设
        # HF_ENDPOINT=https://huggingface.co 改回官方源。
        self.hf_endpoint: str = os.getenv("HF_ENDPOINT", "https://hf-mirror.com").strip() or "https://huggingface.co"
        # 尽早写入进程环境变量：sentence-transformers / huggingface_hub 在 import 时
        # 读取一次 HF_ENDPOINT，必须保证在它被导入前就位（config 是最早被导入的模块）。
        os.environ["HF_ENDPOINT"] = self.hf_endpoint
        # 记忆引擎总开关：关闭时完全退回 SQLite + TF-IDF 行为
        self.memory_v2: bool = os.getenv("MEMORY_V2", "1") != "0"

        # 图像生成（SiliconFlow 文生图；不配置则生图功能关闭）
        self.image_base_url: str = os.getenv("IMAGE_BASE_URL", "https://api.siliconflow.cn/v1").strip()
        self.image_api_key: str = os.getenv("IMAGE_API_KEY", "").strip()
        self.image_model: str = os.getenv("IMAGE_MODEL", "Kwai-Kolors/Kolors").strip()

        # 心情系统：天气城市（留空则按时间段兜底基线，不查天气）
        self.mood_city: str = os.getenv("MOOD_CITY", "").strip()

        # 主动消息：问候与 initiative 共用每日额度；全部运行时读取，热重载即生效。
        self.proactive_greeting_idle_hours: int = max(1, _env_int("PROACTIVE_GREETING_IDLE_HOURS", 8))
        self.proactive_idle_hours: int = max(1, _env_int("PROACTIVE_IDLE_HOURS", 6))
        # 新用户适应期：首次发言后的前 N 天采用更短的主动候选阈值；
        # 关系阶段门槛仍由 initiative 控制，初识阶段不会因此被主动打扰。
        self.proactive_new_user_days: int = max(1, _env_int("PROACTIVE_NEW_USER_DAYS", 3))
        self.proactive_new_user_idle_hours: int = max(1, _env_int("PROACTIVE_NEW_USER_IDLE_HOURS", 2))
        self.proactive_daily_max: int = max(1, _env_int("PROACTIVE_DAILY_MAX", 1))
        self.proactive_global_cooldown_sec: int = max(30, _env_int("PROACTIVE_GLOBAL_COOLDOWN_SEC", 900))
        self.proactive_check_interval_sec: int = max(30, _env_int("PROACTIVE_CHECK_INTERVAL_SEC", 300))
        self.proactive_failure_cooldown_sec: int = max(30, _env_int("PROACTIVE_FAILURE_COOLDOWN_SEC", 900))
        # D12 主动意愿 roll（docs/D9-D12-DESIGN-2026-09-21.md §1）：权重与上下限离线校准
        self.willingness_affection_weight: float = _env_float("WILLINGNESS_AFFECTION_WEIGHT", 0.20)
        self.willingness_tension_weight: float = _env_float("WILLINGNESS_TENSION_WEIGHT", 0.30)
        self.willingness_focus_penalty: float = _env_float("WILLINGNESS_FOCUS_PENALTY", 0.40)
        self.willingness_miss_compensate: float = _env_float("WILLINGNESS_MISS_COMPENSATE", 0.15)
        self.willingness_floor: float = _env_float("WILLINGNESS_FLOOR", 0.05)
        self.willingness_ceil: float = _env_float("WILLINGNESS_CEIL", 0.95)
        # D10 叙事化成本熔断（docs/D9-D12-DESIGN-2026-09-21.md §2，2026-09-21 拍板：
        # 月预算 ¥30、三档 70%/100%/130%、extreme 含回复简短；用户聊天永不受影响）
        self.cost_monthly_budget_cny: float = _env_float("COST_MONTHLY_BUDGET_CNY", 30.0)
        self.cost_soft_ratio: float = _env_float("COST_SOFT_RATIO", 0.70)
        self.cost_extreme_ratio: float = _env_float("COST_EXTREME_RATIO", 1.30)
        self.cost_downgrade_model: str = os.getenv("COST_DOWNGRADE_MODEL", "").strip()
        # D11 离线补算（docs/D9-D12-DESIGN-2026-09-21.md §4：确定性重放+限额裁剪+逐条回放可跳过）
        self.offline_recap_min_gap_hours: float = _env_float("OFFLINE_RECAP_MIN_GAP_HOURS", 8.0)
        self.offline_recap_max_days: int = max(1, _env_int("OFFLINE_RECAP_MAX_DAYS", 14))
        self.offline_recap_event_cap: int = max(1, _env_int("OFFLINE_RECAP_EVENT_CAP", 8))
        self.proactive_image_enabled: bool = os.getenv("PROACTIVE_IMAGE_ENABLED", "1") != "0"
        self.proactive_image_chance_percent: int = max(0, min(100, _env_int("PROACTIVE_IMAGE_CHANCE_PERCENT", 20)))
        self.proactive_image_min_mood: int = max(0, min(100, _env_int("PROACTIVE_IMAGE_MIN_MOOD", 50)))

        # M5 惊喜编排：隔一阵子基于真实共同产物（共同故事/书摘/目标回顾）低频送惊喜。
        # 只基于真实经历、低频、可关闭；出牌经统一仲裁器，消耗共享每日额度。
        self.proactive_surprise_enabled: bool = os.getenv("PROACTIVE_SURPRISE_ENABLED", "1") != "0"
        self.proactive_surprise_min_gap_days: int = max(1, _env_int("PROACTIVE_SURPRISE_MIN_GAP_DAYS", 7))
        self.proactive_surprise_chance_percent: int = max(0, min(100, _env_int("PROACTIVE_SURPRISE_CHANCE_PERCENT", 50)))
        self.proactive_surprise_idle_minutes: int = max(15, _env_int("PROACTIVE_SURPRISE_IDLE_MINUTES", 120))
        self.proactive_surprise_material_days: int = max(7, _env_int("PROACTIVE_SURPRISE_MATERIAL_DAYS", 60))

        # 自制表情包：仅在有明确情绪场景时低频附带，优先复用收藏。
        self.sticker_enabled: bool = os.getenv("STICKER_ENABLED", "1") != "0"
        self.sticker_chance_percent: int = max(0, min(100, _env_int("STICKER_CHANCE_PERCENT", 10)))
        self.sticker_min_message_gap: int = max(2, _env_int("STICKER_MIN_MESSAGE_GAP", 10))
        self.sticker_collection_max: int = max(4, _env_int("STICKER_COLLECTION_MAX", 24))

        # 知识库（D2 RAG）：用户投喂 pdf/txt/md，语义检索相关段落注入对话。
        # 本地检索（BGE-M3）无 LLM 成本；距离阈值门控，不像就不注入，避免硬凑。
        self.kb_enabled: bool = os.getenv("KB_ENABLED", "1") != "0"
        self.kb_chunk_size: int = max(200, _env_int("KB_CHUNK_SIZE", 600))
        self.kb_chunk_overlap: int = max(0, _env_int("KB_CHUNK_OVERLAP", 120))
        self.kb_recall_top_k: int = max(1, min(10, _env_int("KB_RECALL_TOP_K", 3)))
        # cosine 距离阈值：小于该值才认为相关（bge-m3 上 0.55 约等于「有点关系」）
        self.kb_recall_max_distance: float = _env_float("KB_RECALL_MAX_DISTANCE", 0.55)
        # 单文件大小上限（MB）与单用户文档数上限
        self.kb_max_file_mb: int = max(1, _env_int("KB_MAX_FILE_MB", 20))
        self.kb_max_documents: int = max(1, _env_int("KB_MAX_DOCUMENTS", 50))

        # C4 好感度玩法闭环：解锁时刻
        # 连续陪伴多少天触发「连续陪伴」彩蛋
        self.unlock_streak_days: int = max(2, _env_int("UNLOCK_STREAK_DAYS", 7))
        # M3.2 专注陪伴：25/50 分钟安静模式（feature flag，0 关闭）
        self.focus_enabled: bool = os.getenv("FOCUS_ENABLED", "1") != "0"
        # M8 写给未来的我们：未来信件（feature flag，0 关闭）
        self.future_letters_enabled: bool = os.getenv("FUTURE_LETTERS_ENABLED", "1") != "0"
        # M8 关系快照：30/100/365 天纪念页（feature flag，0 关闭）
        self.relationship_snapshots_enabled: bool = os.getenv("RELATIONSHIP_SNAPSHOTS_ENABLED", "1") != "0"
        # M8 双视角叙事：同一经历的双方解释页（feature flag，0 关闭）
        self.dual_perspectives_enabled: bool = os.getenv("DUAL_PERSPECTIVES_ENABLED", "1") != "0"
        # M8 梦境/平行可能性：显式收藏的虚构片段（feature flag，0 关闭）
        self.possibilities_enabled: bool = os.getenv("POSSIBILITIES_ENABLED", "1") != "0"
        # M8.7 不同版本的我们：关系版本检查点（feature flag，0 关闭）
        self.relationship_versions_enabled: bool = os.getenv("RELATIONSHIP_VERSIONS_ENABLED", "1") != "0"

        # 图片理解（视觉模型：SiliconFlow / DashScope 等 OpenAI 兼容视觉端点）
        self.vision_base_url: str = os.getenv("VISION_BASE_URL", "").strip()
        self.vision_api_key: str = os.getenv("VISION_API_KEY", "").strip()
        self.vision_model: str = os.getenv("VISION_MODEL", "").strip()

        # ---- Agent 能力配置组 ----
        # 每步确认：写/命令/外部类工具执行前是否弹确认（1=开，0=关）
        self.agent_confirm_enabled: bool = os.getenv("AGENT_CONFIRM_ENABLED", "1") != "0"
        # 确认超时（秒）：用户不响应则自动按拒绝处理
        self.agent_confirm_timeout: int = _env_int("AGENT_CONFIRM_TIMEOUT", 60)
        # 无 SSE 通道时的确认策略：deny=写/命令/外部工具默认拒绝（安全默认）；
        # allow=放行（旧版本地信任行为，谨慎使用）
        self.agent_confirm_no_channel: str = os.getenv("AGENT_CONFIRM_NO_CHANNEL", "deny").strip().lower()
        # 演示模式（AGENT_DEMO_MODE=1）：工具确认一律自动放行，供演示/录屏时免点击。
        # 硬底线不变：危险命令黑名单、路径白名单、critical 级工具仍拒绝；
        # 每次自动放行都会写审计并打日志。演示结束请置 0 并重启后端。
        self.agent_demo_mode: bool = os.getenv("AGENT_DEMO_MODE", "0").strip().lower() in {
            "1", "true", "on", "yes",
        }
        # 允许注册本机/内网 MCP 服务器（AGENT_MCP_ALLOW_LOOPBACK=1）。
        # 本地 MCP 服务器（npx xxx --port ...）几乎都跑在回环地址上，而默认
        # SSRF 防护会拒绝内网/回环；这是显式的、仅作用于 MCP 注册的放行开关，
        # 不影响 web_fetch 等其它出网路径。
        self.agent_mcp_allow_loopback: bool = os.getenv(
            "AGENT_MCP_ALLOW_LOOPBACK", "0"
        ).strip().lower() in {"1", "true", "on", "yes"}
        # MCP 工具常驻（AGENT_MCP_ALWAYS_ON=1）：默认 MCP 工具按需注入
        # （技能/用户消息命中服务器名或关键词才暴露），此开关打开后全部常驻，
        # 用于演示或排查（代价是每轮工具 schema 变大）。
        self.agent_mcp_always_on: bool = os.getenv(
            "AGENT_MCP_ALWAYS_ON", "0"
        ).strip().lower() in {"1", "true", "on", "yes"}
        # 允许读写操作的根目录白名单（分号分隔；文件/命令工具只允许在此范围内操作）
        self.agent_allowed_roots: list[str] = [
            p.strip() for p in os.getenv("AGENT_ALLOWED_ROOTS", "").split(";") if p.strip()
        ]
        # 危险命令黑名单（语义级；命中直接拒绝，不弹确认）
        # 注意：条目按子串匹配，避免裸 "format" 之类误伤合法命令（如 git log --format=）
        self.agent_block_cmds: list[str] = [
            p.strip().lower() for p in os.getenv(
                "AGENT_BLOCK_CMDS",
                "rd /s;rm -rf;del /f;shutdown;reg delete;diskpart;net user;takeown;icacls;taskkill /f /im;powershell -enc;format c:;format /q;Remove-Item -Recurse;Clear-Content",
            ).split(";") if p.strip()
        ]
        # 工具结果截断上限（字符；超长输出压缩头尾）
        self.agent_max_output_chars: int = _env_int("AGENT_MAX_OUTPUT_CHARS", 4000)
        # 成本闸门（§24.3 第 1 项）：全局并行的子代理 LLM 调用数 / 单次 fanout 任务数 /
        # 单任务 token 预算（prompt+completion，实际或估算）/ 子代理嵌套深度上限
        self.agent_subagent_concurrency: int = max(1, _env_int("AGENT_SUBAGENT_CONCURRENCY", 3))
        self.agent_fanout_max: int = max(1, _env_int("AGENT_FANOUT_MAX", 5))
        self.agent_task_token_budget: int = max(
            1000, _env_int("AGENT_TASK_TOKEN_BUDGET", 120000)
        )
        self.agent_subagent_max_depth: int = max(1, _env_int("AGENT_SUBAGENT_MAX_DEPTH", 1))
        # 外部 Agent 桥（codex_run/dsh_run）已于 2026-09-30 拍板删除；
        # agent_codex_*/agent_dsh_* 配置随之移除。
        # MCP 标准通道 / 远程任务鉴权 token（空 = 仅本机）
        self.agent_remote_token: str = os.getenv("AGENT_REMOTE_TOKEN", "").strip()
        # 远程任务鉴权（来源 IP 语义）：
        # - 回环来源始终免 token（本机进程信任，与绑定地址无关）；
        # - 非回环来源必须配置并携带 AGENT_REMOTE_TOKEN。
        # agent_remote_allow_empty 为历史开关，来源 IP 语义下不再影响判定，
        # 仅保留兼容读取（默认 1）。
        self.agent_remote_allow_empty: bool = os.getenv("AGENT_REMOTE_ALLOW_EMPTY_TOKEN", "1") != "0"
        # Host 白名单（分号分隔）：后端只响应这些 Host，防 DNS rebinding/外部直连。
        # 默认本机；--host 0.0.0.0 局域网访问时追加你的局域网地址，如 192.168.1.10:8801。
        # 注意：Host 白名单决定"谁能到达"，来源 IP 语义决定"是否免 token"，
        # 两者独立（局域网 Host 放行后仍需要 token）。
        self.agent_allowed_hosts: list[str] = [
            p.strip().lower() for p in os.getenv(
                "AGENT_ALLOWED_HOSTS",
                "127.0.0.1:8801;localhost:8801;[::1]:8801",
            ).split(";") if p.strip()
        ]
        # 额外可信浏览器来源（分号分隔）：本机其他可信前端所在 origin，如
        # SillyTavern 酒馆同玩扩展页面（默认 :8000）。只追加进 CORS 与 Origin
        # 白名单，不放宽 Host 校验，也不影响 token 语义（回环仍免 token）。
        self.agent_extra_origins: list[str] = [
            p.strip().lower().rstrip("/") for p in os.getenv(
                "AGENT_EXTRA_ORIGINS",
                "http://127.0.0.1:8000;http://localhost:8000",
            ).split(";") if p.strip()
        ]

    def reload(self) -> None:
        """热重载：重新加载 .env（覆盖已读入的环境变量）并刷新属性。

        调用方还需自行重置依赖缓存的模块状态（如 llm._client、
        persona._persona_cache），本类不做跨模块 import（避免循环依赖）。
        """
        load_dotenv(PROJECT_ROOT / ".env", override=True)
        self._read()
        # .env 若被写进代理变量也拦掉，维持无代理直连策略
        force_direct_network()

    def rebind_data_dir(self, path: str | Path) -> Path:
        """把数据目录切到 path（相对路径按 PROJECT_ROOT 解析）并返回该目录。

        只改进程内状态与 TZTUZHAN_DATA_DIR 环境变量，不写 .env、不搬旧数据；
        供测试夹具在运行期把库/JSON 产物指到临时目录。其它模块缓存的
        data 子路径需调用方另行重置（见 tests/conftest.py 的
        _rebind_cached_module_paths）。
        """
        p = Path(path)
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        p = p.resolve()
        p.mkdir(parents=True, exist_ok=True)
        os.environ["TZTUZHAN_DATA_DIR"] = str(p)
        self.data_dir = p
        return p


config = Config()
# 无代理直连（core/netenv.py）：必须在进程内任何 HTTP 客户端构造之前执行。
# config 是全项目最早的共享 import，落在这里生效最早。
force_direct_network()


def rebind_data_dir(path: str | Path) -> Path:
    """模块级便捷入口：委托 ``config.rebind_data_dir(path)``（测试夹具用）。"""
    return config.rebind_data_dir(path)


def update_env_file(updates: dict[str, str]) -> list[str]:
    """按 key 更新 .env 文件（保留注释与顺序），返回实际更新的 key 列表。

    - 只更新「未注释」的 KEY=value 行；注释示例行保持不动。
    - key 不存在则追加到文件末尾。
    - 调用方随后应 config.reload() 让新值生效。
    """
    env_path = PROJECT_ROOT / ".env"
    lines = env_path.read_text(encoding="utf-8").splitlines(keepends=True) if env_path.exists() else []
    updated: list[str] = []
    for key, value in updates.items():
        key = key.strip().upper()
        if not key or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = str(value).strip()
        # 过滤换行/控制字符，防止通过配置值注入额外的 KEY=value 行
        value = re.sub(r"[\r\n\x00-\x1f\x7f]", "", value).strip()
        # dotenv 语义：值内含 # 会被当注释截断、含空格/引号也需包裹；
        # 对含这些字符的值用双引号包裹并转义内部引号，保证密钥/路径不被静默截断。
        if any(ch in value for ch in ("#", " ", "\t", '"', "'")):
            value = '"' + value.replace('"', '\\"') + '"'
        # 跳过脱敏占位符（前端没改就不动）
        if value.startswith("****") or value.endswith("****") or "****" in value:
            continue
        placed = False
        for i, line in enumerate(lines):
            m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
            if m and m.group(1).upper() == key and not line.lstrip().startswith("#"):
                lines[i] = f"{key}={value}\n"
                placed = True
                break
        if not placed:
            lines.append(f"{key}={value}\n")
        updated.append(key)
    env_path.write_text("".join(lines), encoding="utf-8")
    return updated
