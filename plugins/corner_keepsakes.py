# -*- coding: utf-8 -*-
"""功能插件：角落收藏（产物 / 未来信箱 / 关系快照）。

与陪伴工坊同构：这是**界面能力声明**，把「她的产物柜」「写给未来的信」
「关系快照回看」这三块入口做成可选能力面——不开启时前端不显示，后端接口
本身仍然在（关了不会 404，只是不再露出来）。

默认启用（``enabled_by_default``）：属于陪伴体验的长期留存面，出厂就该有。
"""
from __future__ import annotations

PLUGIN_META = {
    "name": "角落收藏",
    "version": "1.0.0",
    "description": "产物收藏 / 未来信箱 / 关系快照回看的界面入口（可选能力面）",
    "author": "tuzhan",
    # 仅作管理面板展示：出厂启用状态的唯一权威是 loader.DEFAULT_DISABLED_PLUGINS。
    "enabled_by_default": True,
    "ui_capabilities": [
        "corner_keepsakes",
        "artifacts",
        "future_letters",
        "relationship_snapshots",
    ],
}

#: 本插件点亮的界面能力（与 PLUGIN_META 同源）。
UI_CAPABILITIES: tuple[str, ...] = tuple(PLUGIN_META["ui_capabilities"])


def status() -> dict:
    """插件状态快照（纯静态信息，不查库不出网）。"""
    return {
        "ok": True,
        "plugin": "corner_keepsakes",
        "display_name": PLUGIN_META["name"],
        "version": PLUGIN_META["version"],
        "ui_capabilities": list(UI_CAPABILITIES),
    }


def register(ctx) -> None:
    """登记能力面：一条只读状态路由。"""

    def _status(_request=None):
        return status()

    ctx.route("GET", "/status", _status)
