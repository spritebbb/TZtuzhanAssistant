# -*- coding: utf-8 -*-
"""目录插件包：桌面感知（``plugins/desktop_awareness/``）。

声明一块界面能力：

- ``desktop_awareness``：桌面/前台应用感知（是否开启由 ``config.desktop_awareness``
  决定，本插件只负责界面入口）；
- ``desktop_sensory_voice``：**废弃兼容别名**。旧版插件就叫这个名字（插件名是
  持久化状态 ``plugins.json`` 与能力面的对外标识），直接改名会让老用户的启用记录
  失配、前端的 ``has_capability("desktop_sensory_voice")`` 判断失效。因此本插件
  同时点亮两个 id：新代码用 ``desktop_awareness``，旧引用继续命中。
  老名字在状态文件里的映射由 ``backend/plugins/loader.py`` 的
  ``_RENAMED_PLUGINS`` 负责（读时改名，不回写文件）。

默认启用（manifest 的 ``enabled_by_default``）：能力**默认不真正生效**（配置项
默认关），插件启用只是让设置页能看到开关；真正的探测仍走既有 desktop 模块。

manifest 的 ``config_schema`` 刻意为空：这块能力面的开关权威是全局
``config.desktop_awareness``（环境变量 ``DESKTOP_AWARENESS``，隐私默认关），
不在插件配置里复制一份——两份开关会立刻打架（"插件里开了、全局关"时到底听谁）。
"""
from __future__ import annotations

from backend.core.config import config

#: 插件名（= 目录名，也是 ``/plugins/<name>/status`` 的前缀）。
_PLUGIN_NAME = "desktop_awareness"

#: 面板展示用的元信息（与 manifest.json 同源；manifest 是权威声明，这里供
#: 本模块的 status() 在不依赖 loader 的情况下自述）。
_DISPLAY_NAME = "桌面感知"
_VERSION = "2.0.0"

#: 本插件点亮的界面能力（与 manifest.json 的 ``ui_capabilities`` 同源）。
UI_CAPABILITIES: tuple[str, ...] = (
    "desktop_awareness",
    "desktop_sensory_voice",  # 废弃兼容别名，勿删
)


def status() -> dict:
    """插件状态快照 + 配置开关的当前值（只读配置，不探测服务、不出网）。"""
    return {
        "plugin": _PLUGIN_NAME,
        "display_name": _DISPLAY_NAME,
        "version": _VERSION,
        "ui_capabilities": list(UI_CAPABILITIES),
        # 能力入口打开 ≠ 实际上线：这一项才是真正生效的开关。
        "desktop_awareness_enabled": bool(getattr(config, "desktop_awareness", False)),
    }


def register(ctx) -> None:
    """登记能力面：一条只读状态路由。"""

    def _status(_request=None):
        return status()

    ctx.route("GET", "/status", _status)
