# -*- coding: utf-8 -*-
"""功能插件：桌面感知（desktop awareness）。

声明一块界面能力：
- ``desktop_awareness``：桌面/前台应用感知（是否开启由 ``config.desktop_awareness``
  决定，本插件只负责界面入口）。

默认启用（``enabled_by_default``）：能力**默认不真正生效**（配置项默认关），
插件启用只是让设置页能看到开关；真正的探测仍走既有 desktop 模块。

文件名保留 ``desktop_sensory_voice``：插件名是持久化状态（``data/plugins.json``）
与能力面的对外标识，改名会让老用户的启用记录失配、桌面感知测试误伤。
"""
from __future__ import annotations

from backend.core.config import config

PLUGIN_META = {
    "name": "桌面感知",
    "version": "1.1.0",
    "description": "桌面感知的界面入口（可选能力面）",
    "author": "tuzhan",
    # 仅作管理面板展示：出厂启用状态的唯一权威是 loader.DEFAULT_DISABLED_PLUGINS。
    "enabled_by_default": True,
    "ui_capabilities": [
        "desktop_sensory_voice",
        "desktop_awareness",
    ],
}

#: 本插件点亮的界面能力（与 PLUGIN_META 同源）。
UI_CAPABILITIES: tuple[str, ...] = tuple(PLUGIN_META["ui_capabilities"])


def status() -> dict:
    """插件状态快照 + 配置开关的当前值（只读配置，不探测服务、不出网）。"""
    return {
        "ok": True,
        "plugin": "desktop_sensory_voice",
        "display_name": PLUGIN_META["name"],
        "version": PLUGIN_META["version"],
        "ui_capabilities": list(UI_CAPABILITIES),
        # 能力入口打开 ≠ 实际上线：这一项才是真正生效的开关。
        "desktop_awareness_enabled": bool(getattr(config, "desktop_awareness", False)),
    }


def register(ctx) -> None:
    """登记能力面：一条只读状态路由。"""

    def _status(_request=None):
        return status()

    ctx.route("GET", "/status", _status)
