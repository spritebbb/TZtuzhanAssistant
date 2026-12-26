"""记忆引擎：编排记忆系统 v2 的初始化与存量迁移。

对外职责：
- ensure_ready()：启动时初始化 Chroma 并触发存量迁移（embedding 模型预热由
  app 启动流程在后台单独调度，这里不强制加载，避免阻塞启动）
- on_message(user_id, user_text, reply)：对话一轮结束后的写入钩子。Phase 0
  Slice 0.3 起为空实现（唯一写入方 Mem0 通道已删除），保留签名是因为
  pipeline 仍在调用、reset 仍会检查 ``_message_tasks``。
"""
import asyncio

from ..config import config
from ..log import logger

# 只记录会写用户记忆的任务；启动预热/回填不应阻塞“彻底失忆”。
# reset 的 _quiesce_user_writers() 会读这个集合等待在途写入结束。Mem0 通道
# 删除后这里恒为空，但集合本身是 reset 的接口契约，随调用点一起清理。
_message_tasks: set[asyncio.Task] = set()


def ensure_ready() -> bool:
    """初始化记忆 v2 全部组件（幂等，可反复调用）。

    返回是否还有存量记忆待迁移（由调用方在事件循环线程调度迁移任务，
    避免本函数在工作线程里误用 asyncio.get_event_loop）。
    """
    if not config.memory_v2:
        logger.info("[记忆引擎] MEMORY_V2=0，使用旧版检索")
        return False
    try:
        import backend.core.memory.vector_store as vec

        if not vec.enabled():
            logger.warning("[记忆引擎] Chroma 不可用，向量检索降级为 TF-IDF")
            return False
        # 明确记录 embedding 状态，方便排查检索质量（模型 vs 哈希回退）。
        # 注意：这里不再调用 emb.mode()（那会强制触发模型加载/下载）；
        # 预热由启动流程在后台单独调度，避免阻塞应用启动。
        try:
            import backend.core.memory.embedding as emb

            if emb.is_loaded():
                logger.info("[记忆引擎] embedding 状态：model:{}", emb.current_model())
            else:
                logger.info("[记忆引擎] embedding 状态：未加载（待后台预热或哈希降级）")
        except Exception:
            pass
        # 判断是否有存量待迁移（只做判断与日志，调度交给调用方）
        try:
            from .migration import _needs_migration, migrate

            if _needs_migration():
                logger.info("[记忆引擎] 检测到存量记忆待迁移，已交由启动流程调度")
                return True
        except Exception as e:
            logger.warning("[记忆引擎] 存量迁移触发失败：{}", str(e)[:100])
        return False
    except Exception as e:
        logger.warning("[记忆引擎] 初始化失败：{}", str(e)[:100])
        return False


def on_message(user_id: str, user_text: str, reply: str, mock: bool = False) -> None:
    """对话一轮结束后的记忆写入钩子（Phase 0 Slice 0.3 起为空实现）。

    现有 pipeline 已处理 SQLite 落库 + lm 向量索引；用户画像提炼也不再逐条
    触发：pipeline 1.6 已有批量游标路径（≥10 条消息或空闲补提），逐条再调
    一次 LLM 会形成双通道重复开销（S2/R6）。

    Slice 0.3 移除了唯一的写入方（Mem0 通道及其 chroma_mem0 独立库），本函数
    因此不再派发任何后台任务。保留签名是因为 pipeline 仍在调用、reset 仍会
    检查 ``_message_tasks``——两者一并清理前不留半截调用点。
    """
    return
