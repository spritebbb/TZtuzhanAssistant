# -*- coding: utf-8 -*-
"""人格卡热切换：卡片/设置持久化与会话、记忆命名空间隔离。"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _ensure_standalone_data_dir() -> None:
    """脚本式直跑（``python -m tests.test_persona_switcher``）时自建隔离目录。

    pytest 会话里 conftest 的 isolated_data_dir 已经把 config.data_dir 搬到用例
    自己的 tmp_path，这里**不能**再覆盖 TZTUZHAN_DATA_DIR：config 是导入期单例，
    改环境变量对它无效，而行断言会读到夹具目录，写死的模块级 TMP 目录里
    永远没有 personas/（Slice 0.2 驳回 #2 的 6 个硬编码路径用例之一）。
    """
    if not os.environ.get("TZTUZHAN_DATA_DIR"):
        os.environ["TZTUZHAN_DATA_DIR"] = tempfile.mkdtemp(prefix="tz_personas_")


async def main() -> None:
    _ensure_standalone_data_dir()

    from backend.core import persona_profiles as profiles
    from backend.core import persona as persona_runtime
    from backend.core.config import config
    from backend.core.userdb import db, list_facts
    from backend.session import store

    # 运行期权威数据目录（pytest 下就是夹具给的 tmp_path）。
    data_dir = Path(config.data_dir)

    profiles.ensure_library()
    assert profiles.active_id() == "default"
    assert profiles.active_user_id() == "assistant-main", "默认人格必须复用旧数据命名空间"
    assert (data_dir / "personas" / "default" / "persona.md").exists()
    assert (data_dir / "personas" / "default" / "settings.json").exists()

    default_uid = profiles.active_user_id()
    db.add_fact(default_uid, "默认人格记忆")
    await store.append_messages("current", [{"role": "user", "content": "默认人格会话", "ts": 1.0}])
    assert "菟菚" in persona_runtime.load_persona()  # default 阶段建立缓存

    card = b"""---\nname: Luna\ntheme: light\nvoice: zh-CN-XiaoyiNeural\nsubtitle: moon companion\n---\n\n# Luna\n\nYou are Luna.\n"""
    luna = profiles.import_card("persona-Luna.md", card)
    assert luna["name"] == "Luna"
    assert luna["theme"] == "light"
    assert luna["voice"] == "zh-CN-XiaoyiNeural"
    assert luna["motion_enabled"] is True
    assert profiles.update_profile(luna["id"], {"motion_enabled": False})["motion_enabled"] is False
    try:
        profiles.update_profile(luna["id"], {"motion_enabled": "false"})
    except profiles.PersonaProfileError:
        pass
    else:
        raise AssertionError("动效设置必须拒绝字符串布尔值")
    profiles.activate(luna["id"])

    luna_uid = profiles.active_user_id()
    assert luna_uid != default_uid
    # load_persona 缓存按「路径 + mtime」失效：热切换人格、手改卡文件后
    # 都无需清缓存或重启进程（旧 _persona_cache = None 协议仍兼容）
    luna_card = persona_runtime.load_persona()
    assert "You are Luna." in luna_card, "热切换人格后 load_persona 必须自动换卡"
    profiles.active_card_path().write_text(
        luna_card + "\n手改卡生效标记\n", encoding="utf-8"
    )
    assert "手改卡生效标记" in persona_runtime.load_persona(), "手改卡文件后无需重启即生效"
    prompt = persona_runtime.build_system_prompt(
        stage="熟悉",
        address=None,
        lover_confirm=False,
        first_chat=False,
        user_id=luna_uid,
    )
    assert "You are Luna." in prompt, "导入卡正文必须直接进入 system prompt"
    assert "腹黑" not in prompt and "病娇" not in prompt, "不得把原人格性格注入新人格"
    assert "菟丝子意象" not in prompt, "默认人格专属约束不得泄漏到新人格"
    assert list_facts(luna_uid) == [], "新人格不得读到旧人格记忆"
    assert await store.get_messages("current") == [], "新人格不得读到旧人格会话"
    db.add_fact(luna_uid, "Luna 独立记忆")
    await store.append_messages("current", [{"role": "user", "content": "Luna 会话", "ts": 2.0}])

    profiles.activate("default")
    assert [row["content"] for row in list_facts(default_uid)] == ["默认人格记忆"]
    default_messages = await store.get_messages("current")
    assert default_messages and default_messages[0]["content"] == "默认人格会话"

    profiles.activate(luna["id"])
    assert [row["content"] for row in list_facts(luna_uid)] == ["Luna 独立记忆"]
    luna_messages = await store.get_messages("current")
    assert luna_messages and luna_messages[0]["content"] == "Luna 会话"
    # 交回默认人格，避免人格状态（active.json）漏给同 worker 的后续用例；
    # 夹具收尾还会按快照回填 config / 各模块缓存路径。
    profiles.activate("default")
    db.close()

    print("[OK] 人格卡热切换、设置持久化、会话与记忆隔离")


async def test_main() -> None:
    """原生入口：验证人格卡热切换、卡片设置持久化与会话/记忆命名空间隔离。"""
    await main()


if __name__ == "__main__":
    asyncio.run(main())
