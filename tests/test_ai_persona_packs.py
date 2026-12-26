# -*- coding: utf-8 -*-
"""Slice Personas-4：四位 AI 娘极简人格卡 + slices.json + exemplars.json 回归验证。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from backend.core import expression_exemplars, persona_profiles, persona_slices

ROOT = Path(__file__).resolve().parents[1]
RESOURCES_ROOT = ROOT / "backend" / "resources" / "personas"
CARDS_ROOT = ROOT / "personas"

PERSONA_PACKS: tuple[tuple[str, str, str], ...] = (
    ("fatfish", "大肥鱼", "FF"),
    ("catgirl", "双子猫娘", "CG"),
    ("dragongirl", "龙娘", "DG"),
    ("literary", "文学少女", "LT"),
)

BANNED_V4_PHRASES: tuple[str, ...] = (
    "我守着",
    "这话我记下了",
    "这事我心里有数",
    "心里有数",
    "这笔账",
    "我先不接",
    "先不接",
    "这话有点重了",
    "有点重了",
)


def test_persona_files_exist_and_synced() -> None:
    for resource_id, cn_name, _prefix in PERSONA_PACKS:
        pack_dir = RESOURCES_ROOT / resource_id
        assert pack_dir.is_dir(), f"缺少人格资源目录: {pack_dir}"
        persona_md = pack_dir / "persona.md"
        slices_json = pack_dir / "slices.json"
        exemplars_json = pack_dir / "exemplars.json"
        standalone_md = CARDS_ROOT / f"persona-{cn_name}.md"

        assert persona_md.is_file(), f"缺少 {persona_md}"
        assert slices_json.is_file(), f"缺少 {slices_json}"
        assert exemplars_json.is_file(), f"缺少 {exemplars_json}"
        assert standalone_md.is_file(), f"缺少独立导入卡 {standalone_md}"

        assert persona_md.read_text(encoding="utf-8") == standalone_md.read_text(encoding="utf-8"), (
            f"{persona_md} 与 {standalone_md} 内容不一致"
        )


def test_slices_compile_across_stages() -> None:
    persona_slices._resource_cache.clear()
    persona_slices._compile_cache.clear()

    for resource_id, _cn_name, prefix in PERSONA_PACKS:
        res = persona_slices.load_resource(resource_id)
        assert res is not None, f"{resource_id} slices.json 加载或校验失败"
        assert len(res["slices"]) == 4, f"{resource_id} 应包含 4 条极简切片"
        for item in res["slices"]:
            length = len(item["instruction"])
            assert 60 <= length <= 100, f"{item['id']} instruction 长度 {length} 不在 60~100 范围内"
            assert 1 <= len(item.get("examples", [])) <= 2, f"{item['id']} examples 数量应为 1~2 条"

        view_init = persona_slices.build_state_view(
            stage="初识", affection=10, energy=80, now=datetime(2026, 9, 7, 10, 0)
        )
        out_init = persona_slices.compile_slices(view_init, profile_id=resource_id)
        assert out_init is not None
        assert out_init.core_ids == [f"{prefix}-CORE"]
        assert out_init.dynamic_ids == [f"{prefix}-STAGE-INIT"]

        view_familiar = persona_slices.build_state_view(
            stage="熟悉", affection=45, energy=80, now=datetime(2026, 9, 7, 15, 0)
        )
        out_familiar = persona_slices.compile_slices(view_familiar, profile_id=resource_id)
        assert out_familiar is not None
        assert out_familiar.core_ids == [f"{prefix}-CORE"]
        assert out_familiar.dynamic_ids == [f"{prefix}-STAGE-FAMILIAR"]

        view_close = persona_slices.build_state_view(
            stage="亲密", affection=75, energy=80, now=datetime(2026, 9, 7, 20, 0)
        )
        out_close = persona_slices.compile_slices(view_close, profile_id=resource_id)
        assert out_close is not None
        assert out_close.core_ids == [f"{prefix}-CORE"]
        assert out_close.dynamic_ids == [f"{prefix}-STAGE-FAMILIAR", f"{prefix}-STAGE-CLOSE"]


def test_exemplars_valid_and_zero_v4_cliches() -> None:
    expression_exemplars._cache.clear()

    for resource_id, _cn_name, _prefix in PERSONA_PACKS:
        items = expression_exemplars._load(resource_id)
        assert items is not None, f"{resource_id} exemplars.json 加载失败"
        assert [e["id"] for e in items] == ["EX-001", "EX-002", "EX-003", "EX-004"]
        for item in items:
            assert len(item["variations"]) == 2
            for var in item["variations"]:
                line = var["line"]
                for phrase in BANNED_V4_PHRASES:
                    assert phrase not in line, f"{resource_id} {item['id']} 出现禁用鱼八股: {phrase}"


def test_import_card_and_resolve_resource_id(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(persona_profiles, "_ROOT", tmp_path / "personas")
    monkeypatch.setattr(persona_profiles, "_STATE", tmp_path / "personas" / "active.json")
    monkeypatch.setattr(persona_profiles, "_cached_active_id", None)
    monkeypatch.setattr(persona_profiles, "_cached_state_mtime", 0.0)

    for resource_id, cn_name, prefix in PERSONA_PACKS:
        card_file = CARDS_ROOT / f"persona-{cn_name}.md"
        imported = persona_profiles.import_card(card_file.name, card_file.read_bytes())
        profile_id = imported["id"]
        assert persona_profiles.resolve_resource_id(profile_id) == resource_id

        res = persona_slices.load_resource(profile_id)
        assert res is not None and res["persona_id"] == resource_id
        lines = persona_slices.compile_prompt_lines(profile_id=profile_id, stage="初识", affection=10)
        assert len(lines) == 2

        exemplars = expression_exemplars._load(profile_id)
        assert exemplars is not None and len(exemplars) == 4

        persona_profiles.activate(profile_id)
        block = expression_exemplars.build_block("test-user", "初识", 80)
        assert block is not None and "EX-001" not in block and "晚安" in block
        _ = prefix


def test_builtin_ai_personas_auto_provisioned_in_library(tmp_path: Path, monkeypatch) -> None:
    data_personas = tmp_path / "personas"
    monkeypatch.setattr(persona_profiles, "_ROOT", data_personas)
    monkeypatch.setattr(persona_profiles, "_STATE", data_personas / "active.json")
    monkeypatch.setattr(persona_profiles, "_cached_active_id", None)
    monkeypatch.setattr(persona_profiles, "_cached_state_mtime", 0.0)

    profiles = persona_profiles.list_profiles()
    by_id = {p["id"]: p for p in profiles}

    assert persona_profiles.active_id() == persona_profiles.DEFAULT_PERSONA_ID
    assert "default" in by_id
    for resource_id, cn_name, _prefix in PERSONA_PACKS:
        assert resource_id in by_id, f"缺少内置 AI 人格 {resource_id}"
        assert by_id[resource_id]["name"] == cn_name
        assert by_id[resource_id]["subtitle"]
        assert by_id[resource_id]["data_key"] == f"{persona_profiles.DEFAULT_USER_ID}::persona::{resource_id}"

    # 已有用户自定义卡与设置时，重复 ensure_library 不得覆盖
    fatfish_card = data_personas / "fatfish" / "persona.md"
    fatfish_card.write_text("# 大肥鱼\n\n用户手改内容\n", encoding="utf-8")
    persona_profiles.update_profile("fatfish", {"subtitle": "自定义副标题"})
    persona_profiles.ensure_library()
    assert "用户手改内容" in fatfish_card.read_text(encoding="utf-8")
    assert persona_profiles.load_profile("fatfish")["subtitle"] == "自定义副标题"
