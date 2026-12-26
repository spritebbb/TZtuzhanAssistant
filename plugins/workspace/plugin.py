# -*- coding: utf-8 -*-
"""目录插件包：工作区工程与执行（``plugins/workspace/``）。

包结构
------
- ``manifest.json``：对外声明（名称/版本/**config_schema**），管理面板据此渲染表单；
- ``_common.py``：公共安全底座（路径解析、白名单、目录归属、截断、配置读取）；
- ``_files.py``：6 个工程文件工具；
- ``_exec.py``：统一的 ``run``（shell / python 双模式）；
- ``plugin.py``：本文件——只做「注入 ctx + 注册工具」，不含业务实现。

为什么收成一个包
----------------
原来 ``file_ops`` / ``file_edit`` / ``file_search`` / ``code_exec`` 是四个单文件
插件，各自复制了一份 ``_WORK_DIR`` + ``_resolve_path`` + 输出截断，安全口径改
一次要改四遍；``run_command`` 与 ``run_python`` 也只有「怎么起子进程」不同，
其余闸门逐字相同。收编之后安全逻辑只有一份，配置面也只有一个面板。

re-export 的用途：集成测试与内嵌脚本直接 ``import plugin_workspace`` 后取函数，
不必再摸私有模块名（历史上测试是 ``_file_ops._write_file`` 这种脆引用）。
"""
from __future__ import annotations

from backend.tools.base import ToolRegistry

from . import _common
from ._exec import run
from ._files import edit, glob, grep, list_dir, read_file, write_file

__all__ = [
    "register",
    "read_file", "write_file", "edit", "list_dir", "glob", "grep", "run",
]

_OWNER = "workspace"


def register(ctx=None) -> None:
    """注册工作区插件的 7 个工具（``owner="workspace"``）。"""
    # 配置闸门用：ctx 为 None 时 _common 退回 manifest 默认值（脚本/单测可直调）
    _common.set_ctx(ctx)

    ToolRegistry.register_func(
        name="read_file",
        description=(
            "读取文本文件（UTF-8）。不传行号=读全文（按 max_read_chars 截断）；"
            "传 start_line / end_line（1 起、闭区间）=按行分页并带行号输出"
        ),
        func=read_file,
        owner=_OWNER,
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径（相对工作目录或绝对路径）"},
                "start_line": {"type": "integer",
                               "description": "起始行号（1 起，含；留空或 0 表示不启用分页）"},
                "end_line": {"type": "integer",
                             "description": "结束行号（1 起，含；留空或 0 表示到文件末尾）"},
            },
            "required": ["path"],
        },
        category="read",
        needs_confirm=False,
    )

    ToolRegistry.register_func(
        name="write_file",
        description="写入文本文件（UTF-8，自动创建父目录）",
        func=write_file,
        owner=_OWNER,
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "content": {"type": "string", "description": "文件内容"},
            },
            "required": ["path", "content"],
        },
        category="write",
        needs_confirm=True,
    )

    ToolRegistry.register_func(
        name="edit",
        description=(
            "编辑文本文件：把 old_string 精确替换成 new_string。"
            "old_string 必须唯一命中（除非 replace_all=true），否则报错避免改错位置"
        ),
        func=edit,
        owner=_OWNER,
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径（相对工作目录或绝对路径）"},
                "old_string": {"type": "string", "description": "待替换的精确字符串"},
                "new_string": {"type": "string", "description": "替换后的新字符串（空串=删除）"},
                "replace_all": {"type": "boolean",
                                "description": "是否替换所有匹配（默认 false，仅替换唯一匹配）"},
            },
            "required": ["path", "old_string", "new_string"],
        },
        category="write",
        needs_confirm=True,
    )

    ToolRegistry.register_func(
        name="list_dir",
        description="列出目录内容（目录名带 / 后缀；留空=当前工作目录）",
        func=list_dir,
        owner=_OWNER,
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目录路径（留空则当前工作目录）"},
                "max_entries": {"type": "integer",
                                "description": "最多返回多少项（默认 200，超出会给出截断说明）"},
            },
        },
        category="read",
        needs_confirm=False,
    )

    ToolRegistry.register_func(
        name="glob",
        description="按 glob 模式搜索文件名（如 *.py、src/**/*.ts），返回相对路径列表",
        func=glob,
        owner=_OWNER,
        input_schema={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "glob 模式，如 *.py"},
                "path": {"type": "string", "description": "搜索根目录（相对工作目录，留空为工作目录）"},
            },
            "required": ["pattern"],
        },
        category="read",
        needs_confirm=False,
    )

    ToolRegistry.register_func(
        name="grep",
        description=(
            "在文件内容中检索正则表达式，返回 文件:行号:匹配行"
            "（默认跳过 .git / node_modules 等目录）"
        ),
        func=grep,
        owner=_OWNER,
        input_schema={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "正则表达式"},
                "path": {"type": "string", "description": "检索目录（相对工作目录，留空为工作目录）"},
                "include": {"type": "string", "description": "可选：文件名过滤正则，如 .*\\.py$"},
            },
            "required": ["pattern"],
        },
        category="read",
        needs_confirm=False,
    )

    ToolRegistry.register_func(
        name="run",
        description=(
            "执行系统命令或 Python 代码（高危，需用户逐次确认）。"
            "mode=shell 跑命令（走危险命令黑名单与工作目录白名单）；"
            "mode=python 跑代码（在本机以当前用户权限运行，等同本机权限，"
            "非隔离沙箱，仅有限危险模块/反射拦截）。"
            "mode 可省略：只给 code 时按 python，否则按 shell"
        ),
        func=run,
        owner=_OWNER,
        input_schema={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["shell", "python"],
                         "description": "执行模式：shell（默认）/ python"},
                "command": {"type": "string", "description": "shell 模式的命令（如 dir /w）"},
                "code": {"type": "string", "description": "python 模式的代码"},
                "cwd": {"type": "string",
                        "description": "工作目录（可选，必须在允许目录内）"},
                "timeout": {"type": "integer",
                            "description": "本次超时秒数（0=用插件配置的默认上限）"},
            },
        },
        category="run",
        danger_level="high",
        needs_confirm=True,
    )
