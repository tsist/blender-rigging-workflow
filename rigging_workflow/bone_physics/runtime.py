# SPDX-License-Identifier: GPL-3.0-or-later
"""Live bone physics runtime: dual sync modes, multi-view-layer dedup, RAM frame cache & paused drag recoil."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Dict, List, Optional, Tuple

import bpy
from bpy.app.handlers import persistent
import numpy as np

from . import colliders as col_mod
from . import rig_bridge, schema, soft_tissue, solver, topology


@dataclass
class RigRuntimeSession:
    """In-memory live simulation state for a single armature (never persisted to disk)."""
    rig_uid: int
    cached_raw_json: str = ""
    cached_state: Optional[Dict[str, Any]] = None
    config_digest: str = ""
    topologies: Dict[str, topology.PackedChainTopology] = field(default_factory=dict)
    needed_bones: List[str] = field(default_factory=list)
    soft_rel_mats: Dict[str, Tuple[str, np.ndarray, float]] = field(default_factory=dict)
    chain_states: Dict[str, solver.ChainSolverState] = field(default_factory=dict)
    soft_states: Dict[str, soft_tissue.SoftTissueGroupState] = field(default_factory=dict)
    # Lightweight RAM frame cache: (frame_int) -> (input_sig, {bone_name: (loc, quat, scale)})
    ram_cache: Dict[int, Tuple[Tuple[Any, ...], Dict[str, Tuple[Optional[Tuple[float, ...]], Tuple[float, ...], Optional[Tuple[float, ...]]]]]] = field(default_factory=dict)
    last_action_sig: Optional[Tuple[int, int, float]] = None
    last_frame: Optional[int] = None
    last_driver_sig: Optional[float] = None
    recoil_idle_ticks: int = 0
    latest_world_colliders: Optional[col_mod.WorldColliders] = None

    def clear_cache(self) -> None:
        self.ram_cache.clear()

    def reset_all(self) -> None:
        for cs in self.chain_states.values():
            cs.reset()
        for ss in self.soft_states.values():
            ss.reset()
        self.ram_cache.clear()
        self.last_action_sig = None
        self.last_frame = None
        self.recoil_idle_ticks = 0


_SESSIONS: Dict[int, RigRuntimeSession] = {}
_LAST_PRE_KEY: Optional[Tuple[int, int, int]] = None
_LAST_POST_KEY: Optional[Tuple[int, int, int]] = None
_IN_HANDLER: bool = False
_SUSPENDED: bool = False
_TIMER_REGISTERED: bool = False
_HANDLERS_INSTALLED: bool = False
_LAST_HANDLER_ERR: str = ""


def get_session(rig, create: bool = True) -> Optional[RigRuntimeSession]:
    if rig is None:
        return None
    uid = rig.session_uid
    sess = _SESSIONS.get(uid)
    if sess is None and create:
        sess = RigRuntimeSession(rig_uid=uid)
        _SESSIONS[uid] = sess
    return sess


def invalidate_rig(rig) -> None:
    if rig is None:
        return
    sess = _SESSIONS.get(rig.session_uid)
    if sess is not None:
        sess.cached_raw_json = ""
        sess.cached_state = None
        sess.config_digest = ""
        sess.reset_all()


def _fast_state(rig, sess: RigRuntimeSession) -> Dict[str, Any]:
    """Zero-copy cached state lookup avoiding per-frame json.loads & sanitize_state."""
    raw = rig.get(schema.STATE_KEY)
    if isinstance(raw, str) and raw == sess.cached_raw_json and sess.cached_state is not None and sess.config_digest:
        return sess.cached_state
    st = schema.read_state(rig)
    sess.cached_raw_json = raw if isinstance(raw, str) else ""
    sess.cached_state = st
    _ensure_session_compiled(rig, st, sess)
    return st


def clear_all_sessions() -> None:
    global _LAST_PRE_KEY, _LAST_POST_KEY
    _SESSIONS.clear()
    _LAST_PRE_KEY = None
    _LAST_POST_KEY = None


def set_suspended(flag: bool) -> None:
    global _SUSPENDED
    _SUSPENDED = bool(flag)


def _iter_fcurves_for_action(rig) -> Dict[str, List[Any]]:
    """Map PoseBone data_path -> list of FCurves in Blender 5.3 layered actions (fallback compatible)."""
    ad = rig.animation_data
    if ad is None or ad.action is None:
        return {}
    action = ad.action
    slot = ad.action_slot
    fcurves = []
    # Blender 5.x layered action channelbags
    if hasattr(action, "layers") and action.layers:
        for layer in action.layers:
            for strip in layer.strips:
                if hasattr(strip, "channelbag") and slot is not None:
                    bag = strip.channelbag(slot, ensure=False)
                    if bag is not None:
                        fcurves.extend(bag.fcurves)
                elif hasattr(strip, "channelbags"):
                    for bag in strip.channelbags:
                        if slot is None or bag.slot_handle == slot.handle:
                            fcurves.extend(bag.fcurves)
    elif hasattr(action, "fcurves"):
        fcurves.extend(action.fcurves)

    by_path: Dict[str, List[Any]] = {}
    for fc in fcurves:
        if not fc.mute:
            by_path.setdefault(fc.data_path, []).append(fc)
    return by_path


def sample_base_pose_arrays(
    rig,
    bone_names: List[str],
    frame_float: float,
    fcurve_map: Optional[Dict[str, List[Any]]] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Read clean un-simulated base (quats, locs, scales) for chain bones.

    Uses active Action F-curves if the bone is keyed, otherwise identity rest pose so
    writing physics output never feeds back into the rest target on subsequent frames!
    """
    n = len(bone_names)
    quats = np.zeros((n, 4), dtype=np.float64)
    quats[:, 0] = 1.0
    locs = np.zeros((n, 3), dtype=np.float64)
    scales = np.ones((n, 3), dtype=np.float64)
    if fcurve_map is None:
        fcurve_map = _iter_fcurves_for_action(rig)
    if not fcurve_map:
        return quats, locs, scales

    for i, bn in enumerate(bone_names):
        prefix = f'pose.bones["{bn}"]'
        q_fcs = fcurve_map.get(prefix + ".rotation_quaternion")
        if q_fcs:
            for fc in q_fcs:
                if 0 <= fc.array_index < 4:
                    quats[i, fc.array_index] = float(fc.evaluate(frame_float))
            ql = float(np.linalg.norm(quats[i]))
            if ql > 1e-8:
                quats[i] /= ql
            else:
                quats[i] = np.array([1.0, 0.0, 0.0, 0.0])
        l_fcs = fcurve_map.get(prefix + ".location")
        if l_fcs:
            for fc in l_fcs:
                if 0 <= fc.array_index < 3:
                    locs[i, fc.array_index] = float(fc.evaluate(frame_float))
        s_fcs = fcurve_map.get(prefix + ".scale")
        if s_fcs:
            for fc in s_fcs:
                if 0 <= fc.array_index < 3:
                    scales[i, fc.array_index] = float(fc.evaluate(frame_float))
    return quats, locs, scales


def _collect_mesh_fallbacks(scene, state: Dict[str, Any], depsgraph=None) -> List[Tuple[Any, np.ndarray, np.ndarray, float, List[str]]]:
    entries = state.get("mesh_colliders", [])
    if not entries:
        return []
    from mathutils.bvhtree import BVHTree

    out = []
    if depsgraph is None:
        depsgraph = bpy.context.evaluated_depsgraph_get()
    for item in entries:
        if not item.get("enabled", True):
            continue
        obj = scene.objects.get(item.get("object", ""))
        if obj is None or obj.type != "MESH":
            continue
        try:
            bvh = BVHTree.FromObject(obj, depsgraph)
            mw = np.array(obj.matrix_world, dtype=np.float64)
            m_inv = np.linalg.inv(mw)
            out.append((bvh, mw, m_inv, float(item.get("margin", 0.005)), item.get("groups", ["*"])))
        except Exception:
            continue
    return out


def _ensure_session_compiled(rig, state: Dict[str, Any], sess: RigRuntimeSession) -> None:
    digest = schema.state_digest(state)
    if sess.config_digest == digest and sess.topologies is not None:
        return
    sess.config_digest = digest
    sess.topologies.clear()
    new_chain_states: Dict[str, solver.ChainSolverState] = {}
    new_soft_states: Dict[str, soft_tissue.SoftTissueGroupState] = {}
    needed = set()
    soft_rels: Dict[str, Tuple[str, np.ndarray, float]] = {}

    for col in state.get("colliders", []):
        if col.get("enabled", True) and col.get("bone"):
            needed.add(col["bone"])

    for grp in state.get("groups", []):
        gname = grp["name"]
        if grp["kind"] == "SOFT_TISSUE":
            old_ss = sess.soft_states.get(gname)
            new_soft_states[gname] = old_ss if old_ss is not None else soft_tissue.SoftTissueGroupState()
            for sb in grp.get("soft_bindings", []):
                dn = sb["deform"]
                pn = sb.get("parent", "")
                db = rig.data.bones.get(dn)
                if db is None:
                    continue
                if pn:
                    needed.add(pn)
                else:
                    needed.add(dn)
                if pn and pn in rig.data.bones:
                    p_rest = np.array(rig.data.bones[pn].matrix_local, dtype=np.float64)
                    d_rest = np.array(db.matrix_local, dtype=np.float64)
                    try:
                        rel = np.linalg.inv(p_rest) @ d_rest
                    except np.linalg.LinAlgError:
                        rel = np.eye(4, dtype=np.float64)
                    soft_rels[dn] = (pn, rel, float(db.length))
                else:
                    soft_rels[dn] = ("", np.eye(4, dtype=np.float64), float(db.length))
        else:
            topo = topology.pack_chain_topology(rig, grp)
            sess.topologies[gname] = topo
            needed.update(topo.external_parents)
            old_cs = sess.chain_states.get(gname)
            if old_cs is not None and len(old_cs.pos) == len(topo.bone_names):
                new_chain_states[gname] = old_cs
            else:
                new_chain_states[gname] = solver.ChainSolverState()

    sess.needed_bones = sorted(needed)
    sess.soft_rel_mats = soft_rels
    sess.chain_states = new_chain_states
    sess.soft_states = new_soft_states
    sess.clear_cache()


def reset_rig_pose(rig, state: Optional[Dict[str, Any]] = None) -> None:
    """Zero all simulated bones & helper bones to clean base pose and clear runtime state."""
    if rig is None or rig.type != "ARMATURE":
        return
    if state is None:
        state = schema.read_state(rig)
    sess = get_session(rig, create=True)
    if sess is not None:
        sess.reset_all()

    fcurve_map = _iter_fcurves_for_action(rig)
    frame_f = float(bpy.context.scene.frame_current) if bpy.context.scene else 1.0

    for grp in state.get("groups", []):
        if grp.get("baked_muted", False):
            continue
        if grp["kind"] == "SOFT_TISSUE":
            for sb in grp.get("soft_bindings", []):
                hpb = rig.pose.bones.get(sb["helper"])
                if hpb is not None:
                    hpb.rotation_mode = "QUATERNION"
                    hpb.location = (0.0, 0.0, 0.0)
                    hpb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
                    hpb.scale = (1.0, 1.0, 1.0)
        else:
            bnames = [b for b in grp.get("bones", []) if b in rig.pose.bones]
            if not bnames:
                continue
            quats, _locs, _scales = sample_base_pose_arrays(rig, bnames, frame_f, fcurve_map)
            for i, bn in enumerate(bnames):
                pb = rig.pose.bones[bn]
                pb.rotation_mode = "QUATERNION"
                pb.rotation_quaternion = tuple(quats[i])


def _action_motion_sig(rig, fcurve_map: Dict[str, List[Any]]) -> Tuple[int, int, float]:
    """Fast O(active_curves) checksum of Base Action keyframes to auto-invalidate RAM cache on edits."""
    ad = rig.animation_data
    act_ptr = ad.action.as_pointer() if (ad is not None and ad.action is not None) else 0
    total_kp = 0
    acc = 0.0
    if fcurve_map:
        for fcs in fcurve_map.values():
            for fc in fcs:
                n = len(fc.keyframe_points)
                total_kp += n
                if n == 0:
                    continue
                if n <= 64:
                    buf = np.empty(n * 2, dtype=np.float64)
                    fc.keyframe_points.foreach_get("co", buf)
                    acc += float(np.sum(buf)) + float(buf[0] * 1.7 + buf[-1] * 2.9)
                else:
                    step = max(1, n // 8)
                    for idx in range(0, n, step):
                        co = fc.keyframe_points[idx].co
                        acc += float(co[0] + co[1] * 2.3)
                    co_last = fc.keyframe_points[-1].co
                    acc += float(co_last[0] + co_last[1] * 2.9)
    return (act_ptr, total_kp, round(acc, 4))


def _frame_anchor_sig(
    rig_mw: np.ndarray,
    bone_world_mats: Dict[str, np.ndarray],
    group_bridge_evals: List[Tuple[str, bool, float]],
) -> Tuple[Any, ...]:
    """Cheap per-frame input signature covering rig transform, anchor bones, and RigUI bridge switches."""
    acc = float(np.sum(rig_mw[:3, :]))
    w = 1.13
    for bn in sorted(bone_world_mats.keys()):
        m = bone_world_mats[bn]
        acc += float(m[0, 3] + m[1, 3] * 1.7 + m[2, 3] * 2.3 + m[0, 1] * 3.1 + m[1, 2] * 4.3) * w
        w += 0.17
    br_sig = tuple((gname, active, round(mix, 4)) for gname, active, mix in group_bridge_evals)
    return (round(acc, 4), br_sig)


def step_rig_frame(
    rig,
    scene,
    frame_float: float,
    *,
    dt: Optional[float] = None,
    use_cache: bool = True,
    write_pose: bool = True,
    force_reset: bool = False,
    depsgraph=None,
) -> Dict[str, Tuple[Optional[Tuple[float, ...]], Tuple[float, ...], Optional[Tuple[float, ...]]]]:
    """Run one physics frame step for all active groups on `rig`.

    Returns dict of written bone transforms: {bone_name: (loc_or_None, quat_wxyz, scale_or_None)}.
    """
    sess = get_session(rig, create=True)
    assert sess is not None
    state = _fast_state(rig, sess)
    gcfg = state["global"]
    if not gcfg.get("enabled", True):
        return {}

    frame_int = int(round(frame_float))
    reset_frame = int(gcfg.get("reset_frame", 1))
    is_reset = force_reset or (frame_int == reset_frame)

    if is_reset:
        reset_rig_pose(rig, state)
        # Initialize solver state cleanly at reset frame so frame+1 starts with zero velocity!
        sess.last_frame = frame_int

    # Collect lightweight input context BEFORE checking RAM cache so Base Action edits / RigUI toggles
    # immediately invalidate stale cached frames!
    rig_mw = np.array(rig.matrix_world, dtype=np.float64)
    eval_rig = rig.evaluated_get(depsgraph) if depsgraph is not None else rig
    pose_bones = eval_rig.pose.bones
    bone_world_mats: Dict[str, np.ndarray] = {}
    for bn in sess.needed_bones:
        pb = pose_bones.get(bn)
        if pb is not None:
            bone_world_mats[bn] = rig_mw @ np.array(pb.matrix, dtype=np.float64)

    fcurve_map = _iter_fcurves_for_action(rig)
    act_sig = _action_motion_sig(rig, fcurve_map)
    if sess.last_action_sig is not None and sess.last_action_sig != act_sig:
        sess.clear_cache()
    sess.last_action_sig = act_sig

    group_evals: List[Tuple[Dict[str, Any], bool, float]] = []
    bridge_sig_items: List[Tuple[str, bool, float]] = []
    for grp in state.get("groups", []):
        active, eff_mix = rig_bridge.evaluate_group_bridge(
            eval_rig, grp, fcurve_map=fcurve_map, frame_float=frame_float
        )
        group_evals.append((grp, active, eff_mix))
        bridge_sig_items.append((grp["name"], active, eff_mix))

    frame_sig = _frame_anchor_sig(rig_mw, bone_world_mats, bridge_sig_items)

    # Check RAM cache hit on sequential replay / scrub-back (only when inputs match exactly!)
    if use_cache and not is_reset and frame_int in sess.ram_cache:
        cached_sig, cached = sess.ram_cache[frame_int]
        if cached_sig == frame_sig:
            if write_pose:
                for bn, (loc_t, q_t, scl_t) in cached.items():
                    pb = rig.pose.bones.get(bn)
                    if pb is not None:
                        pb.rotation_mode = "QUATERNION"
                        if loc_t is not None:
                            pb.location = loc_t
                        pb.rotation_quaternion = q_t
                        if scl_t is not None:
                            pb.scale = scl_t
            sess.last_frame = frame_int
            return cached
        else:
            # External anchor motion or RigUI bridge changed -> drop stale frames at/after this frame
            for fk in [k for k in sess.ram_cache.keys() if k >= frame_int]:
                del sess.ram_cache[fk]

    # Compute real step dt
    fps = float(scene.render.fps) / max(float(scene.render.fps_base), 1e-6)
    base_dt = 1.0 / max(fps, 1.0)
    if dt is None:
        if sess.last_frame is not None and frame_int > sess.last_frame:
            df = min(frame_int - sess.last_frame, 4)
            step_dt = base_dt * float(df)
        else:
            step_dt = base_dt
    else:
        step_dt = float(dt)

    # Derive pure un-simulated soft-tissue deform world matrices using precomputed rest_rel!
    deform_world_mats: Dict[str, np.ndarray] = {}
    deform_lengths: Dict[str, float] = {}
    for dn, (pn, rel_mat, dlen) in sess.soft_rel_mats.items():
        deform_lengths[dn] = dlen
        if pn and pn in bone_world_mats:
            deform_world_mats[dn] = bone_world_mats[pn] @ rel_mat
        elif dn in bone_world_mats:
            deform_world_mats[dn] = bone_world_mats[dn]

    mesh_fallbacks = _collect_mesh_fallbacks(scene, state, depsgraph=depsgraph)
    backend = solver.get_backend(gcfg.get("backend", "NUMPY_XPBD"))

    written: Dict[str, Tuple[Optional[Tuple[float, ...]], Tuple[float, ...], Optional[Tuple[float, ...]]]] = {}

    # Fast collider build: group colliders by group_set key so identical group masks build ONCE per frame!
    wc_by_key: Dict[str, col_mod.WorldColliders] = {}
    all_cols = state.get("colliders", [])
    sess.latest_world_colliders = None

    # Pre-resolve local pose_bones map once
    dst_pose_bones = rig.pose.bones
    is_fast_mode = gcfg.get("sync_mode", "FAST_SINGLE_PASS") == "FAST_SINGLE_PASS"

    for grp, active, eff_mix in group_evals:
        gname = grp["name"]
        if not active:
            # If baked_muted, leave NLA-driven pose bones untouched; otherwise reset cleanly to base/identity
            # so toggling a RigUI switch or group off mid-animation NEVER freezes stale simulation offset!
            if grp.get("baked_muted", False):
                continue
            if grp["kind"] == "SOFT_TISSUE":
                sstate = sess.soft_states.get(gname)
                if sstate is not None:
                    sstate.reset()
                zero_loc = (0.0, 0.0, 0.0)
                id_q = (1.0, 0.0, 0.0, 0.0)
                one_scl = (1.0, 1.0, 1.0)
                for sb in grp.get("soft_bindings", []):
                    hname = sb["helper"]
                    written[hname] = (zero_loc, id_q, one_scl)
                    if write_pose:
                        hpb = dst_pose_bones.get(hname)
                        if hpb is not None:
                            hpb.rotation_mode = "QUATERNION"
                            hpb.location = zero_loc
                            hpb.rotation_quaternion = id_q
                            hpb.scale = one_scl
            else:
                cstate = sess.chain_states.get(gname)
                if cstate is not None:
                    cstate.reset()
                topo = sess.topologies.get(gname)
                if topo is not None and len(topo.bone_names) > 0:
                    base_q, _bl, _bs = sample_base_pose_arrays(rig, topo.bone_names, frame_float, fcurve_map)
                    for bn, q_row in zip(topo.bone_names, base_q.tolist()):
                        written[bn] = (None, tuple(q_row), None)
                        if write_pose:
                            pb = dst_pose_bones.get(bn)
                            if pb is not None:
                                pb.rotation_mode = "QUATERNION"
                                pb.rotation_quaternion = q_row
            continue

        # Share WorldColliders across groups matching the exact same active collider indices
        col_key = ",".join(
            c["id"] for c in all_cols if c.get("enabled", True) and ("*" in c.get("groups", ["*"]) or gname in c.get("groups", ["*"]))
        )
        wc = wc_by_key.get(col_key)
        if wc is None:
            wc = col_mod.build_world_colliders(all_cols, bone_world_mats, rig_mw, gname, mesh_fallbacks=mesh_fallbacks)
            wc_by_key[col_key] = wc
            if sess.latest_world_colliders is None:
                sess.latest_world_colliders = wc

        if grp["kind"] == "SOFT_TISSUE":
            sstate = sess.soft_states.setdefault(gname, soft_tissue.SoftTissueGroupState())
            res_map = soft_tissue.step_soft_tissue_group(
                grp.get("soft_bindings", []),
                sstate,
                grp["params"],
                gcfg,
                deform_world_mats,
                deform_lengths,
                wc,
                step_dt,
                eff_mix,
            )
            for helper_name, (loc_arr, q_arr, scl_arr) in res_map.items():
                loc_t = (float(loc_arr[0]), float(loc_arr[1]), float(loc_arr[2]))
                q_t = (float(q_arr[0]), float(q_arr[1]), float(q_arr[2]), float(q_arr[3]))
                scl_t = (float(scl_arr[0]), float(scl_arr[1]), float(scl_arr[2]))
                written[helper_name] = (loc_t, q_t, scl_t)
                if write_pose:
                    hpb = dst_pose_bones.get(helper_name)
                    if hpb is not None:
                        hpb.location = loc_t
                        hpb.rotation_quaternion = q_t
                        hpb.scale = scl_t
        else:
            topo = sess.topologies.get(gname)
            if topo is None or len(topo.bone_names) == 0:
                continue
            cstate = sess.chain_states.setdefault(gname, solver.ChainSolverState())
            base_q, base_l, base_s = sample_base_pose_arrays(rig, topo.bone_names, frame_float, fcurve_map)
            # In FAST_SINGLE_PASS live preview, cap substeps to 2 (unconditionally stable implicit spring!)
            # EXACT mode and Bake always use full authored substeps.
            step_params = grp["params"]
            if is_fast_mode and step_params.get("substeps", 4) > 2:
                step_params = {**step_params, "substeps": 2}
            out_q = backend.step_chain_group(
                topo,
                cstate,
                step_params,
                gcfg,
                bone_world_mats,
                rig_mw,
                base_q,
                base_l,
                base_s,
                wc,
                step_dt,
                eff_mix,
            )
            q_list = out_q.tolist()
            if write_pose:
                for bn, q_row in zip(topo.bone_names, q_list):
                    pb = dst_pose_bones.get(bn)
                    if pb is not None:
                        pb.rotation_quaternion = q_row
                    written[bn] = (None, tuple(q_row), None)
            else:
                for bn, q_row in zip(topo.bone_names, q_list):
                    written[bn] = (None, tuple(q_row), None)

    if use_cache and not is_reset and len(sess.ram_cache) < 2000:
        sess.ram_cache[frame_int] = (frame_sig, written)
    sess.last_frame = frame_int
    return written


def _active_physics_rigs(scene) -> List[Any]:
    rigs = []
    for obj in scene.objects:
        if obj.type == "ARMATURE" and not obj.library and schema.has_state(obj):
            rigs.append(obj)
    return rigs


def _step_scene_for_mode(scene, target_mode: str, depsgraph=None) -> None:
    global _IN_HANDLER
    if _IN_HANDLER or _SUSPENDED or scene is None:
        return
    rigs = _active_physics_rigs(scene)
    if not rigs:
        return
    _IN_HANDLER = True
    try:
        frame_f = float(scene.frame_current) + float(scene.frame_subframe)
        for rig in rigs:
            sess = get_session(rig, create=True)
            assert sess is not None
            state = _fast_state(rig, sess)
            gcfg = state["global"]
            if not gcfg.get("enabled", True):
                continue
            if gcfg.get("sync_mode", "FAST_SINGLE_PASS") != target_mode:
                continue
            written = step_rig_frame(rig, scene, frame_f, use_cache=True, write_pose=True, depsgraph=depsgraph)
            if written and target_mode == "EXACT":
                rig.update_tag()
    except Exception as exc:
        # Never crash Blender's playback loop on unexpected user edits; log distinct error once
        global _LAST_HANDLER_ERR
        msg = f"{type(exc).__name__}: {exc}"
        if msg != _LAST_HANDLER_ERR:
            _LAST_HANDLER_ERR = msg
            print(f"[rigging_workflow.bone_physics] 实时解算跳过异常: {msg}")
    finally:
        _IN_HANDLER = False


@persistent
def _on_frame_change_pre(scene, depsgraph=None):
    global _LAST_PRE_KEY
    if _SUSPENDED or scene is None:
        return
    key = (scene.as_pointer(), int(scene.frame_current), int(round(scene.frame_subframe * 10000)))
    if _LAST_PRE_KEY == key:
        return
    _LAST_PRE_KEY = key
    _step_scene_for_mode(scene, "FAST_SINGLE_PASS", depsgraph=depsgraph)


@persistent
def _on_frame_change_post(scene, depsgraph=None):
    global _LAST_POST_KEY
    if _SUSPENDED or scene is None:
        return
    key = (scene.as_pointer(), int(scene.frame_current), int(round(scene.frame_subframe * 10000)))
    if _LAST_POST_KEY == key:
        return
    _LAST_POST_KEY = key
    _step_scene_for_mode(scene, "EXACT", depsgraph=depsgraph)


@persistent
def _on_load_pre(_dummy=None):
    clear_all_sessions()


def _driver_motion_signature(rig, state: Dict[str, Any], sess: RigRuntimeSession) -> float:
    """Cheap scalar checksum of external anchor world matrices to detect paused bone dragging."""
    rig_mw = np.array(rig.matrix_world, dtype=np.float64)
    acc = float(np.sum(rig_mw[:3, 3]))
    checked = set()
    for topo in sess.topologies.values():
        for pn in topo.external_parents:
            if pn not in checked:
                checked.add(pn)
                pb = rig.pose.bones.get(pn)
                if pb is not None:
                    m = pb.matrix
                    acc += float(m[0][3] + m[1][3] * 1.7 + m[2][3] * 2.3 + m[0][1] * 3.1 + m[1][2] * 4.3)
    for grp in state.get("groups", []):
        if grp["kind"] == "SOFT_TISSUE":
            for sb in grp.get("soft_bindings", []):
                pn = sb.get("parent", "") or sb.get("deform", "")
                if pn and pn not in checked:
                    checked.add(pn)
                    pb = rig.pose.bones.get(pn)
                    if pb is not None:
                        m = pb.matrix
                        acc += float(m[0][3] + m[1][3] * 1.7 + m[2][3] * 2.3 + m[0][1] * 3.1)
    return acc


def _paused_recoil_timer() -> float:
    """Lightweight timer for toggleable paused viewport bone-drag recoil (sleeps when idle)."""
    global _IN_HANDLER
    if _SUSPENDED or _IN_HANDLER or bpy.app.background:
        return 0.25
    try:
        ctx = bpy.context
        screen = getattr(ctx, "screen", None)
        scene = getattr(ctx, "scene", None)
        if scene is None or (screen is not None and screen.is_animation_playing):
            return 0.15

        rigs = _active_physics_rigs(scene)
        any_recoil = False
        any_moving = False
        for rig in rigs:
            state = schema.read_state(rig)
            gcfg = state["global"]
            if not gcfg.get("enabled", True) or not gcfg.get("pause_drag_recoil", False):
                continue
            any_recoil = True
            sess = get_session(rig, create=True)
            assert sess is not None
            _ensure_session_compiled(rig, state, sess)
            sig = _driver_motion_signature(rig, state, sess)
            moved = sess.last_driver_sig is None or abs(sig - sess.last_driver_sig) > 1e-5
            sess.last_driver_sig = sig
            if moved:
                sess.recoil_idle_ticks = 0
                sess.clear_cache()
            else:
                sess.recoil_idle_ticks += 1

            # Step for ~1.5s (45 ticks at 30 Hz) after last drag movement so recoil settles cleanly, then sleep!
            if sess.recoil_idle_ticks <= 45:
                any_moving = True
                _IN_HANDLER = True
                try:
                    frame_f = float(scene.frame_current)
                    step_rig_frame(rig, scene, frame_f, dt=1.0 / 30.0, use_cache=False, write_pose=True, force_reset=False)
                    rig.update_tag()
                finally:
                    _IN_HANDLER = False

        if not any_recoil:
            return 0.4
        return (1.0 / 30.0) if any_moving else 0.12
    except Exception:
        return 0.3


def register() -> None:
    global _HANDLERS_INSTALLED, _TIMER_REGISTERED
    if _on_frame_change_pre not in bpy.app.handlers.frame_change_pre:
        bpy.app.handlers.frame_change_pre.append(_on_frame_change_pre)
    if _on_frame_change_post not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(_on_frame_change_post)
    if _on_load_pre not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_on_load_pre)
    _HANDLERS_INSTALLED = True

    if not bpy.app.background and not _TIMER_REGISTERED:
        if not bpy.app.timers.is_registered(_paused_recoil_timer):
            bpy.app.timers.register(_paused_recoil_timer, first_interval=0.25, persistent=True)
        _TIMER_REGISTERED = True


def unregister() -> None:
    global _HANDLERS_INSTALLED, _TIMER_REGISTERED
    if _on_frame_change_pre in bpy.app.handlers.frame_change_pre:
        bpy.app.handlers.frame_change_pre.remove(_on_frame_change_pre)
    if _on_frame_change_post in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(_on_frame_change_post)
    if _on_load_pre in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load_pre)
    _HANDLERS_INSTALLED = False

    if _TIMER_REGISTERED:
        try:
            if bpy.app.timers.is_registered(_paused_recoil_timer):
                bpy.app.timers.unregister(_paused_recoil_timer)
        except Exception:
            pass
        _TIMER_REGISTERED = False
    clear_all_sessions()
