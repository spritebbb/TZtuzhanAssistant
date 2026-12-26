# -*- coding: utf-8 -*-
"""记忆系统 v2 冒烟测试：向量库 / 检索 / 回忆检测 / 查询扩展 / 事实检索。

运行：python -m tests.test_memory_v2
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_memory_v2_"))

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {extra}")


async def main() -> None:
    from backend.core.memory import (
        expand_query,
        looks_like_recall,
        recall,
        recall_facts,
    )
    from backend.core.memory.vector_store import stats as vec_stats
    from backend.core.userdb import db

    print("== 1. 向量库状态 ==")
    s = vec_stats()
    check("Chroma 可用", s.get("enabled") is True, str(s))
    # 逻辑断言：字段存在且为非负整数，不依赖存量数据（新装/CI 环境向量库
    # 可能为空或数量较少，硬编码 >=N 阈值会误报失败）
    check("长期记忆向量字段存在且非负", isinstance(s.get("lm"), int) and s.get("lm", 0) >= 0, f"lm={s.get('lm')}")
    check("事实向量字段存在且非负", isinstance(s.get("facts"), int) and s.get("facts", 0) >= 0, f"facts={s.get('facts')}")
    check("画像向量字段存在且非负", isinstance(s.get("profile"), int) and s.get("profile", 0) >= 0, f"profile={s.get('profile')}")

    user_id = "smoke_test_user"
    db.ensure_user(user_id)

    print("== 2. 检索接口 ==")
    r1 = await recall(user_id, "上次我们聊了什么", mock=True)
    check("recall 返回列表", isinstance(r1, list))
    r2 = await recall_facts(user_id, "用户喜欢什么", mock=True)
    check("recall_facts 返回列表", isinstance(r2, list))
    print(f"   recall={r1}")
    print(f"   facts={r2}")

    print("== 3. 回忆检测 ==")
    check("识别『上次』", looks_like_recall("上次你说过什么"))
    check("识别『还记得』", looks_like_recall("还记得吗"))
    check("不误判闲聊", not looks_like_recall("今天天气不错"))

    print("== 4. 查询扩展 ==")
    terms = await expand_query(user_id, "还记得我说过喜欢什么音乐吗", mock=True)
    check("mock 扩展返回列表", isinstance(terms, list) and len(terms) >= 1, str(terms))
    print(f"   terms={terms}")

    print("== 5. 记忆引擎 ==")
    from backend.core.memory.engine import ensure_ready

    # Slice M-1：引擎只剩启动初始化（on_message 空壳已删除，记忆写入走
    # post_turn_committer 的 SQLite 落库 + 向量索引）。
    ensure_ready()
    check("ensure_ready 不抛异常", True)

    print()
    print(f"=== 测试结果: {PASS} 通过, {FAIL} 失败 ===")
    sys.exit(1 if FAIL else 0)


async def test_main() -> None:
    """原生入口：冒烟验证记忆系统 v2 的向量库、检索、回忆检测、查询扩展与事实检索。

    main() 用 ``sys.exit(FAIL ? 1 : 0)`` 收尾（脚本语义），这里把退出码翻译成断言：
    全通过（退出码 0）算通过，存在失败项则按失败码报红。
    """
    try:
        await main()
    except SystemExit as exc:  # 脚本入口用退出码表达结果
        assert exc.code in (0, None), f"脚本入口以退出码 {exc.code} 结束（存在失败项）"


if __name__ == "__main__":
    asyncio.run(main())
