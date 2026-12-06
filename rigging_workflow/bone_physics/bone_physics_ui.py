# SPDX-License-Identifier: GPL-3.0-or-later
"""Two-tier (Daily / Advanced) Blender 5.3 Bone Physics UI integrated into R·绑定."""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

import bpy
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    StringProperty,
)

from . import bake, native_bridge, presets, preview_guard, rig_bridge, runtime, schema, solver, topology

OPTIONS = "rigging_bone_physics_ui_v1"
_REGISTERED: List[Any] = []
_SYNCING: bool = False
_PRESET_ENUM_CACHE: List[Tuple[str, str, str]] = []
_TEMPLATE_ENUM_CACHE: List[Tuple[str, str, str]] = []


def _target_rig(context):
    from .. import workflow_navigation as nav

    rig, _warn = nav.current_target(context)
    if rig is not None and rig.type == "ARMATURE":
        return rig
    act = getattr(context, "active_object", None)
    if act is not None and act.type == "ARMATURE":
        return act
    return None


def _is_advanced(context) -> bool:
    from .. import workflow_navigation as nav

    opts = nav.options(context)
    return bool(opts and opts.level != "DAILY")


def _preset_items(_self, _context):
    global _PRESET_ENUM_CACHE
    _PRESET_ENUM_CACHE = presets.enum_items()
    return _PRESET_ENUM_CACHE


def _template_items(_self, _context):
    global _TEMPLATE_ENUM_CACHE
    _TEMPLATE_ENUM_CACHE = presets.template_enum_items()
    return _TEMPLATE_ENUM_CACHE


def _group_items(self, context):
    rig = _target_rig(context)
    if rig is None or not schema.has_state(rig):
        return [("__NONE__", "（暂无分组）", "请先新建分组或一键接管当前骨架")]
    state = schema.read_state_cached(rig)
    items = []
    kind_labels = {
        "HAIR_CHAIN": "发束",
        "SKIRT_CAPE": "裙摆",
        "SOFT_TISSUE": "软组织",
        "ACCESSORY_TAIL": "挂饰",
    }
    for g in state.get("groups", []):
        tag = kind_labels.get(g["kind"], g["kind"])
        suffix = " [已烘焙]" if g.get("baked_muted") else ("" if g.get("enabled", True) else " [停用]")
        items.append((g["name"], f"{g['name']}（{tag} · {len(g['bones'])}骨）{suffix}", g.get("preset_id", "")))
    return items or [("__NONE__", "（暂无分组）", "")]


def _collider_items(self, context):
    rig = _target_rig(context)
    if rig is None or not schema.has_state(rig):
        return [("__NONE__", "（暂无碰撞体）", "")]
    state = schema.read_state_cached(rig)
    shape_labels = {"SPHERE": "球体", "CAPSULE": "胶囊", "BOX": "方盒", "PLANE": "平面"}
    items = []
    for c in state.get("colliders", []):
        st = shape_labels.get(c["shape"], c["shape"])
        en = "" if c.get("enabled", True) else " [关]"
        items.append((c["id"], f"{c['name']}（{st} · {c['bone'] or '根'}）{en}", c["id"]))
    return items or [("__NONE__", "（暂无碰撞体）", "")]


def _tag_redraw() -> None:
    try:
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()
    except Exception:
        pass


def sync_ui_from_rig(context, rig=None) -> None:
    """Pull JSON state from active rig into Scene PropertyGroup for live sliders."""
    global _SYNCING
    if _SYNCING or context is None or context.scene is None:
        return
    props = getattr(context.scene, OPTIONS, None)
    if props is None:
        return
    if rig is None:
        rig = _target_rig(context)
    if rig is None or not schema.has_state(rig):
        return

    _SYNCING = True
    try:
        state = schema.read_state_cached(rig)
        gs = state["global"]
        props.global_enabled = bool(gs["enabled"])
        props.sync_mode = gs["sync_mode"]
        props.solver_backend = gs.get("backend", "AUTO")
        props.pause_drag_recoil = bool(gs["pause_drag_recoil"])
        props.preview_guard_enabled = bool(gs.get("preview_guard_enabled", False))
        props.preview_guard_subsurf_mode = gs.get("preview_guard_subsurf_mode", "DROP_1")
        props.preview_guard_pause_art_normal = bool(gs.get("preview_guard_pause_art_normal", True))
        props.reset_frame = int(gs["reset_frame"])
        props.gravity = tuple(gs["gravity"])
        props.wind_dir = tuple(gs["wind_dir"])
        props.wind_strength = float(gs["wind_strength"])
        props.wind_turbulence = float(gs["wind_turbulence"])
        props.wind_freq = float(gs["wind_freq"])
        props.overlay_enabled = bool(gs["overlay_enabled"])
        props.overlay_colliders = bool(gs["overlay_colliders"])
        props.overlay_chains = bool(gs["overlay_chains"])
        props.overlay_links = bool(gs["overlay_links"])
        props.overlay_soft_tissue = bool(gs["overlay_soft_tissue"])
        props.overlay_alpha = float(gs["overlay_alpha"])

        groups = state.get("groups", [])
        if groups:
            gnames = [g["name"] for g in groups]
            gname = props.active_group if props.active_group in gnames else gnames[0]
            if props.active_group != gname:
                props.active_group = gname
            _, grp = schema.find_group(state, gname)
            if grp is not None:
                p = grp["params"]
                props.grp_enabled = bool(grp["enabled"])
                props.grp_mix = float(p["mix"])
                props.grp_stiffness = float(p["stiffness"])
                props.grp_damping = float(p["damping"])
                props.grp_gravity_scale = float(p["gravity_scale"])
                props.grp_wind_scale = float(p["wind_scale"])
                props.grp_collision_enabled = bool(p["collision_enabled"])
                props.grp_self_collision_enabled = bool(p["self_collision_enabled"])
                props.grp_substeps = int(p["substeps"])
                props.grp_bone_radius = float(p["bone_radius"])
                props.grp_max_angle_deg = float(p["max_angle_deg"])
                br = grp["bridge"]
                props.bridge_settings_bone = br["settings_bone"]
                props.bridge_enable_prop = br["enable_prop"]
                props.bridge_mix_prop = br["mix_prop"]

                if grp["kind"] == "SOFT_TISSUE":
                    props.st_freq_x = float(p["freq_x"])
                    props.st_freq_y = float(p["freq_y"])
                    props.st_freq_z = float(p["freq_z"])
                    props.st_damping_ratio = float(p["damping_ratio"])
                    props.st_rot_inertia = float(p["rot_inertia"])
                    props.st_gravity_sag = float(p["gravity_sag"])
                    props.st_max_disp = (float(p["max_disp_x"]), float(p["max_disp_y"]), float(p["max_disp_z"]))
                    props.st_squash_stretch = float(p["squash_stretch"])
                    props.st_max_stretch = float(p["max_stretch"])
                    props.st_max_squish = float(p["max_squish"])
                    props.st_volume_preserve = bool(p["volume_preserve"])
                    props.st_immobile = float(p["immobile"])
                    props.st_collider_push = float(p["collider_push"])
                else:
                    props.ch_angle_stiffness = float(p["angle_stiffness"])
                    props.ch_gravity_falloff = float(p["gravity_falloff"])
                    props.ch_stretch_stiffness = float(p["stretch_stiffness"])
                    props.ch_world_inertia = float(p["world_inertia"])
                    props.ch_local_inertia = float(p["local_inertia"])
                    props.ch_world_damping_loc = float(p["world_damping_loc"])
                    props.ch_world_damping_rot = float(p["world_damping_rot"])
                    props.ch_max_world_speed = float(p["max_world_speed"])
                    props.ch_backstop_enabled = bool(p["backstop_enabled"])
                    props.ch_backstop_distance = float(p["backstop_distance"])
                    props.ch_backstop_radius = float(p["backstop_radius"])
                    props.ch_lateral_links_enabled = bool(p["lateral_links_enabled"])
                    props.ch_lateral_stiffness = float(p["lateral_stiffness"])
                    props.ch_lateral_max_stretch = float(p["lateral_max_stretch"])
                    props.ch_lateral_max_distance = float(p["lateral_max_distance"])
                    props.ch_collision_friction = float(p["collision_friction"])
                    props.ch_collision_margin = float(p["collision_margin"])
                    props.ch_self_col_scale = float(p["self_collision_radius_scale"])
                    props.curve_stiffness = tuple(p["stiffness_curve"])
                    props.curve_damping = tuple(p["damping_curve"])
                    props.curve_gravity = tuple(p["gravity_curve"])
                    props.curve_radius = tuple(p["radius_curve"])
                    props.curve_angle = tuple(p["angle_limit_curve"])

        cols = state.get("colliders", [])
        if cols:
            cids = [c["id"] for c in cols]
            cid = props.active_collider_id if props.active_collider_id in cids else cids[0]
            if props.active_collider_id != cid:
                props.active_collider_id = cid
            col = next((c for c in cols if c["id"] == cid), None)
            if col is not None:
                props.col_name = col["name"]
                props.col_shape = col["shape"]
                props.col_bone = col["bone"]
                props.col_enabled = bool(col["enabled"])
                props.col_head_offset = tuple(col["head_offset"])
                props.col_tail_offset = tuple(col["tail_offset"])
                props.col_radius = float(col["radius"])
                props.col_extents = tuple(col["extents"])
                props.col_normal = tuple(col["normal"])
    finally:
        _SYNCING = False


def _push_global(props, context) -> None:
    if _SYNCING:
        return
    rig = _target_rig(context)
    if rig is None or not schema.has_state(rig):
        return
    state = schema.read_state(rig)
    gs = state["global"]
    gs["enabled"] = bool(props.global_enabled)
    gs["sync_mode"] = props.sync_mode
    gs["backend"] = props.solver_backend
    gs["pause_drag_recoil"] = bool(props.pause_drag_recoil)
    gs["preview_guard_enabled"] = bool(props.preview_guard_enabled)
    gs["preview_guard_subsurf_mode"] = props.preview_guard_subsurf_mode
    gs["preview_guard_pause_art_normal"] = bool(props.preview_guard_pause_art_normal)
    gs["reset_frame"] = int(props.reset_frame)
    gs["gravity"] = list(props.gravity)
    gs["wind_dir"] = list(props.wind_dir)
    gs["wind_strength"] = float(props.wind_strength)
    gs["wind_turbulence"] = float(props.wind_turbulence)
    gs["wind_freq"] = float(props.wind_freq)
    gs["overlay_enabled"] = bool(props.overlay_enabled)
    gs["overlay_colliders"] = bool(props.overlay_colliders)
    gs["overlay_chains"] = bool(props.overlay_chains)
    gs["overlay_links"] = bool(props.overlay_links)
    gs["overlay_soft_tissue"] = bool(props.overlay_soft_tissue)
    gs["overlay_alpha"] = float(props.overlay_alpha)
    schema.write_state(rig, state)
    is_playing = bool(getattr(getattr(context, "screen", None), "is_animation_playing", False))
    if not gs["enabled"] or not gs["preview_guard_enabled"]:
        preview_guard.release(force_all=True)
    elif preview_guard.is_engaged() or is_playing:
        # Immediately engage or re-apply updated sub-options (e.g. KEEP or pause_art_normal) during live playback
        preview_guard.release(force_all=True)
        preview_guard.engage(context.scene, [rig], reason="playback")
    _tag_redraw()


def _push_group(props, context) -> None:
    if _SYNCING:
        return
    rig = _target_rig(context)
    if rig is None or not schema.has_state(rig):
        return
    state = schema.read_state(rig)
    idx, grp = schema.find_group(state, props.active_group)
    if grp is None:
        return
    grp["enabled"] = bool(props.grp_enabled)
    p = grp["params"]
    p["mix"] = float(props.grp_mix)
    p["stiffness"] = float(props.grp_stiffness)
    p["damping"] = float(props.grp_damping)
    p["gravity_scale"] = float(props.grp_gravity_scale)
    p["wind_scale"] = float(props.grp_wind_scale)
    p["collision_enabled"] = bool(props.grp_collision_enabled)
    p["self_collision_enabled"] = bool(props.grp_self_collision_enabled)
    p["substeps"] = int(props.grp_substeps)
    p["bone_radius"] = float(props.grp_bone_radius)
    p["max_angle_deg"] = float(props.grp_max_angle_deg)
    grp["bridge"]["settings_bone"] = props.bridge_settings_bone
    grp["bridge"]["enable_prop"] = props.bridge_enable_prop
    grp["bridge"]["mix_prop"] = props.bridge_mix_prop

    if grp["kind"] == "SOFT_TISSUE":
        p["freq_x"] = float(props.st_freq_x)
        p["freq_y"] = float(props.st_freq_y)
        p["freq_z"] = float(props.st_freq_z)
        p["damping_ratio"] = float(props.st_damping_ratio)
        p["rot_inertia"] = float(props.st_rot_inertia)
        p["gravity_sag"] = float(props.st_gravity_sag)
        p["max_disp_x"] = float(props.st_max_disp[0])
        p["max_disp_y"] = float(props.st_max_disp[1])
        p["max_disp_z"] = float(props.st_max_disp[2])
        p["squash_stretch"] = float(props.st_squash_stretch)
        p["max_stretch"] = float(props.st_max_stretch)
        p["max_squish"] = float(props.st_max_squish)
        p["volume_preserve"] = bool(props.st_volume_preserve)
        p["immobile"] = float(props.st_immobile)
        p["collider_push"] = float(props.st_collider_push)
    else:
        p["angle_stiffness"] = float(props.ch_angle_stiffness)
        p["gravity_falloff"] = float(props.ch_gravity_falloff)
        p["stretch_stiffness"] = float(props.ch_stretch_stiffness)
        p["world_inertia"] = float(props.ch_world_inertia)
        p["local_inertia"] = float(props.ch_local_inertia)
        p["world_damping_loc"] = float(props.ch_world_damping_loc)
        p["world_damping_rot"] = float(props.ch_world_damping_rot)
        p["max_world_speed"] = float(props.ch_max_world_speed)
        p["backstop_enabled"] = bool(props.ch_backstop_enabled)
        p["backstop_distance"] = float(props.ch_backstop_distance)
        p["backstop_radius"] = float(props.ch_backstop_radius)
        p["lateral_links_enabled"] = bool(props.ch_lateral_links_enabled)
        p["lateral_stiffness"] = float(props.ch_lateral_stiffness)
        p["lateral_max_stretch"] = float(props.ch_lateral_max_stretch)
        p["lateral_max_distance"] = float(props.ch_lateral_max_distance)
        p["collision_friction"] = float(props.ch_collision_friction)
        p["collision_margin"] = float(props.ch_collision_margin)
        p["self_collision_radius_scale"] = float(props.ch_self_col_scale)
        p["stiffness_curve"] = list(props.curve_stiffness)
        p["damping_curve"] = list(props.curve_damping)
        p["gravity_curve"] = list(props.curve_gravity)
        p["radius_curve"] = list(props.curve_radius)
        p["angle_limit_curve"] = list(props.curve_angle)

    state["groups"][idx] = schema.sanitize_group(grp)
    schema.write_state(rig, state)
    _tag_redraw()


def _push_collider(props, context) -> None:
    if _SYNCING:
        return
    rig = _target_rig(context)
    if rig is None or not schema.has_state(rig):
        return
    state = schema.read_state(rig)
    for idx, col in enumerate(state.get("colliders", [])):
        if col["id"] == props.active_collider_id:
            col["name"] = props.col_name or col["id"]
            col["shape"] = props.col_shape
            col["bone"] = props.col_bone
            col["enabled"] = bool(props.col_enabled)
            col["head_offset"] = list(props.col_head_offset)
            col["tail_offset"] = list(props.col_tail_offset)
            col["radius"] = float(props.col_radius)
            col["extents"] = list(props.col_extents)
            col["normal"] = list(props.col_normal)
            state["colliders"][idx] = schema.sanitize_collider(col, idx)
            schema.write_state(rig, state)
            _tag_redraw()
            break


def _on_group_select(props, context) -> None:
    if not _SYNCING:
        sync_ui_from_rig(context)


def _on_collider_select(props, context) -> None:
    if not _SYNCING:
        sync_ui_from_rig(context)
        _tag_redraw()


class BP_UI_Options(bpy.types.PropertyGroup):
    # Global controls
    global_enabled: BoolProperty(name="启用骨骼物理", default=True, update=_push_global)
    sync_mode: EnumProperty(
        name="同步模式",
        items=(
            ("FAST_SINGLE_PASS", "单遍流畅", "单次依赖图刷新，高帧率优先（默认）"),
            ("EXACT", "精确同步", "零 1 帧滞后，适合精调防穿模；烘焙始终走精确模式"),
        ),
        default="FAST_SINGLE_PASS",
        update=_push_global,
    )
    pause_drag_recoil: BoolProperty(
        name="暂停拖骨回弹",
        description="时间轴暂停时，拖动头部/身体控制骨局部唤醒对应物理组实时回弹（静稳后自动休眠）",
        default=False,
        update=_push_global,
    )
    preview_guard_enabled: BoolProperty(
        name="预览护航",
        description="默认关闭；开启后仅在播放与拖骨期间临时降档视口细分/暂歇着色法向场，停播、松手、保存、烘焙与渲染自动还原",
        default=False,
        update=_push_global,
    )
    preview_guard_subsurf_mode: EnumProperty(
        name="细分护航",
        items=(
            ("DROP_1", "降 1 级", "播放/拖骨期把视口细分临时降低 1 级（默认），停播立刻还原"),
            ("DISABLE", "暂关细分", "播放/拖骨期临时关闭视口细分换取最高流畅度，停播立刻还原"),
            ("KEEP", "保持细分", "播放/拖骨期不调整视口细分等级"),
        ),
        default="DROP_1",
        update=_push_global,
    )
    preview_guard_pause_art_normal: BoolProperty(
        name="暂歇法向场",
        description="开启预览护航时，播放与拖骨期临时暂歇三渲二艺术法向场几何节点，停播与渲染 100% 自动还原",
        default=True,
        update=_push_global,
    )
    solver_backend: EnumProperty(
        name="解算内核",
        items=(
            ("AUTO", "自动（优先原生 C）", "有原生 C 动态库时自动启用极速解算，缺库自动回退优化版纯 NumPy"),
            ("NATIVE_C_XPBD", "原生 C 加速核", "显式优先调用编译后的原生 C 核，缺库自动回退纯 NumPy"),
            ("NUMPY_ONLY", "仅纯 NumPy", "强制使用纯 Python/NumPy 矢量化内核（用于兼容对照或排查）"),
        ),
        default="AUTO",
        update=_push_global,
    )
    reset_frame: IntProperty(name="复位帧", default=1, update=_push_global)
    gravity: FloatVectorProperty(name="重力", size=3, default=(0.0, 0.0, -9.81), update=_push_global)
    wind_dir: FloatVectorProperty(name="风向", size=3, default=(1.0, 0.0, 0.0), update=_push_global)
    wind_strength: FloatProperty(name="风力强度", default=0.0, min=0.0, max=30.0, update=_push_global)
    wind_turbulence: FloatProperty(name="阵风扰动", default=0.35, min=0.0, max=2.0, update=_push_global)
    wind_freq: FloatProperty(name="风频", default=1.6, min=0.05, max=10.0, update=_push_global)

    # Overlay controls
    overlay_enabled: BoolProperty(name="视口线框叠层", default=False, update=_push_global)
    overlay_colliders: BoolProperty(name="碰撞体", default=True, update=_push_global)
    overlay_chains: BoolProperty(name="骨链包络", default=True, update=_push_global)
    overlay_links: BoolProperty(name="横向连杆", default=True, update=_push_global)
    overlay_soft_tissue: BoolProperty(name="软组织区", default=True, update=_push_global)
    overlay_alpha: FloatProperty(name="叠层透明度", default=0.65, min=0.05, max=1.0, update=_push_global)

    # Group selection & creation
    active_group: EnumProperty(name="物理分组", items=_group_items, update=_on_group_select)
    template_id: EnumProperty(name="整角色模板", items=_template_items)
    preset_id: EnumProperty(name="套用预设", items=_preset_items)
    new_group_name: StringProperty(name="分组名", default="新物理组", maxlen=48)
    custom_preset_id: StringProperty(name="自定义预设编号", default="my_preset", maxlen=48)
    custom_preset_label: StringProperty(name="预设显示名", default="自定义物理预设", maxlen=64)
    custom_template_id: StringProperty(name="模板编号", default="mu_female_custom", maxlen=48)
    custom_template_label: StringProperty(name="模板显示名", default="MU女性自定义模板", maxlen=64)
    custom_template_state: EnumProperty(
        name="着装状态",
        items=(
            ("bare", "素模裸态", "无承托裸态素模参数"),
            ("underwear", "内衣承托", "穿着内衣裤或泳装时的承托参数"),
            ("clothed", "穿着服装", "穿着常规外衣与裤裙时的约束参数"),
        ),
        default="bare",
    )
    preset_file_path: StringProperty(name="预设 JSON 路径", subtype="FILE_PATH")

    # Group Daily parameters
    grp_enabled: BoolProperty(name="启用分组", default=True, update=_push_group)
    grp_mix: FloatProperty(name="混合强度", default=1.0, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    grp_stiffness: FloatProperty(name="刚度", default=0.32, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    grp_damping: FloatProperty(name="阻尼", default=0.16, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    grp_gravity_scale: FloatProperty(name="重力倍率", default=1.0, min=0.0, max=3.0, update=_push_group)
    grp_wind_scale: FloatProperty(name="受风倍率", default=0.6, min=0.0, max=3.0, update=_push_group)
    grp_collision_enabled: BoolProperty(name="解析碰撞", default=True, update=_push_group)
    grp_self_collision_enabled: BoolProperty(name="链间自碰撞", default=False, update=_push_group)
    grp_substeps: IntProperty(name="子步数", default=4, min=1, max=8, update=_push_group)
    grp_bone_radius: FloatProperty(name="碰撞半径(m)", default=0.014, min=0.001, max=0.2, precision=4, update=_push_group)
    grp_max_angle_deg: FloatProperty(name="最大摆角(°)", default=65.0, min=1.0, max=175.0, update=_push_group)

    # Chain Advanced parameters
    ch_angle_stiffness: FloatProperty(name="角度回复", default=0.28, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    ch_gravity_falloff: FloatProperty(name="重力垂坠放松", default=0.45, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    ch_stretch_stiffness: FloatProperty(name="骨长保持", default=0.98, min=0.2, max=1.0, subtype="FACTOR", update=_push_group)
    ch_world_inertia: FloatProperty(name="世界惯性", default=0.72, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    ch_local_inertia: FloatProperty(name="局部惯性", default=0.92, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    ch_world_damping_loc: FloatProperty(name="位移甩飞抑制", default=0.22, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    ch_world_damping_rot: FloatProperty(name="急转甩飞抑制", default=0.18, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    ch_max_world_speed: FloatProperty(name="瞬移限速(m/s)", default=8.0, min=0.5, max=50.0, update=_push_group)
    ch_backstop_enabled: BoolProperty(name="防沉面（Backstop）", default=False, update=_push_group)
    ch_backstop_distance: FloatProperty(name="防沉余量(m)", default=0.008, min=0.0, max=0.2, precision=4, update=_push_group)
    ch_backstop_radius: FloatProperty(name="防沉球径(m)", default=0.06, min=0.005, max=0.5, precision=4, update=_push_group)
    ch_lateral_links_enabled: BoolProperty(name="横向骨连杆防劈叉", default=False, update=_push_group)
    ch_lateral_stiffness: FloatProperty(name="连杆刚度", default=0.35, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    ch_lateral_max_stretch: FloatProperty(name="连杆最大拉伸比", default=1.35, min=1.0, max=2.5, update=_push_group)
    ch_lateral_max_distance: FloatProperty(name="自动连杆搜寻距(m)", default=0.085, min=0.005, max=0.5, precision=4, update=_push_group)
    ch_collision_friction: FloatProperty(name="碰撞滑动摩擦", default=0.28, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    ch_collision_margin: FloatProperty(name="碰撞外扩(m)", default=0.003, min=0.0, max=0.05, precision=4, update=_push_group)
    ch_self_col_scale: FloatProperty(name="自碰撞半径倍率", default=0.9, min=0.3, max=2.5, update=_push_group)

    # 4-point root->tip gradient curves
    curve_stiffness: FloatVectorProperty(name="刚度渐变(根→梢)", size=4, default=(1.0, 0.75, 0.48, 0.25), min=0.0, max=2.0, update=_push_group)
    curve_damping: FloatVectorProperty(name="阻尼渐变(根→梢)", size=4, default=(0.9, 1.0, 1.05, 1.15), min=0.0, max=2.0, update=_push_group)
    curve_gravity: FloatVectorProperty(name="重力渐变(根→梢)", size=4, default=(0.6, 0.9, 1.0, 1.1), min=0.0, max=2.0, update=_push_group)
    curve_radius: FloatVectorProperty(name="半径渐变(根→梢)", size=4, default=(1.0, 1.0, 0.9, 0.75), min=0.1, max=2.5, update=_push_group)
    curve_angle: FloatVectorProperty(name="摆角渐变(根→梢)", size=4, default=(0.65, 0.85, 1.0, 1.15), min=0.1, max=2.0, update=_push_group)

    # Soft-Tissue 6-DoF Advanced parameters
    st_freq_x: FloatProperty(name="横向频率(Hz)", default=2.8, min=0.3, max=18.0, update=_push_group)
    st_freq_y: FloatProperty(name="前后频率(Hz)", default=3.6, min=0.3, max=18.0, update=_push_group)
    st_freq_z: FloatProperty(name="上下频率(Hz)", default=3.4, min=0.3, max=18.0, update=_push_group)
    st_damping_ratio: FloatProperty(name="阻尼比", default=0.32, min=0.05, max=2.5, update=_push_group)
    st_rot_inertia: FloatProperty(name="旋转惯性", default=0.75, min=0.0, max=2.0, update=_push_group)
    st_gravity_sag: FloatProperty(name="重力下垂(m)", default=0.011, min=0.0, max=0.15, precision=4, update=_push_group)
    st_max_disp: FloatVectorProperty(name="最大位移(XYZ)", size=3, default=(0.022, 0.018, 0.028), min=0.001, max=0.2, precision=4, update=_push_group)
    st_squash_stretch: FloatProperty(name="挤压拉伸强度", default=0.55, min=0.0, max=1.5, update=_push_group)
    st_max_stretch: FloatProperty(name="最大拉长比", default=1.14, min=1.0, max=1.5, update=_push_group)
    st_max_squish: FloatProperty(name="最大压扁比", default=0.88, min=0.5, max=1.0, update=_push_group)
    st_volume_preserve: BoolProperty(name="精确体积守恒", default=True, update=_push_group)
    st_immobile: FloatProperty(name="根位移锚定", default=0.18, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)
    st_collider_push: FloatProperty(name="躯干防穿插力", default=0.85, min=0.0, max=1.0, subtype="FACTOR", update=_push_group)

    # Bridge
    bridge_settings_bone: StringProperty(name="设置控制骨", default="", update=_push_group)
    bridge_enable_prop: StringProperty(name="开关属性名", default="", update=_push_group)
    bridge_mix_prop: StringProperty(name="混合属性名", default="", update=_push_group)

    # Collider editor
    active_collider_id: EnumProperty(name="碰撞体", items=_collider_items, update=_on_collider_select)
    col_name: StringProperty(name="名称", default="", update=_push_collider)
    col_shape: EnumProperty(
        name="形状",
        items=(("CAPSULE", "胶囊", ""), ("SPHERE", "球体", ""), ("BOX", "方盒", ""), ("PLANE", "平面", "")),
        default="CAPSULE",
        update=_push_collider,
    )
    col_bone: StringProperty(name="绑定骨骼", default="", update=_push_collider)
    col_enabled: BoolProperty(name="启用碰撞体", default=True, update=_push_collider)
    col_head_offset: FloatVectorProperty(name="起点/中心偏移", size=3, default=(0.0, 0.0, 0.0), precision=4, update=_push_collider)
    col_tail_offset: FloatVectorProperty(name="终点偏移", size=3, default=(0.0, 0.12, 0.0), precision=4, update=_push_collider)
    col_radius: FloatProperty(name="半径(m)", default=0.06, min=0.002, max=2.0, precision=4, update=_push_collider)
    col_extents: FloatVectorProperty(name="半尺寸(XYZ)", size=3, default=(0.06, 0.06, 0.06), precision=4, update=_push_collider)
    col_normal: FloatVectorProperty(name="法向(XYZ)", size=3, default=(0.0, -1.0, 0.0), precision=3, update=_push_collider)

    # Bake controls
    bake_preroll: IntProperty(name="预卷帧数", default=12, min=0, max=120)
    bake_seamless_loop: BoolProperty(name="无缝循环", default=False)
    bake_loop_blend: IntProperty(name="循环过渡帧", default=6, min=0, max=60)


class BP_OT_AdoptRig(bpy.types.Operator):
    bl_idname = "rigging_bp.adopt_rig"
    bl_label = "一键接管当前骨架"
    bl_description = "自动识别头发骨链、胸臀软组织与身体碰撞体，并桥接现有 RigUI 开关"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            self.report({"ERROR"}, "请先激活一个本地角色骨架")
            return {"CANCELLED"}
        try:
            res = rig_bridge.adopt_rig_with_presets(rig, scene=context.scene)
            sync_ui_from_rig(context, rig)
            runtime.reset_rig_pose(rig)
            _tag_redraw()
            self.report(
                {"INFO"},
                f"已接管 {rig.name}：{len(res['groups_added'])} 个分组，{res['colliders_fitted']} 个解析碰撞体",
            )
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_AddGroupFromSelection(bpy.types.Operator):
    bl_idname = "rigging_bp.add_group_selected"
    bl_label = "按选中骨骼新建分组"
    bl_description = "以当前姿态模式下选中的骨骼（自动向下包含子骨）按所选预设创建物理分组"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            self.report({"ERROR"}, "请先激活目标骨架")
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        selected = [pb.name for pb in (context.selected_pose_bones or ())]
        if not selected:
            self.report({"ERROR"}, "请在姿态模式下至少选中一根起始骨骼")
            return {"CANCELLED"}
        preset = presets.get_preset(props.preset_id)
        bones = selected if preset["kind"] == "SOFT_TISSUE" else topology.expand_bone_chains(rig, selected, True)
        try:
            grp = rig_bridge.setup_group_from_preset(
                rig,
                props.new_group_name.strip() or preset["label"],
                props.preset_id,
                bones,
                auto_links=True,
                replace_existing=True,
            )
            props.active_group = grp["name"]
            sync_ui_from_rig(context, rig)
            runtime.invalidate_rig(rig)
            self.report({"INFO"}, f"已创建分组 {grp['name']}（{len(grp['bones'])} 骨）")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_ApplyPreset(bpy.types.Operator):
    bl_idname = "rigging_bp.apply_preset"
    bl_label = "套用预设到当前组"
    bl_description = "用下拉栏选中的预设覆盖当前分组的物理参数"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None or not schema.has_state(rig):
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        state = schema.read_state(rig)
        idx, grp = schema.find_group(state, props.active_group)
        if grp is None:
            return {"CANCELLED"}
        try:
            preset = presets.get_preset(props.preset_id)
            if (preset["kind"] == "SOFT_TISSUE") != (grp["kind"] == "SOFT_TISSUE"):
                self.report({"ERROR"}, "软组织预设与骨链预设不能跨类型直接覆盖")
                return {"CANCELLED"}
            state["groups"][idx] = presets.apply_preset_to_group(grp, props.preset_id)
            schema.write_state(rig, state)
            sync_ui_from_rig(context, rig)
            runtime.invalidate_rig(rig)
            self.report({"INFO"}, f"已套用预设：{preset['label']}")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_RemoveGroup(bpy.types.Operator):
    bl_idname = "rigging_bp.remove_group"
    bl_label = "删除当前分组"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None or not schema.has_state(rig):
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        state = schema.read_state(rig)
        idx, grp = schema.find_group(state, props.active_group)
        if grp is None:
            return {"CANCELLED"}
        state["groups"].pop(idx)
        schema.write_state(rig, state)
        runtime.reset_rig_pose(rig, state)
        sync_ui_from_rig(context, rig)
        _tag_redraw()
        return {"FINISHED"}


class BP_OT_ResetPose(bpy.types.Operator):
    bl_idname = "rigging_bp.reset_pose"
    bl_label = "清零复位"
    bl_description = "清空实时惯性与内存缓存，把所有物理骨恢复到干净静置姿态"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        runtime.reset_rig_pose(rig)
        rig.update_tag()
        _tag_redraw()
        self.report({"INFO"}, "已复位全部物理骨骼并清空内存缓存")
        return {"FINISHED"}


class BP_OT_RebuildLinks(bpy.types.Operator):
    bl_idname = "rigging_bp.rebuild_links"
    bl_label = "重建横向连杆"
    bl_description = "按当前搜寻间距自动在相邻发束或裙片骨链之间建立防劈叉横向约束"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None or not schema.has_state(rig):
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        state = schema.read_state(rig)
        idx, grp = schema.find_group(state, props.active_group)
        if grp is None or grp["kind"] == "SOFT_TISSUE":
            return {"CANCELLED"}
        links = topology.generate_lateral_links(
            rig,
            grp["bones"],
            pinned_bones=grp.get("pinned_bones", ()),
            max_distance=float(grp["params"].get("lateral_max_distance", 0.085)),
            closed_ring=(grp["kind"] == "SKIRT_CAPE"),
        )
        grp["lateral_links"] = links
        grp["params"]["lateral_links_enabled"] = bool(links)
        state["groups"][idx] = schema.sanitize_group(grp)
        schema.write_state(rig, state)
        sync_ui_from_rig(context, rig)
        runtime.invalidate_rig(rig)
        _tag_redraw()
        self.report({"INFO"}, f"已生成 {len(links)} 条横向防散开连杆")
        return {"FINISHED"}


class BP_OT_MirrorGroup(bpy.types.Operator):
    bl_idname = "rigging_bp.mirror_group"
    bl_label = "左右镜像参数"
    bl_description = "把当前分组参数同步到对应的左右对称分组"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        try:
            res = rig_bridge.mirror_group_parameters(rig, props.active_group)
            runtime.invalidate_rig(rig)
            self.report({"INFO"}, f"已将参数同步至对称分组：{res['target']}")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_SyncSameKindGroups(bpy.types.Operator):
    bl_idname = "rigging_bp.sync_same_kind"
    bl_label = "同步到同类型全组"
    bl_description = "将当前分组的物理参数批量复制到本骨架中全部同类型的物理分组"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None or not schema.has_state(rig):
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        state = schema.read_state(rig)
        _, src = schema.find_group(state, props.active_group)
        if src is None:
            return {"CANCELLED"}
        cnt = 0
        for i, g in enumerate(state["groups"]):
            if g["name"] != src["name"] and g["kind"] == src["kind"]:
                g["params"] = copy.deepcopy(src["params"])
                state["groups"][i] = schema.sanitize_group(g)
                cnt += 1
        schema.write_state(rig, state)
        runtime.invalidate_rig(rig)
        self.report({"INFO"}, f"已批量同步参数至 {cnt} 个同类型分组")
        return {"FINISHED"}


class BP_OT_AutoFitColliders(bpy.types.Operator):
    bl_idname = "rigging_bp.autofit_colliders"
    bl_label = "自动拟合身体碰撞体"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        state = schema.read_state(rig)
        cols = topology.auto_fit_colliders(rig, scene=context.scene, prefer_existing_shells=True)
        state["colliders"] = cols
        schema.write_state(rig, state)
        sync_ui_from_rig(context, rig)
        runtime.invalidate_rig(rig)
        _tag_redraw()
        self.report({"INFO"}, f"已自动拟合 {len(cols)} 个解析碰撞体")
        return {"FINISHED"}


class BP_OT_AddCollider(bpy.types.Operator):
    bl_idname = "rigging_bp.add_collider"
    bl_label = "新增碰撞体"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        state = schema.read_state(rig)
        bone_name = ""
        if context.active_pose_bone is not None:
            bone_name = context.active_pose_bone.name
        cid = f"col_{len(state['colliders']) + 1:02d}"
        col = schema.default_collider(cid, f"碰撞体-{bone_name or cid}", shape="CAPSULE", bone=bone_name)
        state["colliders"].append(col)
        schema.write_state(rig, state)
        props = getattr(context.scene, OPTIONS)
        props.active_collider_id = col["id"]
        sync_ui_from_rig(context, rig)
        _tag_redraw()
        return {"FINISHED"}


class BP_OT_RemoveCollider(bpy.types.Operator):
    bl_idname = "rigging_bp.remove_collider"
    bl_label = "删除碰撞体"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None or not schema.has_state(rig):
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        state = schema.read_state(rig)
        state["colliders"] = [c for c in state["colliders"] if c["id"] != props.active_collider_id]
        schema.write_state(rig, state)
        sync_ui_from_rig(context, rig)
        _tag_redraw()
        return {"FINISHED"}


class BP_OT_MirrorCollider(bpy.types.Operator):
    bl_idname = "rigging_bp.mirror_collider"
    bl_label = "镜像碰撞体(.L/.R)"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        try:
            res = rig_bridge.mirror_collider(rig, props.active_collider_id)
            sync_ui_from_rig(context, rig)
            _tag_redraw()
            self.report({"INFO"}, f"已生成镜像碰撞体：{res['mirrored_id']}（绑定 {res['bone']}）")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_SaveUserPreset(bpy.types.Operator):
    bl_idname = "rigging_bp.save_preset"
    bl_label = "保存为自定义预设"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None or not schema.has_state(rig):
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        state = schema.read_state(rig)
        _, grp = schema.find_group(state, props.active_group)
        if grp is None:
            return {"CANCELLED"}
        try:
            fp = bpy.path.abspath(props.preset_file_path) if props.preset_file_path.strip() else None
            path = presets.save_user_preset(
                props.custom_preset_id,
                props.custom_preset_label,
                grp,
                filepath=fp,
            )
            self.report({"INFO"}, f"已保存自定义预设：{path}")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_ApplyTemplate(bpy.types.Operator):
    bl_idname = "rigging_bp.apply_template"
    bl_label = "套用整角色物理模板"
    bl_description = "按模板一键配置或切换当前骨架的头发与软组织参数（支持素模裸态 / 内衣承托 / 穿着服装快速切换）"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            self.report({"ERROR"}, "请先激活一个本地角色骨架")
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        if not props.template_id or props.template_id == "__NONE__":
            self.report({"ERROR"}, "当前没有可用的整角色物理模板")
            return {"CANCELLED"}
        try:
            res = rig_bridge.apply_rig_template(rig, props.template_id, scene=context.scene, adopt_if_missing=True)
            sync_ui_from_rig(context, rig)
            runtime.reset_rig_pose(rig)
            _tag_redraw()
            self.report(
                {"INFO"},
                f"已套用模板「{res['template_label']}」：更新 {len(res['updated_groups'])} 个分组",
            )
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_SaveRigTemplate(bpy.types.Operator):
    bl_idname = "rigging_bp.save_template"
    bl_label = "保存为整角色物理模板"
    bl_description = "把当前骨架的全部物理分组参数与全局设置保存为跨角色可复用的整角色 JSON 模板"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None or not schema.has_state(rig):
            self.report({"ERROR"}, "当前骨架尚未配置骨骼物理")
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        try:
            path = presets.save_rig_template(
                props.custom_template_id,
                props.custom_template_label,
                rig,
                clothing_state=props.custom_template_state,
            )
            self.report({"INFO"}, f"已保存整角色物理模板：{path}")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_LoadPresetFile(bpy.types.Operator):
    bl_idname = "rigging_bp.load_preset_file"
    bl_label = "从 JSON 文件加载预设"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None or not schema.has_state(rig):
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        state = schema.read_state(rig)
        idx, grp = schema.find_group(state, props.active_group)
        if grp is None:
            return {"CANCELLED"}
        try:
            data = presets.load_preset_file(bpy.path.abspath(props.preset_file_path))
            if (data["kind"] == "SOFT_TISSUE") != (grp["kind"] == "SOFT_TISSUE"):
                self.report({"ERROR"}, "JSON 预设类型与当前分组不匹配")
                return {"CANCELLED"}
            grp["preset_id"] = data.get("id", "custom")
            grp["params"].update(data["params"])
            state["groups"][idx] = schema.sanitize_group(grp)
            schema.write_state(rig, state)
            sync_ui_from_rig(context, rig)
            runtime.invalidate_rig(rig)
            self.report({"INFO"}, f"已加载预设：{data.get('label', data.get('id'))}")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_BakeNLA(bpy.types.Operator):
    bl_idname = "rigging_bp.bake_nla"
    bl_label = "一键烘焙到独立 NLA 轨"
    bl_description = "非破坏烘焙所有启用的物理组到独立 Action/NLA 轨道，保留原基础动作并自动静默实时解算"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        props = getattr(context.scene, OPTIONS)
        try:
            res = bake.bake_to_nla(
                rig,
                scene=context.scene,
                preroll=int(props.bake_preroll),
                seamless_loop=bool(props.bake_seamless_loop),
                loop_blend_frames=int(props.bake_loop_blend),
            )
            sync_ui_from_rig(context, rig)
            self.report(
                {"INFO"},
                f"烘焙完成：{res['action']}（{res['bone_count']} 骨，{res['frame_start']}-{res['frame_end']} 帧），实时解算已自动静默",
            )
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_UnbakeNLA(bpy.types.Operator):
    bl_idname = "rigging_bp.unbake_nla"
    bl_label = "取消烘焙恢复实时"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        try:
            res = bake.unbake_nla(rig)
            sync_ui_from_rig(context, rig)
            self.report({"INFO"}, f"已清理 {len(res['removed_tracks'])} 条物理 NLA 轨并恢复实时预览")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_ExportMergedCopy(bpy.types.Operator):
    bl_idname = "rigging_bp.export_merged_copy"
    bl_label = "生成 FBX 合并烘焙副本"
    bl_description = "复制一份仅含合并视觉关键帧的独立骨架副本供导出 FBX / 游戏引擎，不破坏原工程"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        try:
            res = bake.create_export_copy(rig, scene=context.scene)
            self.report({"INFO"}, f"已生成导出副本：{res['export_rig']}（{res['baked_bones']} 根形变骨）")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class BP_OT_OptimizeSubsurf(bpy.types.Operator):
    bl_idname = "rigging_bp.optimize_subsurf"
    bl_label = "修复细分顺序并提速视口"
    bl_description = "把排在骨架前的细分移到末尾并关闭视口限制曲面，保持渲染细分等级不变"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        res = rig_bridge.optimize_viewport_subsurf(rig, scene=context.scene)
        self.report(
            {"INFO"},
            f"重排 {len(res['reordered_meshes'])} 个网格，优化 {len(res['limit_surface_disabled'])} 个视口细分",
        )
        return {"FINISHED"}


class BP_OT_CleanupLegacy(bpy.types.Operator):
    bl_idname = "rigging_bp.cleanup_legacy"
    bl_label = "清理旧布料代理与碰撞壳"
    bl_description = "移除旧版发束布料代理、网格碰撞壳、旧约束与临时胸臀几何节点"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        res = rig_bridge.cleanup_legacy_physics(rig, scene=context.scene)
        self.report(
            {"INFO"},
            f"已清理 {len(res['removed_objects'])} 个旧对象、{len(res['removed_modifiers'])} 个旧修改器、{res['removed_constraints']} 条旧约束",
        )
        return {"FINISHED"}


class BP_PT_Main(bpy.types.Panel):
    bl_idname = "BP_PT_bone_physics_main"
    bl_label = "骨骼实时物理与软组织"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "R·绑定"

    @classmethod
    def poll(cls, context):
        return _target_rig(context) is not None

    def draw(self, context):
        layout = self.layout
        rig = _target_rig(context)
        props = getattr(context.scene, OPTIONS, None)
        if rig is None or props is None:
            return

        advanced = _is_advanced(context)
        has_cfg = schema.has_state(rig)

        # Quick Adoption & Global Bar
        box = layout.box()
        row = box.row(align=True)
        row.label(text=f"目标：{rig.name}", icon="ARMATURE_DATA")
        if not has_cfg:
            box.operator(BP_OT_AdoptRig.bl_idname, icon="PHYSICS")
            row_t0 = box.row(align=True)
            row_t0.prop(props, "template_id", text="")
            row_t0.operator(BP_OT_ApplyTemplate.bl_idname, text="套用整角色模板", icon="IMPORT")
            row2 = box.row(align=True)
            row2.prop(props, "preset_id", text="")
            row2.operator(BP_OT_AddGroupFromSelection.bl_idname, text="按选骨建组", icon="ADD")
            return

        state = schema.read_state_cached(rig)
        row_g = box.row(align=True)
        row_g.prop(props, "global_enabled", toggle=True, icon="PLAY")
        row_g.prop(props, "overlay_enabled", text="调试线框", toggle=True, icon="SHADING_WIRE")
        row_g.operator(BP_OT_ResetPose.bl_idname, text="复位", icon="LOOP_BACK")

        row_m = box.row(align=True)
        row_m.prop(props, "sync_mode", expand=True)
        row_ux = box.row(align=True)
        row_ux.prop(props, "pause_drag_recoil", toggle=True, icon="HAND")
        row_ux.prop(props, "preview_guard_enabled", toggle=True, icon="MOD_TIME")
        if props.preview_guard_enabled:
            row_pg = box.row(align=True)
            row_pg.prop(props, "preview_guard_subsurf_mode", text="")
            row_pg.prop(props, "preview_guard_pause_art_normal", toggle=True)
            if preview_guard.is_engaged():
                box.label(text="预览护航生效中（停播/保存自动还原）", icon="INFO")

        # Quick Setup / Whole-Rig Template & Group Preset Management
        box_p = layout.box()
        box_p.label(text="整角色模板与分组预设", icon="PRESET")
        row_tpl = box_p.row(align=True)
        row_tpl.prop(props, "template_id", text="")
        row_tpl.operator(BP_OT_ApplyTemplate.bl_idname, text="套用整套", icon="CHECKMARK")

        row_act = box_p.row(align=True)
        row_act.prop(props, "active_group", text="")
        row_act.operator(BP_OT_RemoveGroup.bl_idname, text="", icon="TRASH")

        row_pre = box_p.row(align=True)
        row_pre.prop(props, "preset_id", text="")
        row_pre.operator(BP_OT_ApplyPreset.bl_idname, text="套用", icon="CHECKMARK")

        row_add = box_p.row(align=True)
        row_add.prop(props, "new_group_name", text="")
        row_add.operator(BP_OT_AddGroupFromSelection.bl_idname, text="选骨建组", icon="ADD")
        box_p.operator(BP_OT_AdoptRig.bl_idname, text="重新自动识别整角色", icon="AUTO")

        # Active Group Parameters
        _, grp = schema.find_group(state, props.active_group)
        if grp is not None:
            is_soft = grp["kind"] == "SOFT_TISSUE"
            box_d = layout.box()
            hdr = box_d.row(align=True)
            hdr.prop(props, "grp_enabled", text=f"{grp['name']}（{'6DoF软组织' if is_soft else 'XPBD骨链'}）", toggle=True)
            if grp.get("baked_muted"):
                hdr.label(text="已烘焙静默", icon="LOCKED")

            col = box_d.column(align=True)
            col.prop(props, "grp_mix", slider=True)
            col.prop(props, "grp_stiffness", slider=True)
            col.prop(props, "grp_damping", slider=True)
            row_gw = col.row(align=True)
            row_gw.prop(props, "grp_gravity_scale")
            if not is_soft:
                row_gw.prop(props, "grp_wind_scale")
            row_c = col.row(align=True)
            row_c.prop(props, "grp_collision_enabled", toggle=True)
            if not is_soft:
                row_c.prop(props, "grp_self_collision_enabled", toggle=True)

            row_sync = box_d.row(align=True)
            row_sync.operator(BP_OT_MirrorGroup.bl_idname, icon="MOD_MIRROR")
            row_sync.operator(BP_OT_SyncSameKindGroups.bl_idname, icon="DUPLICATE")

            # Advanced Tier Controls
            if advanced:
                box_adv = layout.box()
                box_adv.label(text="进阶解算参数", icon="PREFERENCES")
                col_a = box_adv.column(align=True)
                col_a.prop(props, "grp_substeps")
                col_a.prop(props, "grp_bone_radius")
                col_a.prop(props, "grp_max_angle_deg")

                if is_soft:
                    col_a.separator()
                    row_f = col_a.row(align=True)
                    row_f.prop(props, "st_freq_x", text="X频")
                    row_f.prop(props, "st_freq_y", text="Y频")
                    row_f.prop(props, "st_freq_z", text="Z频")
                    col_a.prop(props, "st_damping_ratio")
                    col_a.prop(props, "st_rot_inertia")
                    col_a.prop(props, "st_gravity_sag")
                    col_a.prop(props, "st_max_disp")
                    col_a.separator()
                    col_a.prop(props, "st_volume_preserve")
                    col_a.prop(props, "st_squash_stretch")
                    row_ss = col_a.row(align=True)
                    row_ss.prop(props, "st_max_squish")
                    row_ss.prop(props, "st_max_stretch")
                    col_a.prop(props, "st_immobile", slider=True)
                    col_a.prop(props, "st_collider_push", slider=True)
                else:
                    col_a.separator()
                    col_a.prop(props, "ch_angle_stiffness", slider=True)
                    col_a.prop(props, "ch_gravity_falloff", slider=True)
                    col_a.prop(props, "ch_stretch_stiffness", slider=True)
                    row_in = col_a.row(align=True)
                    row_in.prop(props, "ch_world_inertia", slider=True)
                    row_in.prop(props, "ch_local_inertia", slider=True)
                    row_wd = col_a.row(align=True)
                    row_wd.prop(props, "ch_world_damping_loc", slider=True)
                    row_wd.prop(props, "ch_world_damping_rot", slider=True)
                    col_a.prop(props, "ch_max_world_speed")

                    # Backstop & Lateral Links
                    col_a.separator()
                    col_a.prop(props, "ch_backstop_enabled")
                    if props.ch_backstop_enabled:
                        row_bs = col_a.row(align=True)
                        row_bs.prop(props, "ch_backstop_distance")
                        row_bs.prop(props, "ch_backstop_radius")

                    col_a.separator()
                    row_lk = col_a.row(align=True)
                    row_lk.prop(props, "ch_lateral_links_enabled")
                    row_lk.operator(BP_OT_RebuildLinks.bl_idname, text=f"重建({len(grp.get('lateral_links', []))})", icon="LINKED")
                    if props.ch_lateral_links_enabled:
                        col_a.prop(props, "ch_lateral_stiffness", slider=True)
                        row_lp = col_a.row(align=True)
                        row_lp.prop(props, "ch_lateral_max_stretch")
                        row_lp.prop(props, "ch_lateral_max_distance")

                    # Collision detail
                    col_a.separator()
                    row_cf = col_a.row(align=True)
                    row_cf.prop(props, "ch_collision_friction", slider=True)
                    row_cf.prop(props, "ch_collision_margin")
                    if props.grp_self_collision_enabled:
                        col_a.prop(props, "ch_self_col_scale")

                    # 4-point Root->Tip Curves
                    box_cv = layout.box()
                    box_cv.label(text="根到梢渐变曲线（4 节点）", icon="FCURVE")
                    box_cv.prop(props, "curve_stiffness")
                    box_cv.prop(props, "curve_damping")
                    box_cv.prop(props, "curve_gravity")
                    box_cv.prop(props, "curve_radius")
                    box_cv.prop(props, "curve_angle")

                # RigUI Bridge
                box_br = layout.box()
                box_br.label(text="RigUI / 控制属性桥接", icon="DRIVER")
                box_br.prop(props, "bridge_settings_bone")
                row_bp = box_br.row(align=True)
                row_bp.prop(props, "bridge_enable_prop")
                row_bp.prop(props, "bridge_mix_prop")

        # Advanced: Environment, Colliders, Custom JSON Preset & Maintenance
        if advanced:
            box_env = layout.box()
            box_env.label(text="全局重力、风场与叠层", icon="FORCE_WIND")
            box_env.prop(props, "reset_frame")
            box_env.prop(props, "gravity")
            box_env.prop(props, "wind_strength")
            if props.wind_strength > 0.0:
                box_env.prop(props, "wind_dir")
                row_wf = box_env.row(align=True)
                row_wf.prop(props, "wind_turbulence")
                row_wf.prop(props, "wind_freq")
            if props.overlay_enabled:
                row_ov = box_env.row(align=True)
                row_ov.prop(props, "overlay_colliders", toggle=True)
                row_ov.prop(props, "overlay_chains", toggle=True)
                row_ov.prop(props, "overlay_links", toggle=True)
                row_ov.prop(props, "overlay_soft_tissue", toggle=True)
                box_env.prop(props, "overlay_alpha", slider=True)

            box_col = layout.box()
            box_col.label(text=f"解析碰撞体（{len(state.get('colliders', []))} 个）", icon="MESH_CAPSULE")
            row_cb = box_col.row(align=True)
            row_cb.operator(BP_OT_AutoFitColliders.bl_idname, text="自动拟合", icon="AUTO")
            row_cb.operator(BP_OT_AddCollider.bl_idname, text="新增", icon="ADD")
            row_cb.operator(BP_OT_MirrorCollider.bl_idname, text="镜像", icon="MOD_MIRROR")
            row_cb.operator(BP_OT_RemoveCollider.bl_idname, text="", icon="TRASH")
            if state.get("colliders"):
                box_col.prop(props, "active_collider_id", text="")
                row_cn = box_col.row(align=True)
                row_cn.prop(props, "col_enabled", text="")
                row_cn.prop(props, "col_name", text="")
                row_cn.prop(props, "col_shape", text="")
                box_col.prop(props, "col_bone")
                box_col.prop(props, "col_head_offset")
                if props.col_shape == "CAPSULE":
                    box_col.prop(props, "col_tail_offset")
                if props.col_shape in ("SPHERE", "CAPSULE"):
                    box_col.prop(props, "col_radius")
                elif props.col_shape == "BOX":
                    box_col.prop(props, "col_extents")
                else:
                    box_col.prop(props, "col_normal")

            box_js = layout.box()
            box_js.label(text="跨工程自定义 JSON 预设与整角色模板", icon="FILE_TEXT")
            row_ji = box_js.row(align=True)
            row_ji.prop(props, "custom_preset_id", text="组编号")
            row_ji.prop(props, "custom_preset_label", text="组名称")
            box_js.prop(props, "preset_file_path", text="文件")
            row_jb = box_js.row(align=True)
            row_jb.operator(BP_OT_SaveUserPreset.bl_idname, icon="FILE_TICK")
            row_jb.operator(BP_OT_LoadPresetFile.bl_idname, icon="IMPORT")
            box_js.separator()
            row_ti = box_js.row(align=True)
            row_ti.prop(props, "custom_template_id", text="模板号")
            row_ti.prop(props, "custom_template_label", text="模板名")
            row_ts = box_js.row(align=True)
            row_ts.prop(props, "custom_template_state", text="着装态")
            row_ts.operator(BP_OT_SaveRigTemplate.bl_idname, text="保存整角色模板", icon="EXPORT")

            box_mt = layout.box()
            box_mt.label(text="解算内核与视口优化", icon="TOOL_SETTINGS")
            box_mt.prop(props, "solver_backend")
            active_bk = solver.active_backend_name(props.solver_backend)
            bk_txt = "原生 C 动态库（极速）" if active_bk == "NATIVE_C_XPBD" else "优化版纯 NumPy（回退）"
            box_mt.label(text=f"当前生效：{bk_txt}", icon="CHECKMARK" if active_bk == "NATIVE_C_XPBD" else "INFO")
            box_mt.operator(BP_OT_OptimizeSubsurf.bl_idname, icon="MOD_SUBSURF")
            box_mt.operator(BP_OT_CleanupLegacy.bl_idname, icon="BRUSH_DATA")

        # Bake & Export Section (always visible in Daily & Advanced)
        box_bk = layout.box()
        box_bk.label(text="非破坏烘焙与导出", icon="ACTION")
        row_bp = box_bk.row(align=True)
        row_bp.prop(props, "bake_preroll")
        row_bp.prop(props, "bake_seamless_loop", toggle=True)
        if props.bake_seamless_loop:
            box_bk.prop(props, "bake_loop_blend")
        box_bk.operator(BP_OT_BakeNLA.bl_idname, icon="REC")
        row_bu = box_bk.row(align=True)
        row_bu.operator(BP_OT_UnbakeNLA.bl_idname, icon="RECOVER_LAST")
        row_bu.operator(BP_OT_ExportMergedCopy.bl_idname, text="导出合并副本", icon="EXPORT")


_CLASSES = (
    BP_UI_Options,
    BP_OT_AdoptRig,
    BP_OT_AddGroupFromSelection,
    BP_OT_ApplyPreset,
    BP_OT_RemoveGroup,
    BP_OT_ResetPose,
    BP_OT_RebuildLinks,
    BP_OT_MirrorGroup,
    BP_OT_SyncSameKindGroups,
    BP_OT_AutoFitColliders,
    BP_OT_AddCollider,
    BP_OT_RemoveCollider,
    BP_OT_MirrorCollider,
    BP_OT_SaveUserPreset,
    BP_OT_ApplyTemplate,
    BP_OT_SaveRigTemplate,
    BP_OT_LoadPresetFile,
    BP_OT_BakeNLA,
    BP_OT_UnbakeNLA,
    BP_OT_ExportMergedCopy,
    BP_OT_OptimizeSubsurf,
    BP_OT_CleanupLegacy,
    BP_PT_Main,
)


@bpy.app.handlers.persistent
def _on_load_post_sync(_dummy=None):
    try:
        ctx = bpy.context
        if ctx is not None and ctx.scene is not None:
            for obj in ctx.scene.objects:
                if obj.type == "ARMATURE" and not obj.library and schema.has_state(obj):
                    sync_ui_from_rig(ctx, obj)
                    break
    except Exception:
        pass


def register() -> None:
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
        _REGISTERED.append(cls)
    setattr(bpy.types.Scene, OPTIONS, bpy.props.PointerProperty(type=BP_UI_Options))
    if _on_load_post_sync not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load_post_sync)


def unregister() -> None:
    if _on_load_post_sync in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load_post_sync)
    if hasattr(bpy.types.Scene, OPTIONS):
        delattr(bpy.types.Scene, OPTIONS)
    for cls in reversed(_REGISTERED):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    _REGISTERED.clear()
