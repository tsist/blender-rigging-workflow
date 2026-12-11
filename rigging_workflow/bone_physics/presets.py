# SPDX-License-Identifier: GPL-3.0-or-later
"""Commercial-grade built-in bone physics presets and cross-project JSON preset I/O."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from . import schema

USER_PRESETS_DIR = Path(__file__).resolve().parent / "user_presets"
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

BUILTIN_PRESETS: Dict[str, Dict[str, Any]] = {
    "hair_bangs": {
        "id": "hair_bangs",
        "label": "轻盈刘海 / 前发",
        "description": "根部挺括、梢部灵动，贴合原生造型并防止刘海贴脸穿入额头",
        "kind": "HAIR_CHAIN",
        "params": {
            "mix": 1.0,
            "stiffness": 0.52,
            "damping": 0.28,
            "gravity_scale": 0.35,
            "wind_scale": 0.40,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "angle_stiffness": 0.54,
            "gravity_falloff": 0.25,
            "stretch_stiffness": 0.99,
            "world_inertia": 0.58,
            "local_inertia": 0.85,
            "world_damping_loc": 0.28,
            "world_damping_rot": 0.24,
            "max_world_speed": 7.5,
            "max_angle_deg": 34.0,
            "backstop_enabled": True,
            "backstop_distance": 0.015,
            "backstop_radius": 0.042,
            "lateral_links_enabled": True,
            "lateral_stiffness": 0.26,
            "lateral_max_stretch": 1.40,
            "lateral_max_distance": 0.045,
            "bone_radius": 0.006,
            "collision_friction": 0.12,
            "collision_margin": 0.001,
            "self_collision_radius_scale": 0.85,
            "stiffness_curve": [1.0, 0.86, 0.68, 0.48],
            "damping_curve": [0.95, 1.0, 1.05, 1.15],
            "gravity_curve": [0.45, 0.75, 0.95, 1.0],
            "radius_curve": [1.0, 0.95, 0.85, 0.72],
            "angle_limit_curve": [0.55, 0.80, 1.0, 1.15],
        },
    },
    "hair_long": {
        "id": "hair_long",
        "label": "长直发 / 后发成片",
        "description": "柔顺垂坠与横向连杆防散片，顺滑贴肩颈滑动防穿模并自然回落",
        "kind": "HAIR_CHAIN",
        "params": {
            "mix": 1.0,
            "stiffness": 0.30,
            "damping": 0.24,
            "gravity_scale": 0.50,
            "wind_scale": 0.70,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "angle_stiffness": 0.32,
            "gravity_falloff": 0.45,
            "stretch_stiffness": 0.99,
            "world_inertia": 0.74,
            "local_inertia": 0.92,
            "world_damping_loc": 0.22,
            "world_damping_rot": 0.18,
            "max_world_speed": 8.5,
            "max_angle_deg": 72.0,
            "backstop_enabled": False,
            "backstop_distance": 0.012,
            "backstop_radius": 0.070,
            "lateral_links_enabled": True,
            "lateral_stiffness": 0.42,
            "lateral_max_stretch": 1.28,
            "lateral_max_distance": 0.085,
            "bone_radius": 0.009,
            "collision_friction": 0.14,
            "collision_margin": 0.002,
            "self_collision_radius_scale": 0.90,
            "stiffness_curve": [1.0, 0.78, 0.56, 0.35],
            "damping_curve": [0.92, 1.0, 1.06, 1.18],
            "gravity_curve": [0.65, 0.92, 1.02, 1.10],
            "radius_curve": [1.0, 1.0, 0.92, 0.80],
            "angle_limit_curve": [0.68, 0.88, 1.0, 1.15],
        },
    },
    "hair_ponytail": {
        "id": "hair_ponytail",
        "label": "高马尾 / 双马尾",
        "description": "根部聚束大弧度甩动，较高惯性跟随与轻度防沉",
        "kind": "HAIR_CHAIN",
        "params": {
            "mix": 1.0,
            "stiffness": 0.28,
            "damping": 0.13,
            "gravity_scale": 1.15,
            "wind_scale": 0.90,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "angle_stiffness": 0.26,
            "gravity_falloff": 0.60,
            "stretch_stiffness": 0.99,
            "world_inertia": 0.84,
            "local_inertia": 0.95,
            "world_damping_loc": 0.16,
            "world_damping_rot": 0.12,
            "max_world_speed": 9.5,
            "max_angle_deg": 92.0,
            "backstop_enabled": False,
            "backstop_distance": 0.010,
            "backstop_radius": 0.070,
            "lateral_links_enabled": False,
            "lateral_stiffness": 0.20,
            "lateral_max_stretch": 1.45,
            "lateral_max_distance": 0.08,
            "bone_radius": 0.022,
            "collision_friction": 0.25,
            "collision_margin": 0.004,
            "self_collision_radius_scale": 0.95,
            "stiffness_curve": [1.0, 0.72, 0.45, 0.20],
            "damping_curve": [0.85, 0.95, 1.05, 1.15],
            "gravity_curve": [0.75, 1.0, 1.08, 1.15],
            "radius_curve": [1.1, 1.05, 0.95, 0.80],
            "angle_limit_curve": [0.75, 0.92, 1.05, 1.20],
        },
    },
    "soft_breast": {
        "id": "soft_breast",
        "label": "胸部软组织 · 素模裸态（MU标准）",
        "description": "MU标准女性素模无承托裸态：丰沛自然上下回弹、适度左右横摆、重力垂感与 6DoF 体积守恒",
        "kind": "SOFT_TISSUE",
        "params": {
            "mix": 1.0,
            "stiffness": 0.44,
            "damping": 0.30,
            "gravity_scale": 1.0,
            "wind_scale": 0.0,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "freq_x": 1.90,
            "freq_y": 2.80,
            "freq_z": 2.15,
            "damping_ratio": 0.22,
            "rot_inertia": 1.22,
            "gravity_sag": 0.013,
            "max_disp_x": 0.034,
            "max_disp_y": 0.024,
            "max_disp_z": 0.046,
            "max_angle_deg": 28.0,
            "squash_stretch": 0.72,
            "max_stretch": 1.18,
            "max_squish": 0.84,
            "volume_preserve": True,
            "immobile": 0.08,
            "max_world_accel": 65.0,
            "bone_radius": 0.045,
            "collider_push": 0.85,
        },
    },
    "soft_breast_underwear": {
        "id": "soft_breast_underwear",
        "label": "胸部软组织 · 内衣承托",
        "description": "穿着内衣/泳装时的弹性承托状态：上下与左右摆幅约素模一半，回稳更快、垂坠克制",
        "kind": "SOFT_TISSUE",
        "params": {
            "mix": 1.0,
            "stiffness": 0.44,
            "damping": 0.30,
            "gravity_scale": 1.0,
            "wind_scale": 0.0,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "freq_x": 2.65,
            "freq_y": 3.50,
            "freq_z": 3.05,
            "damping_ratio": 0.30,
            "rot_inertia": 0.78,
            "gravity_sag": 0.006,
            "max_disp_x": 0.018,
            "max_disp_y": 0.015,
            "max_disp_z": 0.025,
            "max_angle_deg": 16.0,
            "squash_stretch": 0.48,
            "max_stretch": 1.11,
            "max_squish": 0.90,
            "volume_preserve": True,
            "immobile": 0.18,
            "max_world_accel": 60.0,
            "bone_radius": 0.045,
            "collider_push": 0.85,
        },
    },
    "soft_breast_clothed": {
        "id": "soft_breast_clothed",
        "label": "胸部软组织 · 穿着服装",
        "description": "穿着校服/上衣/外套时的约束状态：克制微弹、防穿外衣并保留轻度动态呼吸感",
        "kind": "SOFT_TISSUE",
        "params": {
            "mix": 1.0,
            "stiffness": 0.44,
            "damping": 0.30,
            "gravity_scale": 0.80,
            "wind_scale": 0.0,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "freq_x": 3.80,
            "freq_y": 4.60,
            "freq_z": 4.40,
            "damping_ratio": 0.46,
            "rot_inertia": 0.45,
            "gravity_sag": 0.003,
            "max_disp_x": 0.010,
            "max_disp_y": 0.009,
            "max_disp_z": 0.014,
            "max_angle_deg": 9.0,
            "squash_stretch": 0.24,
            "max_stretch": 1.05,
            "max_squish": 0.95,
            "volume_preserve": True,
            "immobile": 0.32,
            "max_world_accel": 55.0,
            "bone_radius": 0.045,
            "collider_push": 0.85,
        },
    },
    "soft_glute": {
        "id": "soft_glute",
        "label": "臀部软组织 · 素模裸态（MU标准）",
        "description": "MU标准女性素模无承托裸态：清晰紧实上下震颤、跑跳落地挤压与体积守恒",
        "kind": "SOFT_TISSUE",
        "params": {
            "mix": 1.0,
            "stiffness": 0.44,
            "damping": 0.30,
            "gravity_scale": 0.95,
            "wind_scale": 0.0,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "freq_x": 3.15,
            "freq_y": 3.35,
            "freq_z": 2.45,
            "damping_ratio": 0.26,
            "rot_inertia": 0.96,
            "gravity_sag": 0.008,
            "max_disp_x": 0.018,
            "max_disp_y": 0.020,
            "max_disp_z": 0.038,
            "max_angle_deg": 21.0,
            "squash_stretch": 0.62,
            "max_stretch": 1.14,
            "max_squish": 0.87,
            "volume_preserve": True,
            "immobile": 0.10,
            "max_world_accel": 65.0,
            "bone_radius": 0.055,
            "collider_push": 0.75,
        },
    },
    "soft_glute_underwear": {
        "id": "soft_glute_underwear",
        "label": "臀部软组织 · 贴身内裤",
        "description": "穿着内裤/泳装时的轻度包覆承托状态：上下弹幅适度收敛，回弹利落紧实",
        "kind": "SOFT_TISSUE",
        "params": {
            "mix": 1.0,
            "stiffness": 0.44,
            "damping": 0.30,
            "gravity_scale": 0.85,
            "wind_scale": 0.0,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "freq_x": 3.80,
            "freq_y": 4.00,
            "freq_z": 3.15,
            "damping_ratio": 0.34,
            "rot_inertia": 0.62,
            "gravity_sag": 0.004,
            "max_disp_x": 0.012,
            "max_disp_y": 0.013,
            "max_disp_z": 0.022,
            "max_angle_deg": 12.5,
            "squash_stretch": 0.40,
            "max_stretch": 1.08,
            "max_squish": 0.92,
            "volume_preserve": True,
            "immobile": 0.20,
            "max_world_accel": 60.0,
            "bone_radius": 0.055,
            "collider_push": 0.75,
        },
    },
    "soft_glute_clothed": {
        "id": "soft_glute_clothed",
        "label": "臀部软组织 · 穿着裤装/裙装",
        "description": "穿着下装时的紧实收敛状态：仅保留轻微落地缓冲，防止穿破贴身裤裙",
        "kind": "SOFT_TISSUE",
        "params": {
            "mix": 1.0,
            "stiffness": 0.44,
            "damping": 0.30,
            "gravity_scale": 0.70,
            "wind_scale": 0.0,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "freq_x": 4.80,
            "freq_y": 5.00,
            "freq_z": 4.30,
            "damping_ratio": 0.48,
            "rot_inertia": 0.35,
            "gravity_sag": 0.002,
            "max_disp_x": 0.007,
            "max_disp_y": 0.008,
            "max_disp_z": 0.012,
            "max_angle_deg": 7.0,
            "squash_stretch": 0.20,
            "max_stretch": 1.04,
            "max_squish": 0.96,
            "volume_preserve": True,
            "immobile": 0.35,
            "max_world_accel": 55.0,
            "bone_radius": 0.055,
            "collider_push": 0.75,
        },
    },
    "skirt_pleated": {
        "id": "skirt_pleated",
        "label": "百褶短裙 / 环形裙摆",
        "description": "强横向骨连杆防裙片劈叉，配防沉面与大腿防穿模",
        "kind": "SKIRT_CAPE",
        "params": {
            "mix": 1.0,
            "stiffness": 0.36,
            "damping": 0.20,
            "gravity_scale": 1.10,
            "wind_scale": 0.65,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "angle_stiffness": 0.34,
            "gravity_falloff": 0.45,
            "stretch_stiffness": 0.99,
            "world_inertia": 0.74,
            "local_inertia": 0.92,
            "world_damping_loc": 0.24,
            "world_damping_rot": 0.20,
            "max_world_speed": 8.0,
            "max_angle_deg": 68.0,
            "backstop_enabled": True,
            "backstop_distance": 0.010,
            "backstop_radius": 0.080,
            "lateral_links_enabled": True,
            "lateral_stiffness": 0.68,
            "lateral_max_stretch": 1.18,
            "lateral_max_distance": 0.14,
            "bone_radius": 0.018,
            "collision_friction": 0.22,
            "collision_margin": 0.005,
            "self_collision_radius_scale": 0.90,
            "stiffness_curve": [1.0, 0.78, 0.54, 0.35],
            "damping_curve": [0.95, 1.0, 1.05, 1.12],
            "gravity_curve": [0.75, 0.95, 1.05, 1.12],
            "radius_curve": [1.0, 1.0, 1.0, 0.95],
            "angle_limit_curve": [0.70, 0.90, 1.0, 1.10],
        },
    },
    "cape_cloak": {
        "id": "cape_cloak",
        "label": "长披风 / 外套下摆",
        "description": "宽幅成片垂坠与风场波浪，横向连杆保持布幅轮廓",
        "kind": "SKIRT_CAPE",
        "params": {
            "mix": 1.0,
            "stiffness": 0.18,
            "damping": 0.14,
            "gravity_scale": 1.20,
            "wind_scale": 1.25,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "angle_stiffness": 0.16,
            "gravity_falloff": 0.65,
            "stretch_stiffness": 0.98,
            "world_inertia": 0.85,
            "local_inertia": 0.96,
            "world_damping_loc": 0.15,
            "world_damping_rot": 0.14,
            "max_world_speed": 10.0,
            "max_angle_deg": 95.0,
            "backstop_enabled": False,
            "backstop_distance": 0.012,
            "backstop_radius": 0.090,
            "lateral_links_enabled": True,
            "lateral_stiffness": 0.58,
            "lateral_max_stretch": 1.22,
            "lateral_max_distance": 0.18,
            "bone_radius": 0.020,
            "collision_friction": 0.30,
            "collision_margin": 0.005,
            "self_collision_radius_scale": 0.95,
            "stiffness_curve": [1.0, 0.65, 0.35, 0.14],
            "damping_curve": [0.88, 0.98, 1.08, 1.20],
            "gravity_curve": [0.80, 1.0, 1.08, 1.15],
            "radius_curve": [1.0, 1.0, 1.0, 0.95],
            "angle_limit_curve": [0.75, 0.92, 1.05, 1.20],
        },
    },
    "accessory_tail": {
        "id": "accessory_tail",
        "label": "尾巴 / 挂饰 / 兽耳",
        "description": "清脆回弹加尾端追随，适合兽耳、尾巴、蝴蝶结和腰间挂件",
        "kind": "ACCESSORY_TAIL",
        "params": {
            "mix": 1.0,
            "stiffness": 0.48,
            "damping": 0.14,
            "gravity_scale": 0.65,
            "wind_scale": 0.50,
            "collision_enabled": True,
            "self_collision_enabled": False,
            "substeps": 4,
            "angle_stiffness": 0.46,
            "gravity_falloff": 0.25,
            "stretch_stiffness": 0.99,
            "world_inertia": 0.76,
            "local_inertia": 0.92,
            "world_damping_loc": 0.18,
            "world_damping_rot": 0.15,
            "max_world_speed": 9.0,
            "max_angle_deg": 62.0,
            "backstop_enabled": False,
            "backstop_distance": 0.008,
            "backstop_radius": 0.06,
            "lateral_links_enabled": False,
            "lateral_stiffness": 0.20,
            "lateral_max_stretch": 1.40,
            "lateral_max_distance": 0.08,
            "bone_radius": 0.018,
            "collision_friction": 0.20,
            "collision_margin": 0.003,
            "self_collision_radius_scale": 0.90,
            "stiffness_curve": [1.0, 0.80, 0.55, 0.30],
            "damping_curve": [0.90, 0.98, 1.05, 1.15],
            "gravity_curve": [0.60, 0.85, 1.0, 1.10],
            "radius_curve": [1.0, 0.95, 0.85, 0.70],
            "angle_limit_curve": [0.70, 0.88, 1.0, 1.15],
        },
    },
}


def list_presets(include_user: bool = True) -> List[Dict[str, Any]]:
    items = [copy.deepcopy(p) for p in BUILTIN_PRESETS.values()]
    for item in items:
        item["builtin"] = True
    if include_user and USER_PRESETS_DIR.is_dir():
        for path in sorted(USER_PRESETS_DIR.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("id") and data.get("kind") in schema.GROUP_KINDS:
                    data = copy.deepcopy(data)
                    data["builtin"] = False
                    data["file"] = str(path)
                    items.append(data)
            except (OSError, ValueError):
                continue
    return items


def get_preset(preset_id: str) -> Dict[str, Any]:
    if preset_id in BUILTIN_PRESETS:
        return copy.deepcopy(BUILTIN_PRESETS[preset_id])
    for item in list_presets(include_user=True):
        if item.get("id") == preset_id:
            return item
    raise ValueError(f"未找到骨骼物理预设：{preset_id}")


def apply_preset_to_group(group: Dict[str, Any], preset_id: str) -> Dict[str, Any]:
    preset = get_preset(preset_id)
    group["kind"] = preset["kind"]
    group["preset_id"] = preset["id"]
    base_params = (
        schema.default_soft_tissue_params()
        if preset["kind"] == "SOFT_TISSUE"
        else schema.default_chain_params()
    )
    base_params.update(copy.deepcopy(preset.get("params", {})))
    group["params"] = base_params
    return schema.sanitize_group(group)


def save_user_preset(
    preset_id: str,
    label: str,
    group: Dict[str, Any],
    description: str = "",
    filepath: str | Path | None = None,
) -> Path:
    clean_id = "".join(ch for ch in str(preset_id).strip() if ch.isalnum() or ch in ("_", "-"))
    if not clean_id:
        raise ValueError("预设编号不能为空且仅限字母、数字、下划线或短横线")
    payload = {
        "schema": "rigging.bone-physics-preset.v1",
        "id": clean_id,
        "label": str(label or clean_id),
        "description": str(description),
        "kind": group["kind"],
        "params": copy.deepcopy(group["params"]),
    }
    if filepath is not None:
        out_path = Path(filepath)
    else:
        USER_PRESETS_DIR.mkdir(parents=True, exist_ok=True)
        out_path = USER_PRESETS_DIR / f"{clean_id}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out_path


def load_preset_file(filepath: str | Path) -> Dict[str, Any]:
    path = Path(filepath)
    if not path.is_file():
        raise ValueError(f"预设文件不存在：{path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("kind") not in schema.GROUP_KINDS or not isinstance(data.get("params"), dict):
        raise ValueError(f"预设文件格式无效：{path}")
    return data


def enum_items() -> List[Tuple[str, str, str]]:
    out = []
    for item in list_presets(include_user=True):
        out.append((item["id"], item.get("label", item["id"]), item.get("description", "")))
    return out


# ---------------------------------------------------------------------------
# Whole-Rig Universal Physics Templates (`rigging.bone-physics-template.v1`)
# ---------------------------------------------------------------------------

def infer_group_role(group: Dict[str, Any]) -> str:
    """Classify a bone physics group into a canonical anatomical/garment role for template matching."""
    kind = str(group.get("kind", ""))
    name = str(group.get("name", "")).lower()
    preset = str(group.get("preset_id", "")).lower()
    if kind == "SOFT_TISSUE":
        if any(k in name or k in preset for k in ("胸", "breast", "bust", "boob", "chest")):
            return "soft_breast"
        if any(k in name or k in preset for k in ("臀", "glute", "butt", "hip", "尻")):
            return "soft_glute"
        return "soft_other"
    if kind == "HAIR_CHAIN":
        if any(k in name or k in preset for k in ("前发", "刘海", "bang", "front")):
            return "front_hair"
        if any(k in name or k in preset for k in ("后发", "长发", "rear", "back", "long")):
            return "rear_hair"
        if any(k in name or k in preset for k in ("马尾", "ponytail", "twin")):
            return "ponytail_hair"
        return "hair_generic"
    if kind == "SKIRT_CAPE":
        if any(k in name or k in preset for k in ("披风", "斗篷", "外套", "cape", "cloak")):
            return "cape_cloak"
        return "skirt_pleated"
    return "accessory_tail"


def list_templates() -> List[Dict[str, Any]]:
    """List all whole-rig physics templates stored in `bone_physics/templates/*.json`."""
    items: List[Dict[str, Any]] = []
    if TEMPLATES_DIR.is_dir():
        for path in sorted(TEMPLATES_DIR.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if (
                    isinstance(data, dict)
                    and data.get("schema") == "rigging.bone-physics-template.v1"
                    and data.get("id")
                    and isinstance(data.get("roles"), dict)
                ):
                    item = copy.deepcopy(data)
                    item["file"] = str(path)
                    items.append(item)
            except (OSError, ValueError):
                continue
    # Keep canonical MU female base templates prominently ordered at top
    priority = {
        "mu_female_base_bare": 0,
        "mu_female_base_underwear": 1,
        "mu_female_base_clothed": 2,
    }
    items.sort(key=lambda x: (priority.get(x["id"], 99), x["id"]))
    return items


def get_template(template_id: str) -> Dict[str, Any]:
    for item in list_templates():
        if item.get("id") == template_id:
            return item
    raise ValueError(f"未找到整角色物理模板：{template_id}")


def load_template_file(filepath: str | Path) -> Dict[str, Any]:
    path = Path(filepath)
    if not path.is_file():
        raise ValueError(f"整角色物理模板文件不存在：{path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or data.get("schema") != "rigging.bone-physics-template.v1"
        or not isinstance(data.get("roles"), dict)
    ):
        raise ValueError(f"整角色物理模板格式无效：{path}")
    return data


def save_rig_template(
    template_id: str,
    label: str,
    rig,
    *,
    description: str = "",
    body_type: str = "MU标准体型女性素模",
    clothing_state: str = "bare",
    filepath: str | Path | None = None,
) -> Path:
    """Export the tuned physics profile of `rig` as a reusable whole-rig template JSON."""
    clean_id = "".join(ch for ch in str(template_id).strip() if ch.isalnum() or ch in ("_", "-"))
    if not clean_id:
        raise ValueError("模板编号不能为空且仅限字母、数字、下划线或短横线")
    state = schema.read_state(rig)
    roles: Dict[str, Dict[str, Any]] = {}
    for grp in state.get("groups", []):
        role = infer_group_role(grp)
        roles[role] = {
            "default_name": grp["name"],
            "kind": grp["kind"],
            "preset_id": grp.get("preset_id", ""),
            "bridge": copy.deepcopy(grp.get("bridge", {})),
            "params": copy.deepcopy(grp["params"]),
        }
    if not roles:
        raise ValueError("当前骨架没有可保存为模板的物理分组")

    payload = {
        "schema": "rigging.bone-physics-template.v1",
        "id": clean_id,
        "label": str(label or clean_id),
        "description": str(description),
        "body_type": str(body_type),
        "clothing_state": str(clothing_state),
        "source_rig": rig.name,
        "global": {
            k: copy.deepcopy(v)
            for k, v in state["global"].items()
            if not k.startswith("overlay_")
        },
        "roles": roles,
        "collider_policy": {
            "auto_fit": True,
            "prefer_existing_shells": True,
            "reference_collider_count": len(state.get("colliders", [])),
        },
    }
    if filepath is not None:
        out_path = Path(filepath)
    else:
        TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
        out_path = TEMPLATES_DIR / f"{clean_id}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out_path


def template_enum_items() -> List[Tuple[str, str, str]]:
    items = list_templates()
    if not items:
        return [("__NONE__", "（暂无整角色模板）", "请先在进阶区保存或放入模板 JSON")]
    return [(t["id"], t.get("label", t["id"]), t.get("description", "")) for t in items]
