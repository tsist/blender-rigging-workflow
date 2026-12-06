# SPDX-License-Identifier: GPL-3.0-or-later
"""Unified bone physics schema, validation, 4-point curve sampling and persistence."""
from __future__ import annotations

import copy
import hashlib
import json
import math
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np

STATE_KEY = "rigging_bone_physics_v1"
SCHEMA = "rigging.bone-physics.v1"
SCHEMA_VERSION = 1

GROUP_KINDS = ("HAIR_CHAIN", "SKIRT_CAPE", "SOFT_TISSUE", "ACCESSORY_TAIL")
SYNC_MODES = ("FAST_SINGLE_PASS", "EXACT")
COLLIDER_SHAPES = ("SPHERE", "CAPSULE", "BOX", "PLANE")
SOLVER_BACKENDS = ("AUTO", "NATIVE_C_XPBD", "NUMPY_ONLY")
PREVIEW_GUARD_SUBSURF_MODES = ("DROP_1", "DISABLE", "KEEP")

_STATE_READ_CACHE: Dict[int, Tuple[str, Dict[str, Any]]] = {}


def clamp_float(value: Any, lo: float, hi: float, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(v):
        return float(default)
    return max(float(lo), min(float(hi), v))


def clamp_int(value: Any, lo: int, hi: int, default: int) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return int(default)
    return max(int(lo), min(int(hi), v))


def sanitize_vec3(value: Any, default: Sequence[float]) -> List[float]:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        out = []
        for idx, item in enumerate(value):
            try:
                v = float(item)
            except (TypeError, ValueError):
                v = float(default[idx])
            out.append(v if math.isfinite(v) else float(default[idx]))
        return out
    return [float(default[0]), float(default[1]), float(default[2])]


def sanitize_curve4(value: Any, lo: float, hi: float, default: Sequence[float]) -> List[float]:
    if isinstance(value, (list, tuple)) and len(value) == 4:
        return [clamp_float(value[i], lo, hi, default[i]) for i in range(4)]
    return [float(default[i]) for i in range(4)]


def sample_curve4(curve: Sequence[float], t: np.ndarray) -> np.ndarray:
    """Piecewise-linear + smooth cubic-Hermite-like evaluation of a 4-point [0, 1/3, 2/3, 1] curve."""
    c = np.asarray(curve, dtype=np.float64)
    if c.shape != (4,):
        c = np.full(4, float(c.flat[0]) if c.size else 1.0, dtype=np.float64)
    t_clamped = np.clip(np.asarray(t, dtype=np.float64), 0.0, 1.0)
    knots = np.array([0.0, 1.0 / 3.0, 2.0 / 3.0, 1.0], dtype=np.float64)
    return np.interp(t_clamped, knots, c)


def default_global_settings() -> Dict[str, Any]:
    return {
        "enabled": True,
        "sync_mode": "FAST_SINGLE_PASS",
        "backend": "AUTO",
        "pause_drag_recoil": False,
        "preview_guard_enabled": False,
        "preview_guard_subsurf_mode": "DROP_1",
        "preview_guard_pause_art_normal": True,
        "reset_frame": 1,
        "gravity": [0.0, 0.0, -9.81],
        "wind_dir": [1.0, 0.0, 0.0],
        "wind_strength": 0.0,
        "wind_turbulence": 0.35,
        "wind_freq": 1.6,
        "overlay_enabled": False,
        "overlay_colliders": True,
        "overlay_chains": True,
        "overlay_links": True,
        "overlay_soft_tissue": True,
        "overlay_alpha": 0.65,
    }


def default_chain_params() -> Dict[str, Any]:
    return {
        # Daily parameters
        "mix": 1.0,
        "stiffness": 0.32,
        "damping": 0.16,
        "gravity_scale": 1.0,
        "wind_scale": 0.6,
        "collision_enabled": True,
        "self_collision_enabled": False,
        # Advanced XPBD & stability parameters
        "substeps": 4,
        "angle_stiffness": 0.28,
        "gravity_falloff": 0.45,
        "stretch_stiffness": 0.98,
        "world_inertia": 0.72,
        "local_inertia": 0.92,
        "world_damping_loc": 0.22,
        "world_damping_rot": 0.18,
        "max_world_speed": 8.0,
        "max_angle_deg": 65.0,
        # Magica Cloth 2 Backstop virtual anti-sink surface
        "backstop_enabled": False,
        "backstop_distance": 0.008,
        "backstop_radius": 0.06,
        # KawaiiPhysics / Swingy Bone Links
        "lateral_links_enabled": False,
        "lateral_stiffness": 0.35,
        "lateral_max_stretch": 1.35,
        "lateral_max_distance": 0.09,
        # Collision tuning
        "bone_radius": 0.014,
        "collision_friction": 0.28,
        "collision_margin": 0.003,
        "self_collision_radius_scale": 0.9,
        # 4-point root-to-tip gradient curves [root, 1/3, 2/3, tip]
        "stiffness_curve": [1.0, 0.75, 0.48, 0.25],
        "damping_curve": [0.9, 1.0, 1.05, 1.15],
        "gravity_curve": [0.6, 0.9, 1.0, 1.1],
        "radius_curve": [1.0, 1.0, 0.9, 0.75],
        "angle_limit_curve": [0.65, 0.85, 1.0, 1.15],
    }


def default_soft_tissue_params() -> Dict[str, Any]:
    return {
        # Daily parameters
        "mix": 1.0,
        "stiffness": 0.45,
        "damping": 0.28,
        "gravity_scale": 1.0,
        "wind_scale": 0.0,
        "collision_enabled": True,
        "self_collision_enabled": False,
        # 6-DoF Soft-Tissue physical parameters
        "substeps": 4,
        "freq_x": 2.8,
        "freq_y": 3.6,
        "freq_z": 3.4,
        "damping_ratio": 0.32,
        "rot_inertia": 0.75,
        "gravity_sag": 0.012,
        "max_disp_x": 0.024,
        "max_disp_y": 0.020,
        "max_disp_z": 0.028,
        "max_angle_deg": 18.0,
        "squash_stretch": 0.55,
        "max_stretch": 1.14,
        "max_squish": 0.88,
        "volume_preserve": True,
        "immobile": 0.18,
        "max_world_accel": 60.0,
        "bone_radius": 0.045,
        "collider_push": 0.85,
    }


def default_group(name: str, kind: str = "HAIR_CHAIN", preset_id: str = "") -> Dict[str, Any]:
    if kind not in GROUP_KINDS:
        kind = "HAIR_CHAIN"
    params = default_soft_tissue_params() if kind == "SOFT_TISSUE" else default_chain_params()
    return {
        "name": str(name),
        "kind": kind,
        "preset_id": str(preset_id),
        "enabled": True,
        "baked_muted": False,
        "bones": [],
        "pinned_bones": [],
        # For SOFT_TISSUE: mapping [{deform, helper, parent}]
        "soft_bindings": [],
        # Explicit lateral links [[bone_a, bone_b, rest_len], ...]
        "lateral_links": [],
        # RigUI / control bone property bridge
        "bridge": {
            "settings_bone": "",
            "enable_prop": "",
            "mix_prop": "",
        },
        "params": params,
    }


def default_collider(
    cid: str,
    name: str,
    shape: str = "CAPSULE",
    bone: str = "",
) -> Dict[str, Any]:
    if shape not in COLLIDER_SHAPES:
        shape = "CAPSULE"
    return {
        "id": str(cid),
        "name": str(name),
        "shape": shape,
        "bone": str(bone),
        "head_offset": [0.0, 0.0, 0.0],
        "tail_offset": [0.0, 0.12, 0.0],
        "radius": 0.06,
        "extents": [0.06, 0.06, 0.06],
        "normal": [0.0, -1.0, 0.0],
        "enabled": True,
        "groups": ["*"],
    }


def default_state() -> Dict[str, Any]:
    return {
        "schema": SCHEMA,
        "version": SCHEMA_VERSION,
        "global": default_global_settings(),
        "groups": [],
        "colliders": [],
        "mesh_colliders": [],
        "bakes": [],
    }


def sanitize_group(raw: Dict[str, Any]) -> Dict[str, Any]:
    kind = raw.get("kind", "HAIR_CHAIN")
    if kind not in GROUP_KINDS:
        kind = "HAIR_CHAIN"
    g = default_group(raw.get("name", "未命名分组"), kind=kind, preset_id=raw.get("preset_id", ""))
    g["enabled"] = bool(raw.get("enabled", True))
    g["baked_muted"] = bool(raw.get("baked_muted", False))
    g["bones"] = [str(b) for b in raw.get("bones", []) if isinstance(b, str) and b]
    g["pinned_bones"] = [str(b) for b in raw.get("pinned_bones", []) if isinstance(b, str) and b]
    raw_sb = raw.get("soft_bindings", [])
    if isinstance(raw_sb, list):
        g["soft_bindings"] = [
            {
                "deform": str(item.get("deform", "")),
                "helper": str(item.get("helper", "")),
                "parent": str(item.get("parent", "")),
            }
            for item in raw_sb
            if isinstance(item, dict) and item.get("deform") and item.get("helper")
        ]
    raw_links = raw.get("lateral_links", [])
    if isinstance(raw_links, list):
        links = []
        for item in raw_links:
            if isinstance(item, (list, tuple)) and len(item) >= 3:
                try:
                    rl = float(item[2])
                except (TypeError, ValueError):
                    continue
                if isinstance(item[0], str) and isinstance(item[1], str) and math.isfinite(rl) and rl > 1e-6:
                    links.append([item[0], item[1], rl])
        g["lateral_links"] = links
    br = raw.get("bridge", {})
    if isinstance(br, dict):
        g["bridge"] = {
            "settings_bone": str(br.get("settings_bone", "")),
            "enable_prop": str(br.get("enable_prop", "")),
            "mix_prop": str(br.get("mix_prop", "")),
        }
    rp = raw.get("params", {})
    if not isinstance(rp, dict):
        rp = {}
    p = g["params"]
    if kind == "SOFT_TISSUE":
        p["mix"] = clamp_float(rp.get("mix"), 0.0, 1.0, p["mix"])
        p["stiffness"] = clamp_float(rp.get("stiffness"), 0.0, 1.0, p["stiffness"])
        p["damping"] = clamp_float(rp.get("damping"), 0.0, 1.0, p["damping"])
        p["gravity_scale"] = clamp_float(rp.get("gravity_scale"), 0.0, 3.0, p["gravity_scale"])
        p["wind_scale"] = clamp_float(rp.get("wind_scale"), 0.0, 3.0, p["wind_scale"])
        p["collision_enabled"] = bool(rp.get("collision_enabled", p["collision_enabled"]))
        p["self_collision_enabled"] = bool(rp.get("self_collision_enabled", False))
        p["substeps"] = clamp_int(rp.get("substeps"), 1, 8, p["substeps"])
        p["freq_x"] = clamp_float(rp.get("freq_x"), 0.3, 18.0, p["freq_x"])
        p["freq_y"] = clamp_float(rp.get("freq_y"), 0.3, 18.0, p["freq_y"])
        p["freq_z"] = clamp_float(rp.get("freq_z"), 0.3, 18.0, p["freq_z"])
        p["damping_ratio"] = clamp_float(rp.get("damping_ratio"), 0.05, 2.5, p["damping_ratio"])
        p["rot_inertia"] = clamp_float(rp.get("rot_inertia"), 0.0, 2.0, p["rot_inertia"])
        p["gravity_sag"] = clamp_float(rp.get("gravity_sag"), 0.0, 0.15, p["gravity_sag"])
        p["max_disp_x"] = clamp_float(rp.get("max_disp_x"), 0.001, 0.2, p["max_disp_x"])
        p["max_disp_y"] = clamp_float(rp.get("max_disp_y"), 0.001, 0.2, p["max_disp_y"])
        p["max_disp_z"] = clamp_float(rp.get("max_disp_z"), 0.001, 0.2, p["max_disp_z"])
        p["max_angle_deg"] = clamp_float(rp.get("max_angle_deg"), 0.0, 65.0, p["max_angle_deg"])
        p["squash_stretch"] = clamp_float(rp.get("squash_stretch"), 0.0, 1.5, p["squash_stretch"])
        p["max_stretch"] = clamp_float(rp.get("max_stretch"), 1.0, 1.5, p["max_stretch"])
        p["max_squish"] = clamp_float(rp.get("max_squish"), 0.5, 1.0, p["max_squish"])
        p["volume_preserve"] = bool(rp.get("volume_preserve", p["volume_preserve"]))
        p["immobile"] = clamp_float(rp.get("immobile"), 0.0, 1.0, p["immobile"])
        p["max_world_accel"] = clamp_float(rp.get("max_world_accel"), 5.0, 300.0, p["max_world_accel"])
        p["bone_radius"] = clamp_float(rp.get("bone_radius"), 0.002, 0.3, p["bone_radius"])
        p["collider_push"] = clamp_float(rp.get("collider_push"), 0.0, 1.0, p["collider_push"])
    else:
        p["mix"] = clamp_float(rp.get("mix"), 0.0, 1.0, p["mix"])
        p["stiffness"] = clamp_float(rp.get("stiffness"), 0.0, 1.0, p["stiffness"])
        p["damping"] = clamp_float(rp.get("damping"), 0.0, 1.0, p["damping"])
        p["gravity_scale"] = clamp_float(rp.get("gravity_scale"), 0.0, 3.0, p["gravity_scale"])
        p["wind_scale"] = clamp_float(rp.get("wind_scale"), 0.0, 3.0, p["wind_scale"])
        p["collision_enabled"] = bool(rp.get("collision_enabled", p["collision_enabled"]))
        p["self_collision_enabled"] = bool(rp.get("self_collision_enabled", p["self_collision_enabled"]))
        p["substeps"] = clamp_int(rp.get("substeps"), 1, 8, p["substeps"])
        p["angle_stiffness"] = clamp_float(rp.get("angle_stiffness"), 0.0, 1.0, p["angle_stiffness"])
        p["gravity_falloff"] = clamp_float(rp.get("gravity_falloff"), 0.0, 1.0, p["gravity_falloff"])
        p["stretch_stiffness"] = clamp_float(rp.get("stretch_stiffness"), 0.2, 1.0, p["stretch_stiffness"])
        p["world_inertia"] = clamp_float(rp.get("world_inertia"), 0.0, 1.0, p["world_inertia"])
        p["local_inertia"] = clamp_float(rp.get("local_inertia"), 0.0, 1.0, p["local_inertia"])
        p["world_damping_loc"] = clamp_float(rp.get("world_damping_loc"), 0.0, 1.0, p["world_damping_loc"])
        p["world_damping_rot"] = clamp_float(rp.get("world_damping_rot"), 0.0, 1.0, p["world_damping_rot"])
        p["max_world_speed"] = clamp_float(rp.get("max_world_speed"), 0.5, 50.0, p["max_world_speed"])
        p["max_angle_deg"] = clamp_float(rp.get("max_angle_deg"), 1.0, 175.0, p["max_angle_deg"])
        p["backstop_enabled"] = bool(rp.get("backstop_enabled", p["backstop_enabled"]))
        p["backstop_distance"] = clamp_float(rp.get("backstop_distance"), 0.0, 0.2, p["backstop_distance"])
        p["backstop_radius"] = clamp_float(rp.get("backstop_radius"), 0.005, 0.5, p["backstop_radius"])
        p["lateral_links_enabled"] = bool(rp.get("lateral_links_enabled", p["lateral_links_enabled"]))
        p["lateral_stiffness"] = clamp_float(rp.get("lateral_stiffness"), 0.0, 1.0, p["lateral_stiffness"])
        p["lateral_max_stretch"] = clamp_float(rp.get("lateral_max_stretch"), 1.0, 2.5, p["lateral_max_stretch"])
        p["lateral_max_distance"] = clamp_float(rp.get("lateral_max_distance"), 0.005, 0.5, p["lateral_max_distance"])
        p["bone_radius"] = clamp_float(rp.get("bone_radius"), 0.001, 0.2, p["bone_radius"])
        p["collision_friction"] = clamp_float(rp.get("collision_friction"), 0.0, 1.0, p["collision_friction"])
        p["collision_margin"] = clamp_float(rp.get("collision_margin"), 0.0, 0.05, p["collision_margin"])
        p["self_collision_radius_scale"] = clamp_float(
            rp.get("self_collision_radius_scale"), 0.3, 2.5, p["self_collision_radius_scale"]
        )
        p["stiffness_curve"] = sanitize_curve4(rp.get("stiffness_curve"), 0.0, 2.0, p["stiffness_curve"])
        p["damping_curve"] = sanitize_curve4(rp.get("damping_curve"), 0.0, 2.0, p["damping_curve"])
        p["gravity_curve"] = sanitize_curve4(rp.get("gravity_curve"), 0.0, 2.0, p["gravity_curve"])
        p["radius_curve"] = sanitize_curve4(rp.get("radius_curve"), 0.1, 2.5, p["radius_curve"])
        p["angle_limit_curve"] = sanitize_curve4(rp.get("angle_limit_curve"), 0.1, 2.0, p["angle_limit_curve"])
    return g


def sanitize_collider(raw: Dict[str, Any], fallback_idx: int = 0) -> Dict[str, Any]:
    cid = str(raw.get("id") or f"col_{fallback_idx}")
    name = str(raw.get("name") or cid)
    shape = str(raw.get("shape", "CAPSULE")).upper()
    c = default_collider(cid, name, shape=shape, bone=str(raw.get("bone", "")))
    c["head_offset"] = sanitize_vec3(raw.get("head_offset"), c["head_offset"])
    c["tail_offset"] = sanitize_vec3(raw.get("tail_offset"), c["tail_offset"])
    c["radius"] = clamp_float(raw.get("radius"), 0.002, 2.0, c["radius"])
    c["extents"] = [clamp_float(v, 0.002, 2.0, 0.06) for v in sanitize_vec3(raw.get("extents"), c["extents"])]
    nrm = sanitize_vec3(raw.get("normal"), c["normal"])
    ln = math.sqrt(nrm[0] ** 2 + nrm[1] ** 2 + nrm[2] ** 2)
    c["normal"] = [nrm[0] / ln, nrm[1] / ln, nrm[2] / ln] if ln > 1e-8 else [0.0, -1.0, 0.0]
    c["enabled"] = bool(raw.get("enabled", True))
    groups = raw.get("groups", ["*"])
    c["groups"] = [str(g) for g in groups if isinstance(g, str) and g] if isinstance(groups, list) and groups else ["*"]
    return c


def sanitize_state(raw: Any) -> Dict[str, Any]:
    state = default_state()
    if not isinstance(raw, dict):
        return state
    g_raw = raw.get("global", {})
    if isinstance(g_raw, dict):
        gs = state["global"]
        gs["enabled"] = bool(g_raw.get("enabled", gs["enabled"]))
        sm = str(g_raw.get("sync_mode", gs["sync_mode"]))
        gs["sync_mode"] = sm if sm in SYNC_MODES else "FAST_SINGLE_PASS"
        bk = str(g_raw.get("backend", gs["backend"]))
        if bk == "NUMPY_XPBD":
            bk = "AUTO"
        gs["backend"] = bk if bk in SOLVER_BACKENDS else "AUTO"
        gs["pause_drag_recoil"] = bool(g_raw.get("pause_drag_recoil", gs["pause_drag_recoil"]))
        gs["preview_guard_enabled"] = bool(g_raw.get("preview_guard_enabled", gs["preview_guard_enabled"]))
        pg_mode = str(g_raw.get("preview_guard_subsurf_mode", gs["preview_guard_subsurf_mode"]))
        gs["preview_guard_subsurf_mode"] = pg_mode if pg_mode in PREVIEW_GUARD_SUBSURF_MODES else "DROP_1"
        gs["preview_guard_pause_art_normal"] = bool(
            g_raw.get("preview_guard_pause_art_normal", gs["preview_guard_pause_art_normal"])
        )
        gs["reset_frame"] = clamp_int(g_raw.get("reset_frame"), -100000, 100000, gs["reset_frame"])
        gs["gravity"] = sanitize_vec3(g_raw.get("gravity"), gs["gravity"])
        gs["wind_dir"] = sanitize_vec3(g_raw.get("wind_dir"), gs["wind_dir"])
        gs["wind_strength"] = clamp_float(g_raw.get("wind_strength"), 0.0, 30.0, gs["wind_strength"])
        gs["wind_turbulence"] = clamp_float(g_raw.get("wind_turbulence"), 0.0, 2.0, gs["wind_turbulence"])
        gs["wind_freq"] = clamp_float(g_raw.get("wind_freq"), 0.05, 10.0, gs["wind_freq"])
        gs["overlay_enabled"] = bool(g_raw.get("overlay_enabled", gs["overlay_enabled"]))
        gs["overlay_colliders"] = bool(g_raw.get("overlay_colliders", gs["overlay_colliders"]))
        gs["overlay_chains"] = bool(g_raw.get("overlay_chains", gs["overlay_chains"]))
        gs["overlay_links"] = bool(g_raw.get("overlay_links", gs["overlay_links"]))
        gs["overlay_soft_tissue"] = bool(g_raw.get("overlay_soft_tissue", gs["overlay_soft_tissue"]))
        gs["overlay_alpha"] = clamp_float(g_raw.get("overlay_alpha"), 0.05, 1.0, gs["overlay_alpha"])

    seen_names = set()
    for item in raw.get("groups", []) if isinstance(raw.get("groups"), list) else []:
        if not isinstance(item, dict):
            continue
        grp = sanitize_group(item)
        base = grp["name"]
        idx = 2
        while grp["name"] in seen_names:
            grp["name"] = f"{base}_{idx}"
            idx += 1
        seen_names.add(grp["name"])
        state["groups"].append(grp)

    seen_cids = set()
    for i, item in enumerate(raw.get("colliders", []) if isinstance(raw.get("colliders"), list) else []):
        if not isinstance(item, dict):
            continue
        col = sanitize_collider(item, i)
        base_id = col["id"]
        idx = 2
        while col["id"] in seen_cids:
            col["id"] = f"{base_id}_{idx}"
            idx += 1
        seen_cids.add(col["id"])
        state["colliders"].append(col)

    for item in raw.get("mesh_colliders", []) if isinstance(raw.get("mesh_colliders"), list) else []:
        if isinstance(item, dict) and isinstance(item.get("object"), str) and item["object"]:
            groups = item.get("groups", ["*"])
            state["mesh_colliders"].append({
                "object": item["object"],
                "margin": clamp_float(item.get("margin"), 0.0, 0.1, 0.005),
                "enabled": bool(item.get("enabled", True)),
                "groups": [str(g) for g in groups if isinstance(g, str) and g] if isinstance(groups, list) and groups else ["*"],
            })

    for item in raw.get("bakes", []) if isinstance(raw.get("bakes"), list) else []:
        if isinstance(item, dict) and isinstance(item.get("action"), str) and isinstance(item.get("track"), str):
            state["bakes"].append(copy.deepcopy(item))

    return state


def read_state(rig) -> Dict[str, Any]:
    raw_str = rig.get(STATE_KEY) if rig is not None else None
    if not isinstance(raw_str, str) or not raw_str.strip():
        return default_state()
    try:
        parsed = json.loads(raw_str)
    except ValueError:
        return default_state()
    return sanitize_state(parsed)


def has_state(rig) -> bool:
    return rig is not None and isinstance(rig.get(STATE_KEY), str) and bool(rig.get(STATE_KEY))


def read_state_cached(rig) -> Dict[str, Any]:
    """Read-only zero-parse cached state lookup for UI draw, GPU overlay, timers, and runtime hot paths."""
    if rig is None:
        return default_state()
    raw_str = rig.get(STATE_KEY)
    if not isinstance(raw_str, str) or not raw_str:
        return default_state()
    uid = getattr(rig, "session_uid", id(rig))
    hit = _STATE_READ_CACHE.get(uid)
    if hit is not None and hit[0] == raw_str:
        return hit[1]
    st = read_state(rig)
    if len(_STATE_READ_CACHE) > 64:
        _STATE_READ_CACHE.clear()
    _STATE_READ_CACHE[uid] = (raw_str, st)
    return st


def clear_read_cache(rig=None) -> None:
    if rig is None:
        _STATE_READ_CACHE.clear()
    else:
        _STATE_READ_CACHE.pop(getattr(rig, "session_uid", id(rig)), None)


def write_state(rig, state: Dict[str, Any]) -> Dict[str, Any]:
    clean = sanitize_state(state)
    encoded = json.dumps(clean, ensure_ascii=False, allow_nan=False)
    rig[STATE_KEY] = encoded
    uid = getattr(rig, "session_uid", id(rig))
    _STATE_READ_CACHE[uid] = (encoded, copy.deepcopy(clean))
    return clean


def state_digest(state: Dict[str, Any]) -> str:
    """Stable hash of physics simulation parameters (excludes UI overlay, preview guard & bake records)."""
    payload = {
        "global": {
            k: v
            for k, v in state.get("global", {}).items()
            if not k.startswith(("overlay_", "preview_guard_"))
        },
        "groups": state.get("groups", []),
        "colliders": state.get("colliders", []),
        "mesh_colliders": state.get("mesh_colliders", []),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def find_group(state: Dict[str, Any], name: str) -> Tuple[int, Dict[str, Any] | None]:
    for idx, grp in enumerate(state.get("groups", [])):
        if grp.get("name") == name:
            return idx, grp
    return -1, None
