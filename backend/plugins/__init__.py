# -*- coding: utf-8 -*-
"""插件系统包（v3：能力面 = 工具 + 定时任务 + 钩子 + 路由 + 事件 + 私有存储）。"""
from .loader import (
    DEFAULT_DISABLED_PLUGINS,
    PLUGINS_DIR,
    enable_plugin,
    has_capability,
    is_plugin_enabled,
    load_all_plugins,
    load_plugin,
    plugin_states,
    set_disabled,
    start_watch,
    ui_capabilities,
    unload_plugin,
    watch_plugins,
)

__all__ = ["DEFAULT_DISABLED_PLUGINS", "PLUGINS_DIR", "enable_plugin", "load_all_plugins",
           "load_plugin", "unload_plugin", "watch_plugins", "start_watch",
           "plugin_states", "set_disabled",
           # Phase 1 Slice 1.4：界面能力面查询
           "ui_capabilities", "has_capability", "is_plugin_enabled"]
