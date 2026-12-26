# -*- coding: utf-8 -*-
"""Phase 2 Slice 2.2：OpenAPI 契约架构门（/api/* 100% 显式响应模型）。

这一层守的是「合同」，不是「功能」：路由能不能跑由各功能用例负责，
这里只回答三个问题——

1. ``/api/*`` 里每个返回 JSON 的操作，200 响应是否有**显式**的 schema
   （``$ref`` 或带 items 的类型化数组）？没有的话前端只能看到 ``{}``，
   等于后端对外宣称「我不知道我返回什么」。
2. ``app.openapi()`` 构建期是否打出了任何 "Duplicate Operation ID" 警告？
   重名会让代码生成器把两个接口合成一个（历史上 ``plugin_gateway`` 这条
   五方法通配路由就踩过），所以它必须是零警告。
3. ``scripts/export_openapi.py`` 这个离线导出器产出的是不是一份合法的
   OpenAPI 3.x 文档、路径数量是否覆盖了真实规模？

为什么在这里主动清 ``app.openapi_schema``
------------------------------------------
FastAPI 把生成结果缓存在应用实例上：第二次 ``app.openapi()`` 直接返回缓存，
既不重新扫路由，也不会再发重名警告。不清缓存，「无重名」这条永远是假绿。
"""
from __future__ import annotations

import json
import warnings
from pathlib import Path
from typing import Any, Iterator

import pytest

from scripts import export_openapi as exporter

#: 只把 ``/api/*`` 计入「必须显式声明」的范围：``/mcp/*``（对外 MCP 网关）
#: 与 ``/plugins/*``（插件通配转发）的响应形状由插件/工具自行决定，不在
#: 后端 OpenAPI 的承诺范围内。
_API_PREFIX = "/api/"

#: path item 里可能出现的非 HTTP 方法键，遍历时跳过。
_NON_METHOD_KEYS = {
    "parameters", "summary", "description", "servers", "$ref", "callbacks",
}

#: 真实规模的兜底下限（Prune-1 精简后实测：107 条路径 / 115 个 /api 操作 /
#: 108 个 /api JSON 200 / 100 条 /api 路径）：
#: 定得比实际低一点，这样「路由被整片删掉」会红，而正常增删不会假红。
#: ——历史：精简前约 210 条路径 / 190 个 /api 操作 / 150 底线；
#: 2026-10 Prune-1 物理删除 22 个后端路由模块后按实测值重新标定。
_MIN_TOTAL_PATHS = 100
_MIN_API_OPERATIONS = 105
_MIN_API_PATHS = 90


# --------------------------------------------------------------------------
# 契约构建（模块内只构建一次）
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def openapi_contract() -> tuple[dict[str, Any], list[str]]:
    """离线 fresh 构建一次契约，并收集构建期冒出的全部警告文本。"""
    with exporter.offline_environment():
        app = exporter.import_app()
        # 必须清缓存：否则拿到的是别处已经生成过的旧文档，重名警告也不会重现。
        app.openapi_schema = None
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            document = app.openapi()
    return document, [str(item.message) for item in caught]


def _iter_operations(document: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """按 (path, METHOD, operation) 遍历整份文档里的全部操作。"""
    paths = document.get("paths") or {}
    for path in sorted(paths):
        item = paths[path] or {}
        if not isinstance(item, dict):
            continue
        for key, operation in sorted(item.items()):
            if key in _NON_METHOD_KEYS or not isinstance(operation, dict):
                continue
            yield path, key.upper(), operation


def _iter_api_operations(
    document: dict[str, Any],
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path, method, operation in _iter_operations(document):
        if path.startswith(_API_PREFIX):
            yield path, method, operation


def _success_schema(operation: dict[str, Any]) -> tuple[Any, str]:
    """返回 (schema, 判定)。

    判定为 ``"missing"`` 表示没有 200；``"not_json"`` 表示 200 不是
    ``application/json``（SSE / 音频 / 文件下载 / HTML，不走响应模型校验）。
    """
    responses = operation.get("responses") or {}
    success = responses.get("200", responses.get(200))
    if not isinstance(success, dict):
        return None, "missing"
    media = (success.get("content") or {}).get("application/json")
    if not isinstance(media, dict):
        return None, "not_json"
    return media.get("schema"), "json"


def _is_explicit_schema(schema: Any) -> bool:
    """``$ref`` / 带 items 的类型化数组 / 全由 $ref 组成的联合，才算显式。"""
    if not isinstance(schema, dict) or not schema:
        return False
    if "$ref" in schema:
        return True
    for combinator in ("anyOf", "oneOf", "allOf"):
        branches = schema.get(combinator)
        if isinstance(branches, list) and branches:
            if all(isinstance(b, dict) and "$ref" in b for b in branches):
                return True
    if schema.get("type") == "array":
        items = schema.get("items")
        return isinstance(items, dict) and bool(items)
    return False


def _describe_offender(method: str, path: str, schema: Any) -> str:
    rendered = json.dumps(schema, ensure_ascii=False, sort_keys=True) if schema else "{}"
    return f"{method} {path} -> {rendered}"


# --------------------------------------------------------------------------
# (a) /api/* 的 JSON 200 必须是显式 schema
# --------------------------------------------------------------------------


def test_all_api_json_routes_have_explicit_response_schema(
    openapi_contract: tuple[dict[str, Any], list[str]],
) -> None:
    document, _build_warnings = openapi_contract
    checked = 0
    offenders: list[str] = []

    for path, method, operation in _iter_api_operations(document):
        schema, kind = _success_schema(operation)
        if kind != "json":
            continue
        checked += 1
        if not _is_explicit_schema(schema):
            offenders.append(_describe_offender(method, path, schema))

    assert checked >= _MIN_API_OPERATIONS, (
        f"只扫到 {checked} 个 /api 的 JSON 200 操作——远低于预期规模，"
        f"说明路由没被注册上或本用例的遍历逻辑坏了（底线 {_MIN_API_OPERATIONS}）"
    )
    assert not offenders, (
        f"{len(offenders)}/{checked} 个 /api JSON 操作缺少显式响应模型"
        f"（200 application/json 的 schema 是空的或是无 $ref 的裸对象）。\n"
        "补法：在 backend/api/_schemas.py 里照着真实返回 dict 加一个继承 ApiBase\n"
        "的响应模型，然后在路由上加 response_model=...（SSE / 二进制 / 文件下载\n"
        "端点改成 response_class=StreamingResponse|FileResponse|Response + response_model=None）。\n"
        "未声明者：\n  " + "\n  ".join(offenders)
    )


# --------------------------------------------------------------------------
# (b) 零重名：构建期无警告 + 产物里 operationId 唯一
# --------------------------------------------------------------------------


def test_openapi_has_no_duplicate_operation_ids(
    openapi_contract: tuple[dict[str, Any], list[str]],
) -> None:
    document, build_warnings = openapi_contract

    duplicates = [text for text in build_warnings if "Duplicate Operation ID" in text]
    assert not duplicates, (
        f"app.openapi() 打出了 {len(duplicates)} 条 Duplicate Operation ID 警告：\n  "
        + "\n  ".join(duplicates)
        + "\n同一条 APIRoute 挂多个 method（或两处路由同名同路径）会共用同一个 "
        "operationId；把它从 schema 里摘掉（include_in_schema=False）或给 "
        "operation_id=... 一个唯一值。"
    )

    seen: dict[str, str] = {}
    clashes: list[str] = []
    for path, method, operation in _iter_operations(document):
        operation_id = operation.get("operationId")
        if not isinstance(operation_id, str) or not operation_id:
            continue
        where = f"{method} {path}"
        if operation_id in seen:
            clashes.append(f"{operation_id}: {seen[operation_id]} 与 {where}")
        else:
            seen[operation_id] = where
    assert not clashes, (
        "产物里存在重复的 operationId（代码生成器会把两个接口合成一个）：\n  "
        + "\n  ".join(clashes)
    )


# --------------------------------------------------------------------------
# (c) 离线导出器产出一份合法、够用的 OpenAPI 文档
# --------------------------------------------------------------------------


def test_export_openapi_script_produces_valid_schema(tmp_path: Path) -> None:
    target = tmp_path / "openapi.json"
    written = exporter.export_openapi(target)

    assert written == target, "export_openapi 应把文件写到调用方指定的路径"
    assert target.is_file(), "契约文件没有被写出来"

    raw = target.read_text(encoding="utf-8")
    assert raw.endswith("\n"), "契约文件缺少末尾换行（diff 噪声与 --check 假红的常见源头）"

    document = json.loads(raw)
    assert isinstance(document, dict), "契约顶层必须是 JSON 对象"

    version = document.get("openapi")
    assert isinstance(version, str) and version.startswith("3."), (
        f"openapi 版本字段应形如 3.x，实际是 {version!r}"
    )
    assert (document.get("info") or {}).get("title"), "契约缺少 info.title"
    assert isinstance(document.get("paths"), dict), "契约缺少 paths 对象"

    paths = document["paths"]
    assert len(paths) >= _MIN_TOTAL_PATHS, (
        f"只导出了 {len(paths)} 条路径（底线 {_MIN_TOTAL_PATHS}）——"
        "要么路由没挂载，要么导出器拿到的不是完整的 app"
    )

    components = (document.get("components") or {}).get("schemas") or {}
    assert components, "components.schemas 为空：没有任何可复用的响应模型"

    api_paths = [path for path in paths if path.startswith(_API_PREFIX)]
    assert len(api_paths) >= _MIN_API_PATHS, (
        f"只导出 {len(api_paths)} 条 /api 路径，规模异常（底线 {_MIN_API_PATHS}）"
    )

    # 确定性：canonical 形态必须与落盘字节一致（--check 依赖这一点）
    canonical = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert canonical == raw, "落盘格式不是确定性形态（indent=2 / sort_keys / ensure_ascii=False）"
