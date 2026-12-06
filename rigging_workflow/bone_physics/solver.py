# SPDX-License-Identifier: GPL-3.0-or-later
"""Vectorized NumPy Small-Steps XPBD Bone Chain/Tree Solver with pluggable backend protocol."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Dict, List, Optional, Protocol, Tuple

import numpy as np

from . import colliders as col_mod
from . import native_bridge, schema
from .topology import PackedChainTopology


def _batch_inv_3x3(m: np.ndarray) -> np.ndarray:
    """Fast vectorized analytic cofactor 3x3 inverse avoiding np.linalg.inv LAPACK dispatch overhead."""
    a00, a01, a02 = m[:, 0, 0], m[:, 0, 1], m[:, 0, 2]
    a10, a11, a12 = m[:, 1, 0], m[:, 1, 1], m[:, 1, 2]
    a20, a21, a22 = m[:, 2, 0], m[:, 2, 1], m[:, 2, 2]
    c00 = a11 * a22 - a12 * a21
    c01 = -(a10 * a22 - a12 * a20)
    c02 = a10 * a21 - a11 * a20
    det = a00 * c00 + a01 * c01 + a02 * c02
    if np.any(np.abs(det) < 1e-12):
        try:
            return np.linalg.inv(m)
        except np.linalg.LinAlgError:
            return np.linalg.pinv(m)
    inv_det = 1.0 / det
    out = np.empty_like(m)
    out[:, 0, 0] = c00 * inv_det
    out[:, 0, 1] = -(a01 * a22 - a02 * a21) * inv_det
    out[:, 0, 2] = (a01 * a12 - a02 * a11) * inv_det
    out[:, 1, 0] = c01 * inv_det
    out[:, 1, 1] = (a00 * a22 - a02 * a20) * inv_det
    out[:, 1, 2] = -(a00 * a12 - a02 * a10) * inv_det
    out[:, 2, 0] = c02 * inv_det
    out[:, 2, 1] = -(a00 * a21 - a01 * a20) * inv_det
    out[:, 2, 2] = (a00 * a11 - a01 * a10) * inv_det
    return out


def _vec_norm(a: np.ndarray, keepdims: bool = False) -> np.ndarray:
    """Fast Euclidean norm avoiding np.linalg.norm wrapper overhead."""
    return np.sqrt(np.sum(a * a, axis=-1, keepdims=keepdims))


def _fast_cross(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Fast 3D batch cross product avoiding np.cross/moveaxis Python dispatch overhead."""
    out = np.empty_like(a)
    out[:, 0] = a[:, 1] * b[:, 2] - a[:, 2] * b[:, 1]
    out[:, 1] = a[:, 2] * b[:, 0] - a[:, 0] * b[:, 2]
    out[:, 2] = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
    return out


def _quat_from_two_unit_vecs(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Vectorized shortest-arc quaternion (w, x, y, z) rotating unit vector u -> v. Shape (N, 3) -> (N, 4)."""
    dots = np.clip(np.sum(u * v, axis=1), -1.0, 1.0)
    cross = _fast_cross(u, v)
    w = 1.0 + dots
    q = np.empty((len(u), 4), dtype=np.float64)
    q[:, 0] = w
    q[:, 1:] = cross
    anti = w < 1e-6
    if np.any(anti):
        ua = u[anti]
        alt = np.where(np.abs(ua[:, 0:1]) < 0.9, np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]))
        axis = _fast_cross(ua, alt)
        axis = axis / np.maximum(_vec_norm(axis, keepdims=True), 1e-8)
        q[anti, 0] = 0.0
        q[anti, 1:] = axis
    return q / np.maximum(_vec_norm(q, keepdims=True), 1e-12)


def _quat_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Vectorized Hamilton product (w, x, y, z). Shapes (N, 4), (N, 4) -> (N, 4)."""
    aw, ax, ay, az = a[:, 0], a[:, 1], a[:, 2], a[:, 3]
    bw, bx, by, bz = b[:, 0], b[:, 1], b[:, 2], b[:, 3]
    return np.column_stack((
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    ))


def _quat_to_rotmat(q: np.ndarray) -> np.ndarray:
    """Vectorized quaternion (w, x, y, z) -> (N, 3, 3) rotation matrices."""
    w, x, y, z = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    m = np.empty((len(q), 3, 3), dtype=np.float64)
    m[:, 0, 0] = 1.0 - 2.0 * (yy + zz)
    m[:, 0, 1] = 2.0 * (xy - wz)
    m[:, 0, 2] = 2.0 * (xz + wy)
    m[:, 1, 0] = 2.0 * (xy + wz)
    m[:, 1, 1] = 1.0 - 2.0 * (xx + zz)
    m[:, 1, 2] = 2.0 * (yz - wx)
    m[:, 2, 0] = 2.0 * (xz - wy)
    m[:, 2, 1] = 2.0 * (yz + wx)
    m[:, 2, 2] = 1.0 - 2.0 * (xx + yy)
    return m


def _quat_slerp_batch(q0: np.ndarray, q1: np.ndarray, t: float) -> np.ndarray:
    """Vectorized SLERP between unit quaternions q0 and q1 with scalar t in [0, 1]."""
    if t <= 1e-6:
        return q0.copy()
    if t >= 1.0 - 1e-6:
        return q1.copy()
    dots = np.sum(q0 * q1, axis=1)
    q1_adj = np.where((dots < 0.0)[:, None], -q1, q1)
    dots = np.abs(dots)
    dots = np.clip(dots, 0.0, 1.0)
    close = dots > 0.9995
    out = np.empty_like(q0)
    if np.any(close):
        lin = (1.0 - t) * q0[close] + t * q1_adj[close]
        out[close] = lin / np.maximum(np.linalg.norm(lin, axis=1, keepdims=True), 1e-12)
    far = ~close
    if np.any(far):
        theta = np.arccos(dots[far])
        sin_t = np.sin(theta)
        w0 = (np.sin((1.0 - t) * theta) / sin_t)[:, None]
        w1 = (np.sin(t * theta) / sin_t)[:, None]
        out[far] = w0 * q0[far] + w1 * q1_adj[far]
    return out


def _rotmat_to_quat_single(r: np.ndarray) -> np.ndarray:
    """Robust Shepperd conversion from single 3x3 orthogonal matrix to unit (w,x,y,z)."""
    tr = r[0, 0] + r[1, 1] + r[2, 2]
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        return np.array([0.25 * s, (r[2, 1] - r[1, 2]) / s, (r[0, 2] - r[2, 0]) / s, (r[1, 0] - r[0, 1]) / s])
    if r[0, 0] > r[1, 1] and r[0, 0] > r[2, 2]:
        s = math.sqrt(1.0 + r[0, 0] - r[1, 1] - r[2, 2]) * 2.0
        return np.array([(r[2, 1] - r[1, 2]) / s, 0.25 * s, (r[0, 1] + r[1, 0]) / s, (r[0, 2] + r[2, 0]) / s])
    if r[1, 1] > r[2, 2]:
        s = math.sqrt(1.0 + r[1, 1] - r[0, 0] - r[2, 2]) * 2.0
        return np.array([(r[0, 2] - r[2, 0]) / s, (r[0, 1] + r[1, 0]) / s, 0.25 * s, (r[1, 2] + r[2, 1]) / s])
    s = math.sqrt(1.0 + r[2, 2] - r[0, 0] - r[1, 1]) * 2.0
    return np.array([(r[1, 0] - r[0, 1]) / s, (r[0, 2] + r[2, 0]) / s, (r[1, 2] + r[2, 1]) / s, 0.25 * s])


@dataclass
class ChainSolverState:
    """Mutable per-group particle & orientation state in world space."""
    initialized: bool = False
    pos: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))       # (N, 3) bone tail world pos
    vel: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))       # (N, 3) bone tail world vel (m/s)
    prev_pos: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))  # (N, 3)
    heads: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))     # (N, 3) latest solved head pos
    prev_ext_pos: Dict[str, np.ndarray] = field(default_factory=dict)                         # ext parent -> (3,)
    prev_ext_rot: Dict[str, np.ndarray] = field(default_factory=dict)                         # ext parent -> (3, 3)
    prev_quats: np.ndarray = field(default_factory=lambda: np.zeros((0, 4), dtype=np.float64))
    link_stretch_ratios: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.float64))
    native_ext_pos: Optional[np.ndarray] = None
    native_ext_rot: Optional[np.ndarray] = None
    out_quats_buf: Optional[np.ndarray] = None
    sim_time: float = 0.0

    def reset(self) -> None:
        self.initialized = False
        if len(self.vel):
            self.vel[:] = 0.0
        self.prev_ext_pos.clear()
        self.prev_ext_rot.clear()
        self.native_ext_pos = None
        self.native_ext_rot = None
        self.sim_time = 0.0


class SolverBackend(Protocol):
    """Pluggable chain solver backend interface (allows future native C/ctypes drop-in)."""
    name: str

    def step_chain_group(
        self,
        topo: PackedChainTopology,
        state: ChainSolverState,
        params: Dict[str, Any],
        global_cfg: Dict[str, Any],
        ext_parent_mats: Dict[str, np.ndarray],
        rig_world_mat: np.ndarray,
        base_quats: np.ndarray,
        base_locs: np.ndarray,
        base_scales: np.ndarray,
        world_colliders: col_mod.WorldColliders,
        dt: float,
        effective_mix: float,
    ) -> np.ndarray:
        ...


class NumPyXPBDBackend:
    """Zero-dependency NumPy 2.x vectorized Small-Steps XPBD solver."""

    name = "NUMPY_XPBD"

    def _compute_base_pose_world(
        self,
        topo: PackedChainTopology,
        ext_parent_mats: Dict[str, np.ndarray],
        rig_world_mat: np.ndarray,
        base_quats: np.ndarray,
        base_locs: np.ndarray,
        base_scales: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Forward kinematics of base (un-simulated) pose across depth levels.

        Returns:
            base_heads: (N, 3) world head positions
            base_tails: (N, 3) world tail positions
            base_world_mats: (N, 4, 4) full world matrices of base pose
            base_zero_mats: (N, 4, 4) zero-rotation world frames (before bone rotation_quaternion)
        """
        n = len(topo.bone_names)
        base_world = np.zeros((n, 4, 4), dtype=np.float64)
        base_zero = np.zeros((n, 4, 4), dtype=np.float64)
        base_heads = np.zeros((n, 3), dtype=np.float64)
        base_tails = np.zeros((n, 3), dtype=np.float64)
        q_rotmats = _quat_to_rotmat(base_quats)

        for lvl_arr, p_arr in zip(topo.level_indices, topo.level_parents):
            # Assemble parent world matrices for this level
            p_mats = np.empty((len(lvl_arr), 4, 4), dtype=np.float64)
            for k, (bi, pi) in enumerate(zip(lvl_arr, p_arr)):
                if pi >= 0:
                    p_mats[k] = base_world[pi]
                else:
                    pname = topo.parent_names[bi]
                    p_mats[k] = ext_parent_mats.get(pname, rig_world_mat) if pname else rig_world_mat

            zero_m = p_mats @ topo.rel_mats[lvl_arr]
            # Apply bone local translation (usually 0 for hair, preserved if present)
            loc_l = base_locs[lvl_arr]
            if np.any(loc_l != 0.0):
                zero_m[:, :3, 3] += np.einsum("nij,nj->ni", zero_m[:, :3, :3], loc_l)

            base_zero[lvl_arr] = zero_m
            # Apply base rotation and scale
            rot_m = zero_m[:, :3, :3] @ q_rotmats[lvl_arr]
            scaled_rot = rot_m * base_scales[lvl_arr, None, :]
            w_m = np.zeros_like(zero_m)
            w_m[:, :3, :3] = scaled_rot
            w_m[:, :3, 3] = zero_m[:, :3, 3]
            w_m[:, 3, 3] = 1.0
            base_world[lvl_arr] = w_m

            base_heads[lvl_arr] = w_m[:, :3, 3]
            base_tails[lvl_arr] = w_m[:, :3, 3] + w_m[:, :3, 1] * topo.rest_lengths[lvl_arr, None]

        return base_heads, base_tails, base_world, base_zero

    def step_chain_group(
        self,
        topo: PackedChainTopology,
        state: ChainSolverState,
        params: Dict[str, Any],
        global_cfg: Dict[str, Any],
        ext_parent_mats: Dict[str, np.ndarray],
        rig_world_mat: np.ndarray,
        base_quats: np.ndarray,
        base_locs: np.ndarray,
        base_scales: np.ndarray,
        world_colliders: col_mod.WorldColliders,
        dt: float,
        effective_mix: float,
    ) -> np.ndarray:
        n = len(topo.bone_names)
        if n == 0:
            return np.zeros((0, 4), dtype=np.float64)

        base_heads, base_tails, base_world, _ = self._compute_base_pose_world(
            topo, ext_parent_mats, rig_world_mat, base_quats, base_locs, base_scales
        )
        # Actual world bone lengths (accounts for armature/parent scale)
        world_lengths = np.maximum(np.linalg.norm(base_tails - base_heads, axis=1), 1e-5)

        if (not state.initialized) or len(state.pos) != n or len(state.vel) != n:
            state.pos = base_tails.copy()
            state.vel = np.zeros((n, 3), dtype=np.float64)
            state.prev_pos = base_tails.copy()
            state.heads = base_heads.copy()
            state.prev_quats = base_quats.copy()
            state.prev_ext_pos = {
                nm: ext_parent_mats.get(nm, rig_world_mat)[:3, 3].copy() for nm in topo.external_parents
            }
            state.prev_ext_rot = {
                nm: self._orthonormal_rot(ext_parent_mats.get(nm, rig_world_mat)[:3, :3])
                for nm in topo.external_parents
            }
            state.prev_ext_pos["__RIG__"] = rig_world_mat[:3, 3].copy()
            state.prev_ext_rot["__RIG__"] = self._orthonormal_rot(rig_world_mat[:3, :3])
            state.link_stretch_ratios = np.ones((len(topo.link_i),), dtype=np.float64)
            state.initialized = True
            return base_quats.copy()

        dt = max(1e-4, min(float(dt), 0.1))
        substeps = max(1, min(8, int(params.get("substeps", 4))))
        sub_dt = dt / float(substeps)

        # Use prebaked per-bone 4-point curves (eliminates 5x np.interp every frame!)
        t = topo.chain_t
        curves = topo.ensure_baked_curves(params)
        stiff_arr = curves["stiff"]
        angle_stiff_arr = curves["angle_stiff"]
        damp_arr = curves["damp"]
        grav_arr = curves["grav"]
        radii_arr = curves["radii"]
        cos_lim = curves["cos_lim"]
        sin_lim = curves["sin_lim"]

        # World / Local inertia & KawaiiPhysics world-motion damping (teleport & spin stabilizer!)
        world_inertia = float(params["world_inertia"])
        local_inertia = float(params["local_inertia"])
        wd_loc = float(params["world_damping_loc"])
        wd_rot = float(params["world_damping_rot"])
        max_speed = float(params["max_world_speed"])

        # Compute per-external-parent rigid delta between previous frame and current frame
        cur_ext_pos = {
            nm: ext_parent_mats.get(nm, rig_world_mat)[:3, 3].copy() for nm in topo.external_parents
        }
        cur_ext_rot = {
            nm: self._orthonormal_rot(ext_parent_mats.get(nm, rig_world_mat)[:3, :3])
            for nm in topo.external_parents
        }
        cur_ext_pos["__RIG__"] = rig_world_mat[:3, 3].copy()
        cur_ext_rot["__RIG__"] = self._orthonormal_rot(rig_world_mat[:3, :3])

        # World translation/rotation inertia carry-over (Magica Cloth 2 + KawaiiPhysics)
        carry_loc = 1.0 - world_inertia * (1.0 - wd_loc)
        carry_rot = 1.0 - local_inertia * (1.0 - wd_rot)

        pos = state.pos.copy()
        vel = state.vel.copy()

        # Apply rigid carry-over per precomputed external anchor group (prevents teleport & 180-deg snap explosion!)
        n_ext = len(topo.external_parents)
        for a_slot, idx_a in topo.anchor_bone_groups:
            akey = topo.external_parents[a_slot] if a_slot < n_ext else "__RIG__"
            p0 = state.prev_ext_pos.get(akey, cur_ext_pos[akey])
            r0 = state.prev_ext_rot.get(akey, cur_ext_rot[akey])
            p1 = cur_ext_pos[akey]
            r1 = cur_ext_rot[akey]
            dp = p1 - p0
            dp_norm = float(math.sqrt(float(dp[0] * dp[0] + dp[1] * dp[1] + dp[2] * dp[2])))
            drot = r1 @ r0.T

            eff_carry = carry_loc
            if dp_norm > max_speed * dt and dp_norm > 1e-6:
                eff_carry = max(eff_carry, 1.0 - (max_speed * dt) / dp_norm)
            if eff_carry > 1e-5:
                pos[idx_a] += dp * eff_carry

            if carry_rot > 1e-5:
                rel_p = pos[idx_a] - p1[None, :]
                rot_p = (rel_p @ drot.T) + p1[None, :]
                pos[idx_a] = pos[idx_a] * (1.0 - carry_rot) + rot_p * carry_rot
                vel[idx_a] = vel[idx_a] * (1.0 - carry_rot) + (vel[idx_a] @ drot.T) * carry_rot

        state.prev_ext_pos = cur_ext_pos
        state.prev_ext_rot = cur_ext_rot

        # External forces (gravity + animated wind turbulence)
        gravity_vec = np.asarray(global_cfg.get("gravity", [0.0, 0.0, -9.81]), dtype=np.float64)
        g_norm = float(np.linalg.norm(gravity_vec))
        g_dir = gravity_vec / g_norm if g_norm > 1e-6 else np.array([0.0, 0.0, -1.0])

        wind_strength = float(global_cfg.get("wind_strength", 0.0)) * float(params.get("wind_scale", 0.0))
        wind_dir = np.asarray(global_cfg.get("wind_dir", [1.0, 0.0, 0.0]), dtype=np.float64)
        wd_len = float(np.linalg.norm(wind_dir))
        wind_dir = wind_dir / wd_len if wd_len > 1e-6 else np.array([1.0, 0.0, 0.0])
        wind_turb = float(global_cfg.get("wind_turbulence", 0.35))
        wind_freq = float(global_cfg.get("wind_freq", 1.6))

        # Precompute per-bone anchor mask (level-0 external anchors vs in-group parent tails)
        # Note: for connected bones (95%+ of hair/skirt chains), head == parent's tail directly!
        # For any unconnected in-group child, store its rest local offset vector from parent tail so
        # pure-vector substep projection stays O(N) with ZERO 4x4 matrix/quaternion ops inside substeps!
        base_q_mats = _quat_to_rotmat(base_quats)
        base_dirs_world = (base_tails - base_heads) / world_lengths[:, None]
        base_outward_w = np.einsum("nij,nj->ni", base_world[:, :3, :3], topo.outward_local)
        base_outward_w /= np.maximum(_vec_norm(base_outward_w, keepdims=True), 1e-8)

        # Precompute child head offset relative to parent tail in world space at rest/base pose
        has_in_parent = topo.parent_idx >= 0
        child_head_gap = np.zeros((n, 3), dtype=np.float64)
        if np.any(has_in_parent):
            child_head_gap[has_in_parent] = base_heads[has_in_parent] - base_tails[topo.parent_idx[has_in_parent]]

        # Magica Cloth 2 Gravity Falloff
        grav_falloff = float(params.get("gravity_falloff", 0.45))
        align_g = np.sum(base_dirs_world * g_dir[None, :], axis=1)
        falloff_factor = 1.0 - grav_falloff * np.clip(0.5 * (1.0 - align_g), 0.0, 1.0)
        eff_stiff = np.clip((0.55 * stiff_arr + 0.45 * angle_stiff_arr) * falloff_factor, 0.0, 1.0)

        omega = 2.0 * math.pi * (0.60 + 4.80 * eff_stiff)
        zeta = 0.16 + 1.35 * damp_arr
        k_sp = omega * omega
        c_sp = 2.0 * zeta * omega
        imp_denom = 1.0 + sub_dt * c_sp + (sub_dt * sub_dt) * k_sp

        stretch_stiff = float(params.get("stretch_stiffness", 0.98))
        use_backstop = bool(params.get("backstop_enabled", False))
        bs_dist = float(params.get("backstop_distance", 0.008))
        bs_rad = float(params.get("backstop_radius", 0.06))
        use_links = bool(params.get("lateral_links_enabled", False)) and len(topo.link_i) > 0
        link_stiff = float(params.get("lateral_stiffness", 0.35))
        link_max_stretch = float(params.get("lateral_max_stretch", 1.35))
        use_col = bool(params.get("collision_enabled", True)) and not world_colliders.is_empty
        col_friction = float(params.get("collision_friction", 0.28))
        col_margin = float(params.get("collision_margin", 0.003))
        use_self_col = bool(params.get("self_collision_enabled", False)) and len(topo.self_pair_i) > 0
        self_rad_scale = float(params.get("self_collision_radius_scale", 0.9))

        pinned = topo.pinned_mask
        solved_heads = base_heads.copy()
        if np.any(has_in_parent):
            solved_heads[has_in_parent] = pos[topo.parent_idx[has_in_parent]] + child_head_gap[has_in_parent]

        # Use precomputed lateral link arrays & level specs from topology
        if use_links:
            li, lj, lrest = topo.link_i, topo.link_j, topo.link_rest
            link_max_l = lrest * link_max_stretch
            link_k_base = 1.0 - math.pow(max(1.0 - link_stiff * 0.85, 1e-4), 1.0 / substeps)
            link_valid = topo.link_valid
            li_v, lj_v = topo.li_v, topo.lj_v
            wi_v, wj_v = topo.wi_v, topo.wj_v

        # Precompute wind ortho vector once per frame
        wind_ortho = np.cross(wind_dir, np.array([0.0, 0.0, 1.0]))
        if float(np.linalg.norm(wind_ortho)) < 1e-5:
            wind_ortho = np.array([0.0, 1.0, 0.0])

        free_mask = ~pinned
        has_free = bool(np.any(free_mask))
        fric_keep = math.pow(max(1.0 - col_friction, 0.05), 1.0 / substeps) if col_friction > 1e-4 else 1.0

        level_specs = topo.level_specs

        for _s_idx in range(substeps):
            state.sim_time += sub_dt
            pos_before = pos.copy()

            # 1. Implicit Spring-Damper Prediction (pure vector, unconditionally stable!)
            accel = gravity_vec[None, :] * grav_arr[:, None]
            if wind_strength > 1e-5:
                phase = state.sim_time * wind_freq * 2.0 * math.pi
                spatial = pos[:, 0] * 3.7 + pos[:, 1] * 2.9 + pos[:, 2] * 4.3 + t * 2.4
                gust = 1.0 + wind_turb * (0.65 * np.sin(phase + spatial) + 0.35 * np.cos(phase * 1.73 - spatial * 0.7))
                flutter = (0.28 * wind_turb * np.sin(phase * 1.37 + spatial * 1.3))[:, None] * wind_ortho[None, :]
                accel = accel + (wind_strength * gust)[:, None] * wind_dir[None, :] + wind_strength * flutter

            target_now = solved_heads + base_dirs_world * world_lengths[:, None]
            vel = (vel + sub_dt * (accel + k_sp[:, None] * (target_now - pos))) / imp_denom[:, None]

            v_norm = _vec_norm(vel, keepdims=True)
            over_v = v_norm[:, 0] > max_speed
            if over_v.any():
                vel[over_v] *= (max_speed / v_norm[over_v])

            pos = pos + sub_dt * vel

            # 2. Fast Pure-Vector Top-Down Distance, Cone & Backstop Pass (ZERO matrices/quats inside substeps!)
            self._project_positions_fast(
                level_specs, pos, solved_heads, base_heads, child_head_gap, base_dirs_world, base_outward_w,
                world_lengths, stretch_stiff, cos_lim, sin_lim, use_backstop, bs_dist, bs_rad
            )

            # 3. Horizontal Lateral BoneConstraint Links
            if use_links and len(li_v) > 0:
                dl = pos[lj] - pos[li]
                dlen = _vec_norm(dl, keepdims=True)
                d_unit = dl / np.maximum(dlen, 1e-8)
                err = dlen[:, 0] - lrest
                k_eff = np.where(dlen[:, 0] > link_max_l, max(link_k_base, 0.75), link_k_base)
                corr = (err * k_eff)[:, None] * d_unit
                corr_v = corr[link_valid]
                np.add.at(pos, li_v, corr_v * wi_v)
                np.add.at(pos, lj_v, -corr_v * wj_v)

            # 4. Full-Segment Midpoint + Tip Collision
            hit_any = None
            hit_nrm = None
            if use_col and has_free:
                mid_pts = 0.5 * (solved_heads + pos)
                push_mid, hit_mid, nrm_mid = col_mod.resolve_points_against_colliders(
                    mid_pts, radii_arr * 0.90, world_colliders, margin=col_margin
                )
                pos[free_mask] += push_mid[free_mask] * 0.85

                push_tip, hit_tip, nrm_tip = col_mod.resolve_points_against_colliders(
                    pos, radii_arr, world_colliders, margin=col_margin
                )
                pos[free_mask] += push_tip[free_mask]
                hit_any = (hit_mid | hit_tip) & free_mask
                if col_friction > 1e-4 and hit_any.any():
                    hit_nrm = np.where(hit_tip[:, None], nrm_tip, nrm_mid)

            # 5. Optional Inter-Chain Self-Collision
            if use_self_col:
                col_mod.resolve_self_collision(
                    pos, radii_arr, topo.self_pair_i, topo.self_pair_j, radius_scale=self_rad_scale, stiffness=0.45
                )

            # 6. Post-Collision Fast Vector Length Re-Projection
            if use_links or use_col or use_self_col:
                self._project_positions_fast(
                    level_specs, pos, solved_heads, base_heads, child_head_gap, base_dirs_world, base_outward_w,
                    world_lengths, 1.0, cos_lim, sin_lim, use_backstop, bs_dist, bs_rad
                )

            # 7. Macklin Small-Steps XPBD Velocity Derivation + Tangential Collision Friction
            vel = (pos - pos_before) / sub_dt
            if hit_nrm is not None and hit_any is not None:
                v_n = np.sum(vel[hit_any] * hit_nrm[hit_any], axis=1, keepdims=True) * hit_nrm[hit_any]
                v_t = vel[hit_any] - v_n
                vel[hit_any] = v_n + v_t * fric_keep

        # 8. Extract Exact Blender Local PoseBone Quaternions ONCE per frame (instead of 8x per frame!)
        solved_world, solved_heads, solved_quats = self._extract_quaternions_once(
            topo,
            pos,
            ext_parent_mats,
            rig_world_mat,
            base_quats,
            base_q_mats,
            base_locs,
            base_scales,
            world_lengths,
            pinned,
        )

        # Record live link stretch ratios for GPU debug overlay
        if len(topo.link_i) > 0:
            dl_final = _vec_norm(pos[topo.link_j] - pos[topo.link_i])
            state.link_stretch_ratios = dl_final / np.maximum(topo.link_rest, 1e-6)
        else:
            state.link_stretch_ratios = np.zeros((0,), dtype=np.float64)

        state.pos = pos
        state.vel = vel
        state.prev_pos = pos.copy()
        state.heads = solved_heads

        # Blend final local quaternions with Base Pose using effective_mix, maintaining hemisphere continuity
        out_quats = _quat_slerp_batch(base_quats, solved_quats, float(effective_mix))
        if len(state.prev_quats) == n:
            flip = np.sum(out_quats * state.prev_quats, axis=1) < 0.0
            out_quats[flip] = -out_quats[flip]
        state.prev_quats = out_quats.copy()
        return out_quats

    @staticmethod
    def _project_positions_fast(
        level_specs,
        pos: np.ndarray,
        solved_heads: np.ndarray,
        base_heads: np.ndarray,
        child_head_gap: np.ndarray,
        base_dirs_world: np.ndarray,
        base_outward_w: np.ndarray,
        world_lengths: np.ndarray,
        stretch_stiff: float,
        cos_lim: np.ndarray,
        sin_lim: np.ndarray,
        use_backstop: bool,
        bs_dist: float,
        bs_rad: float,
    ) -> None:
        """Ultra-fast pure-vector top-down distance, cone limit & backstop projection (0 matrices/quats)."""
        for lvl_arr, p_arr, in_p, all_in, any_in, pin_l, has_pin in level_specs:
            if all_in:
                heads_l = pos[p_arr] + child_head_gap[lvl_arr]
            elif not any_in:
                heads_l = base_heads[lvl_arr]
            else:
                heads_l = base_heads[lvl_arr].copy()
                heads_l[in_p] = pos[p_arr[in_p]] + child_head_gap[lvl_arr[in_p]]
            solved_heads[lvl_arr] = heads_l

            rdir = base_dirs_world[lvl_arr]
            lengths_l = world_lengths[lvl_arr]
            cur_tails = pos[lvl_arr]

            if use_backstop:
                target_t = heads_l + rdir * lengths_l[:, None]
                bs_center = target_t - (bs_dist + bs_rad) * base_outward_w[lvl_arr]
                diff_bs = cur_tails - bs_center
                d_bs = np.sqrt((diff_bs * diff_bs).sum(axis=1, keepdims=True))
                hit_bs = (d_bs[:, 0] < bs_rad) & (~pin_l) if has_pin else (d_bs[:, 0] < bs_rad)
                if hit_bs.any():
                    cur_tails = cur_tails.copy()
                    cur_tails[hit_bs] = bs_center[hit_bs] + (diff_bs[hit_bs] / np.maximum(d_bs[hit_bs], 1e-8)) * bs_rad

            d_vec = cur_tails - heads_l
            d_len = np.sqrt((d_vec * d_vec).sum(axis=1, keepdims=True))
            d_unit = np.where(d_len > 1e-7, d_vec / np.maximum(d_len, 1e-7), rdir)

            cl = cos_lim[lvl_arr]
            dot = (d_unit * rdir).sum(axis=1)
            over = (dot < cl) & (~pin_l) if has_pin else (dot < cl)
            if over.any():
                sl = sin_lim[lvl_arr]
                perp = d_unit[over] - dot[over, None] * rdir[over]
                plen = np.sqrt((perp * perp).sum(axis=1, keepdims=True))
                perp_u = perp / np.maximum(plen, 1e-7)
                d_unit[over] = cl[over, None] * rdir[over] + sl[over, None] * perp_u
                d_unit[over] /= np.maximum(np.sqrt((d_unit[over] * d_unit[over]).sum(axis=1, keepdims=True)), 1e-8)

            if stretch_stiff >= 0.9999:
                new_tails = heads_l + d_unit * lengths_l[:, None]
            else:
                proj_len = lengths_l[:, None] * stretch_stiff + d_len * (1.0 - stretch_stiff)
                new_tails = heads_l + d_unit * proj_len
            if has_pin:
                new_tails[pin_l] = heads_l[pin_l] + rdir[pin_l] * lengths_l[pin_l, None]
            pos[lvl_arr] = new_tails

    @staticmethod
    def _extract_quaternions_once(
        topo: PackedChainTopology,
        pos: np.ndarray,
        ext_parent_mats: Dict[str, np.ndarray],
        rig_world_mat: np.ndarray,
        base_quats: np.ndarray,
        base_q_mats: np.ndarray,
        base_locs: np.ndarray,
        base_scales: np.ndarray,
        world_lengths: np.ndarray,
        pinned: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Convert final solved particle positions into exact hierarchical PoseBone local quaternions ONCE per frame."""
        n = len(topo.bone_names)
        solved_world = np.zeros((n, 4, 4), dtype=np.float64)
        solved_heads = np.zeros((n, 3), dtype=np.float64)
        solved_quats = base_quats.copy()

        for lvl_arr, p_arr in zip(topo.level_indices, topo.level_parents):
            k_len = len(lvl_arr)
            p_mats = np.empty((k_len, 4, 4), dtype=np.float64)
            for k, (bi, pi) in enumerate(zip(lvl_arr, p_arr)):
                if pi >= 0:
                    p_mats[k] = solved_world[pi]
                else:
                    pname = topo.parent_names[bi]
                    p_mats[k] = ext_parent_mats.get(pname, rig_world_mat) if pname else rig_world_mat

            zero_m = p_mats @ topo.rel_mats[lvl_arr]
            loc_l = base_locs[lvl_arr]
            if np.any(loc_l != 0.0):
                zero_m[:, :3, 3] += np.einsum("nij,nj->ni", zero_m[:, :3, :3], loc_l)

            heads_l = zero_m[:, :3, 3]
            solved_heads[lvl_arr] = heads_l
            zero_rot = zero_m[:, :3, :3]
            pin_l = pinned[lvl_arr]

            d_vec = pos[lvl_arr] - heads_l
            d_len = _vec_norm(d_vec, keepdims=True)
            base_rot_w = zero_rot @ base_q_mats[lvl_arr]
            rdir_local = base_rot_w[:, :, 1] / np.maximum(_vec_norm(base_rot_w[:, :, 1], keepdims=True), 1e-8)
            d_unit = np.where(d_len > 1e-7, d_vec / np.maximum(d_len, 1e-7), rdir_local)

            # Snap particle strictly onto final solved bone tip so next frame starts exact
            pos[lvl_arr] = heads_l + np.where(pin_l[:, None], rdir_local, d_unit) * world_lengths[lvl_arr, None]

            inv_zero_rot = _batch_inv_3x3(zero_rot)
            sim_dir_loc = np.einsum("nij,nj->ni", inv_zero_rot, d_unit)
            sim_dir_loc /= np.maximum(_vec_norm(sim_dir_loc, keepdims=True), 1e-8)

            base_dir_loc = base_q_mats[lvl_arr, :, 1]
            base_dir_loc = base_dir_loc / np.maximum(_vec_norm(base_dir_loc, keepdims=True), 1e-8)

            dq_swing = _quat_from_two_unit_vecs(base_dir_loc, sim_dir_loc)
            q_sim = _quat_mul(dq_swing, base_quats[lvl_arr])
            q_sim /= np.maximum(_vec_norm(q_sim, keepdims=True), 1e-12)
            if np.any(pin_l):
                q_sim[pin_l] = base_quats[lvl_arr][pin_l]
            solved_quats[lvl_arr] = q_sim

            q_sim_mats = _quat_to_rotmat(q_sim)
            w_rot = (zero_rot @ q_sim_mats) * base_scales[lvl_arr, None, :]
            solved_world[lvl_arr, :3, :3] = w_rot
            solved_world[lvl_arr, :3, 3] = heads_l
            solved_world[lvl_arr, 3, 3] = 1.0

        return solved_world, solved_heads, solved_quats

    @staticmethod
    def _orthonormal_rot(mat3: np.ndarray) -> np.ndarray:
        cols = np.linalg.norm(mat3, axis=0)
        return mat3 / np.maximum(cols[None, :], 1e-8)


class NativeCXPBDBackend:
    """Compiled C99 L1-cache Small-Steps XPBD solver (~100x faster than NumPy) with seamless fallback."""

    name = "NATIVE_C_XPBD"

    def __init__(self, fallback: NumPyXPBDBackend) -> None:
        self._fallback = fallback

    def step_chain_group(
        self,
        topo: PackedChainTopology,
        state: ChainSolverState,
        params: Dict[str, Any],
        global_cfg: Dict[str, Any],
        ext_parent_mats: Dict[str, np.ndarray],
        rig_world_mat: np.ndarray,
        base_quats: np.ndarray,
        base_locs: np.ndarray,
        base_scales: np.ndarray,
        world_colliders: col_mod.WorldColliders,
        dt: float,
        effective_mix: float,
    ) -> np.ndarray:
        # Rare BVHTree mesh collider fallback stays in Python/NumPy
        if world_colliders.meshes or not native_bridge.is_native_available():
            return self._fallback.step_chain_group(
                topo, state, params, global_cfg, ext_parent_mats, rig_world_mat,
                base_quats, base_locs, base_scales, world_colliders, dt, effective_mix,
            )

        n = len(topo.bone_names)
        if n == 0:
            return np.zeros((0, 4), dtype=np.float64)

        n_ext = len(topo.external_parents)
        ext_mats = np.empty((n_ext + 1, 4, 4), dtype=np.float64)
        for idx, nm in enumerate(topo.external_parents):
            ext_mats[idx] = ext_parent_mats.get(nm, rig_world_mat)
        ext_mats[n_ext] = rig_world_mat

        return native_bridge.call_step_chain_native(
            topo,
            state,
            params,
            global_cfg,
            ext_mats,
            base_quats,
            base_locs,
            base_scales,
            world_colliders,
            dt,
            effective_mix,
        )


_NUMPY_BACKEND = NumPyXPBDBackend()
_NATIVE_BACKEND = NativeCXPBDBackend(_NUMPY_BACKEND)
_BACKENDS: Dict[str, SolverBackend] = {
    "NUMPY_ONLY": _NUMPY_BACKEND,
    "NUMPY_XPBD": _NUMPY_BACKEND,
    "NATIVE_C_XPBD": _NATIVE_BACKEND,
}


def get_backend(name: str = "AUTO") -> SolverBackend:
    if name == "NUMPY_ONLY":
        return _NUMPY_BACKEND
    if name in ("AUTO", "NATIVE_C_XPBD", "NUMPY_XPBD") and native_bridge.is_native_available():
        return _NATIVE_BACKEND
    return _NUMPY_BACKEND


def active_backend_name(configured: str = "AUTO") -> str:
    return get_backend(configured).name
