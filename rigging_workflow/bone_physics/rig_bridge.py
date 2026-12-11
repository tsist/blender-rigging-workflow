# SPDX-License-Identifier: GPL-3.0-or-later
"""Rig bridging (RigUI / control panel / legacy C94 upgrades / external rig adoption / subsurf fix)."""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Sequence, Tuple

import bpy

from . import presets, schema, topology

SOFT_CONSTRAINT_NAME = "BP软组织叠加v1"
LEGACY_ELASTIC_CONSTRAINT = "C94弹性叠加v1"
HELPER_COLLECTION_NAME = "BP软组织输出"


def validate_local_rig(rig) -> None:
    if (
        not isinstance(rig, bpy.types.Object)
        or rig.type != "ARMATURE"
        or rig.library
        or rig.override_library
        or rig.data.library
        or rig.data.override_library
    ):
        raise ValueError("请选择当前场景中的本地可写骨架对象")


def evaluate_group_bridge(
    rig,
    group: Dict[str, Any],
    *,
    fcurve_map: Optional[Dict[str, List[Any]]] = None,
    frame_float: Optional[float] = None,
) -> Tuple[bool, float]:
    """Evaluate effective (enabled, mix) combining group settings and bridged RigUI/control properties."""
    if not group.get("enabled", True) or group.get("baked_muted", False):
        return False, 0.0

    mix = float(group.get("params", {}).get("mix", 1.0))
    br = group.get("bridge", {})
    sb_name = br.get("settings_bone", "")
    if not sb_name:
        return (mix > 1e-5), max(0.0, min(1.0, mix))

    pb = rig.pose.bones.get(sb_name)
    if pb is None:
        return (mix > 1e-5), max(0.0, min(1.0, mix))

    def _read_prop(prop_name: str):
        if fcurve_map and frame_float is not None:
            dpath = f'pose.bones["{sb_name}"]["{prop_name}"]'
            fcs = fcurve_map.get(dpath)
            if fcs:
                return float(fcs[0].evaluate(frame_float))
        if prop_name in pb:
            return pb[prop_name]
        return None

    en_prop = br.get("enable_prop", "")
    if en_prop:
        val = _read_prop(en_prop)
        if val is not None:
            if isinstance(val, bool):
                if not val:
                    return False, 0.0
            elif isinstance(val, (int, float)):
                fval = float(val)
                if fval <= 1e-5:
                    return False, 0.0
                # Some RigUI properties (like 前发物理 / 后发物理) are 0..1 floats acting as on/mix!
                mix *= max(0.0, min(1.0, fval))

    mix_prop = br.get("mix_prop", "")
    if mix_prop:
        val = _read_prop(mix_prop)
        if isinstance(val, (int, float)):
            mix *= max(0.0, min(1.0, float(val)))

    return (mix > 1e-5), max(0.0, min(1.0, mix))


def _ensure_settings_prop(pb, key: str, default_val: float, min_v: float = 0.0, max_v: float = 1.0, is_bool: bool = False) -> None:
    if key in pb:
        return
    if is_bool:
        pb[key] = 1 if default_val >= 0.5 else 0
        try:
            ui = pb.id_properties_ui(key)
            ui.update(min=0, max=1, soft_min=0, soft_max=1)
        except Exception:
            pass
    else:
        pb[key] = float(default_val)
        try:
            ui = pb.id_properties_ui(key)
            ui.update(min=min_v, max=max_v, soft_min=min_v, soft_max=max_v)
        except Exception:
            pass


def _find_soft_anchor_bone(rig, deform_name: str) -> str:
    """Find upstream kinematic anchor bone for a soft-tissue deform bone (avoids reading own output)."""
    pb = rig.pose.bones.get(deform_name)
    if pb is None:
        return ""
    for c in pb.constraints:
        if c.type == "COPY_TRANSFORMS" and c.name != SOFT_CONSTRAINT_NAME and getattr(c, "target", None) == rig and getattr(c, "subtarget", ""):
            return c.subtarget
    if pb.parent is not None:
        return pb.parent.name
    return ""


def ensure_soft_tissue_helpers(
    rig,
    deform_names: Sequence[str],
    bridge: Optional[Dict[str, str]] = None,
) -> List[Dict[str, str]]:
    """Ensure each soft-tissue deform bone has a non-deform helper bone + 6-DoF additive constraint.

    Reuses existing `弹性输出-*` helper bones (from legacy c94_elastic_v1) when present,
    upgrading the rotation-only constraint to full 6-DoF `COPY_TRANSFORMS` (`AFTER_FULL`, LOCAL->LOCAL)
    while preserving RigUI driver wiring.
    """
    validate_local_rig(rig)
    bridge = bridge or {}
    sb_name = bridge.get("settings_bone", "")
    en_prop = bridge.get("enable_prop", "")
    mix_prop = bridge.get("mix_prop", "")

    # Map each deform bone to existing or new helper bone name
    plan: List[Tuple[str, str, str, bool]] = []  # (deform, helper, anchor, needs_create)
    for dname in deform_names:
        if dname not in rig.data.bones:
            continue
        pb = rig.pose.bones[dname]
        existing_helper = ""
        for c in pb.constraints:
            if c.name in (SOFT_CONSTRAINT_NAME, LEGACY_ELASTIC_CONSTRAINT) and getattr(c, "target", None) == rig and getattr(c, "subtarget", ""):
                existing_helper = c.subtarget
                break
        if not existing_helper:
            # Check standard C94 naming: 形变-胸部.L -> 弹性输出-胸部.L
            cand = dname.replace("形变-", "弹性输出-", 1) if dname.startswith("形变-") else f"BP软组织-{dname}"
            if cand in rig.data.bones and not rig.data.bones[cand].use_deform:
                existing_helper = cand
        helper_name = existing_helper or (
            dname.replace("形变-", "弹性输出-", 1) if dname.startswith("形变-") else f"BP软组织-{dname}"
        )
        anchor = _find_soft_anchor_bone(rig, dname)
        plan.append((dname, helper_name, anchor, helper_name not in rig.data.bones))

    # Create missing helper bones in Edit Mode cleanly
    if any(item[3] for item in plan):
        prev_active = bpy.context.view_layer.objects.active
        prev_mode = prev_active.mode if prev_active else "OBJECT"
        if prev_active and prev_mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        bpy.context.view_layer.objects.active = rig
        rig.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            col = rig.data.collections.get(HELPER_COLLECTION_NAME) or rig.data.collections.new(HELPER_COLLECTION_NAME)
            col.is_visible = False
            for dname, hname, _anchor, needs_create in plan:
                if not needs_create:
                    continue
                src_eb = rig.data.edit_bones[dname]
                eb = rig.data.edit_bones.new(hname)
                eb.head = src_eb.head.copy()
                eb.tail = src_eb.tail.copy()
                eb.roll = src_eb.roll
                eb.parent = None
                eb.use_deform = False
                col.assign(eb)
        finally:
            bpy.ops.object.mode_set(mode="OBJECT")
            if prev_active and prev_active.name in bpy.context.view_layer.objects:
                bpy.context.view_layer.objects.active = prev_active

    # Configure helper pose bones & deform 6-DoF additive constraints
    sb_pb = rig.pose.bones.get(sb_name) if sb_name else None
    if sb_pb is not None:
        if en_prop:
            _ensure_settings_prop(sb_pb, en_prop, 1.0, is_bool=True)
        if mix_prop:
            _ensure_settings_prop(sb_pb, mix_prop, 1.0, 0.0, 1.0, is_bool=False)

    bindings: List[Dict[str, str]] = []
    for dname, hname, anchor, _ in plan:
        dpb = rig.pose.bones[dname]
        hpb = rig.pose.bones[hname]
        hpb.rotation_mode = "QUATERNION"
        hpb.location = (0.0, 0.0, 0.0)
        hpb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        hpb.scale = (1.0, 1.0, 1.0)
        hpb.bone.use_deform = False

        # Remove legacy rotation-only C94 constraint & its driver if upgrading to 6-DoF
        for old_c in list(dpb.constraints):
            if old_c.name in (LEGACY_ELASTIC_CONSTRAINT, SOFT_CONSTRAINT_NAME):
                try:
                    cpath = old_c.path_from_id("influence")
                    if rig.animation_data and rig.animation_data.drivers:
                        for fc in list(rig.animation_data.drivers):
                            if fc.data_path == cpath:
                                rig.animation_data.drivers.remove(fc)
                except Exception:
                    pass
                dpb.constraints.remove(old_c)

        con = dpb.constraints.new(type="COPY_TRANSFORMS")
        con.name = SOFT_CONSTRAINT_NAME
        con.target = rig
        con.subtarget = hname
        con.mix_mode = "AFTER_FULL"
        con.owner_space = "LOCAL"
        con.target_space = "LOCAL"
        con.influence = 1.0

        # Wire driver to RigUI / 骨架设置 enable * mix when available
        if sb_pb is not None and (en_prop or mix_prop):
            fcurve = con.driver_add("influence")
            drv = fcurve.driver
            drv.type = "SCRIPTED"
            parts = []
            if en_prop:
                var_e = drv.variables.new()
                var_e.name = "e"
                var_e.type = "SINGLE_PROP"
                var_e.targets[0].id = rig
                var_e.targets[0].data_path = f'pose.bones["{sb_name}"]["{en_prop}"]'
                parts.append("min(max(e,0),1)")
            if mix_prop:
                var_w = drv.variables.new()
                var_w.name = "w"
                var_w.type = "SINGLE_PROP"
                var_w.targets[0].id = rig
                var_w.targets[0].data_path = f'pose.bones["{sb_name}"]["{mix_prop}"]'
                parts.append("min(max(w,0),1)")
            drv.expression = "*".join(parts) if parts else "1.0"

        bindings.append({
            "deform": dname,
            "helper": hname,
            "parent": anchor,
        })
    return bindings


def mute_legacy_hair_cloth_constraints(rig, bones: Sequence[str], remove: bool = False) -> int:
    """Mute or remove old Cloth proxy DAMPED_TRACK / COPY_LOCATION constraints on hair physics bones."""
    count = 0
    for bn in bones:
        pb = rig.pose.bones.get(bn)
        if pb is None:
            continue
        pb.rotation_mode = "QUATERNION"
        for c in list(pb.constraints):
            if c.type in ("DAMPED_TRACK", "COPY_LOCATION", "TRACK_TO") and getattr(c, "target", None) is not None:
                if c.target.type == "MESH" and any(m.type == "CLOTH" for m in c.target.modifiers):
                    if remove:
                        pb.constraints.remove(c)
                    else:
                        c.mute = True
                    count += 1
    return count


def setup_group_from_preset(
    rig,
    group_name: str,
    preset_id: str,
    bones: Sequence[str],
    *,
    pinned_bones: Sequence[str] = (),
    auto_links: bool = True,
    bridge: Optional[Dict[str, str]] = None,
    replace_existing: bool = True,
) -> Dict[str, Any]:
    """Create or update a bone physics group on any local rig from a preset."""
    validate_local_rig(rig)
    preset = presets.get_preset(preset_id)
    state = schema.read_state(rig)

    idx, existing = schema.find_group(state, group_name)
    if existing is not None and not replace_existing:
        raise ValueError(f"分组已存在：{group_name}")

    grp = schema.default_group(group_name, kind=preset["kind"], preset_id=preset["id"])
    grp = presets.apply_preset_to_group(grp, preset_id)
    if bridge:
        grp["bridge"].update({k: str(v) for k, v in bridge.items() if k in grp["bridge"]})

    valid_bones = [b for b in bones if b in rig.data.bones]
    if not valid_bones:
        raise ValueError(f"分组 {group_name} 未提供当前骨架中存在的骨骼")

    if grp["kind"] == "SOFT_TISSUE":
        bindings = ensure_soft_tissue_helpers(rig, valid_bones, bridge=grp["bridge"])
        grp["bones"] = [b["deform"] for b in bindings]
        grp["soft_bindings"] = bindings
    else:
        grp["bones"] = valid_bones
        grp["pinned_bones"] = [b for b in pinned_bones if b in valid_bones]
        for bn in valid_bones:
            pb = rig.pose.bones.get(bn)
            if pb is not None:
                pb.rotation_mode = "QUATERNION"
        if auto_links and grp["params"].get("lateral_links_enabled", False):
            grp["lateral_links"] = topology.generate_lateral_links(
                rig,
                valid_bones,
                pinned_bones=grp["pinned_bones"],
                max_distance=float(grp["params"].get("lateral_max_distance", 0.085)),
                closed_ring=(grp["kind"] == "SKIRT_CAPE"),
            )

    grp = schema.sanitize_group(grp)
    if idx >= 0:
        state["groups"][idx] = grp
    else:
        state["groups"].append(grp)
    schema.write_state(rig, state)
    return grp


def adopt_rig_with_presets(
    rig,
    scene=None,
    *,
    include_hair: bool = True,
    include_soft_tissue: bool = True,
    fit_colliders: bool = True,
    prefer_existing_shells: bool = True,
    mute_legacy_cloth: bool = True,
) -> Dict[str, Any]:
    """One-click adoption of any rig (external unmarked like Anon, C94, or Modular) into Bone Physics."""
    validate_local_rig(rig)
    if scene is None:
        scene = bpy.context.scene

    summary: Dict[str, Any] = {
        "rig": rig.name,
        "groups_added": [],
        "colliders_fitted": 0,
        "legacy_constraints_muted": 0,
    }

    if include_hair:
        for hspec in topology.detect_hair_groups(rig):
            if mute_legacy_cloth:
                summary["legacy_constraints_muted"] += mute_legacy_hair_cloth_constraints(rig, hspec["bones"], remove=False)
            grp = setup_group_from_preset(
                rig,
                hspec["name"],
                hspec["preset_id"],
                hspec["bones"],
                pinned_bones=hspec.get("pinned_bones", ()),
                auto_links=True,
                bridge=hspec.get("bridge"),
                replace_existing=True,
            )
            summary["groups_added"].append({
                "name": grp["name"],
                "kind": grp["kind"],
                "preset": grp["preset_id"],
                "bone_count": len(grp["bones"]),
                "pinned_count": len(grp["pinned_bones"]),
                "link_count": len(grp["lateral_links"]),
            })

    if include_soft_tissue:
        for sspec in topology.detect_soft_tissue_groups(rig):
            grp = setup_group_from_preset(
                rig,
                sspec["name"],
                sspec["preset_id"],
                sspec["deforms"],
                auto_links=False,
                bridge=sspec.get("bridge"),
                replace_existing=True,
            )
            summary["groups_added"].append({
                "name": grp["name"],
                "kind": grp["kind"],
                "preset": grp["preset_id"],
                "bone_count": len(grp["bones"]),
                "helper_count": len(grp["soft_bindings"]),
            })

    state = schema.read_state(rig)
    if fit_colliders:
        cols = topology.auto_fit_colliders(rig, scene=scene, prefer_existing_shells=prefer_existing_shells)
        state["colliders"] = cols
        summary["colliders_fitted"] = len(cols)

    # Also disable old Cloth proxies & PNW softbody modifier in viewport (non-destructively; cleanup removes them)
    if mute_legacy_cloth:
        for obj in scene.objects:
            if obj.type != "MESH":
                continue
            for m in obj.modifiers:
                if m.type == "CLOTH" and ("前发物理" in obj.name or "后发物理" in obj.name):
                    m.show_viewport = False
                    m.show_render = False
                elif m.type == "NODES" and m.name == "PNW_胸臀实时弹性":
                    m.show_viewport = False
                    m.show_render = False

    state["global"]["enabled"] = True
    schema.write_state(rig, state)
    return summary


def apply_rig_template(
    rig,
    template: str | Dict[str, Any],
    scene=None,
    *,
    adopt_if_missing: bool = True,
    refit_colliders: bool = False,
    prefer_existing_shells: bool = True,
    mute_legacy_cloth: bool = True,
    cleanup_legacy: bool = False,
    optimize_subsurf: bool = False,
    disable_viewport_limit_surface: bool = True,
) -> Dict[str, Any]:
    """Apply a whole-rig physics template (e.g. `mu_female_base_bare`) to any local character rig.

    - If the rig is not yet configured (or missing groups and `adopt_if_missing=True`), adopts bones & colliders first.
    - Matches each existing physics group by anatomical role (`front_hair`, `rear_hair`, `soft_breast`, `soft_glute`, etc.)
      and applies the template's exact parameters & preset IDs while keeping the rig's own bones and RigUI bindings intact.
    """
    validate_local_rig(rig)
    if scene is None:
        scene = bpy.context.scene
    tpl = presets.get_template(template) if isinstance(template, str) else copy.deepcopy(template)
    roles_cfg = tpl.get("roles", {})

    adopt_summary = None
    if not schema.has_state(rig) or (adopt_if_missing and len(schema.read_state(rig).get("groups", [])) == 0):
        adopt_summary = adopt_rig_with_presets(
            rig,
            scene=scene,
            include_hair=True,
            include_soft_tissue=True,
            fit_colliders=True,
            prefer_existing_shells=prefer_existing_shells,
            mute_legacy_cloth=mute_legacy_cloth,
        )

    state = schema.read_state(rig)
    # Apply global defaults from template (preserving current viewport overlay preferences)
    tpl_global = tpl.get("global", {})
    if isinstance(tpl_global, dict):
        for k, v in tpl_global.items():
            if not k.startswith("overlay_") and k in state["global"]:
                state["global"][k] = copy.deepcopy(v)

    updated_groups: List[Dict[str, Any]] = []
    for idx, grp in enumerate(state.get("groups", [])):
        role = presets.infer_group_role(grp)
        role_spec = roles_cfg.get(role)
        # Fallback for generic single-group hair when template specifies rear_hair
        if role_spec is None and role == "hair_generic":
            role_spec = roles_cfg.get("rear_hair") or roles_cfg.get("front_hair")
        if role_spec is None:
            continue
        if (role_spec.get("kind") == "SOFT_TISSUE") != (grp["kind"] == "SOFT_TISSUE"):
            continue
        pid = str(role_spec.get("preset_id") or "")
        if pid:
            try:
                grp = presets.apply_preset_to_group(grp, pid)
            except ValueError:
                grp["preset_id"] = pid
        if isinstance(role_spec.get("params"), dict):
            grp["params"].update(copy.deepcopy(role_spec["params"]))
        # Rebuild lateral links if template changed lateral_max_distance on a chain group
        if grp["kind"] != "SOFT_TISSUE" and grp["params"].get("lateral_links_enabled", False):
            grp["lateral_links"] = topology.generate_lateral_links(
                rig,
                grp["bones"],
                pinned_bones=grp.get("pinned_bones", ()),
                max_distance=float(grp["params"].get("lateral_max_distance", 0.085)),
                closed_ring=(grp["kind"] == "SKIRT_CAPE"),
            )
        state["groups"][idx] = schema.sanitize_group(grp)
        updated_groups.append({
            "name": state["groups"][idx]["name"],
            "role": role,
            "preset_id": state["groups"][idx]["preset_id"],
            "bone_count": len(state["groups"][idx]["bones"]),
        })

    if refit_colliders or (not state.get("colliders") and tpl.get("collider_policy", {}).get("auto_fit", True)):
        state["colliders"] = topology.auto_fit_colliders(
            rig,
            scene=scene,
            prefer_existing_shells=bool(tpl.get("collider_policy", {}).get("prefer_existing_shells", prefer_existing_shells)),
        )

    state["global"]["enabled"] = True
    clean = schema.write_state(rig, state)

    out: Dict[str, Any] = {
        "rig": rig.name,
        "template_id": tpl.get("id", "custom"),
        "template_label": tpl.get("label", tpl.get("id", "custom")),
        "clothing_state": tpl.get("clothing_state", ""),
        "updated_groups": updated_groups,
        "collider_count": len(clean["colliders"]),
    }
    if adopt_summary is not None:
        out["adopt"] = adopt_summary
    if cleanup_legacy:
        out["cleanup"] = cleanup_legacy_physics(rig, scene=scene)
    if optimize_subsurf:
        out["subsurf_opt"] = optimize_viewport_subsurf(
            rig,
            scene=scene,
            fix_subsurf_before_armature=True,
            disable_viewport_limit_surface=disable_viewport_limit_surface,
        )
    return out


def cleanup_legacy_physics(rig, scene=None) -> Dict[str, Any]:
    """Remove legacy Cloth proxy meshes, mesh collider shells, Cloth constraints and PNW chest/glute GN node."""
    validate_local_rig(rig)
    if scene is None:
        scene = bpy.context.scene

    removed_objects: List[str] = []
    removed_modifiers: List[str] = []
    removed_constraints = 0

    # 1. Remove old Cloth constraints on all bones managed by bone_physics
    state = schema.read_state(rig)
    all_chain_bones = []
    for grp in state.get("groups", []):
        if grp["kind"] != "SOFT_TISSUE":
            all_chain_bones.extend(grp.get("bones", []))
    removed_constraints += mute_legacy_hair_cloth_constraints(rig, all_chain_bones, remove=True)

    # 2. Remove old Cloth proxy meshes & 碰撞-* collision shell objects tied to this rig
    to_remove = []
    for obj in list(scene.objects):
        if obj.type != "MESH":
            continue
        is_cloth_proxy = any(m.type == "CLOTH" for m in obj.modifiers) and ("物理" in obj.name)
        is_col_shell = (
            obj.name.startswith("碰撞-")
            and any(m.type == "COLLISION" for m in obj.modifiers)
            and any(c.type == "CHILD_OF" and c.target == rig for c in obj.constraints)
        )
        if is_cloth_proxy or is_col_shell:
            to_remove.append(obj)

    for obj in to_remove:
        name = obj.name
        mesh_data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh_data and mesh_data.users == 0:
            bpy.data.meshes.remove(mesh_data)
        removed_objects.append(name)

    # Remove empty legacy collections (`头发碰撞体`, `头发物理模拟`) if present and empty
    for cname in ("头发碰撞体", "头发物理模拟"):
        col_coll = bpy.data.collections.get(cname)
        if col_coll is not None and len(col_coll.objects) == 0 and len(col_coll.children) == 0:
            bpy.data.collections.remove(col_coll)

    # 3. Remove legacy `PNW_胸臀实时弹性` modifier and its drivers on meshes deformed by this rig
    for obj in scene.objects:
        if obj.type != "MESH":
            continue
        uses_rig = any(m.type == "ARMATURE" and m.object == rig for m in obj.modifiers)
        if not uses_rig:
            continue
        pnw = obj.modifiers.get("PNW_胸臀实时弹性")
        if pnw is not None:
            ng = getattr(pnw, "node_group", None)
            if obj.animation_data and obj.animation_data.drivers:
                prefix = f'modifiers["{pnw.name}"]'
                for fc in list(obj.animation_data.drivers):
                    if fc.data_path.startswith(prefix):
                        obj.animation_data.drivers.remove(fc)
            obj.modifiers.remove(pnw)
            removed_modifiers.append(f"{obj.name}:PNW_胸臀实时弹性")
            if ng and ng.users == 0:
                bpy.data.node_groups.remove(ng)

    # Remove stale legacy c94_elastic_v1 custom key so there are no conflicting dual records
    if "c94_elastic_v1" in rig:
        del rig["c94_elastic_v1"]

    return {
        "removed_objects": sorted(removed_objects),
        "removed_modifiers": removed_modifiers,
        "removed_constraints": removed_constraints,
    }


def optimize_viewport_subsurf(
    rig,
    scene=None,
    *,
    fix_subsurf_before_armature: bool = True,
    disable_viewport_limit_surface: bool = True,
) -> Dict[str, Any]:
    """Fix SUBSURF preceding ARMATURE on skinned meshes and optionally disable expensive CPU limit_surface."""
    validate_local_rig(rig)
    if scene is None:
        scene = bpy.context.scene

    reordered: List[str] = []
    limit_surface_updated: List[str] = []
    prev_active = bpy.context.view_layer.objects.active

    try:
        for obj in scene.objects:
            if obj.type != "MESH":
                continue
            arm_idx = next((i for i, m in enumerate(obj.modifiers) if m.type == "ARMATURE" and m.object == rig), -1)
            if arm_idx < 0:
                continue
            sub_m = next((m for m in obj.modifiers if m.type == "SUBSURF"), None)
            if sub_m is None:
                continue
            if fix_subsurf_before_armature and obj.modifiers.find(sub_m.name) < arm_idx:
                bpy.context.view_layer.objects.active = obj
                # Move SUBSURF to the end of the stack (after ARMATURE and Artistic Normal Field GN)
                while obj.modifiers.find(sub_m.name) < len(obj.modifiers) - 1:
                    bpy.ops.object.modifier_move_down(modifier=sub_m.name)
                reordered.append(obj.name)
            if disable_viewport_limit_surface and getattr(sub_m, "use_limit_surface", False):
                sub_m.use_limit_surface = False
                limit_surface_updated.append(obj.name)
    finally:
        if prev_active and prev_active.name in bpy.context.view_layer.objects:
            bpy.context.view_layer.objects.active = prev_active

    return {
        "reordered_meshes": reordered,
        "limit_surface_disabled": limit_surface_updated,
    }


def mirror_group_parameters(rig, source_group_name: str) -> Dict[str, Any]:
    """Copy parameters from a .L/.R group to its mirror counterpart (or mirror colliders)."""
    validate_local_rig(rig)
    state = schema.read_state(rig)
    _, src = schema.find_group(state, source_group_name)
    if src is None:
        raise ValueError(f"未找到源分组：{source_group_name}")
    target_name = topology.find_mirror_bone_name(source_group_name)
    if not target_name:
        raise ValueError(f"分组名称不含可镜像的左右标识：{source_group_name}")
    tidx, dst = schema.find_group(state, target_name)
    if dst is None:
        raise ValueError(f"未找到对称分组：{target_name}")
    if dst["kind"] != src["kind"]:
        raise ValueError("对称分组类型不一致，无法同步参数")
    dst["params"] = copy.deepcopy(src["params"])
    dst["preset_id"] = src.get("preset_id", "")
    state["groups"][tidx] = schema.sanitize_group(dst)
    schema.write_state(rig, state)
    return {"source": source_group_name, "target": target_name}


def mirror_collider(rig, collider_id: str) -> Dict[str, Any]:
    """Create or update the .L/.R mirror of an analytic collider on the mirrored bone."""
    validate_local_rig(rig)
    state = schema.read_state(rig)
    src = next((c for c in state["colliders"] if c["id"] == collider_id), None)
    if src is None:
        raise ValueError(f"未找到碰撞体：{collider_id}")
    m_bone = topology.find_mirror_bone_name(src["bone"])
    if not m_bone or m_bone not in rig.data.bones:
        raise ValueError(f"碰撞体父骨没有对应的左右镜像骨骼：{src['bone']}")

    mirrored = copy.deepcopy(src)
    m_id = topology.find_mirror_bone_name(src["id"]) or (src["id"] + "_mirror")
    m_name = topology.find_mirror_bone_name(src["name"]) or (src["name"] + " 镜像")
    mirrored["id"] = m_id
    mirrored["name"] = m_name
    mirrored["bone"] = m_bone
    # Mirror local X offset & normal X component (standard symmetrical Blender bone axes)
    mirrored["head_offset"][0] = -mirrored["head_offset"][0]
    mirrored["tail_offset"][0] = -mirrored["tail_offset"][0]
    mirrored["normal"][0] = -mirrored["normal"][0]

    existing_idx = next((i for i, c in enumerate(state["colliders"]) if c["id"] == m_id), -1)
    if existing_idx >= 0:
        state["colliders"][existing_idx] = schema.sanitize_collider(mirrored)
    else:
        state["colliders"].append(schema.sanitize_collider(mirrored))
    schema.write_state(rig, state)
    return {"source": collider_id, "mirrored_id": m_id, "bone": m_bone}
