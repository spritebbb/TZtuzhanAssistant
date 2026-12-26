# -*- coding: utf-8 -*-
"""功能插件：世界资讯（每日事件感摘要 + 兴趣源抓取）。

Phase 1 Slice 1.4 之前，这两个常驻循环硬编码在 ``backend/app.py`` 的 ``_startup()``
里：进程一启动就每小时跑一遍，跟用户要不要外部资讯无关。现在生命周期归本插件：

- 插件**默认禁用**（``loader.DEFAULT_DISABLED_PLUGINS`` 含 ``world_feeds``）：
  要不要把外部内容接进陪伴体验是用户的选择，不该是出厂默认；
- 启用后 ``register(ctx)`` 用 ``ctx.schedule(3600, ...)`` 注册两个每小时 tick，
  禁用/重载时由 ``cleanup_plugin`` 自动取消——不再是一段没人回收的启动协程；
- 首轮 tick 在加载后立即补跑一次（``initial_delay=0``），与原 ``news_loop`` /
  ``feed_loop`` 的「启动即补一次」对齐，否则开机后要等一小时才有当日摘要。

运行环境差异的处理：**没有事件循环**时（同步脚本、pytest 里直接 ``load_plugin``）
只跳过定时任务注册并记一条 info，不抛错——插件加载不该因为加载上下文不同而失败。

外部内容纪律（沿用原模块约定）：全程 fail-soft，抓取/压缩失败只记日志，绝不影响
主流程；摘要落在 kv（``greeting:news:{day}``），素材进 interest_feeds 两张表。
"""
from __future__ import annotations

import asyncio

from backend.core.log import logger

PLUGIN_META = {
    "name": "世界资讯",
    "version": "1.0.0",
    "description": "每日外部世界摘要 + 兴趣源抓取的界面入口（默认禁用；每小时补一次）",
    "author": "tuzhan",
    # 仅作管理面板展示：出厂启用状态的唯一权威是 loader.DEFAULT_DISABLED_PLUGINS。
    "enabled_by_default": False,
    "ui_capabilities": [
        "world_feeds",
        "news_digest",
        "interest_feeds",
    ],
}

#: 本插件点亮的界面能力（与 PLUGIN_META 同源）。
UI_CAPABILITIES: tuple[str, ...] = tuple(PLUGIN_META["ui_capabilities"])

#: 两个 tick 的周期（秒）。与原 news_loop / feed_loop 的 3600s 保持一致。
NEWS_INTERVAL_SEC = 3600
FEED_INTERVAL_SEC = 3600


# ---- 探测与 tick 实现 ----

def loop_running() -> bool:
    """当前线程是否有运行中的事件循环（``ctx.schedule`` 的硬前置条件）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


async def _current_user_id() -> str:
    """当前激活人格的 user id；用户还没建档时返回空串（tick 直接空转）。"""
    from backend.core.persona_profiles import active_user_id
    from backend.core.userdb import db

    uid = active_user_id()
    if not uid or not db.get_user(uid):
        return ""
    return uid


async def news_tick() -> bool:
    """跑一轮事件感补算：为当前用户补当日外部世界摘要（幂等）。返回是否真跑了。"""
    from datetime import datetime

    from backend.core.news_digest import ensure_daily_news

    uid = await _current_user_id()
    if not uid:
        return False
    await ensure_daily_news(uid, datetime.now().date().isoformat())
    return True


async def interest_tick() -> int:
    """跑一轮兴趣源拉取：只拉到期源（无源零动作）。返回新增素材条数。"""
    from backend.core.interest_feed import pull_due_feeds

    uid = await _current_user_id()
    if not uid:
        return 0
    return await pull_due_feeds(uid)


def status() -> dict:
    """插件状态快照（纯静态信息，不触发抓取）。"""
    return {
        "ok": True,
        "plugin": "world_feeds",
        "display_name": PLUGIN_META["name"],
        "version": PLUGIN_META["version"],
        "ui_capabilities": list(UI_CAPABILITIES),
        "news_interval_sec": NEWS_INTERVAL_SEC,
        "feed_interval_sec": FEED_INTERVAL_SEC,
        "loop_running": loop_running(),
    }


# ---- 插件入口 ----

def register(ctx) -> None:
    """登记能力面：状态路由 + 手动补跑路由 + 两个每小时定时任务（有事件循环时）。"""

    def _status(_request=None):
        return status()

    async def _tick_now(_request=None):
        """手动补跑一次（会真实抓取/可能触发压缩模型调用，按需用）。"""
        news = await news_tick()
        items = await interest_tick()
        return {"ok": True, "news_generated": news, "feed_items": items}

    ctx.route("GET", "/status", _status)
    ctx.route("POST", "/tick", _tick_now)

    if not loop_running():
        # 同步上下文加载（脚本 / 单测）：定时任务无处安放，明确跳过而不是抛错。
        logger.info("[世界资讯] 无运行中的事件循环：跳过定时任务注册（能力已登记）")
        return

    ctx.schedule(NEWS_INTERVAL_SEC, news_tick, name="world-feeds-news", initial_delay=0)
    ctx.schedule(FEED_INTERVAL_SEC, interest_tick, name="world-feeds-interest", initial_delay=0)
