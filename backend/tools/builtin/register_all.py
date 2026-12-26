# -*- coding: utf-8 -*-
"""注册内置工具（v2：仅记忆系统）。

其余工具已全部插件化（plugins/，由插件系统加载管理），两个目录包 + 四个单文件：
- ``plugins/workspace/``（目录包）：read_file / write_file / edit / list_dir /
  glob / grep / run（shell 与 python 双模式合一的统一执行入口）；
- ``plugins/todo/``（目录包）：todo_write / todo_read；
- ``plugins/web_search/``（目录包）：web_search / web_fetch；
- 单文件：subagent / skill / system。
人格、记忆、好感度三大核心保留内置（用户要求）。
"""
from __future__ import annotations

from . import memory


def register_all() -> None:
    memory.register()
