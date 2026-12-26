# -*- coding: utf-8 -*-
"""工作区插件的公共安全底座（``plugins/workspace/_common.py``）。

为什么单独一个模块
------------------
``_files.py``（6 个文件工具）与 ``_exec.py``（``run``）共用四件东西：
路径解析（含 ``~`` 展开与相对路径基准）、白名单校验、目录归属判定、输出截断。
上一版它们各自复制一份（``file_ops.py`` / ``file_edit.py`` / ``file_search.py`` /
``code_exec.py`` 各有一份 ``_WORK_DIR`` + ``_resolve_path`` + 截断逻辑），改一处
安全口径要改四遍——这正是「四份副本漂移」的典型形状。收编成一个插件包之后，
这些只留一份。

配置读取的两条纪律
------------------
1. **实时读**：每次调用都问 ``ctx.config.get(...)``（它自己带 mtime 缓存），
   管理面板 PUT 完立刻生效，不需要重载插件——重载会丢掉插件持有的运行期状态。
2. **读坏不炸**：无 ctx（脚本/单测直接 import）、读盘异常、值类型不对，一律
   回落到声明里的默认值并做数值范围钳制。配置是可选增强，不该让工具挂掉。
"""
from __future__ import annotations

import os
from pathlib import Path

from backend.tools.safety import check_path

#: ``register()`` 注入的插件上下文（每次调用实时读配置；None = 无配置面）。
_ctx = None

#: 配置项默认值（与 manifest.json 的 ``config_schema.default`` 保持一致）。
_DEFAULTS: dict[str, object] = {
    "enable_exec": True,
    "command_timeout": 30,
    "python_timeout": 60,
    "max_output_chars": 5000,
    "max_read_chars": 10000,
    "max_search_results": 100,
}

#: 数值型配置的钳制区间（与 manifest 的 min/max 保持一致）。
_RANGES: dict[str, tuple[int, int]] = {
    "command_timeout": (5, 300),
    "python_timeout": (5, 300),
    "max_output_chars": (1000, 50000),
    "max_read_chars": (2000, 100000),
    "max_search_results": (10, 500),
}


def set_ctx(ctx) -> None:
    """注入插件上下文（``plugin.register()`` 调用；None 表示退化为纯默认值）。"""
    global _ctx
    _ctx = ctx


def get_ctx():
    """当前注入的上下文（测试/诊断用；正常代码通过下面的读取函数取值）。"""
    return _ctx


# --------------------------------------------------------------------------- #
# 配置读取
# --------------------------------------------------------------------------- #


def _raw(key: str):
    """读一个配置项的原始值：ctx 不可用/抛异常时回落到声明默认值。"""
    default = _DEFAULTS.get(key)
    ctx = _ctx
    if ctx is None:
        return default
    try:
        return ctx.config.get(key, default)
    except Exception:  # noqa: BLE001 —— 配置面不可用不许拖垮工具
        return default


def config_bool(key: str) -> bool:
    """读一个布尔配置（非布尔值回落默认值，不做「真值即真」的宽松转换）。"""
    value = _raw(key)
    if isinstance(value, bool):
        return value
    return bool(_DEFAULTS.get(key, False))


def config_int(key: str) -> int:
    """读一个数值配置：转 int → 按 manifest 声明的区间钳制。"""
    value = _raw(key)
    if isinstance(value, bool):  # bool 是 int 的子类，不能当数值用
        value = None
    try:
        number = int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = int(_DEFAULTS.get(key, 0))  # type: ignore[arg-type]
    low, high = _RANGES.get(key, (None, None))  # type: ignore[assignment]
    if low is not None:
        number = max(int(low), number)
    if high is not None:
        number = min(int(high), number)
    return number


# --------------------------------------------------------------------------- #
# 路径
# --------------------------------------------------------------------------- #


def work_dir() -> Path:
    """当前工作目录（每次实时取 ``os.getcwd()``，不固化导入时的值）。

    旧实现把 ``Path(os.getcwd())`` 存成模块常量：进程启动后换工作目录（测试
    夹具、桌面端切换工作区）时，相对路径会继续按启动时的旧目录解析。
    """
    return Path(os.getcwd())


def resolve_path(path: str, *, allow_empty_cwd: bool = False) -> tuple[Path | None, str]:
    """把入参路径解析成绝对路径并过安全白名单。

    Args:
        path: 用户/模型给的原样路径（可带 ``~``，可相对）。
        allow_empty_cwd: ``path`` 为空时是否退回工作目录（``list_dir`` /
            ``glob`` / ``grep`` 这类「不传就搜整个工作区」的工具用）。

    Returns:
        ``(绝对路径, "")`` 或 ``(None, 失败原因)``；失败原因已经是可直接
        交给 ``tool_failure`` 的中文文案。
    """
    if not path:
        if not allow_empty_cwd:
            return None, "（缺少路径）"
        target = work_dir()
    else:
        try:
            raw = Path(path).expanduser()
            target = raw.resolve() if (path.startswith("~") or raw.is_absolute()) \
                else (work_dir() / path).resolve()
        except (ValueError, OSError):
            return None, "（路径无效）"
    ok, err = check_path(target)
    if not ok:
        return None, f"（路径不允许：{err}）"
    return target, ""


def check_within(root: Path, target: Path) -> bool:
    """校验 ``target`` 是否落在 ``root`` 目录内（防符号链接/相对路径穿越）。

    与 ``safety.check_path`` 同口径：前缀之后必须跟路径分隔符（或恰好相等），
    避免 ``D:\\proj`` 误匹配 ``D:\\project-evil`` 这类前缀碰撞。
    """
    try:
        inner = str(target.resolve()).casefold().rstrip("\\/")
        outer = str(root.resolve()).casefold().rstrip("\\/")
        return inner == outer or inner.startswith(outer + os.sep)
    except (ValueError, OSError):
        return False


# --------------------------------------------------------------------------- #
# 输出
# --------------------------------------------------------------------------- #


def truncate_middle(text: str, max_chars: int) -> str:
    """超长文本保留头尾各一半，中间用「省略 N 字符」提示替代。

    为什么不直接 ``text[:max_chars]``：命令/代码执行的报错通常在**尾部**
    （traceback 最后一行），只留头部会把最有用的部分切掉。
    """
    if not text:
        return text
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    head_len = max_chars // 2
    tail_len = max_chars - head_len
    omitted = len(text) - head_len - tail_len
    return (
        text[:head_len]
        + f"\n…（输出过长，中间省略 {omitted} 字符）…\n"
        + text[-tail_len:]
    )
