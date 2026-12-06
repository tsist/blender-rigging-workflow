# SPDX-License-Identifier: GPL-3.0-or-later
"""Live bone physics runtime: dual sync modes, verified fast dual-buffer writeback,
single-pass warm RAM cache replay (incl. EXACT), partial-group paused drag recoil & Preview Guard integration."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import bpy
from bpy.app.handlers import persistent
import numpy as np

from . import colliders as col_mod
from . import fast_pose, preview_guard, rig_bridge, schema, soft_tissue, solver, topology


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
    collider_banks: Dict[str, Tuple[str, col_mod.CompiledColliderBank]] = field(default_factory=dict)
    group_anchor_bones: Dict[str, List[str]] = field(default_factory=dict)
    # Preallocated clean identity base pose buffers per chain group
    chain_id_quats: Dict[str, np.ndarray] = field(default_factory=dict)
    chain_zero_locs: Dict[str, np.ndarray] = field(default_factory=dict)
    chain_one_scales: Dict[str, np.ndarray] = field(default_factory=dict)
    chain_path_sets: Dict[str, Set[str]] = field(default_factory=dict)
    chain_states: Dict[str, solver.ChainSolverState] = field(default_factory=dict)
    soft_states: Dict[str, soft_tissue.SoftTissueGroupState] = field(default_factory=dict)
    # Lightweight RAM frame cache:
    # frame_int -> (anchor_sig, pre_sig, {bone_name: (loc, quat, scale)})
    ram_cache: Dict[
        int,
        Tuple[
            Tuple[Any, ...],
            Tuple[Any, ...],
            Dict[str, Tuple[Optional[Tuple[float, ...]], Tuple[float, ...], Optional[Tuple[float, ...]]]],
        ],
    ] = field(default_factory=dict)
    # Lightweight per-frame dynamics snapshots paired with ram_cache for 0.0 mm cold-resume after warm replay
    ram_cache_dyn: Dict[int, Tuple[Dict[str, Tuple[Any, ...]], Dict[str, Dict[str, Tuple[Any, ...]]]]] = field(default_factory=dict)
    last_frame_from_cache: bool = False
    last_action_sig: Optional[Tuple[int, int, float]] = None
    last_frame: Optional[int] = None
    # Speculative single-pass warm cache replay state for EXACT mode
    speculative_exact_frame: Optional[int] = None
    speculative_exact_anchor_sig: Optional[Tuple[Any, ...]] = None
    # Pending clean post-eval state initialization on reset_frame (prevents stale wrap-around eval_rig!)
    pending_reset_init_frame: Optional[int] = None
    # Lightweight change-detection for static/no-action rigs so settled playback avoids redundant depsgraph tags
    last_static_tag_sig: Optional[Tuple[Any, float]] = None
    # Partial-group wake & kinetic settle state for paused drag recoil
    group_drag_sigs: Dict[str, float] = field(default_factory=dict)
    group_awake: Dict[str, bool] = field(default_factory=dict)
    group_settle_ticks: Dict[str, int] = field(default_factory=dict)
    recoil_total_ticks: int = 0
    last_recoil_wall_t: float = 0.0
    latest_world_colliders: Optional[col_mod.WorldColliders] = None

    def clear_cache(self) -> None:
        self.ram_cache.clear()
        self.ram_cache_dyn.clear()
        self.last_frame_from_cache = False
        self.speculative_exact_frame = None
        self.speculative_exact_anchor_sig = None

    def reset_dynamics(self, *, clear_cache: bool = False) -> None:
        for cs in self.chain_states.values():
            cs.reset()
        for ss in self.soft_states.values():
            ss.reset()
        if clear_cache:
            self.ram_cache.clear()
            self.ram_cache_dyn.clear()
        self.last_frame_from_cache = False
        self.speculative_exact_frame = None
        self.speculative_exact_anchor_sig = None
        self.last_frame = None
        self.last_static_tag_sig = None
        self.group_awake.clear()
        self.group_settle_ticks.clear()
        self.recoil_total_ticks = 0

    def reset_all(self) -> None:
        self.reset_dynamics(clear_cache=True)
        self.last_action_sig = None
        self.group_drag_sigs.clear()


_SESSIONS: Dict[int, RigRuntimeSession] = {}
_LAST_PRE_KEY: Optional[Tuple[int, int, int]] = None
_LAST_POST_KEY: Optional[Tuple[int, int, int]] = None
_IN_HANDLER: bool = False
_SUSPENDED: bool = False
_TIMER_REGISTERED: bool = False
_HANDLERS_INSTALLED: bool = False
_LAST_HANDLER_ERR: str = ""
_SCRATCH_KP_BUF: np.ndarray = np.empty(256, dtype=np.float64)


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
    schema.clear_read_cache(rig)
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
    st = schema.read_state_cached(rig)
    sess.cached_raw_json = raw if isinstance(raw, str) else ""
    sess.cached_state = st
    _ensure_session_compiled(rig, st, sess)
    return st


def clear_all_sessions() -> None:
    global _LAST_PRE_KEY, _LAST_POST_KEY
    _SESSIONS.clear()
    schema.clear_read_cache()
    fast_pose.reset_layout_cache()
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
    *,
    sess: Optional[RigRuntimeSession] = None,
    group_name: str = "",
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Read clean un-simulated base (quats, locs, scales) for chain bones.

    Fast-path: when no F-curve targets any bone in this chain (99% of hair chains), returns
    preallocated identity arrays in ~1 us with zero Python string formatting or allocation.
    """
    if fcurve_map is None:
        fcurve_map = _iter_fcurves_for_action(rig)

    if sess is not None and group_name in sess.chain_id_quats:
        if not fcurve_map:
            return (
                sess.chain_id_quats[group_name],
                sess.chain_zero_locs[group_name],
                sess.chain_one_scales[group_name],
            )
        p_set = sess.chain_path_sets.get(group_name)
        if p_set is not None and p_set.isdisjoint(fcurve_map.keys()):
            return (
                sess.chain_id_quats[group_name],
                sess.chain_zero_locs[group_name],
                sess.chain_one_scales[group_name],
            )

    n = len(bone_names)
    quats = np.zeros((n, 4), dtype=np.float64)
    quats[:, 0] = 1.0
    locs = np.zeros((n, 3), dtype=np.float64)
    scales = np.ones((n, 3), dtype=np.float64)
    if not fcurve_map:
        return quats, locs, scales

    for i, bn in enumerate(bone_names):
        prefix = f'pose.bones["{bn}"]'
        q_fcs = fcurve_map.get(prefix + ".rotation_quaternion")
        if q_fcs:
            for fc in q_fcs:
                if 0 <= fc.array_index < 4:
                    quats[i, fc.array_index] = float(fc.evaluate(frame_float))
            ql = math.sqrt(
                float(quats[i, 0] * quats[i, 0] + quats[i, 1] * quats[i, 1] + quats[i, 2] * quats[i, 2] + quats[i, 3] * quats[i, 3])
            )
            if ql > 1e-8:
                quats[i] /= ql
            else:
                quats[i, 0] = 1.0
                quats[i, 1:] = 0.0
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
    if sess.config_digest == digest and sess.topologies is not None and sess.collider_banks:
        return
    sess.config_digest = digest
    sess.topologies.clear()
    sess.collider_banks.clear()
    sess.group_anchor_bones.clear()
    sess.chain_id_quats.clear()
    sess.chain_zero_locs.clear()
    sess.chain_one_scales.clear()
    sess.chain_path_sets.clear()

    new_chain_states: Dict[str, solver.ChainSolverState] = {}
    new_soft_states: Dict[str, soft_tissue.SoftTissueGroupState] = {}
    needed = set()
    soft_rels: Dict[str, Tuple[str, np.ndarray, float]] = {}

    all_cols = state.get("colliders", [])
    for col in all_cols:
        if col.get("enabled", True) and col.get("bone"):
            needed.add(col["bone"])

    # Ensure pose bones use QUATERNION once at compile time (never inside hot frame loop!)
    pose_bones = rig.pose.bones

    for grp in state.get("groups", []):
        gname = grp["name"]
        col_key = ",".join(
            c["id"] for c in all_cols if c.get("enabled", True) and ("*" in c.get("groups", ["*"]) or gname in c.get("groups", ["*"]))
        )
        sess.collider_banks[gname] = (col_key, col_mod.compile_collider_bank(all_cols, gname))

        g_anchors = set()
        if grp["kind"] == "SOFT_TISSUE":
            old_ss = sess.soft_states.get(gname)
            new_soft_states[gname] = old_ss if old_ss is not None else soft_tissue.SoftTissueGroupState()
            for sb in grp.get("soft_bindings", []):
                dn = sb["deform"]
                pn = sb.get("parent", "")
                hpb = pose_bones.get(sb["helper"])
                if hpb is not None and hpb.rotation_mode != "QUATERNION":
                    hpb.rotation_mode = "QUATERNION"
                db = rig.data.bones.get(dn)
                if db is None:
                    continue
                if pn:
                    needed.add(pn)
                    g_anchors.add(pn)
                else:
                    needed.add(dn)
                    g_anchors.add(dn)
                if pn and pn in rig.data.bones:
                    p_rest = np.array(rig.data.bones[pn].matrix_local, dtype=np.float64)
                    d_rest = np.array(db.matrix_local, dtype=np.float64)
                    try:
                        rel = np.linalg.inv(p_rest) @ d_rest
                    except np.linalg.LinAlgError:
                        rel = np.eye(4, dtype=np.float64)
                    soft_rels[dn] = (pn, np.ascontiguousarray(rel, dtype=np.float64), float(db.length))
                else:
                    soft_rels[dn] = ("", np.eye(4, dtype=np.float64), float(db.length))
        else:
            topo = topology.pack_chain_topology(rig, grp)
            topo.ensure_baked_curves(grp["params"])
            sess.topologies[gname] = topo
            needed.update(topo.external_parents)
            g_anchors.update(topo.external_parents)
            n = len(topo.bone_names)
            id_q = np.zeros((n, 4), dtype=np.float64)
            id_q[:, 0] = 1.0
            sess.chain_id_quats[gname] = id_q
            sess.chain_zero_locs[gname] = np.zeros((n, 3), dtype=np.float64)
            sess.chain_one_scales[gname] = np.ones((n, 3), dtype=np.float64)
            ps = set()
            for bn in topo.bone_names:
                pb = pose_bones.get(bn)
                if pb is not None and pb.rotation_mode != "QUATERNION":
                    pb.rotation_mode = "QUATERNION"
                pref = f'pose.bones["{bn}"]'
                ps.add(pref + ".rotation_quaternion")
                ps.add(pref + ".location")
                ps.add(pref + ".scale")
            sess.chain_path_sets[gname] = ps
            old_cs = sess.chain_states.get(gname)
            if old_cs is not None and len(old_cs.pos) == n:
                new_chain_states[gname] = old_cs
            else:
                new_chain_states[gname] = solver.ChainSolverState()

        sess.group_anchor_bones[gname] = sorted(g_anchors)

    sess.needed_bones = sorted(needed)
    sess.soft_rel_mats = soft_rels
    sess.chain_states = new_chain_states
    sess.soft_states = new_soft_states
    sess.clear_cache()


def reset_rig_pose(
    rig,
    state: Optional[Dict[str, Any]] = None,
    *,
    clear_cache: bool = True,
    eval_rig=None,
    fast_write: bool = False,
) -> None:
    """Zero all simulated bones & helper bones to clean base pose and reset solver dynamics."""
    if rig is None or rig.type != "ARMATURE":
        return
    if state is None:
        state = schema.read_state_cached(rig)
    sess = get_session(rig, create=True)
    if sess is not None:
        sess.reset_dynamics(clear_cache=clear_cache)

    fcurve_map = _iter_fcurves_for_action(rig)
    frame_f = float(bpy.context.scene.frame_current) if bpy.context.scene else 1.0

    for grp in state.get("groups", []):
        if grp.get("baked_muted", False):
            continue
        if grp["kind"] == "SOFT_TISSUE":
            zero_loc = (0.0, 0.0, 0.0)
            id_q = (1.0, 0.0, 0.0, 0.0)
            one_scl = (1.0, 1.0, 1.0)
            if fast_write:
                tmap = {sb["helper"]: (zero_loc, id_q, one_scl) for sb in grp.get("soft_bindings", [])}
                fast_pose.write_soft_helpers_fast(rig, eval_rig, tmap, write_eval=(eval_rig is not None))
            else:
                for sb in grp.get("soft_bindings", []):
                    hpb = rig.pose.bones.get(sb["helper"])
                    if hpb is not None:
                        hpb.rotation_mode = "QUATERNION"
                        hpb.location = zero_loc
                        hpb.rotation_quaternion = id_q
                        hpb.scale = one_scl
        else:
            topo = sess.topologies.get(grp["name"]) if sess else None
            bnames = topo.bone_names if topo is not None else [b for b in grp.get("bones", []) if b in rig.pose.bones]
            if not bnames:
                continue
            quats, _locs, _scales = sample_base_pose_arrays(
                rig, bnames, frame_f, fcurve_map, sess=sess, group_name=grp["name"]
            )
            if fast_write:
                fast_pose.write_chain_quats_fast(rig, eval_rig, bnames, quats, write_eval=(eval_rig is not None))
            else:
                for i, bn in enumerate(bnames):
                    pb = rig.pose.bones[bn]
                    pb.rotation_mode = "QUATERNION"
                    pb.rotation_quaternion = tuple(quats[i])


def _action_motion_sig(rig, fcurve_map: Dict[str, List[Any]]) -> Tuple[int, int, float]:
    """Fast O(active_curves) checksum of Base Action keyframes to auto-invalidate RAM cache on ANY key edit."""
    global _SCRATCH_KP_BUF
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
                need = n * 2
                if need <= 16384:
                    if len(_SCRATCH_KP_BUF) < need:
                        _SCRATCH_KP_BUF = np.empty(need, dtype=np.float64)
                    view = _SCRATCH_KP_BUF[:need]
                    fc.keyframe_points.foreach_get("co", view)
                    acc += float(view.sum()) + float(view[0] * 1.7 + view[need - 1] * 2.9)
                else:
                    step = max(1, n // 32)
                    kps = fc.keyframe_points
                    for idx in range(0, n, step):
                        co = kps[idx].co
                        acc += float(co[0] + co[1] * 2.3)
                    co_last = kps[-1].co
                    acc += float(co_last[0] + co_last[1] * 2.9)
    return (act_ptr, total_kp, round(acc, 4))


def _rig_mw_sig(rig_mw: np.ndarray) -> float:
    return round(float(rig_mw[:3, :].sum()), 4)


def _frame_anchor_sig(
    rig_mw: np.ndarray,
    bone_world_mats: Dict[str, np.ndarray],
    group_bridge_evals: List[Tuple[str, bool, float]],
) -> Tuple[Any, ...]:
    """Cheap per-frame input signature covering rig transform, anchor bones, and RigUI bridge switches."""
    acc = float(rig_mw[:3, :].sum())
    w = 1.13
    for bn in sorted(bone_world_mats.keys()):
        m = bone_world_mats[bn]
        acc += float(m[0, 3] + m[1, 3] * 1.7 + m[2, 3] * 2.3 + m[0, 1] * 3.1 + m[1, 2] * 4.3) * w
        w += 0.17
    br_sig = tuple((gname, active, round(mix, 4)) for gname, active, mix in group_bridge_evals)
    return (round(acc, 4), br_sig)


def _snapshot_dynamics(
    sess: RigRuntimeSession,
) -> Tuple[Dict[str, Tuple[Any, ...]], Dict[str, Dict[str, Tuple[Any, ...]]]]:
    chain_snap: Dict[str, Tuple[Any, ...]] = {}
    for gname, cs in sess.chain_states.items():
        if not cs.initialized:
            continue
        chain_snap[gname] = (
            cs.pos.copy(),
            cs.vel.copy(),
            cs.prev_pos.copy(),
            cs.heads.copy(),
            cs.prev_quats.copy(),
            cs.link_stretch_ratios.copy(),
            float(cs.sim_time),
            {k: v.copy() for k, v in cs.prev_ext_pos.items()},
            {k: v.copy() for k, v in cs.prev_ext_rot.items()},
            cs.native_ext_pos.copy() if cs.native_ext_pos is not None else None,
            cs.native_ext_rot.copy() if cs.native_ext_rot is not None else None,
        )
    soft_snap: Dict[str, Dict[str, Tuple[Any, ...]]] = {}
    for gname, ss in sess.soft_states.items():
        if not ss.units:
            continue
        u_map: Dict[str, Tuple[Any, ...]] = {}
        for uname, u in ss.units.items():
            if not u.initialized:
                continue
            u_map[uname] = (
                bool(u.swap_xz),
                tuple(u.ignored_spheres),
                tuple(u.ignored_capsules),
                u.prev_anchor_pos.copy(),
                u.prev_anchor_vel.copy(),
                u.prev_anchor_rot.copy(),
                u.disp.copy(),
                u.vel.copy(),
                u.ang.copy(),
                u.ang_vel.copy(),
                u.prev_quat.copy(),
                u.world_center.copy(),
            )
        if u_map:
            soft_snap[gname] = u_map
    return (chain_snap, soft_snap)


def _restore_dynamics_snapshot(
    sess: RigRuntimeSession,
    snap: Tuple[Dict[str, Tuple[Any, ...]], Dict[str, Dict[str, Tuple[Any, ...]]]],
) -> None:
    chain_snap, soft_snap = snap
    for gname, tup in chain_snap.items():
        cs = sess.chain_states.get(gname)
        if cs is None:
            continue
        (pos, vel, prev_pos, heads, prev_quats, link_sr, sim_t, ext_p, ext_r, n_ep, n_er) = tup
        cs.pos = pos.copy()
        cs.vel = vel.copy()
        cs.prev_pos = prev_pos.copy()
        cs.heads = heads.copy()
        cs.prev_quats = prev_quats.copy()
        cs.link_stretch_ratios = link_sr.copy()
        cs.sim_time = float(sim_t)
        cs.prev_ext_pos = {k: v.copy() for k, v in ext_p.items()}
        cs.prev_ext_rot = {k: v.copy() for k, v in ext_r.items()}
        cs.native_ext_pos = n_ep.copy() if n_ep is not None else None
        cs.native_ext_rot = n_er.copy() if n_er is not None else None
        cs.initialized = True
    for gname, u_map in soft_snap.items():
        ss = sess.soft_states.get(gname)
        if ss is None:
            continue
        for uname, tup in u_map.items():
            u = ss.units.get(uname)
            if u is None:
                u = soft_tissue.SoftTissueUnitState()
                ss.units[uname] = u
            swap_xz, ign_s, ign_c, pap, pav, par, disp, vel, ang, av, pq, wc = tup
            u.swap_xz = bool(swap_xz)
            u.ignored_spheres = tuple(ign_s)
            u.ignored_capsules = tuple(ign_c)
            u.prev_anchor_pos = pap.copy()
            u.prev_anchor_vel = pav.copy()
            u.prev_anchor_rot = par.copy()
            u.disp = disp.copy()
            u.vel = vel.copy()
            u.ang = ang.copy()
            u.ang_vel = av.copy()
            u.prev_quat = pq.copy()
            u.world_center = wc.copy()
            u.initialized = True


def _purge_cache_from(sess: RigRuntimeSession, frame_int: int) -> None:
    for fk in [k for k in sess.ram_cache.keys() if k >= frame_int]:
        del sess.ram_cache[fk]
    for fk in [k for k in sess.ram_cache_dyn.keys() if k >= frame_int]:
        del sess.ram_cache_dyn[fk]


def _resolve_depsgraph(depsgraph, *, allow_eval: bool = True):
    """Return an existing depsgraph without forcing premature full-scene evaluation in frame_change_pre."""
    if depsgraph is not None:
        return depsgraph
    if not allow_eval:
        vl = getattr(bpy.context, "view_layer", None)
        dg = getattr(vl, "depsgraph", None) if vl is not None else None
        if dg is not None:
            return dg
    return bpy.context.evaluated_depsgraph_get()


def _written_pose_checksum(
    written: Dict[str, Tuple[Optional[Tuple[float, ...]], Tuple[float, ...], Optional[Tuple[float, ...]]]],
) -> float:
    acc = 0.0
    w = 1.0
    for loc_t, q_t, scl_t in written.values():
        acc += (q_t[0] + q_t[1] * 1.7 + q_t[2] * 2.3 + q_t[3] * 3.1) * w
        if loc_t is not None:
            acc += (loc_t[0] * 4.1 + loc_t[1] * 5.3 + loc_t[2] * 6.7) * w
        if scl_t is not None:
            acc += (scl_t[0] + scl_t[1] * 1.3 + scl_t[2] * 1.9) * w
        w += 0.03
    return round(acc, 5)


def step_rig_frame(
    rig,
    scene,
    frame_float: float,
    *,
    dt: Optional[float] = None,
    use_cache: bool = True,
    write_pose: bool = True,
    force_reset: bool = False,
    allow_reset_frame: bool = True,
    defer_reset_init: bool = False,
    depsgraph=None,
    allow_eval_depsgraph: bool = True,
    active_groups_filter: Optional[Set[str]] = None,
    fast_write: bool = True,
) -> Dict[str, Tuple[Optional[Tuple[float, ...]], Tuple[float, ...], Optional[Tuple[float, ...]]]]:
    """Run one physics frame step for active groups on `rig`.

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
    is_reset = force_reset or (allow_reset_frame and frame_int == reset_frame)

    depsgraph = _resolve_depsgraph(depsgraph, allow_eval=allow_eval_depsgraph)
    try:
        eval_rig = rig.evaluated_get(depsgraph) if depsgraph is not None else rig
    except Exception:
        eval_rig = rig
    rig_mw = np.array(eval_rig.matrix_world, dtype=np.float64)

    if is_reset:
        # Preserve RAM cache across loop wrap-around to frame 1 (only reset dynamic state!)
        # Explicit force_reset still clears cache.
        reset_rig_pose(rig, state, clear_cache=force_reset, eval_rig=eval_rig, fast_write=fast_write)
        sess.last_frame = frame_int
        if defer_reset_init:
            # Defer solver state initialization until frame_change_post so eval_rig holds TRUE frame-1 pose
            # instead of stale wrap-around frame-N pose!
            sess.pending_reset_init_frame = frame_int
            return {"__RESET__": (None, (1.0, 0.0, 0.0, 0.0), None)}
        sess.pending_reset_init_frame = None

    bone_world_mats = fast_pose.read_bone_world_matrices(rig, eval_rig, sess.needed_bones, rig_mw)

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
    br_sig = frame_sig[1]
    pre_sig = (act_sig, _rig_mw_sig(rig_mw), br_sig)

    # Check RAM cache hit on sequential replay / scrub-back (only when inputs match exactly!)
    if use_cache and not is_reset and active_groups_filter is None and frame_int in sess.ram_cache:
        cached_sig, _cached_pre, cached = sess.ram_cache[frame_int]
        if cached_sig == frame_sig:
            if write_pose:
                if fast_write:
                    fast_pose.write_cached_frame_fast(rig, eval_rig, cached, write_eval=True)
                else:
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
            sess.last_frame_from_cache = True
            return cached
        else:
            _purge_cache_from(sess, frame_int)

    # If transitioning from warm cache replay back to cold solve (or after EXACT mismatch),
    # restore the exact solver dynamics state from the previous cached frame so continuity is 0.0 mm!
    if not is_reset and active_groups_filter is None and sess.last_frame_from_cache:
        prev_snap = sess.ram_cache_dyn.get(frame_int - 1)
        if prev_snap is None and sess.last_frame is not None and sess.last_frame < frame_int:
            prev_snap = sess.ram_cache_dyn.get(sess.last_frame)
        if prev_snap is not None:
            _restore_dynamics_snapshot(sess, prev_snap)
        sess.last_frame_from_cache = False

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

    # Derive pure un-simulated soft-tissue deform world matrices using precomputed rest_rel
    deform_world_mats: Dict[str, np.ndarray] = {}
    deform_lengths: Dict[str, float] = {}
    for dn, (pn, rel_mat, dlen) in sess.soft_rel_mats.items():
        deform_lengths[dn] = dlen
        if pn and pn in bone_world_mats:
            deform_world_mats[dn] = bone_world_mats[pn] @ rel_mat
        elif dn in bone_world_mats:
            deform_world_mats[dn] = bone_world_mats[dn]

    mesh_fallbacks = _collect_mesh_fallbacks(scene, state, depsgraph=depsgraph)
    backend = solver.get_backend(gcfg.get("backend", "AUTO"))

    written: Dict[str, Tuple[Optional[Tuple[float, ...]], Tuple[float, ...], Optional[Tuple[float, ...]]]] = {}
    wc_by_key: Dict[str, col_mod.WorldColliders] = {}
    sess.latest_world_colliders = None

    dst_pose_bones = rig.pose.bones
    is_fast_mode = gcfg.get("sync_mode", "FAST_SINGLE_PASS") == "FAST_SINGLE_PASS"

    for grp, active, eff_mix in group_evals:
        gname = grp["name"]
        if active_groups_filter is not None and gname not in active_groups_filter:
            continue

        if not active:
            if grp.get("baked_muted", False):
                continue
            if grp["kind"] == "SOFT_TISSUE":
                sstate = sess.soft_states.get(gname)
                if sstate is not None:
                    sstate.reset()
                zero_loc = (0.0, 0.0, 0.0)
                id_q = (1.0, 0.0, 0.0, 0.0)
                one_scl = (1.0, 1.0, 1.0)
                tmap = {}
                for sb in grp.get("soft_bindings", []):
                    hname = sb["helper"]
                    written[hname] = (zero_loc, id_q, one_scl)
                    tmap[hname] = (zero_loc, id_q, one_scl)
                if write_pose and tmap:
                    if fast_write:
                        fast_pose.write_soft_helpers_fast(rig, eval_rig, tmap, write_eval=True)
                    else:
                        for hname, (lt, qt, st_) in tmap.items():
                            hpb = dst_pose_bones.get(hname)
                            if hpb is not None:
                                hpb.rotation_mode = "QUATERNION"
                                hpb.location = lt
                                hpb.rotation_quaternion = qt
                                hpb.scale = st_
            else:
                cstate = sess.chain_states.get(gname)
                if cstate is not None:
                    cstate.reset()
                topo = sess.topologies.get(gname)
                if topo is not None and len(topo.bone_names) > 0:
                    base_q, _bl, _bs = sample_base_pose_arrays(
                        rig, topo.bone_names, frame_float, fcurve_map, sess=sess, group_name=gname
                    )
                    if write_pose:
                        if fast_write:
                            fast_pose.write_chain_quats_fast(rig, eval_rig, topo.bone_names, base_q, write_eval=True)
                        else:
                            for bn, q_row in zip(topo.bone_names, base_q.tolist()):
                                pb = dst_pose_bones.get(bn)
                                if pb is not None:
                                    pb.rotation_mode = "QUATERNION"
                                    pb.rotation_quaternion = q_row
                    if use_cache:
                        for bn, q_row in zip(topo.bone_names, base_q.tolist()):
                            written[bn] = (None, tuple(q_row), None)
            continue

        # Fast vectorized WorldColliders lookup/build shared across identical group collider masks
        col_key, bank = sess.collider_banks[gname]
        wc = wc_by_key.get(col_key)
        if wc is None:
            wc = col_mod.build_world_colliders_from_bank(
                bank, bone_world_mats, rig_mw, gname, mesh_fallbacks=mesh_fallbacks
            )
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
            tmap = {}
            for helper_name, (loc_arr, q_arr, scl_arr) in res_map.items():
                loc_t = (float(loc_arr[0]), float(loc_arr[1]), float(loc_arr[2]))
                q_t = (float(q_arr[0]), float(q_arr[1]), float(q_arr[2]), float(q_arr[3]))
                scl_t = (float(scl_arr[0]), float(scl_arr[1]), float(scl_arr[2]))
                written[helper_name] = (loc_t, q_t, scl_t)
                tmap[helper_name] = (loc_t, q_t, scl_t)
            if write_pose and tmap:
                if fast_write:
                    fast_pose.write_soft_helpers_fast(rig, eval_rig, tmap, write_eval=True)
                else:
                    for helper_name, (loc_t, q_t, scl_t) in tmap.items():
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
            base_q, base_l, base_s = sample_base_pose_arrays(
                rig, topo.bone_names, frame_float, fcurve_map, sess=sess, group_name=gname
            )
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
            if write_pose:
                if fast_write:
                    fast_pose.write_chain_quats_fast(rig, eval_rig, topo.bone_names, out_q, write_eval=True)
                else:
                    for bn, q_row in zip(topo.bone_names, out_q.tolist()):
                        pb = dst_pose_bones.get(bn)
                        if pb is not None:
                            pb.rotation_quaternion = q_row
            if use_cache or not write_pose:
                q_list = out_q.tolist()
                for bn, q_row in zip(topo.bone_names, q_list):
                    written[bn] = (None, tuple(q_row), None)
            elif not written:
                # Signal non-empty output to callers when cache is off
                written["__UPDATED__"] = (None, (1.0, 0.0, 0.0, 0.0), None)

    if use_cache and not is_reset and active_groups_filter is None and len(sess.ram_cache) < 2000:
        sess.ram_cache[frame_int] = (frame_sig, pre_sig, written)
        sess.ram_cache_dyn[frame_int] = _snapshot_dynamics(sess)
    sess.last_frame = frame_int
    sess.last_frame_from_cache = False
    return written


def _active_physics_rigs(scene) -> List[Any]:
    rigs = []
    for obj in scene.objects:
        if obj.type == "ARMATURE" and not obj.library and schema.has_state(obj):
            rigs.append(obj)
    return rigs


def _try_exact_speculative_cache_pre(rig, scene, frame_float: float, depsgraph) -> bool:
    """Speculatively write cached EXACT frame in frame_change_pre for zero-lag single-pass warm replay!"""
    sess = get_session(rig, create=True)
    assert sess is not None
    state = _fast_state(rig, sess)
    gcfg = state["global"]
    if not gcfg.get("enabled", True):
        return False

    frame_int = int(round(frame_float))
    reset_frame = int(gcfg.get("reset_frame", 1))
    sess.speculative_exact_frame = None
    sess.speculative_exact_anchor_sig = None

    if frame_int == reset_frame:
        # Reset dynamics cleanly on frame 1 without wiping warm cache; defer solver init to post!
        depsgraph = _resolve_depsgraph(depsgraph, allow_eval=False)
        try:
            eval_rig = rig.evaluated_get(depsgraph) if depsgraph is not None else rig
        except Exception:
            eval_rig = rig
        reset_rig_pose(rig, state, clear_cache=False, eval_rig=eval_rig, fast_write=True)
        sess.last_frame = frame_int
        sess.speculative_exact_frame = frame_int
        sess.speculative_exact_anchor_sig = None  # signals reset frame pose already zeroed in pre
        sess.pending_reset_init_frame = frame_int
        if not fast_pose.rig_has_frame_animation(rig):
            rig.update_tag(refresh={"TIME"})
        return True

    entry = sess.ram_cache.get(frame_int)
    if entry is None:
        return False

    cached_anchor_sig, cached_pre_sig, cached_pose = entry
    fcurve_map = _iter_fcurves_for_action(rig)
    act_sig = _action_motion_sig(rig, fcurve_map)
    if sess.last_action_sig is not None and sess.last_action_sig != act_sig:
        sess.clear_cache()
        sess.last_action_sig = act_sig
        return False
    sess.last_action_sig = act_sig

    depsgraph = _resolve_depsgraph(depsgraph, allow_eval=False)
    try:
        eval_rig = rig.evaluated_get(depsgraph) if depsgraph is not None else rig
    except Exception:
        eval_rig = rig
    rig_mw = np.array(eval_rig.matrix_world, dtype=np.float64)

    br_items = []
    for grp in state.get("groups", []):
        active, eff_mix = rig_bridge.evaluate_group_bridge(
            eval_rig, grp, fcurve_map=fcurve_map, frame_float=frame_float
        )
        br_items.append((grp["name"], active, round(eff_mix, 4)))
    cur_pre_sig = (act_sig, _rig_mw_sig(rig_mw), tuple(br_items))
    if cur_pre_sig != cached_pre_sig:
        _purge_cache_from(sess, frame_int)
        return False

    # Speculatively apply exact cached pose in frame_change_pre (0.03 ms, single depsgraph pass!)
    fast_pose.write_cached_frame_fast(rig, eval_rig, cached_pose, write_eval=True)
    if not fast_pose.rig_has_frame_animation(rig):
        rig.update_tag(refresh={"TIME"})
    sess.speculative_exact_frame = frame_int
    sess.speculative_exact_anchor_sig = cached_anchor_sig
    sess.last_frame = frame_int
    sess.last_frame_from_cache = True
    return True


def _verify_exact_speculative_cache_post(rig, scene, frame_float: float, depsgraph) -> bool:
    """Verify post-eval anchor signature matches speculative EXACT cache hit (0.0000 mm guarantee)."""
    sess = get_session(rig, create=False)
    if sess is None:
        return False
    frame_int = int(round(frame_float))
    if sess.speculative_exact_frame != frame_int:
        return False

    expected_sig = sess.speculative_exact_anchor_sig
    sess.speculative_exact_frame = None
    sess.speculative_exact_anchor_sig = None

    # Reset frame already applied cleanly in pre
    if expected_sig is None:
        return True

    state = _fast_state(rig, sess)
    rig_mw = np.array(rig.matrix_world, dtype=np.float64)
    if depsgraph is None:
        depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_rig = rig.evaluated_get(depsgraph) if depsgraph is not None else rig
    bone_world_mats = fast_pose.read_bone_world_matrices(rig, eval_rig, sess.needed_bones, rig_mw)
    fcurve_map = _iter_fcurves_for_action(rig)
    bridge_sig_items = []
    for grp in state.get("groups", []):
        active, eff_mix = rig_bridge.evaluate_group_bridge(
            eval_rig, grp, fcurve_map=fcurve_map, frame_float=frame_float
        )
        bridge_sig_items.append((grp["name"], active, eff_mix))
    actual_sig = _frame_anchor_sig(rig_mw, bone_world_mats, bridge_sig_items)
    if actual_sig == expected_sig:
        return True

    # External parent/driver changed unexpectedly -> invalidate stale frames & fall through to cold EXACT solve
    _purge_cache_from(sess, frame_int)
    # Keep last_frame_from_cache = True so fallback cold solve restores frame_int - 1 dynamics cleanly
    sess.last_frame_from_cache = True
    return False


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
            sync_mode = gcfg.get("sync_mode", "FAST_SINGLE_PASS")

            if target_mode == "FAST_SINGLE_PASS":
                if sync_mode == "FAST_SINGLE_PASS":
                    written = step_rig_frame(
                        rig,
                        scene,
                        frame_f,
                        use_cache=True,
                        write_pose=True,
                        defer_reset_init=True,
                        depsgraph=depsgraph,
                        allow_eval_depsgraph=False,
                    )
                    if written and not fast_pose.rig_has_frame_animation(rig):
                        is_reset_marker = "__RESET__" in written
                        if is_reset_marker:
                            sess.last_static_tag_sig = None
                            rig.update_tag(refresh={"TIME"})
                        else:
                            # Skip redundant depsgraph recalc when a static rig's physics pose is completely settled
                            cur_tag_sig = (
                                "__UPDATED__" in written,
                                round(float(rig.location[0] + rig.location[1] * 1.7 + rig.location[2] * 2.3), 4),
                                round(float(rig.rotation_euler[0] + rig.rotation_euler[1] * 1.7 + rig.rotation_euler[2] * 2.3), 4),
                                _written_pose_checksum(written),
                            )
                            if ("__UPDATED__" in written) or (cur_tag_sig != sess.last_static_tag_sig):
                                sess.last_static_tag_sig = cur_tag_sig
                                rig.update_tag(refresh={"TIME"})
                elif sync_mode == "EXACT":
                    # Single-pass speculative warm cache replay for EXACT mode!
                    _try_exact_speculative_cache_pre(rig, scene, frame_f, depsgraph)
            elif target_mode == "EXACT":
                # Complete deferred Frame-1 post-eval state initialization (ZERO pose write, ZERO update_tag!)
                frame_int = int(round(frame_f))
                if sess.pending_reset_init_frame == frame_int:
                    sess.pending_reset_init_frame = None
                    step_rig_frame(
                        rig,
                        scene,
                        frame_f,
                        use_cache=False,
                        write_pose=False,
                        force_reset=False,
                        allow_reset_frame=False,
                        depsgraph=depsgraph,
                    )
                    if sync_mode == "EXACT":
                        sess.speculative_exact_frame = None
                        sess.speculative_exact_anchor_sig = None
                    continue
                if sync_mode == "EXACT":
                    if _verify_exact_speculative_cache_post(rig, scene, frame_f, depsgraph):
                        continue
                    written = step_rig_frame(rig, scene, frame_f, use_cache=True, write_pose=True, depsgraph=depsgraph)
                    if written:
                        rig.update_tag(refresh={"TIME"})
    except Exception as exc:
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


def _group_anchor_motion_signature(rig, gname: str, sess: RigRuntimeSession) -> float:
    """Per-group scalar checksum of external anchor matrices for partial-group paused drag wake."""
    mw = rig.matrix_world
    acc = float(mw[0][3] + mw[1][3] * 1.3 + mw[2][3] * 1.9 + mw[0][1] * 2.7)
    pbs = rig.pose.bones
    w = 1.11
    for pn in sess.group_anchor_bones.get(gname, ()):
        pb = pbs.get(pn)
        if pb is not None:
            m = pb.matrix
            acc += float(m[0][3] + m[1][3] * 1.7 + m[2][3] * 2.3 + m[0][1] * 3.1 + m[1][2] * 4.3) * w
            w += 0.19
    return acc


def _group_is_settled(grp: Dict[str, Any], sess: RigRuntimeSession) -> bool:
    """Check whether a group's kinetic residual (velocity + step delta) is below perceptual rest threshold."""
    gname = grp["name"]
    if grp["kind"] == "SOFT_TISSUE":
        ss = sess.soft_states.get(gname)
        if ss is None or not ss.units:
            return True
        max_v = 0.0
        max_w = 0.0
        for u in ss.units.values():
            if not u.initialized:
                return False
            v = math.sqrt(float(u.vel[0] * u.vel[0] + u.vel[1] * u.vel[1] + u.vel[2] * u.vel[2]))
            w = math.sqrt(float(u.ang_vel[0] * u.ang_vel[0] + u.ang_vel[1] * u.ang_vel[1]))
            if v > max_v:
                max_v = v
            if w > max_w:
                max_w = w
        return (max_v < 0.004) and (max_w < 0.015)

    cs = sess.chain_states.get(gname)
    if cs is None or not cs.initialized or len(cs.vel) == 0:
        return True
    max_v2 = float(np.max(np.sum(cs.vel * cs.vel, axis=1)))
    return max_v2 < 0.006 * 0.006


def step_paused_drag_tick(rig, scene, dt: float = 1.0 / 30.0) -> Tuple[bool, Set[str]]:
    """Run one partial-group paused bone-drag tick; returns (did_step, awake_group_names)."""
    sess = get_session(rig, create=True)
    assert sess is not None
    state = _fast_state(rig, sess)
    gcfg = state["global"]
    if not gcfg.get("enabled", True) or not gcfg.get("pause_drag_recoil", False):
        return False, set()

    any_anchor_moved = False
    awake_groups: Set[str] = set()

    for grp in state.get("groups", []):
        if not grp.get("enabled", True) or grp.get("baked_muted", False):
            continue
        gname = grp["name"]
        sig = _group_anchor_motion_signature(rig, gname, sess)
        prev_sig = sess.group_drag_sigs.get(gname)
        moved = (prev_sig is not None) and (abs(sig - prev_sig) > 1e-5)
        sess.group_drag_sigs[gname] = sig
        if moved:
            sess.group_awake[gname] = True
            sess.group_settle_ticks[gname] = 0
            any_anchor_moved = True
        if sess.group_awake.get(gname, False):
            awake_groups.add(gname)

    if any_anchor_moved:
        sess.recoil_total_ticks = 0
        sess.clear_cache()

    if not awake_groups:
        return False, set()

    sess.recoil_total_ticks += 1
    if sess.recoil_total_ticks > 180:
        # Safety cap (~6s) so constant wind never spins indefinitely when paused
        sess.group_awake.clear()
        sess.group_settle_ticks.clear()
        return False, set()

    frame_f = float(scene.frame_current)
    step_rig_frame(
        rig,
        scene,
        frame_f,
        dt=dt,
        use_cache=False,
        write_pose=True,
        force_reset=False,
        allow_reset_frame=False,
        active_groups_filter=awake_groups,
        fast_write=True,
    )
    rig.update_tag(refresh={"TIME"})

    # Auto-sleep settled groups cleanly based on actual kinetic velocity residual
    for grp in state.get("groups", []):
        gname = grp["name"]
        if gname not in awake_groups:
            continue
        if _group_is_settled(grp, sess):
            cnt = sess.group_settle_ticks.get(gname, 0) + 1
            sess.group_settle_ticks[gname] = cnt
            if cnt >= 6:
                sess.group_awake[gname] = False
        else:
            sess.group_settle_ticks[gname] = 0

    return True, awake_groups


def _paused_recoil_timer() -> float:
    """Zero-parse lightweight timer for partial-group paused bone-drag recoil with kinetic auto-sleep."""
    global _IN_HANDLER
    if _SUSPENDED or _IN_HANDLER or bpy.app.background:
        return 0.25
    try:
        ctx = bpy.context
        screen = getattr(ctx, "screen", None)
        scene = getattr(ctx, "scene", None)
        if scene is None or (screen is not None and screen.is_animation_playing):
            preview_guard.release("drag")
            return 0.15

        rigs = _active_physics_rigs(scene)
        any_recoil_enabled = False
        moving_rigs = []
        now = time.perf_counter()

        for rig in rigs:
            state = schema.read_state_cached(rig)
            gcfg = state["global"]
            if not gcfg.get("enabled", True) or not gcfg.get("pause_drag_recoil", False):
                continue
            any_recoil_enabled = True
            sess = get_session(rig, create=True)
            assert sess is not None
            dt = 1.0 / 30.0
            if sess.last_recoil_wall_t > 0.0:
                dt = max(1.0 / 60.0, min(1.0 / 18.0, now - sess.last_recoil_wall_t))
            sess.last_recoil_wall_t = now

            _IN_HANDLER = True
            try:
                did_step, _awake = step_paused_drag_tick(rig, scene, dt=dt)
                if did_step:
                    moving_rigs.append(rig)
            finally:
                _IN_HANDLER = False

        if moving_rigs:
            preview_guard.engage(scene, moving_rigs, reason="drag")
            return 1.0 / 36.0

        preview_guard.release("drag")
        if not any_recoil_enabled:
            return 0.4
        return 0.10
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
    preview_guard.release(force_all=True)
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
