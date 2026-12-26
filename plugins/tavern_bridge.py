# -*- coding: utf-8 -*-
"""功能插件：酒馆桥（外部会话接入）。

**默认禁用**（``enabled_by_default: False``，同时在 loader.DEFAULT_DISABLED_PLUGINS
里）：开启意味着把外部酒馆（SillyTavern 等）的会话流接进本地关系数据，涉及用户自己
的地址与凭据，出厂不该替用户打开。

插件本体只声明界面能力 + 一个只读状态路由；真正的接桥通道仍由既有
``backend/core/tavern.py`` / ``backend/api/tavern.py`` 提供，本插件不复制一份实现。
"""
from __future__ import annotations

PLUGIN_META = {
    "name": "酒馆桥",
    "version": "1.0.0",
    "description": "外部酒馆会话桥接的界面入口（默认禁用；需用户自备地址与凭据）",
    "author": "tuzhan",
    # 仅作管理面板展示：出厂启用状态的唯一权威是 loader.DEFAULT_DISABLED_PLUGINS。
    "enabled_by_default": False,
    "ui_capabilities": [
        "tavern_bridge",
        "tavern",
    ],
}

#: 本插件点亮的界面能力（与 PLUGIN_META 同源）。
UI_CAPABILITIES: tuple[str, ...] = tuple(PLUGIN_META["ui_capabilities"])


def status() -> dict:
    """插件状态快照 + 接桥前置条件提示（不探测网络，探测由 tavern API 负责）。"""
    return {
        "ok": True,
        "plugin": "tavern_bridge",
        "display_name": PLUGIN_META["name"],
        "version": PLUGIN_META["version"],
        "ui_capabilities": list(UI_CAPABILITIES),
        # 启用本插件只代表「界面入口打开」，不代表外部酒馆已连上。
        "requires": "外部酒馆地址与凭据（在酒馆设置页配置）",
    }


def register(ctx) -> None:
    """登记能力面：一条只读状态路由。"""

    def _status(_request=None):
        return status()

    ctx.route("GET", "/status", _status)
