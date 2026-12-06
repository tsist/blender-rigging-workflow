# SPDX-License-Identifier: GPL-3.0-or-later
"""Non-destructive isolated Action + NLA baking, seamless loop blending, unbake & FBX export copy."""
from __future__ import annotations

import copy
import math
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

import bpy
import numpy as np

from . import colliders as col_mod
from . import preview_guard, rig_bridge, runtime, schema, soft_tissue, solver, topology

MANAGED_TRACK_PREFIX = "BP物理烘焙-"


def _slerp_single(q0: np.ndarray, q1: np.ndarray, t: float) -> np.ndarray:
    q1a = -q1 if float(np.dot(q0, q1)) < 0.0 else q1
    dot = max(0.0, min(1.0, float(np.dot(q0, q1a))))
    if dot > 0.9995:
        out = (1.0 - t) * q0 + t * q1a
        return out / max(float(np.linalg.norm(out)), 1e-12)
    theta = math.acos(dot)
    sin_t = math.sin(theta)
    return (math.sin((1.0 - t) * theta) / sin_t) * q0 + (math.sin(t * theta) / sin_t) * q1a


def _write_fcurve_bulk(bag, data_path: str, index: int, frames: np.ndarray, values: np.ndarray) -> None:
    fc = bag.fcurves.new(data_path, index=index)
    n = len(frames)
    fc.keyframe_points.add(n)
    pts = np.column_stack((frames, values)).astype(np.float32)
    fc.keyframe_points.foreach_set("co", pts.ravel())
    # Linear interpolation gives frame-exact deterministic parity with live sampled simulation
    for kp in fc.keyframe_points:
        kp.interpolation = "LINEAR"
    fc.update()


def _ensure_hemisphere_continuity(quats_t: np.ndarray) -> np.ndarray:
    out = quats_t.copy()
    for f in range(1, len(out)):
        if float(np.dot(out[f], out[f - 1])) < 0.0:
            out[f] = -out[f]
    return out


def bake_to_nla(
    rig,
    scene=None,
    *,
    frame_start: Optional[int] = None,
    frame_end: Optional[int] = None,
    preroll: int = 12,
    seamless_loop: bool = False,
    loop_blend_frames: int = 6,
    group_names: Optional[Sequence[str]] = None,
    action_name: Optional[str] = None,
    mute_live_after_bake: bool = True,
) -> Dict[str, Any]:
    """Bake active bone physics groups into an isolated Action + managed NLA track.

    - Base Action on `rig.animation_data.action` stays 100% untouched.
    - Always uses exact evaluated per-frame parent & collider transforms (zero lag).
    - Auto-mutes baked groups on the live solver so there is never double deformation.
    - Cold-reopening with the addon disabled replays frame-exact baked motion natively.
    """
    rig_bridge.validate_local_rig(rig)
    preview_guard.release(force_all=True)
    if scene is None:
        scene = bpy.context.scene

    state = schema.read_state(rig)
    gcfg = state["global"]
    start = int(scene.frame_start if frame_start is None else frame_start)
    end = int(scene.frame_end if frame_end is None else frame_end)
    if end < start:
        raise ValueError("结束帧不能小于起始帧")
    preroll = max(0, min(int(preroll), 240))
    loop_blend_frames = max(0, min(int(loop_blend_frames), max(0, (end - start) // 3)))

    selected_groups = []
    target_set = set(group_names) if group_names else None
    for grp in state.get("groups", []):
        if target_set is not None and grp["name"] not in target_set:
            continue
        if not grp.get("enabled", True):
            continue
        # Temporarily ignore baked_muted so re-baking a previously baked group works seamlessly
        g_copy = copy.deepcopy(grp)
        g_copy["baked_muted"] = False
        active, _ = rig_bridge.evaluate_group_bridge(rig, g_copy)
        if active:
            selected_groups.append(grp)

    if not selected_groups:
        raise ValueError("没有启用且可烘焙的骨骼物理分组")

    # Preserve original scene & NLA state
    orig_frame = scene.frame_current
    orig_subframe = scene.frame_subframe
    ad = rig.animation_data_create()
    orig_action = ad.action
    orig_slot = ad.action_slot
    orig_use_nla = ad.use_nla

    # Mute existing managed BP NLA tracks during clean base sampling
    managed_tracks = [t for t in ad.nla_tracks if t.name.startswith(MANAGED_TRACK_PREFIX)]
    prev_track_mutes = {t: t.mute for t in managed_tracks}

    # Build topologies & needed bone sets
    topos: Dict[str, topology.PackedChainTopology] = {}
    needed_bones = set()
    for col in state.get("colliders", []):
        if col.get("enabled", True) and col.get("bone"):
            needed_bones.add(col["bone"])
    for grp in selected_groups:
        if grp["kind"] == "SOFT_TISSUE":
            for sb in grp.get("soft_bindings", []):
                if sb.get("parent"):
                    needed_bones.add(sb["parent"])
                elif sb.get("deform"):
                    needed_bones.add(sb["deform"])
        else:
            topo = topology.pack_chain_topology(rig, grp)
            topos[grp["name"]] = topo
            needed_bones.update(topo.external_parents)

    fps = float(scene.render.fps) / max(float(scene.render.fps_base), 1e-6)
    dt = 1.0 / max(fps, 1.0)
    span = end - start + 1

    # Frame timeline for solving:
    # - If seamless_loop: run 1 full cycle warm-up (looping [start..end]) BEFORE recording [start..end]
    # - Else: hold at `start` (or walk `start-preroll..start`) for `preroll` warm-up steps
    if seamless_loop and span >= 2:
        warmup_frames = [start + (k % span) for k in range(max(preroll, span))]
    else:
        warmup_frames = [max(start - preroll + k, start) if (start - preroll + k) < start else start for k in range(preroll)]
    sample_frames = list(range(start, end + 1))

    # Pass 1: Pure Base Motion Capture (single clean pass per unique frame!)
    runtime.set_suspended(True)
    try:
        for t in managed_tracks:
            t.mute = True
        # Reset physics bones to clean base before sampling
        for grp in selected_groups:
            if grp["kind"] == "SOFT_TISSUE":
                for sb in grp.get("soft_bindings", []):
                    hpb = rig.pose.bones.get(sb["helper"])
                    if hpb is not None:
                        hpb.rotation_mode = "QUATERNION"
                        hpb.location = (0.0, 0.0, 0.0)
                        hpb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
                        hpb.scale = (1.0, 1.0, 1.0)
            else:
                for bn in grp.get("bones", []):
                    pb = rig.pose.bones.get(bn)
                    if pb is not None:
                        pb.rotation_mode = "QUATERNION"
                        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)

        unique_frames = sorted(set(warmup_frames + sample_frames))
        captured: Dict[int, Dict[str, Any]] = {}
        fcurve_map = runtime._iter_fcurves_for_action(rig)

        for f in unique_frames:
            scene.frame_set(f)
            deps = bpy.context.evaluated_depsgraph_get()
            ev_rig = rig.evaluated_get(deps)
            rig_mw = np.array(ev_rig.matrix_world, dtype=np.float64)

            bmats: Dict[str, np.ndarray] = {}
            for bn in needed_bones:
                pb = ev_rig.pose.bones.get(bn)
                if pb is not None:
                    bmats[bn] = rig_mw @ np.array(pb.matrix, dtype=np.float64)

            # Soft-tissue pure anchor-derived deform matrices
            dmats: Dict[str, np.ndarray] = {}
            dlens: Dict[str, float] = {}
            for grp in selected_groups:
                if grp["kind"] != "SOFT_TISSUE":
                    continue
                for sb in grp.get("soft_bindings", []):
                    dn = sb["deform"]
                    pn = sb.get("parent", "")
                    db = rig.data.bones.get(dn)
                    if db is None:
                        continue
                    dlens[dn] = float(db.length)
                    if pn and pn in bmats and pn in rig.data.bones:
                        p_rest = np.array(rig.data.bones[pn].matrix_local, dtype=np.float64)
                        d_rest = np.array(db.matrix_local, dtype=np.float64)
                        try:
                            rel = np.linalg.inv(p_rest) @ d_rest
                        except np.linalg.LinAlgError:
                            rel = np.eye(4, dtype=np.float64)
                        dmats[dn] = bmats[pn] @ rel
                    else:
                        pb = ev_rig.pose.bones.get(dn)
                        dmats[dn] = (rig_mw @ np.array(pb.matrix, dtype=np.float64)) if pb else (rig_mw @ np.array(db.matrix_local, dtype=np.float64))

            # Evaluate RigUI bridge mix per group at frame f (supports animated RigUI toggles!)
            group_mix: Dict[str, Tuple[bool, float]] = {}
            for grp in selected_groups:
                g_tmp = copy.deepcopy(grp)
                g_tmp["baked_muted"] = False
                group_mix[grp["name"]] = rig_bridge.evaluate_group_bridge(ev_rig, g_tmp)

            # Evaluate mesh colliders if enabled
            mesh_fb = runtime._collect_mesh_fallbacks(scene, state, depsgraph=deps)

            # Sample base poses for chain groups
            base_poses: Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
            for gname, topo in topos.items():
                base_poses[gname] = runtime.sample_base_pose_arrays(rig, topo.bone_names, float(f), fcurve_map)

            captured[f] = {
                "rig_mw": rig_mw,
                "bmats": bmats,
                "dmats": dmats,
                "dlens": dlens,
                "group_mix": group_mix,
                "mesh_fb": mesh_fb,
                "base_poses": base_poses,
            }

        # Pass 2: Compiled Native-C / Optimized NumPy Exact Offline Solve
        backend = solver.get_backend(gcfg.get("backend", "AUTO"))
        col_banks = {
            grp["name"]: col_mod.compile_collider_bank(state.get("colliders", []), grp["name"])
            for grp in selected_groups
        }
        chain_states = {gname: solver.ChainSolverState() for gname in topos}
        soft_states = {grp["name"]: soft_tissue.SoftTissueGroupState() for grp in selected_groups if grp["kind"] == "SOFT_TISSUE"}

        # Storage for recorded frames [0..span-1]
        rec_chain_quats: Dict[str, np.ndarray] = {}  # bone_name -> (span, 4)
        rec_soft: Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray]] = {}  # helper -> (loc(span,3), quat(span,4), scale(span,3))

        for gname, topo in topos.items():
            for bn in topo.bone_names:
                rec_chain_quats[bn] = np.zeros((span, 4), dtype=np.float64)
                rec_chain_quats[bn][:, 0] = 1.0
        for grp in selected_groups:
            if grp["kind"] == "SOFT_TISSUE":
                for sb in grp.get("soft_bindings", []):
                    rec_soft[sb["helper"]] = (
                        np.zeros((span, 3), dtype=np.float64),
                        np.tile(np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64), (span, 1)),
                        np.ones((span, 3), dtype=np.float64),
                    )

        def _step_captured(f: int, record_idx: Optional[int]) -> None:
            cap = captured[f]
            for grp in selected_groups:
                gname = grp["name"]
                active, eff_mix = cap["group_mix"][gname]
                wc = col_mod.build_world_colliders_from_bank(
                    col_banks[gname], cap["bmats"], cap["rig_mw"], gname, mesh_fallbacks=cap["mesh_fb"]
                )
                if grp["kind"] == "SOFT_TISSUE":
                    res = soft_tissue.step_soft_tissue_group(
                        grp.get("soft_bindings", []),
                        soft_states[gname],
                        grp["params"],
                        gcfg,
                        cap["dmats"],
                        cap["dlens"],
                        wc,
                        dt,
                        eff_mix if active else 0.0,
                    )
                    if record_idx is not None:
                        for hname, (loc_a, q_a, scl_a) in res.items():
                            rec_soft[hname][0][record_idx] = loc_a
                            rec_soft[hname][1][record_idx] = q_a
                            rec_soft[hname][2][record_idx] = scl_a
                else:
                    topo = topos[gname]
                    bq, bl, bs = cap["base_poses"][gname]
                    out_q = backend.step_chain_group(
                        topo,
                        chain_states[gname],
                        grp["params"],
                        gcfg,
                        cap["bmats"],
                        cap["rig_mw"],
                        bq,
                        bl,
                        bs,
                        wc,
                        dt,
                        eff_mix if active else 0.0,
                    )
                    if record_idx is not None:
                        for bi, bn in enumerate(topo.bone_names):
                            rec_chain_quats[bn][record_idx] = out_q[bi]

        # Run warm-up frames
        for wf in warmup_frames:
            _step_captured(wf, None)
        # Run recorded frames
        for idx_r, rf in enumerate(sample_frames):
            _step_captured(rf, idx_r)

        # Optional seamless loop tail-to-head crossfade
        if seamless_loop and loop_blend_frames > 0 and span > loop_blend_frames:
            for bn, arr in rec_chain_quats.items():
                q_start = arr[0].copy()
                for k in range(loop_blend_frames):
                    pos_idx = span - loop_blend_frames + k
                    alpha = float(k + 1) / float(loop_blend_frames)
                    # Smoothstep blend toward start frame pose
                    w = alpha * alpha * (3.0 - 2.0 * alpha)
                    arr[pos_idx] = _slerp_single(arr[pos_idx], q_start, w)
            for hname, (l_arr, q_arr, s_arr) in rec_soft.items():
                l0, q0, s0 = l_arr[0].copy(), q_arr[0].copy(), s_arr[0].copy()
                for k in range(loop_blend_frames):
                    pos_idx = span - loop_blend_frames + k
                    alpha = float(k + 1) / float(loop_blend_frames)
                    w = alpha * alpha * (3.0 - 2.0 * alpha)
                    l_arr[pos_idx] = (1.0 - w) * l_arr[pos_idx] + w * l0
                    q_arr[pos_idx] = _slerp_single(q_arr[pos_idx], q0, w)
                    s_arr[pos_idx] = (1.0 - w) * s_arr[pos_idx] + w * s0

        # Ensure quaternion hemisphere continuity for clean F-curves
        for bn in list(rec_chain_quats.keys()):
            rec_chain_quats[bn] = _ensure_hemisphere_continuity(rec_chain_quats[bn])
        for hname, (l_arr, q_arr, s_arr) in list(rec_soft.items()):
            rec_soft[hname] = (l_arr, _ensure_hemisphere_continuity(q_arr), s_arr)

        # Pass 3: Write isolated Blender 5.3 Layered Action + Managed NLA Track
        act_name = action_name or f"BP_{rig.name}_{start}_{end}_{uuid.uuid4().hex[:6]}"
        if act_name in bpy.data.actions:
            old_act = bpy.data.actions[act_name]
            if old_act.users == 0:
                bpy.data.actions.remove(old_act)
            else:
                act_name = f"{act_name}_{uuid.uuid4().hex[:4]}"

        action = bpy.data.actions.new(act_name)
        slot = action.slots.new(id_type="OBJECT", name=rig.name)
        strip_act = action.layers.new("骨骼物理烘焙").strips.new(type="KEYFRAME")
        bag = strip_act.channelbag(slot, ensure=True)

        frames_np = np.arange(start, end + 1, dtype=np.float64)
        curve_count = 0

        for bn, q_arr in rec_chain_quats.items():
            pb = rig.pose.bones[bn]
            pb.rotation_mode = "QUATERNION"
            dpath = pb.path_from_id("rotation_quaternion")
            for axis in range(4):
                _write_fcurve_bulk(bag, dpath, axis, frames_np, q_arr[:, axis])
                curve_count += 1

        for hname, (l_arr, q_arr, s_arr) in rec_soft.items():
            hpb = rig.pose.bones[hname]
            hpb.rotation_mode = "QUATERNION"
            for attr, arr, dims in (("location", l_arr, 3), ("rotation_quaternion", q_arr, 4), ("scale", s_arr, 3)):
                dpath = hpb.path_from_id(attr)
                for axis in range(dims):
                    _write_fcurve_bulk(bag, dpath, axis, frames_np, arr[:, axis])
                    curve_count += 1

        # Remove previous managed tracks covering the same groups or mute them cleanly
        baked_group_names = [g["name"] for g in selected_groups]
        track = ad.nla_tracks.new()
        track.name = f"{MANAGED_TRACK_PREFIX}{uuid.uuid4().hex[:8]}"
        nla_strip = track.strips.new(act_name, start, action)
        nla_strip.action_slot = slot
        nla_strip.action_frame_start = float(start)
        nla_strip.action_frame_end = float(end)
        nla_strip.frame_start = float(start)
        nla_strip.frame_end = float(end)
        nla_strip.blend_type = "REPLACE"
        nla_strip.extrapolation = "HOLD"
        ad.use_nla = True

        # Ensure Base Action binding stayed 100% intact
        ad.action = orig_action
        if orig_action is not None and orig_slot is not None:
            ad.action_slot = orig_slot

        # Mute older managed tracks so the newest bake is active
        for old_t in managed_tracks:
            old_t.mute = True

        # Auto-mute live solver on baked groups (eliminates double deformation!)
        if mute_live_after_bake:
            for grp in state["groups"]:
                if grp["name"] in baked_group_names:
                    grp["baked_muted"] = True

        record = {
            "action": action.name,
            "slot": slot.identifier,
            "track": track.name,
            "groups": baked_group_names,
            "frame_start": start,
            "frame_end": end,
            "preroll": preroll,
            "seamless_loop": bool(seamless_loop),
            "bone_count": len(rec_chain_quats) + len(rec_soft),
            "curve_count": curve_count,
        }
        state["bakes"].append(record)
        schema.write_state(rig, state)
        runtime.invalidate_rig(rig)
        return {"baked": True, **record}
    except Exception:
        # Roll back NLA track mutes on failure
        ad.use_nla = orig_use_nla
        for t, was_muted in prev_track_mutes.items():
            try:
                t.mute = was_muted
            except ReferenceError:
                pass
        raise
    finally:
        scene.frame_set(orig_frame, subframe=orig_subframe)
        runtime.set_suspended(False)


def unbake_nla(rig, *, remove_tracks: bool = True, restore_live: bool = True) -> Dict[str, Any]:
    """Unbake managed Bone Physics NLA tracks and re-enable live simulation."""
    rig_bridge.validate_local_rig(rig)
    state = schema.read_state(rig)
    removed_tracks: List[str] = []
    removed_actions: List[str] = []

    ad = rig.animation_data
    if ad is not None:
        for track in list(ad.nla_tracks):
            if track.name.startswith(MANAGED_TRACK_PREFIX):
                tname = track.name
                acts = [s.action for s in track.strips if s.action is not None]
                if remove_tracks:
                    ad.nla_tracks.remove(track)
                    removed_tracks.append(tname)
                    for act in acts:
                        if act.users == 0:
                            removed_actions.append(act.name)
                            bpy.data.actions.remove(act)
                else:
                    track.mute = True

    if restore_live:
        for grp in state.get("groups", []):
            grp["baked_muted"] = False
    if remove_tracks:
        state["bakes"] = []

    schema.write_state(rig, state)
    runtime.reset_rig_pose(rig, state)
    return {
        "unbaked": True,
        "removed_tracks": removed_tracks,
        "removed_actions": removed_actions,
        "live_restored": restore_live,
    }


def create_export_copy(
    rig,
    scene=None,
    *,
    frame_start: Optional[int] = None,
    frame_end: Optional[int] = None,
    copy_name: Optional[str] = None,
    bake_deform_only: bool = True,
    return_source_samples: bool = False,
) -> Dict[str, Any]:
    """Create a merged-bake armature copy with all physics & constraints baked down for FBX/game export.

    Original rig, Base Action, and NLA tracks remain 100% untouched.
    """
    rig_bridge.validate_local_rig(rig)
    preview_guard.release(force_all=True)
    if scene is None:
        scene = bpy.context.scene

    start = int(scene.frame_start if frame_start is None else frame_start)
    end = int(scene.frame_end if frame_end is None else frame_end)
    if end < start:
        raise ValueError("结束帧不能小于起始帧")

    # Duplicate rig + armature data independently
    exp_name = copy_name or f"{rig.name}_ExportBaked"
    new_data = rig.data.copy()
    new_data.name = exp_name + "_Data"
    new_rig = rig.copy()
    new_rig.name = exp_name
    new_rig.data = new_data
    scene.collection.objects.link(new_rig)
    new_rig.hide_viewport = False
    try:
        new_rig.hide_set(False)
    except Exception:
        pass

    # Clear custom bone physics metadata, drivers & constraints on export copy
    if schema.STATE_KEY in new_rig:
        del new_rig[schema.STATE_KEY]
    if new_rig.animation_data:
        new_rig.animation_data_clear()
    for pb in new_rig.pose.bones:
        for c in list(pb.constraints):
            pb.constraints.remove(c)

    # Re-parent deform bones directly to nearest deform ancestor & strip non-deform bones FIRST
    # when bake_deform_only=True, and normalize bone inheritance so local transforms reconstruct
    # exact evaluated world matrices identically in Blender and exported FBX!
    prev_active = bpy.context.view_layer.objects.active
    prev_selected = list(bpy.context.selected_objects)
    prev_mode = prev_active.mode if prev_active else "OBJECT"
    if prev_active and prev_mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in prev_selected:
        try:
            obj.select_set(False)
        except Exception:
            pass
    bpy.context.view_layer.objects.active = new_rig
    new_rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        ebones = new_rig.data.edit_bones
        if bake_deform_only:
            reparent_map: Dict[str, Optional[str]] = {}
            for eb in ebones:
                if not eb.use_deform:
                    continue
                p = eb.parent
                while p is not None and not p.use_deform:
                    p = p.parent
                reparent_map[eb.name] = p.name if p is not None else None
            for bname, pname in reparent_map.items():
                eb = ebones[bname]
                eb.use_connect = False
                eb.parent = ebones[pname] if pname is not None else None
            for eb in list(ebones):
                if not eb.use_deform:
                    ebones.remove(eb)
        # Ensure clean full-inheritance FK hierarchy on export copy (preserving exact rest matrix_local)
        for eb in ebones:
            eb.use_connect = False
            eb.use_inherit_rotation = True
            eb.inherit_scale = "FULL"
            eb.use_local_location = True
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
        new_rig.select_set(False)
        for obj in prev_selected:
            if obj.name in bpy.context.view_layer.objects:
                try:
                    obj.select_set(True)
                except Exception:
                    pass
        if prev_active and prev_active.name in bpy.context.view_layer.objects:
            bpy.context.view_layer.objects.active = prev_active

    # Order target bones topologically (parent before child) on the NEW export hierarchy
    def _bone_depth(bone) -> int:
        d = 0
        p = bone.parent
        while p is not None:
            d += 1
            p = p.parent
        return d

    ordered_bones = sorted(new_rig.data.bones, key=lambda b: (_bone_depth(b), b.name))
    target_bones = [b.name for b in ordered_bones]
    new_parent_name = {b.name: (b.parent.name if b.parent is not None else None) for b in ordered_bones}
    rest_local = {b.name: b.matrix_local.copy() for b in ordered_bones}
    rest_local_inv = {b.name: b.matrix_local.inverted_safe() for b in ordered_bones}
    rest_rel = {
        b.name: (rest_local_inv[b.parent.name] @ rest_local[b.name]) if b.parent is not None else rest_local[b.name]
        for b in ordered_bones
    }
    new_rig_mw_inv = new_rig.matrix_world.inverted_safe()

    span = end - start + 1
    frames_np = np.arange(start, end + 1, dtype=np.float64)

    rec_loc = {bn: np.zeros((span, 3), dtype=np.float64) for bn in target_bones}
    rec_quat = {bn: np.zeros((span, 4), dtype=np.float64) for bn in target_bones}
    rec_scl = {bn: np.ones((span, 3), dtype=np.float64) for bn in target_bones}
    # Record exact source world tails on sampled frames for end-to-end world-space verification
    source_world_tails: Dict[int, Dict[str, List[float]]] = {}

    orig_frame = scene.frame_current
    orig_subframe = scene.frame_subframe

    # If live physics hasn't been baked yet on source rig, ensure sequential stepping from reset frame
    src_state = schema.read_state(rig)
    has_active_live = src_state["global"].get("enabled", True) and any(
        g.get("enabled", True) and not g.get("baked_muted", False) for g in src_state.get("groups", [])
    )

    from mathutils import Matrix

    try:
        if has_active_live:
            runtime.reset_rig_pose(rig, src_state)
            if start > int(src_state["global"].get("reset_frame", 1)):
                for wf in range(int(src_state["global"].get("reset_frame", 1)), start):
                    scene.frame_set(wf)

        for idx_f, f in enumerate(range(start, end + 1)):
            scene.frame_set(f)
            deps = bpy.context.evaluated_depsgraph_get()
            ev_rig = rig.evaluated_get(deps)
            ev_mw = ev_rig.matrix_world
            mw_delta = new_rig_mw_inv @ ev_mw

            recon_arm_mat: Dict[str, Matrix] = {}
            frame_tails: Dict[str, List[float]] = {}

            for bn in target_bones:
                pb = ev_rig.pose.bones.get(bn)
                if pb is None:
                    continue
                target_arm_mat = mw_delta @ pb.matrix
                frame_tails[bn] = list(ev_mw @ pb.tail)
                pname = new_parent_name[bn]
                if pname is not None and pname in recon_arm_mat:
                    base_mat = recon_arm_mat[pname] @ rest_rel[bn]
                else:
                    base_mat = rest_local[bn]
                local_mat = base_mat.inverted_safe() @ target_arm_mat
                loc, rot, scl = local_mat.decompose()
                rec_loc[bn][idx_f] = (loc.x, loc.y, loc.z)
                rec_quat[bn][idx_f] = (rot.w, rot.x, rot.y, rot.z)
                rec_scl[bn][idx_f] = (scl.x, scl.y, scl.z)
                # Track exact reconstructed matrix so children absorb any slight parent shear cleanly
                recon_arm_mat[bn] = base_mat @ Matrix.LocRotScale(loc, rot, scl)
            source_world_tails[f] = frame_tails
    finally:
        scene.frame_set(orig_frame, subframe=orig_subframe)

    for pb in new_rig.pose.bones:
        pb.rotation_mode = "QUATERNION"

    act = bpy.data.actions.new(f"{exp_name}_Action")
    slot = act.slots.new(id_type="OBJECT", name=new_rig.name)
    strip = act.layers.new("导出合并动作").strips.new(type="KEYFRAME")
    bag = strip.channelbag(slot, ensure=True)

    for bn in target_bones:
        pb = new_rig.pose.bones[bn]
        q_clean = _ensure_hemisphere_continuity(rec_quat[bn])
        for attr, arr, dims in (("location", rec_loc[bn], 3), ("rotation_quaternion", q_clean, 4), ("scale", rec_scl[bn], 3)):
            dpath = pb.path_from_id(attr)
            for axis in range(dims):
                _write_fcurve_bulk(bag, dpath, axis, frames_np, arr[:, axis])

    ad_new = new_rig.animation_data_create()
    ad_new.action = act
    ad_new.action_slot = slot
    ad_new.use_nla = False

    out = {
        "export_rig": new_rig.name,
        "action": act.name,
        "slot": slot.identifier,
        "frame_start": start,
        "frame_end": end,
        "baked_bones": len(target_bones),
        "deform_only": bool(bake_deform_only),
    }
    if return_source_samples:
        out["_source_world_tails"] = source_world_tails
    return out
