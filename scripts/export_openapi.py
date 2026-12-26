# -*- coding: utf-8 -*-
"""Phase 2 Slice 2.2：离线导出后端 OpenAPI 契约（前端/插件/契约测试的共同真相源）。

为什么需要一个专门的导出器
--------------------------
``/openapi.json`` 是「后端对外的接口合同」。此前它是空的：Batch A/B 的路由
没有 ``response_model``，schema 里全是 ``{}``，前端只能手写类型、插件只能猜
字段、契约回归也无从核对。Slice 2.1/2.2 把全部 ``/api/*`` 都声明了显式模型
之后，还需要一件东西把这份合同**固化到仓库里**并**可比对**：

- ``python scripts/export_openapi.py``            重新生成契约文件；
- ``python scripts/export_openapi.py --check``    只比对，漂移就 exit 1
  （CI/提交前钩子用；退出码一模一样才算没漂）；
- ``--output PATH``                               写到别处（默认见 ``DEFAULT_OUTPUT``）。

为什么必须是「离线」的
----------------------
导出契约只需要 Python 侧的模型定义，**不需要**任何真实数据、真实模型或网络。
但 ``import backend.app`` 会连带构造 config / features / 各仓储模块，其中若干
处在导入期或首次调用时会惰性建表。只要 ``TZTUZHAN_DATA_DIR`` 指向仓库里的
``data/``，一次误触就会写穿用户的实库（2026-09-18 有过先例）。因此本脚本在
**导入 backend.app 之前**硬性钉住三件事：

1. ``TZTUZHAN_DATA_DIR`` → 一次性临时目录（**永不**是真实 ``data/``）；
2. ``MEMORY_EMBED_FORCE=1`` → 不加载/下载 embedding 模型（导出与向量无关）；
3. ``MEMORY_V2=0`` → 走旧检索路径，不初始化新引擎。

三个变量在 ``build_openapi()`` 收尾时按原值还原，避免调用方（例如 pytest
worker 里的后续用例）被顺手改掉的全局环境带偏。

确定性
------
同一份代码必须产出同一份字节，否则 ``--check`` 永远假红：

``json.dumps(..., indent=2, sort_keys=True, ensure_ascii=False)`` + 末尾一个换行，
文件按 UTF-8、``\\n`` 换行写入（Windows 下也不会变成 CRLF）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    # 以 `python scripts/export_openapi.py` 直接运行时，sys.path[0] 是 scripts/，
    # 仓库根不在路径上，`import backend` 会失败。
    sys.path.insert(0, str(_REPO_ROOT))

DEFAULT_OUTPUT = _REPO_ROOT / "frontend" / "src" / "api" / "generated" / "openapi.json"

# 绝不能写进去的真实数据目录（含其全部子路径）。
_REAL_DATA_DIR = (_REPO_ROOT / "data").resolve()

# 「离线三闸」中除数据目录之外的两项。
_OFFLINE_ENV: dict[str, str] = {
    "MEMORY_EMBED_FORCE": "1",
    "MEMORY_V2": "0",
}

#: 环境变量的完整清单（快照/还原用）。
_MANAGED_ENV: tuple[str, ...] = ("TZTUZHAN_DATA_DIR", *_OFFLINE_ENV)


def _points_at_real_data(raw: str) -> bool:
    """``raw`` 是否指向仓库里的真实 ``data/``（含子路径）。"""
    if not raw.strip():
        return False
    resolved = Path(raw).expanduser().resolve()
    return resolved == _REAL_DATA_DIR or resolved.is_relative_to(_REAL_DATA_DIR)


def _force_offline_data_dir() -> None:
    """把数据目录钉到一次性临时目录。

    已经指向临时目录（pytest 的 ``conftest`` 就是这么做的）就沿用——那同样
    不碰真实 ``data/``，而沿用能让调用方自己的隔离夹具继续生效。
    """
    raw = os.environ.get("TZTUZHAN_DATA_DIR", "")
    if raw.strip() and not _points_at_real_data(raw):
        return
    os.environ["TZTUZHAN_DATA_DIR"] = tempfile.mkdtemp(prefix="tztuzhan_openapi_")


@contextmanager
def offline_environment() -> Iterator[None]:
    """进入离线环境，退出时把三个变量还原成进入前的值（含「原本未设置」）。"""
    snapshot: dict[str, str | None] = {name: os.environ.get(name) for name in _MANAGED_ENV}
    try:
        _force_offline_data_dir()
        for name, value in _OFFLINE_ENV.items():
            os.environ[name] = value
        yield
    finally:
        for name, previous in snapshot.items():
            if previous is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous


def import_app():
    """在离线环境里导入并返回 ``backend.app.app``。

    导入必须在 :func:`offline_environment` 之后（config 在导入期就读环境变量），
    所以这里再兜一次底：调用方忘了套上下文也不会踩到真实 ``data/``。
    """
    if _points_at_real_data(os.environ.get("TZTUZHAN_DATA_DIR", "")):
        _force_offline_data_dir()
    from backend.app import app  # noqa: PLC0415 - 必须在环境变量就位后导入

    return app


def build_openapi() -> dict[str, Any]:
    """离线构建并返回 OpenAPI 文档（``app.openapi()`` 的纯数据形态）。"""
    with offline_environment():
        return import_app().openapi()


def render_openapi(document: dict[str, Any]) -> str:
    """确定性序列化：同一份 schema 必得同一串字符（含末尾换行）。"""
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def export_openapi(output: str | Path | None = None) -> Path:
    """把契约写到 ``output``（缺省 :data:`DEFAULT_OUTPUT`），返回实际路径。"""
    target = Path(output).expanduser() if output else DEFAULT_OUTPUT
    target.parent.mkdir(parents=True, exist_ok=True)
    rendered = render_openapi(build_openapi())
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(rendered)
    return target


def openapi_drift(output: str | Path | None = None) -> bool:
    """``output`` 与当前代码产出的契约是否不一致（文件缺失也算漂移）。"""
    target = Path(output).expanduser() if output else DEFAULT_OUTPUT
    if not target.is_file():
        return True
    try:
        existing = target.read_text(encoding="utf-8")
    except OSError:
        return True
    return existing != render_openapi(build_openapi())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="export_openapi.py",
        description="离线导出后端 OpenAPI 契约（不碰真实 data/、不加载模型、不联网）",
    )
    parser.add_argument(
        "--output", "-o", default=None,
        help=f"输出路径（默认 {DEFAULT_OUTPUT.relative_to(_REPO_ROOT)}）",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="只校验：文件与当前代码一致则退出 0，漂移则退出 1（不写文件）",
    )
    args = parser.parse_args(argv)
    target = Path(args.output).expanduser() if args.output else DEFAULT_OUTPUT

    if args.check:
        if openapi_drift(target):
            print(
                f"[openapi] 契约已漂移：{target}\n"
                f"[openapi] 跑一次 `python scripts/export_openapi.py` 重新导出后一起提交。",
                file=sys.stderr,
            )
            return 1
        print(f"[openapi] 契约一致：{target}")
        return 0

    written = export_openapi(target)
    print(f"[openapi] 已写入 {written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
