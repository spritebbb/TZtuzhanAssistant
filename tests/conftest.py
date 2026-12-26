# -*- coding: utf-8 -*-
"""测试隔离兜底：没有显式指定数据目录时，绝不落到真实 data/。

多数脚本式用例自己 ``setdefault("TZTUZHAN_DATA_DIR", mkdtemp())``，但 pytest
直接收集的 test_*.py 会以 config 的默认 data_dir 为准，也就是仓库里的
``data/``。加密迁移（P3-04 E）之后那里是锁定的实库：2026-09-18 实测直接
``pytest tests/`` 会打到真实库上——轻则用例假红，重则维护/重置类用例改写
真实数据。

本文件在收集任何测试模块之前把变量钉到一次性临时目录，保证「跑回归」与
「碰真实数据」是两件事。需要针对特定目录跑测试时显式传 TZTUZHAN_DATA_DIR。

Slice 0.1 追加两层隔离，供需要「进程内已有全局状态」的用例使用：
- ``_golden_template_db``：全 session 只建一次干净三件套（bot.db / sessions.db /
  agent_tasks.db）当模板；
- ``isolated_data_dir``：函数级夹具，把 config / userdb / features 以及各模块
  缓存的 data 子路径一起搬到 tmp_path，收尾关连接。

Phase 0 Slice 0.2：脚本式用例已全部迁移到原生 pytest 收集，
``isolated_data_dir`` 因此改为 ``autouse=True``——每个 test_* 用例都自动拿到
一份独立的 tmp_path 数据目录 + 金模板 v51 bot.db 拷贝；收尾除了关库、还原
路径，还会清 backend.storage.runtime 的加密态缓存/持久化门与 key broker 的
内存密钥，避免上一个用例的锁定态/加密态泄漏到下一个用例。

Slice 0.2 审查驳回 #1：把「换了数据目录但模块里还留着旧目录产物」的四处
根因补上——
1. ``backend.maintenance.loop`` 把六个 data 子路径全固化成模块常量（之前只
   改了 ``_DATA``，于是备份/生图/截图/checkpoint 继续读写上一份目录）；
2. ``backend.session.store`` / ``backend.agent.session`` 的建表只在模块级
   ``_initialized`` 为 False 时执行一次，换目录后新库里没有表（``no such
   table: sessions / agent_tasks``）——换目录后必须显式补建；
3. ``backend.core.persona_profiles`` 的 ``_ROOT`` 与 ``_STATE`` 是一对，且
   ``active_id()`` 有 mtime 缓存：只改 ``_ROOT`` 会继续读旧目录的 active.json
   （人格 id 在新库里不存在 → PersonaProfileError / FileNotFoundError）；
4. ``backend.core.telemetry`` 持有常驻连接：不关就会把事件写进上一个目录，
   并占住 tmp_path 里的 -wal/-shm 句柄，收尾时删不掉（WinError 32）。
另外把 telemetry 之外的进程内缓存（persona 卡文本、mood_rules 规则快照、
plugins.loader 禁用集）一并清掉，并在夹具进出各快照/回填一次 config 的
可变属性——一个用例改过的 config（或 reload 过的 .env）不再漏进下一个用例。

Slice 0.2 审查驳回 #2：两处根因收口——
1. **速度**：金模板从「只建 bot.db」扩成「三件套（bot.db / sessions.db /
   agent_tasks.db）各建一次」，``isolated_data_dir`` 改成三次 copyfile 并把两个
   库模块的 ``_initialized`` 直接置 True——此前每个用例都要跑一遍
   sessions/agent_tasks 的建表 DDL（全套 800+ 用例 = 800+ 次 CREATE TABLE）。
2. **默认值污染**：模块级 ``os.environ["SEARCH_ENABLED"]="0"`` /
   ``PROACTIVE_DAILY_MAX=...`` 这类写入活到整个会话，别的用例一旦
   ``config.reload()`` 就会继承它们（test_search_routing 静默拿到空结果、
   test_proactive_arbiter 的「额度=1」断言假红）。夹具进入时先把这几项钉回
   干净默认值，再拍照；收尾回填的就是这份干净快照。
"""
from __future__ import annotations

import copy
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

import pytest

# Slice 0.2：这两个用例要真实网络/真实模型，不进默认回归。
# （pytest.ini 的 addopts 里也 --ignore 了，双保险：即使显式目录收集也不导入。）
collect_ignore = ["test_live_chat.py", "test_recall_real.py"]

if not os.environ.get("TZTUZHAN_DATA_DIR"):
    os.environ["TZTUZHAN_DATA_DIR"] = tempfile.mkdtemp(prefix="tztuzhan_pytest_")

# 睡眠门控测试豁免：她的睡眠时段（深夜）会让所有断言 mock 回复非空的套件
# 整批假红（睡眠门控对前两条消息返回空回复）。置一次即全套生效；
# 生产环境不设此变量，门控照常工作。
os.environ.setdefault("TZTUZHAN_NO_SLEEP_GATE", "1")

# 记忆重构：默认不加载真实本地 embedding 模型——首次下载/加载 BGE-M3 会让
# 单测既慢又依赖网络，哈希回退向量对边界回归足够。需要在真模型下跑的用例
# 打 ``@pytest.mark.real_embed`` 并在自身里显式置 MEMORY_EMBED_FORCE=0。
os.environ.setdefault("MEMORY_EMBED_FORCE", "1")

# 已导入模块里缓存的 data 子路径：模块名 → ((属性名, 子路径), ...)。
# 子路径为 None 表示该属性本身就是数据目录。模块未被导入时整块跳过（未导入
# 的模块下次导入会读到新的 config.data_dir，无需回填）。
_CACHED_MODULE_PATHS: dict[str, tuple[tuple[str, str | None], ...]] = {
    "backend.session.store": (("_DB", "sessions.db"),),
    "backend.agent.session": (("_DB", "agent_tasks.db"),),
    # 人格库：_ROOT 与 _STATE 必须成对改——_STATE 是 import 期用旧 _ROOT 拼出来的
    # 兄弟常量，只改 _ROOT 会让 active.json 继续指向上一份目录。
    "backend.core.persona_profiles": (
        ("_ROOT", "personas"),
        ("_STATE", "personas/active.json"),
    ),
    "backend.core.mood_rules": (("_RULES_PATH", "mood_rules.json"),),
    "backend.plugins.loader": (("_STATE_FILE", "plugins.json"),),
    "backend.tools.audit": (("_LOG_PATH", "tool_log.jsonl"),),
    "backend.tools.mcp_server": (("_PERSIST_PATH", "mcp_servers.json"),),
    "backend.api.images": (("_DATA_DIR", None),),
    "backend.core.tts": (("_TTS_DIR", "tts_cache"),),
    "backend.core.local_tts": (("_TTS_DIR", "tts_cache"),),
    # 维护循环把「三个库 + 生图 + 截图 + 备份」全固化成模块常量：漏掉哪一个，
    # 对应的维护动作就继续读写上一份目录（跨用例串数据，且备份/清理会删错地方）。
    "backend.maintenance.loop": (
        ("_DATA", None),
        ("_SESSIONS_DB", "sessions.db"),
        ("_BOT_DB", "bot.db"),
        ("_AGENT_DB", "agent_tasks.db"),
        ("_IMGS", "imgs"),
        ("_SCREENSHOTS", "screenshots"),
        ("_BACKUPS", "backups"),
    ),
}

# 换目录后「必须有一张建好的表」的两个模块（都靠模块级 ``_init()`` 建表、
# ``_initialized`` 记状态）。Slice 0.2 驳回 #2 起改为：建库只在金模板阶段做
# 一次，夹具里直接拷现成的库文件 + 置 ``_initialized = True``。
# 元组含义：(模块名, 金模板字段名, 该库在数据目录里的文件名)。
_TEMPLATE_DBS: tuple[tuple[str, str, str], ...] = (
    ("backend.session.store", "sessions", "sessions.db"),
    ("backend.agent.session", "agent", "agent_tasks.db"),
)

_SCHEMA_INIT_MODULES = tuple(module_name for module_name, _field, _name in _TEMPLATE_DBS)

# 夹具进入时钉回的「干净默认值」：这些字段有可能被模块级 os.environ 写入
# （SEARCH_ENABLED=0 / PROACTIVE_DAILY_MAX=2 …）经 config.reload() 带进别的用例，
# 让「应当联网检索」或「每日额度=1」的断言静默失败。见 Slice 0.2 驳回 #2。
#
# mood_city 一并钉空：它一旦非空，mood 状态行会走 ``_weather_via_search`` 发真实
# 网络请求（本机 .env 常配了城市，多个用例正是靠 ``MOOD_CITY=""`` 关掉它）。
# 这里把它写进干净默认值，避免「检索总开关变回 True」之后天气查询跟着复活、
# 既拖慢整轮回归又依赖外网。
_CLEAN_CONFIG_DEFAULTS: dict[str, object] = {
    "search_enabled": True,
    "proactive_daily_max": 1,
    "mood_city": "",
}


def _rebind_cached_module_paths(target_dir: Path) -> None:
    """把「模块级常量已缓存 data_dir 子路径」的已导入模块改指到 target_dir。

    这些模块在 import 时就把 ``config.data_dir / "xxx"`` 固化成模块常量，
    只改 config.data_dir 对它们无效——测试里必须显式改属性，否则读写仍
    落在真实 data/ 或上一个用例的 tmp_path 上。

    改完路径还要做两件事（缺一件就会在新目录上撞到旧目录的残留）：
    - 把两个库模块的 ``_initialized`` 置为 False（新目录里的库还没有表，
      随后由 ``_install_template_dbs`` 拷模板并置回 True）；
    - 清掉按路径/mtime 缓存内容的模块状态（见 ``_reset_module_caches``）。
    """
    target = Path(target_dir)
    for module_name, attributes in _CACHED_MODULE_PATHS.items():
        module = sys.modules.get(module_name)
        if module is None:
            continue
        for attribute, child in attributes:
            if hasattr(module, attribute):
                setattr(module, attribute, target / child if child else target)
    _mark_module_schemas_stale()
    _reset_module_caches()


def _mark_module_schemas_stale() -> None:
    """把库模块的 ``_initialized`` 置 False：换了目录，表就还不存在。"""
    for module_name in _SCHEMA_INIT_MODULES:
        module = sys.modules.get(module_name)
        if module is not None and hasattr(module, "_initialized"):
            module._initialized = False


def _reset_module_caches() -> None:
    """清掉「路径换了但内容/连接还缓存着旧目录」的模块级状态（仅已导入模块）。"""
    profiles = sys.modules.get("backend.core.persona_profiles")
    if profiles is not None:
        # active_id() 的缓存键是 _STATE 的 mtime：不清就会用旧目录的人格 id，
        # 而该 id 在新 _ROOT 里没有 settings.json → PersonaProfileError。
        profiles._cached_active_id = None
        profiles._cached_state_mtime = 0.0

    persona = sys.modules.get("backend.core.persona")
    if persona is not None and hasattr(persona, "_persona_cache"):
        # 人格卡文本缓存（路径, mtime, 文本）：置 None 让默认人格在新
        # target/personas 下重新初始化，而不是复用旧目录读到的正文。
        persona._persona_cache = None

    mood = sys.modules.get("backend.core.mood_rules")
    if mood is not None:
        cache = getattr(mood, "_cache", None)
        if isinstance(cache, dict):
            # 规则快照按 mtime 失效；两个目录的文件 mtime 撞上就会复用旧规则
            cache.clear()

    loader = sys.modules.get("backend.plugins.loader")
    if loader is not None and hasattr(loader, "_disabled_cache"):
        loader._disabled_cache = None

    _close_telemetry_connection()


def _close_telemetry_connection() -> None:
    """关掉 telemetry 的常驻连接（仅在模块已导入时生效）。

    不关会两头出问题：新用例的 telemetry_events 写进上一个目录（串数据），
    而且 tmp_path 里的 -wal/-shm 句柄不释放，收尾删目录时报 PermissionError
    （WinError 32）。模块自带 ``close_for_tests()``（内部持 ``_lock`` 且幂等），
    兜底再按同一语义手工清一遍，防止模块没有该函数时留下半关闭状态。
    """
    telemetry = sys.modules.get("backend.core.telemetry")
    if telemetry is None:
        return
    closer = getattr(telemetry, "close_for_tests", None)
    if callable(closer):
        try:
            closer()
            return
        except Exception:  # noqa: BLE001 - 关不掉也不该让用例变红
            pass
    lock = getattr(telemetry, "_lock", None)
    try:
        if lock is not None:
            with lock:
                _drop_telemetry_globals(telemetry)
        else:
            _drop_telemetry_globals(telemetry)
    except Exception:  # noqa: BLE001
        pass


def _drop_telemetry_globals(telemetry) -> None:
    """按 ``close_for_tests()`` 的语义清 telemetry 的进程内连接状态。"""
    conn = getattr(telemetry, "_conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    telemetry._conn = None
    telemetry._conn_path = None
    telemetry._last_prune_day = ""


def _snapshot_config() -> dict:
    """快照 config 的全部可变属性（夹具进入前的那一份）。"""
    from backend.core.config import config

    return copy.deepcopy(config.__dict__)


def _restore_config(snapshot: dict) -> None:
    """把 config 属性回填到快照值：一个用例改过的配置不漏进下一个用例。

    用例可能直接改属性（``config.desktop_awareness = True``）或先写 .env 再
    ``config.reload()``——两种都会污染同 worker 里的后续用例。这里只回填
    ``config.__dict__``（其中也包括 ``data_dir``），不重新读 .env：重新读会把
    用户本机 .env 的值搬进 config，反而让「默认值」断言变红。进程环境变量
    TZTUZHAN_DATA_DIR 由调用方回填。
    """
    from backend.core.config import config

    state = config.__dict__
    for key in [key for key in state if key not in snapshot]:
        state.pop(key, None)  # 用例临时挂上去的属性也不留
    state.update(snapshot)


def _reset_storage_runtime_state() -> None:
    """清掉 storage.runtime 与 key broker 的进程内状态（仅对已导入模块生效）。

    - ``backend.storage.runtime``：加密态判定缓存（journal 指纹）、迁移/持久化
      门计数——上一个用例留下的锁定/迁移态会让下一个用例误判库已加密或拒写；
    - ``backend.core.key_broker``：内存里的 MK（应用锁/加密用例会把 broker 解
      锁或装上测试密钥），不还原会跨用例泄漏。

    两个模块都可能根本没被导入（明文快测），故全部按 sys.modules 查找。
    """
    runtime = sys.modules.get("backend.storage.runtime")
    if runtime is not None:
        reset_cache = getattr(runtime, "reset_cache", None)
        if callable(reset_cache):
            try:
                reset_cache()
            except Exception:  # noqa: BLE001 - 隔离收尾不该让用例变红
                pass
        # 迁移/持久化门：计数归零 + 放门，避免「上一个用例迁移到一半」的状态
        if getattr(runtime, "_gate_depth", 0) or getattr(runtime, "_gate_engaged", False):
            try:
                setattr(runtime, "_gate_depth", 0)
                setattr(runtime, "_gate_engaged", False)
            except Exception:  # noqa: BLE001
                pass

    key_broker = sys.modules.get("backend.core.key_broker")
    if key_broker is not None:
        reset_broker = getattr(key_broker, "reset_for_testing", None)
        if callable(reset_broker):
            try:
                reset_broker()
            except Exception:  # noqa: BLE001
                pass


def _reset_llm_cached_client() -> None:
    """重置 ``backend.core.llm`` 的进程级缓存 client（仅已导入时生效）。

    为什么必须清：``llm.get_client()`` 把「第一条路由的 client」缓存进模块级
    ``_client``，之后 ``chat(..., task=None)`` 一直复用它，**完全绕过**
    ``_client_for_route``。而 tests/test_model_routes.py 的 ``suite_*`` 用例正是靠
    ``monkeypatch.setattr(llm, "_client_for_route", ...)`` 注入假 client——同一个
    xdist worker 上只要前面有任何一个用例先真实跑过 ``get_client()``，
    ``_client`` 就已被钉成真实实例，后面这些用例会静默拿到旧 client（断言
    ``used == ["chat_routine"]`` 变红或真的去打网络）。所以收尾时一并复位。

    优先调用模块自带的 ``reset_client()``（若将来加上），否则按同一语义手工清：
    ``_client = None`` + 清空按端点缓存的 ``_client_cache``。
    """
    llm = sys.modules.get("backend.core.llm")
    if llm is None:
        return
    reset = getattr(llm, "reset_client", None)
    if callable(reset):
        try:
            reset()
            return
        except Exception:  # noqa: BLE001 - 清不掉也不该让用例变红
            pass
    try:
        llm._client = None
    except Exception:  # noqa: BLE001
        pass
    cache = getattr(llm, "_client_cache", None)
    if isinstance(cache, dict):
        try:
            cache.clear()
        except Exception:  # noqa: BLE001
            pass


class GoldenTemplates(NamedTuple):
    """金模板三件套（全 session 只建一次，之后每用例 copyfile）。"""

    bot: Path       # v51 bot.db（userdb 全量 _prepare_schema）
    sessions: Path  # sessions/messages/archives
    agent: Path     # agent_tasks


def _checkpoint_database(module_name: str) -> None:
    """把模块库的 WAL 帧并回主库并关连接（否则只拷主文件会丢刚落的数据）。"""
    module = sys.modules.get(module_name)
    raw = getattr(module, "_connect_raw", None) if module is not None else None
    if not callable(raw):
        return
    conn = raw()
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()


@pytest.fixture(scope="session")
def _golden_template_db(tmp_path_factory) -> GoldenTemplates:
    """全 session 建一次干净三件套，作各用例的模板库（省掉逐用例建表成本）。

    1. bot.db：用一份全新的 UserDB() 在临时目录里跑完整 _prepare_schema；
    2. sessions.db / agent_tasks.db：把两个库模块的 ``_DB`` 指到同一临时目录，
       调各自的 ``_init()`` 建表（这是**整轮回归里唯一一次**建这两张库）；
    3. 三份都 checkpoint 把 WAL 帧并回主库、关连接，再拷成 template_*.db。

    建完把 config.data_dir 还原，避免建模板这件事本身污染其它用例的路径。
    """
    from backend.core import userdb as userdb_mod

    build_dir = tmp_path_factory.mktemp("golden_db")
    previous_data_dir = Path(userdb_mod.config.data_dir)
    try:
        userdb_mod.config.rebind_data_dir(build_dir)
        fresh = userdb_mod.UserDB()
        fresh.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        fresh.close()
        built_bot = build_dir / "bot.db"
        if not built_bot.is_file() or built_bot.stat().st_size == 0:
            raise RuntimeError(f"金模板库构建失败：{built_bot} 不存在或为空")
        templates: dict[str, Path] = {"bot": build_dir / "template_bot.db"}
        shutil.copyfile(built_bot, templates["bot"])

        for module_name, field, filename in _TEMPLATE_DBS:
            module = sys.modules.get(module_name)
            if module is None or not hasattr(module, "_DB"):
                continue
            module._DB = build_dir / filename
            if hasattr(module, "_initialized"):
                module._initialized = False
            init = getattr(module, "_init", None)
            if not callable(init):
                continue
            init()
            module._initialized = True
            _checkpoint_database(module_name)
            built = build_dir / filename
            if not built.is_file() or built.stat().st_size == 0:
                raise RuntimeError(f"金模板库构建失败：{built} 不存在或为空")
            template = build_dir / f"template_{filename}"
            shutil.copyfile(built, template)
            templates[field] = template

        # 模块没被导入的子集（纯单元测试）时对应字段为 None：那不是错误，
        # 该库由 _connect() 照旧惰性建表（_install_template_dbs 会置 False）。
        return GoldenTemplates(
            bot=templates["bot"],
            sessions=templates.get("sessions"),
            agent=templates.get("agent"),
        )
    finally:
        userdb_mod.config.rebind_data_dir(previous_data_dir)


def _apply_clean_config_defaults() -> None:
    """把易被模块级 os.environ 变更带偏的配置项钉回干净默认值（拍照前调用）。"""
    from backend.core.config import config

    for key, value in _CLEAN_CONFIG_DEFAULTS.items():
        setattr(config, key, value)


def _install_template_dbs(target: Path, templates: GoldenTemplates) -> None:
    """把三件套里剩下两个库拷进 target，并置 ``_initialized = True``。

    取代「每个用例跑一遍 CREATE TABLE DDL」：模板库已含最终 schema，直接拷
    文件即可，``_connect()`` 看到 ``_initialized`` 为 True 就不会再建表。

    拷贝失败（磁盘满 / 权限 / 加密锁定态）时把该模块的 ``_initialized`` 置回
    False——交给首次 ``_connect()`` 惰性建表，而不是让用例炸成 ERROR。
    """
    for module_name, field, filename in _TEMPLATE_DBS:
        module = sys.modules.get(module_name)
        if module is None or not hasattr(module, "_initialized"):
            continue
        template = getattr(templates, field, None)
        if template is None or not Path(template).is_file():
            module._initialized = False
            continue
        try:
            for suffix in ("-wal", "-shm"):
                stale = target / f"{filename}{suffix}"
                if stale.exists():
                    stale.unlink()
            shutil.copyfile(template, target / filename)
            module._initialized = True
        except OSError:
            module._initialized = False


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, _golden_template_db) -> Path:
    """把全进程的数据目录搬到 tmp_path，用完关连接（不碰真实 data/）。

    Slice 0.2 起 ``autouse=True``：每个 test_* 用例自动获得独立数据目录，
    不再依赖用例自己 setdefault 环境变量。

    顺序有讲究：先钉干净默认值再拍照（模块级 env 污染不进门），然后 config
    （其余 rebind 都读它），再 userdb（拷模板库 + 置快开位），再 features
    （开关文件），最后回填已导入模块的缓存路径、再拷 sessions/agent_tasks
    模板库并置 ``_initialized``。收尾把 config 属性和各模块状态还原到夹具
    进入前的样子、清 storage.runtime/key broker 进程内状态、复位
    ``backend.core.llm`` 的缓存 client（否则跨用例残留旧实例，见
    ``_reset_llm_cached_client``）、关掉 userdb 与 telemetry 的连接（后者不关会
    占住 tmp_path 的文件句柄），避免污染后续用例。
    """
    from backend.core import features
    from backend.core import userdb as userdb_mod

    _apply_clean_config_defaults()
    config_snapshot = _snapshot_config()
    previous_data_dir = Path(userdb_mod.config.data_dir)
    try:
        userdb_mod.config.rebind_data_dir(tmp_path)
        userdb_mod.db.rebind_data_dir(tmp_path, template_db=_golden_template_db.bot)
        features.rebind_data_dir(tmp_path)
        _rebind_cached_module_paths(tmp_path)
        _install_template_dbs(tmp_path, _golden_template_db)
        yield tmp_path
    finally:
        _reset_storage_runtime_state()
        _reset_llm_cached_client()
        try:
            userdb_mod.db.close()
        except Exception:  # noqa: BLE001 - 已关闭/锁定态关闭失败不该让用例变红
            pass
        userdb_mod.db.rebind_data_dir(previous_data_dir)
        features.rebind_data_dir(previous_data_dir)
        _rebind_cached_module_paths(previous_data_dir)
        _restore_config(config_snapshot)
        os.environ["TZTUZHAN_DATA_DIR"] = str(previous_data_dir)
