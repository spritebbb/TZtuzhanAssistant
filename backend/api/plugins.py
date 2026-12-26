# -*- coding: utf-8 -*-
"""插件管理 API：列表 / 启用 / 禁用 / 重载 + 插件 HTTP 路由网关。

网关：/plugins/{plugin}/{path} → 按 (插件, METHOD, path) 分发到插件注册的 handler，
插件热装卸后立即生效，无需重启。
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..core.log import logger
from ..plugins import loader
from ..plugins.context import (
    dispatch_route,
    get_plugin_config_values,
    validate_and_update_plugin_config,
)
from ._schemas import (
    PluginConfigResponse,
    PluginConfigUpdate,
    PluginDetailResponse,
    PluginListResponse,
    PluginSourceResponse,
)

router = APIRouter(prefix="/api", tags=["plugins"])

# 插件路由网关（根级路径，不走 /api 前缀）
gateway = APIRouter(tags=["plugins"])


@router.get("/plugins", response_model=PluginListResponse)
async def api_plugins_list():
    """插件列表：元信息 + 状态 + 注册的能力 + 错误信息。

    Phase 1 Slice 1.4：额外给两处 ``ui_capabilities``——每个插件自己的声明
    （``plugins[].ui_capabilities``，禁用/未加载时为空数组）和当前真正点亮的
    汇总清单（顶层 ``ui_capabilities``，只统计已加载且未禁用的插件）。
    前端一次请求就能决定界面露哪些入口，不必自己拼。
    """
    return {
        "ok": True,
        "plugins": list(loader.plugin_states().values()),
        "ui_capabilities": loader.ui_capabilities(),
    }


@router.post("/plugins/{name}/enable", response_model=PluginDetailResponse)
async def api_plugin_enable(name: str):
    """启用插件：先加载，成功后再清除禁用标记（失败保持禁用，避免半注册状态残留）。

    Phase 0 Slice 0.3 起 system 插件出厂默认禁用，启用逻辑收口到
    ``loader.enable_plugin``（清标记 → 加载 → 失败回滚），与测试/启动脚本共用
    同一条路径，避免这里和 loader 各写一份顺序不同的实现。
    """
    if not loader.plugin_name_ok(name):
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    if loader.resolve_plugin_source(name) is None:
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    # 注：load_plugin 不挪线程池——插件顶层代码会用 ctx.schedule 注册定时
    # 任务，其要求在事件循环所在线程执行（工作线程无 running loop 会直接
    # RuntimeError）。插件加载是低频管理操作，exec 的阻塞时长可接受。
    ok = loader.enable_plugin(name)
    st = loader.plugin_states().get(name, {})
    if not ok:
        return JSONResponse({
            "ok": False,
            "error": st.get("error") or "加载失败",
            "plugin": st,
        }, status_code=500)
    return {"ok": True, "plugin": st}


@router.post("/plugins/{name}/disable", response_model=PluginDetailResponse)
async def api_plugin_disable(name: str):
    """禁用插件：卸载并持久化禁用状态（重启后仍禁用）。"""
    if not loader.plugin_name_ok(name):
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    if not loader.set_disabled(name, True):
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    return {"ok": True, "plugin": loader.plugin_states().get(name, {})}


@router.post("/plugins/{name}/reload", response_model=PluginDetailResponse)
async def api_plugin_reload(name: str):
    """手动重载插件（禁用状态下返回 400）。

    统一走 ``loader.resolve_plugin_source``：单文件插件与目录级插件包在这条路径
    上是同一件事，不必各写一份 `<name>.py` 的拼路径逻辑。
    """
    if not loader.plugin_name_ok(name):
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    source = loader.resolve_plugin_source(name)
    if source is None:
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    if name in loader.plugin_states() and loader.plugin_states()[name].get("disabled"):
        return JSONResponse({"ok": False, "error": "插件已禁用，请先启用"}, status_code=400)
    ok = loader.load_plugin(source)
    st = loader.plugin_states().get(name, {})
    if not ok:
        return JSONResponse({
            "ok": False,
            "error": st.get("error") or "加载失败",
            "plugin": st,
        }, status_code=500)
    return {"ok": True, "plugin": st}


@router.get("/plugins/{name}/source", response_model=PluginSourceResponse)
async def api_plugin_source(name: str):
    """查看插件源码（只读；仅限 plugins/ 目录内的入口文件，防路径穿越）。

    目录包的入口由 manifest 声明（可能指向包内子目录的 .py），因此这里先用
    ``resolve_plugin_source`` 拿到入口，再做归属校验；越界入口（``../evil.py``）
    在 loader 解析阶段已被 ``plugin_name_ok``/默认入口兜住，这里仍保留
    ``is_relative_to`` 这道纵深防御。
    """
    if not loader.plugin_name_ok(name):
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    source = loader.resolve_plugin_source(name)
    if source is None:
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    plugins_root = loader.PLUGINS_DIR.resolve()
    path = source.entry.resolve()
    # 用 is_relative_to 做目录归属判断（旧实现 startswith 缺少尾部分隔符，
    # 遇到 plugins_xxx 同前缀目录时存在前缀绕过风险）
    if not path.is_relative_to(plugins_root):
        return JSONResponse({"ok": False, "error": "非法路径"}, status_code=400)
    if not path.exists():
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    try:
        source_code = path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"读取失败: {e}"}, status_code=500)
    return {"ok": True, "name": name, "source": source_code[:100_000]}


def _plugin_missing(name: str) -> bool:
    """插件是否存在（磁盘上有来源，或内存里有状态记录）。"""
    return not loader.plugin_name_ok(name) or (
        loader.resolve_plugin_source(name) is None and name not in loader.plugin_states()
    )


@router.get("/plugins/{name}/config", response_model=PluginConfigResponse)
async def api_plugin_config_get(name: str):
    """读取插件的自描述配置：声明 + 当前值 + 默认值。

    禁用中的插件也能读：schema 从磁盘 manifest 里取（见
    ``loader.get_plugin_config_schema``），用户可以先关掉插件再调参数。
    """
    if _plugin_missing(name):
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    config_schema = loader.get_plugin_config_schema(name)
    values, defaults = get_plugin_config_values(name, config_schema)
    return {
        "ok": True,
        "name": name,
        "config_schema": config_schema,
        "values": values,
        "defaults": defaults,
    }


@router.put("/plugins/{name}/config", response_model=PluginConfigResponse)
async def api_plugin_config_update(name: str, body: PluginConfigUpdate):
    """写入插件配置（严格按 schema 校验；任何一项不合法整体拒绝）。"""
    if _plugin_missing(name):
        return JSONResponse({"ok": False, "error": f"插件不存在: {name}"}, status_code=404)
    config_schema = loader.get_plugin_config_schema(name)
    try:
        values, defaults = validate_and_update_plugin_config(name, config_schema, body.values)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return {
        "ok": True,
        "name": name,
        "config_schema": config_schema,
        "values": values,
        "defaults": defaults,
    }


@gateway.api_route(
    "/plugins/{plugin}/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    include_in_schema=False,
)
async def plugin_gateway(plugin: str, path: str, request: Request):
    """插件 HTTP 路由网关：按 (插件, METHOD, /path) 分发到插件 handler。

    不进 OpenAPI 契约（``include_in_schema=False``）：这是一条覆盖五方法的
    通配路由，响应形状完全由各插件的 handler 决定，无从静态声明；而同一个
    APIRoute 多方法会产出同一个 ``operationId``，把它放进 schema 只会让
    ``app.openapi()`` 连发四条 "Duplicate Operation ID" 警告，换不来任何有用
    信息。插件自身的接口在插件文档里描述，不在
    后端 OpenAPI 里冒充。
    """
    handler = dispatch_route(plugin, request.method, "/" + path)
    if handler is None:
        return JSONResponse({"ok": False, "error": "插件路由不存在"}, status_code=404)
    try:
        result = handler(request)
        if hasattr(result, "__await__"):
            result = await result
    except Exception as e:
        logger.exception("[插件网关] {} {} 执行失败", plugin, path)
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=500)
    if isinstance(result, JSONResponse) or hasattr(result, "status_code"):
        return result
    if isinstance(result, (dict, list)):
        return JSONResponse(result)
    return JSONResponse({"ok": True, "data": str(result)})
