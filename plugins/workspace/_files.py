# -*- coding: utf-8 -*-
"""工作区插件的工程文件工具（``plugins/workspace/_files.py``）。

六个工具：``read_file`` / ``write_file`` / ``edit`` / ``list_dir`` / ``glob`` /
``grep``。收编了原 ``plugins/file_ops.py``、``plugins/file_edit.py``、
``plugins/file_search.py`` 的全部能力，安全口径统一走 ``_common``：

- 路径一律过 ``_common.resolve_path``（``~`` 展开 + 相对 ``work_dir()`` + 白名单）；
- 递归扫描一律用 ``_common.check_within`` 复检（防符号链接把结果带到根外）；
- 阻塞 IO（读盘/遍历目录/正则扫描）全部丢 ``asyncio.to_thread``，不阻塞事件循环。
"""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

from backend.tools.base import tool_failure

from . import _common

#: 正则长度上限：阻断灾难性回溯（ReDoS）。超长 pattern 几乎必是误传或恶意构造，
#: 直接拒绝而非编译扫描。
_MAX_PATTERN_LEN = 256
#: 单行扫描最大长度：超长单行（压缩成一行的 js/css、日志）跳过，避免回溯放大。
_MAX_LINE_LEN = 4096

#: grep 默认跳过的目录（隐藏目录 + 常见产物/依赖目录）。
_SKIP_DIRS = frozenset({
    ".git", ".venv", "node_modules", "dist", "dist-electron",
    "release", "__pycache__", ".npm-cache", ".tmp", "data",
})

#: ``read_file`` 单行展示的最大字符数（分页模式）。超长行会让「带行号输出」
#: 变成一整屏垃圾，截断并标注原始长度。
_LINE_DISPLAY_MAX = 2000


# --------------------------------------------------------------------------- #
# read_file：全文 / 行号分页
# --------------------------------------------------------------------------- #


def _read_file_sync(path: str, start_line: int, end_line: int) -> str:
    target, err = _common.resolve_path(path)
    if target is None:
        return tool_failure(err)
    try:
        if not target.exists():
            return tool_failure(f"（文件不存在: {path}）")
        if target.is_dir():
            return tool_failure(f"（{path} 是目录，非文件）")
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # 明确告知「这份文件按文本读不了」，不再提示调用不存在的能力
        # （旧实现让模型去调 read_file_binary，而那个工具根本没注册）。
        return tool_failure(f"（{path} 是二进制或非 UTF-8 文件，无法按文本读取）")
    except PermissionError:
        return tool_failure("（无权限读取）")
    except Exception as e:  # noqa: BLE001 —— 读盘异常统一转成可读失败
        return tool_failure(f"（读取失败：{e}）")

    if start_line > 0 or end_line > 0:
        lines = content.splitlines()
        total = len(lines)
        if total == 0:
            return tool_failure(f"（{path} 是空文件，没有可展示的行）")
        begin = max(1, int(start_line) or 1)
        finish = int(end_line) or total
        finish = min(finish, total)
        if begin > total:
            return tool_failure(f"（起始行 {begin} 超出文件总行数 {total}）")
        if finish < begin:
            return tool_failure(f"（结束行 {finish} 小于起始行 {begin}）")
        shown: list[str] = []
        for number in range(begin, finish + 1):
            line = lines[number - 1]
            if len(line) > _LINE_DISPLAY_MAX:
                line = line[:_LINE_DISPLAY_MAX] + f"…（本行共 {len(line)} 字符）"
            shown.append(f"{number}\t{line}")
        return "\n".join(shown) + f"\n（第 {begin}-{finish} 行，共 {total} 行）"

    max_chars = _common.config_int("max_read_chars")
    if len(content) > max_chars:
        content = _common.truncate_middle(content, max_chars)
    return content if content else "（空文件）"


async def read_file(path: str = "", start_line: int = 0, end_line: int = 0) -> str:
    """读取文本文件：不传行号=全文（按 ``max_read_chars`` 截断），传了=行号分页。"""
    if not path:
        return tool_failure("（缺少文件路径）")
    return await asyncio.to_thread(_read_file_sync, path, int(start_line or 0), int(end_line or 0))


# --------------------------------------------------------------------------- #
# write_file / edit
# --------------------------------------------------------------------------- #


def _write_file_sync(path: str, content: str) -> str:
    target, err = _common.resolve_path(path)
    if target is None:
        return tool_failure(err)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content or "", encoding="utf-8")
    except PermissionError:
        return tool_failure("（无权限写入）")
    except Exception as e:  # noqa: BLE001
        return tool_failure(f"（写入失败：{e}）")
    return f"（已写入 {len(content or '')} 字符到 {path}）"


async def write_file(path: str = "", content: str = "") -> str:
    """写入文本文件（UTF-8，自动创建父目录）。"""
    if not path:
        return tool_failure("（缺少文件路径）")
    return await asyncio.to_thread(_write_file_sync, path, content)


def _edit_sync(path: str, old_string: str, new_string: str, replace_all: bool) -> str:
    target, err = _common.resolve_path(path)
    if target is None:
        return tool_failure(err)
    try:
        if not target.exists():
            return tool_failure(f"（文件不存在: {path}）")
        if target.is_dir():
            return tool_failure(f"（{path} 是目录，非文件）")
        content = target.read_text(encoding="utf-8")
    except PermissionError:
        return tool_failure("（无权限读取）")
    except Exception as e:  # noqa: BLE001
        return tool_failure(f"（读取失败：{e}）")

    if replace_all:
        if old_string not in content:
            return tool_failure(f"（未找到匹配: {old_string[:50]}）")
        count = content.count(old_string)
        new_content = content.replace(old_string, new_string)
        message = f"（已删除 {count} 处匹配）" if not new_string else f"（已替换 {count} 处匹配）"
    else:
        index = content.find(old_string)
        if index == -1:
            return tool_failure(f"（未找到匹配: {old_string[:50]}）")
        count = content.count(old_string)
        if count > 1:
            # 歧义必须报错，不能让模型「猜一个位置」改错文件
            return tool_failure(f"（匹配出现 {count} 次，请加 replace_all=true 避免歧义）")
        new_content = content[:index] + (new_string or "") + content[index + len(old_string):]
        message = "（已替换 1 处）"

    try:
        target.write_text(new_content, encoding="utf-8")
    except PermissionError:
        return tool_failure("（无权限写入）")
    except Exception as e:  # noqa: BLE001
        return tool_failure(f"（写入失败：{e}）")
    return message


async def edit(path: str = "", old_string: str = "", new_string: str = "",
               replace_all: bool = False) -> str:
    """精确替换文件内容：``old_string`` 必须唯一命中（或显式 ``replace_all``）。"""
    if not path or not old_string:
        return tool_failure("（缺少文件路径或待替换内容）")
    return await asyncio.to_thread(_edit_sync, path, old_string, new_string, bool(replace_all))


# --------------------------------------------------------------------------- #
# list_dir
# --------------------------------------------------------------------------- #


def _list_dir_sync(path: str, max_entries: int) -> str:
    target, err = _common.resolve_path(path, allow_empty_cwd=True)
    if target is None:
        return tool_failure(err)
    try:
        if not target.exists():
            return tool_failure(f"（目录不存在: {path or '.'}）")
        if not target.is_dir():
            return tool_failure(f"（{path} 不是目录）")
        entries = sorted(target.iterdir())
    except PermissionError:
        return tool_failure("（无权限访问）")
    except Exception as e:  # noqa: BLE001
        return tool_failure(f"（列出目录失败：{e}）")
    if not entries:
        return "（空目录）"
    limit = max(1, int(max_entries or 200))
    shown = entries[:limit]
    items = [f"{entry.name}/" if entry.is_dir() else entry.name for entry in shown]
    body = "\n".join(items)
    if len(entries) > limit:
        body += f"\n…（共 {len(entries)} 项，已显示前 {limit} 项；可传 max_entries 查看更多）"
    return body


async def list_dir(path: str = "", max_entries: int = 200) -> str:
    """列出目录内容（目录名带 ``/`` 后缀；留空 = 当前工作目录）。"""
    return await asyncio.to_thread(_list_dir_sync, path, int(max_entries or 200))


# --------------------------------------------------------------------------- #
# glob / grep
# --------------------------------------------------------------------------- #


def _resolve_root(path: str, what: str) -> tuple[Path | None, str]:
    """解析搜索根目录：留空=工作目录；不存在/不是目录一律给可读失败。"""
    root, err = _common.resolve_path(path, allow_empty_cwd=True)
    if root is None:
        return None, err.replace("路径不允许", f"路径不允许（{what}）")
    if not root.exists():
        return None, f"（目录不存在: {path or '.'}）"
    if not root.is_dir():
        return None, f"（{path} 不是目录）"
    return root, ""


def _glob_sync(pattern: str, path: str) -> str:
    if not pattern:
        return tool_failure("（缺少 glob 模式，例如 *.py 或 src/**/*.ts）")
    if Path(pattern).is_absolute():
        return tool_failure("（glob 模式不能是绝对路径，请用 path 指定根目录）")
    root, err = _resolve_root(path, "搜索根目录")
    if root is None:
        return tool_failure(err)
    try:
        matches = [item for item in root.glob(pattern) if item.is_file()]
    except (ValueError, OSError) as e:
        return tool_failure(f"（搜索失败：{e}）")
    # 符号链接可能把结果带到根外，逐个复检而非信任 glob 的输出
    relative = sorted(
        str(item.relative_to(root)) for item in matches if _common.check_within(root, item)
    )
    if not relative:
        return f"（无匹配: {pattern}）"
    limit = _common.config_int("max_search_results")
    body = "\n".join(relative[:limit])
    if len(relative) > limit:
        body += f"\n…（共 {len(relative)} 个，已显示前 {limit} 个）"
    return body


def _compile_guard(pattern: str, what: str = "模式") -> re.Pattern:
    """编译正则并做 ReDoS 防护：长度上限 + 编译异常转可读错误。"""
    if not pattern:
        raise ValueError(f"（缺少{what}）")
    if len(pattern) > _MAX_PATTERN_LEN:
        raise ValueError(f"（{what}过长（>{_MAX_PATTERN_LEN} 字符），已拒绝）")
    return re.compile(pattern)


def _grep_sync(pattern: str, path: str, include: str) -> str:
    if not pattern:
        return tool_failure("（缺少检索模式）")
    root, err = _resolve_root(path, "检索根目录")
    if root is None:
        return tool_failure(err)
    limit = _common.config_int("max_search_results")
    try:
        rx = _compile_guard(pattern)
        include_rx = _compile_guard(include, "文件名过滤") if include else None
        results: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for filename in filenames:
                if include_rx is not None and not include_rx.search(filename):
                    continue
                file_path = Path(dirpath) / filename
                if not _common.check_within(root, file_path):
                    continue
                try:
                    with open(file_path, "r", encoding="utf-8", errors="replace") as handle:
                        for lineno, line in enumerate(handle, 1):
                            stripped = line.rstrip("\n")
                            # 超长单行跳过：单行内灾难性回溯会被放大成秒级卡死
                            if len(stripped) > _MAX_LINE_LEN:
                                continue
                            if rx.search(stripped):
                                rel = str(file_path.relative_to(root))
                                results.append(f"{rel}:{lineno}:{stripped[:200]}")
                                if len(results) >= limit:
                                    break
                except (OSError, PermissionError):
                    continue
                if len(results) >= limit:
                    break
            if len(results) >= limit:
                break
    except ValueError as e:
        return tool_failure(str(e))
    except re.error as e:
        return tool_failure(f"（正则非法：{e}）")
    except Exception as e:  # noqa: BLE001
        return tool_failure(f"（检索失败：{e}）")

    if not results:
        return f"（无匹配: {pattern}）"
    body = "\n".join(results)
    return body if len(results) < limit else body + f"\n…（已达上限 {limit} 条，可缩小检索范围）"


async def glob(pattern: str = "", path: str = "") -> str:
    """按 glob 模式搜索文件名（默认在项目根内递归搜索）。"""
    return await asyncio.to_thread(_glob_sync, pattern, path)


async def grep(pattern: str = "", path: str = "", include: str = "") -> str:
    """在文件内容中检索正则，返回 ``文件:行号:匹配行``（跳过 .git/node_modules 等）。"""
    return await asyncio.to_thread(_grep_sync, pattern, path, include)
