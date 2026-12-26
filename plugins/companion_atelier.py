# -*- coding: utf-8 -*-
"""功能插件：陪伴工坊（共创 / 共列 / 观察 / 阅读地图）。

这一层是**界面能力声明**而不是新业务：共创（colists）、共读/写作、观察记录、
阅读地图这些玩法的后端实现各自在既有 core/api 模块里，插件负责回答一个问题：
「这个发行版要不要在界面上露出这批入口」。

所以本文件只做两件事：
1. ``PLUGIN_META["ui_capabilities"]`` 声明点亮的界面能力（``/api/meta`` 透给前端）；
2. ``register(ctx)`` 注册一个只读 ``GET /plugins/companion_atelier/status``，
   让「插件到底活着没有、声明了哪些能力」能被直接探到，不必去猜。

默认启用（``enabled_by_default``）：这是陪伴产品的核心体验面，出厂就该有。
"""
from __future__ import annotations

PLUGIN_META = {
    "name": "陪伴工坊",
    "version": "1.0.0",
    "description": "共创 / 共列清单 / 观察记录 / 阅读地图的界面入口（可选能力面）",
    "author": "tuzhan",
    # 仅作管理面板展示：出厂启用状态的唯一权威是 loader.DEFAULT_DISABLED_PLUGINS。
    "enabled_by_default": True,
    "ui_capabilities": [
        "companion_atelier",
        "cowriting",
        "colists",
        "observations",
        "reading_map",
    ],
}

#: 本插件点亮的界面能力（与 PLUGIN_META 同源，避免两处各写一份口径）。
UI_CAPABILITIES: tuple[str, ...] = tuple(PLUGIN_META["ui_capabilities"])


def status() -> dict:
    """插件状态快照（不碰数据库、不出网，纯静态信息）。"""
    return {
        "ok": True,
        "plugin": "companion_atelier",
        "display_name": PLUGIN_META["name"],
        "version": PLUGIN_META["version"],
        "ui_capabilities": list(UI_CAPABILITIES),
    }


def register(ctx) -> None:
    """登记能力面：一条只读状态路由（前端/运维用来确认插件已生效）。"""

    def _status(_request=None):
        return status()

    ctx.route("GET", "/status", _status)
