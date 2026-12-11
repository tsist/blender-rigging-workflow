# SPDX-License-Identifier: GPL-3.0-or-later
"""6-DoF Volume-Preserving Soft-Tissue Solver (breast, glute, cheek, belly)."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Dict, List, Tuple

import numpy as np

from . import colliders as col_mod
from . import native_bridge


def _euler_xz_to_quat(rx: float, rz: float) -> np.ndarray:
    """Small-angle local X (pitch) and Z (yaw/side-swing) rotation quaternion (w, x, y, z) without Y-twist."""
    cx, sx = math.cos(0.5 * rx), math.sin(0.5 * rx)
    cz, sz = math.cos(0.5 * rz), math.sin(0.5 * rz)
    # q = qz * qx (no Y-roll)
    return np.array([cz * cx, cz * sx, sz * sx, sz * cx], dtype=np.float64)


def _smooth_soft_clamp_ratio(r: float, knee: float = 0.65) -> float:
    """C1-continuous clamp: 100% linear up to `knee`, then smoothly saturates toward 1.0."""
    if r <= knee:
        return r
    rem = max(1.0 - knee, 1e-4)
    return knee + rem * math.tanh((r - knee) / rem)


def _soft_clamp_vec3(u: np.ndarray, limits: np.ndarray) -> np.ndarray:
    """Smooth ellipsoid soft clamp preserving linear spring amplitude up to 65% of limits."""
    safe_lim = np.maximum(limits, 1e-5)
    norm_u = u / safe_lim
    r = float(np.linalg.norm(norm_u))
    if r <= 1e-8:
        return u
    r_clamped = _smooth_soft_clamp_ratio(r, knee=0.65)
    return (norm_u * (r_clamped / r)) * safe_lim


@dataclass
class SoftTissueUnitState:
    """Per-zone 6-DoF state in bone local space."""
    initialized: bool = False
    # True when rest bone local X aligns closer to World vertical Z than local Z (e.g. 90°-rolled glute bones)
    swap_xz: bool = False
    # Indices of spheres/capsules already overlapping rest anchor_pos (host torso shells), ignored so rest never puffs
    ignored_spheres: Tuple[int, ...] = ()
    ignored_capsules: Tuple[int, ...] = ()
    prev_anchor_pos: np.ndarray = field(default_factory=lambda: np.zeros(3, dtype=np.float64))
    prev_anchor_vel: np.ndarray = field(default_factory=lambda: np.zeros(3, dtype=np.float64))
    prev_anchor_rot: np.ndarray = field(default_factory=lambda: np.eye(3, dtype=np.float64))
    # Local linear displacement (m) & velocity (m/s)
    disp: np.ndarray = field(default_factory=lambda: np.zeros(3, dtype=np.float64))
    vel: np.ndarray = field(default_factory=lambda: np.zeros(3, dtype=np.float64))
    # Local swing angles (pitch around X, side-swing around Z) & angular vel
    ang: np.ndarray = field(default_factory=lambda: np.zeros(2, dtype=np.float64))
    ang_vel: np.ndarray = field(default_factory=lambda: np.zeros(2, dtype=np.float64))
    prev_quat: np.ndarray = field(default_factory=lambda: np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64))
    # Latest world-space center for GPU debug overlay
    world_center: np.ndarray = field(default_factory=lambda: np.zeros(3, dtype=np.float64))

    def reset(self) -> None:
        self.initialized = False
        self.swap_xz = False
        self.ignored_spheres = ()
        self.ignored_capsules = ()
        self.disp[:] = 0.0
        self.vel[:] = 0.0
        self.ang[:] = 0.0
        self.ang_vel[:] = 0.0
        self.prev_anchor_vel[:] = 0.0
        self.prev_quat = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)


def _filter_world_colliders_for_unit(
    wc: col_mod.WorldColliders,
    ignored_spheres: Tuple[int, ...],
    ignored_capsules: Tuple[int, ...],
) -> col_mod.WorldColliders:
    if not ignored_spheres and not ignored_capsules:
        return wc
    out = col_mod.WorldColliders(
        box_c=wc.box_c,
        box_axes=wc.box_axes,
        box_ext=wc.box_ext,
        pln_p=wc.pln_p,
        pln_n=wc.pln_n,
        meshes=wc.meshes,
    )
    if len(wc.sph_r) > 0:
        keep_s = np.ones(len(wc.sph_r), dtype=bool)
        for idx in ignored_spheres:
            if 0 <= idx < len(keep_s):
                keep_s[idx] = False
        if np.any(keep_s):
            out.sph_c = wc.sph_c[keep_s]
            out.sph_r = wc.sph_r[keep_s]
    if len(wc.cap_r) > 0:
        keep_c = np.ones(len(wc.cap_r), dtype=bool)
        for idx in ignored_capsules:
            if 0 <= idx < len(keep_c):
                keep_c[idx] = False
        if np.any(keep_c):
            out.cap_a = wc.cap_a[keep_c]
            out.cap_b = wc.cap_b[keep_c]
            out.cap_ab = wc.cap_ab[keep_c]
            out.cap_ab2 = wc.cap_ab2[keep_c]
            out.cap_r = wc.cap_r[keep_c]
    return out


def _detect_rest_overlapping_colliders(
    anchor_pos: np.ndarray,
    radius: float,
    wc: col_mod.WorldColliders,
    margin: float = 0.002,
) -> Tuple[Tuple[int, ...], Tuple[int, ...]]:
    """Find host-torso spheres/capsules already intersecting the soft-tissue rest center."""
    ign_s: List[int] = []
    ign_c: List[int] = []
    if len(wc.sph_r) > 0:
        d = np.linalg.norm(anchor_pos[None, :] - wc.sph_c, axis=1)
        min_d = wc.sph_r + radius + margin
        for i in range(len(wc.sph_r)):
            if d[i] < min_d[i]:
                ign_s.append(i)
    if len(wc.cap_r) > 0:
        ap = anchor_pos[None, :] - wc.cap_a
        t = np.clip(np.sum(ap * wc.cap_ab, axis=1) / np.maximum(wc.cap_ab2, 1e-8), 0.0, 1.0)
        closest = wc.cap_a + wc.cap_ab * t[:, None]
        d = np.linalg.norm(anchor_pos[None, :] - closest, axis=1)
        min_d = wc.cap_r + radius + margin
        for i in range(len(wc.cap_r)):
            if d[i] < min_d[i]:
                ign_c.append(i)
    return tuple(ign_s), tuple(ign_c)


@dataclass
class SoftTissueGroupState:
    units: Dict[str, SoftTissueUnitState] = field(default_factory=dict)

    def reset(self) -> None:
        for u in self.units.values():
            u.reset()


def step_soft_tissue_group(
    bindings: List[Dict[str, str]],
    group_state: SoftTissueGroupState,
    params: Dict[str, Any],
    global_cfg: Dict[str, Any],
    deform_world_mats: Dict[str, np.ndarray],
    deform_lengths: Dict[str, float],
    world_colliders: col_mod.WorldColliders,
    dt: float,
    effective_mix: float,
) -> Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Step all soft-tissue zones in a group and return {helper_name: (loc, quat_wxyz, scale)}."""
    results: Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    dt = max(1e-4, min(float(dt), 0.1))
    substeps = max(1, min(8, int(params.get("substeps", 4))))
    sub_dt = dt / float(substeps)

    # Semantic spring natural angular frequencies (rad/s):
    # freq_x = anatomical lateral (左右), freq_y = outward normal (前后), freq_z = anatomical vertical (上下)
    # Neutral 1.0x at daily stiffness=0.44 and damping=0.30 so authored Hz values are transparent!
    stiff_mult = 0.45 + 1.25 * float(params.get("stiffness", 0.44))
    omega_lat = 2.0 * math.pi * float(params.get("freq_x", 2.0)) * stiff_mult
    omega_out = 2.0 * math.pi * float(params.get("freq_y", 2.9)) * stiff_mult
    omega_vert = 2.0 * math.pi * float(params.get("freq_z", 2.15)) * stiff_mult

    damp_mult = 0.40 + 2.0 * float(params.get("damping", 0.30))
    zeta = max(0.05, min(2.5, float(params.get("damping_ratio", 0.22)) * damp_mult))

    gravity_w = np.asarray(global_cfg.get("gravity", [0.0, 0.0, -9.81]), dtype=np.float64) * float(params.get("gravity_scale", 1.0))
    g_mag = max(float(np.linalg.norm(gravity_w)), 1e-5)
    g_unit_w = gravity_w / g_mag

    grav_sag = float(params.get("gravity_sag", 0.013))
    rot_inertia = float(params.get("rot_inertia", 1.15))
    lim_lat = float(params.get("max_disp_x", 0.032))
    lim_out = float(params.get("max_disp_y", 0.022))
    lim_vert = float(params.get("max_disp_z", 0.044))
    max_ang_vert_rad = math.radians(float(params.get("max_angle_deg", 28.0)))
    # Lateral swing angle limit scales proportionally from lateral/vertical displacement ratio
    lat_ang_ratio = max(0.45, min(1.0, lim_lat / max(lim_vert, 1e-4)))
    max_ang_lat_rad = max_ang_vert_rad * lat_ang_ratio
    squash_strength = float(params.get("squash_stretch", 0.70))
    max_stretch = float(params.get("max_stretch", 1.18))
    max_squish = float(params.get("max_squish", 0.84))
    vol_preserve = bool(params.get("volume_preserve", True))
    immobile = float(params.get("immobile", 0.08))
    max_accel = float(params.get("max_world_accel", 65.0))
    radius = float(params.get("bone_radius", 0.045))
    col_push = float(params.get("collider_push", 0.85))
    use_col = bool(params.get("collision_enabled", True)) and not world_colliders.is_empty

    use_native = (
        global_cfg.get("backend", "AUTO") != "NUMPY_ONLY"
        and not world_colliders.meshes
        and native_bridge.is_native_available()
    )
    native_lib = native_bridge.load_native_lib() if use_native else None
    g_unit_t = (float(g_unit_w[0]), float(g_unit_w[1]), float(g_unit_w[2]))
    m_mix = max(0.0, min(1.0, float(effective_mix)))

    for item in bindings:
        deform_name = item["deform"]
        helper_name = item["helper"]
        mat = deform_world_mats.get(deform_name)
        if mat is None:
            continue

        unit = group_state.units.get(helper_name)
        if unit is None:
            unit = SoftTissueUnitState()
            group_state.units[helper_name] = unit

        blen = max(float(deform_lengths.get(deform_name, 0.08)), 0.02)

        if not unit.initialized:
            rot_raw = mat[:3, :3]
            col_scales = np.linalg.norm(rot_raw, axis=0)
            rot_ortho = rot_raw / np.maximum(col_scales[None, :], 1e-8)
            anchor_pos = mat[:3, 3] + rot_ortho[:, 1] * (0.60 * blen * float(col_scales[1]))
            unit.swap_xz = bool(abs(float(rot_ortho[2, 0])) > abs(float(rot_ortho[2, 2])))
            if use_col:
                unit.ignored_spheres, unit.ignored_capsules = _detect_rest_overlapping_colliders(
                    anchor_pos, radius, world_colliders, margin=0.002
                )
            else:
                unit.ignored_spheres, unit.ignored_capsules = (), ()
            unit.prev_anchor_pos = np.array(anchor_pos, dtype=np.float64, copy=True)
            unit.prev_anchor_vel = np.zeros(3, dtype=np.float64)
            unit.prev_anchor_rot = np.array(rot_ortho, dtype=np.float64, copy=True)
            unit.disp = np.zeros(3, dtype=np.float64)
            unit.vel = np.zeros(3, dtype=np.float64)
            unit.ang = np.zeros(2, dtype=np.float64)
            unit.ang_vel = np.zeros(2, dtype=np.float64)
            unit.prev_quat = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)
            unit.world_center = np.array(anchor_pos, dtype=np.float64, copy=True)
            unit.initialized = True
            results[helper_name] = (
                np.zeros(3, dtype=np.float64),
                np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64),
                np.ones(3, dtype=np.float64),
            )
            continue

        if native_lib is not None:
            import ctypes
            eff_wc = (
                _filter_world_colliders_for_unit(world_colliders, unit.ignored_spheres, unit.ignored_capsules)
                if (use_col and col_push > 1e-4)
                else col_mod.WorldColliders()
            )
            col_s, _crefs = native_bridge.pack_colliders_struct(eff_wc)
            cfg_u = native_bridge._BPSoftUnitConfig(
                substeps=substeps,
                swap_xz=1 if unit.swap_xz else 0,
                vol_preserve=1 if vol_preserve else 0,
                use_col=1 if (use_col and col_push > 1e-4 and not eff_wc.is_empty) else 0,
                dt=dt,
                effective_mix=m_mix,
                omega_lat=omega_lat,
                omega_out=omega_out,
                omega_vert=omega_vert,
                zeta=zeta,
                g_unit_w=g_unit_t,
                grav_sag=grav_sag,
                rot_inertia=rot_inertia,
                lim_lat=lim_lat,
                lim_out=lim_out,
                lim_vert=lim_vert,
                max_ang_vert_rad=max_ang_vert_rad,
                max_ang_lat_rad=max_ang_lat_rad,
                squash_strength=squash_strength,
                max_stretch=max_stretch,
                max_squish=max_squish,
                immobile=immobile,
                max_accel=max_accel,
                radius=radius,
                col_push=col_push,
                bone_length=blen,
            )
            mat_c = np.ascontiguousarray(mat, dtype=np.float64)
            out_loc = np.empty(3, dtype=np.float64)
            out_q = np.empty(4, dtype=np.float64)
            out_scl = np.empty(3, dtype=np.float64)
            native_lib.bp_step_soft_tissue_unit(
                ctypes.byref(cfg_u),
                native_bridge._dptr(mat_c),
                ctypes.byref(col_s),
                native_bridge._dptr(unit.prev_anchor_pos),
                native_bridge._dptr(unit.prev_anchor_vel),
                native_bridge._dptr(unit.prev_anchor_rot),
                native_bridge._dptr(unit.disp),
                native_bridge._dptr(unit.vel),
                native_bridge._dptr(unit.ang),
                native_bridge._dptr(unit.ang_vel),
                native_bridge._dptr(unit.prev_quat),
                native_bridge._dptr(unit.world_center),
                native_bridge._dptr(out_loc),
                native_bridge._dptr(out_q),
                native_bridge._dptr(out_scl),
            )
            results[helper_name] = (out_loc, out_q, out_scl)
            continue

        # Pure-Python/NumPy fallback
        rot_raw = mat[:3, :3]
        col_scales = np.linalg.norm(rot_raw, axis=0)
        rot_ortho = rot_raw / np.maximum(col_scales[None, :], 1e-8)
        anchor_pos = mat[:3, 3] + rot_ortho[:, 1] * (0.60 * blen * float(col_scales[1]))

        # Map semantic (lateral, outward, vertical) frequencies & limits into this bone's actual local XYZ axes
        if unit.swap_xz:
            # Bone local X == vertical, local Z == lateral
            omega = np.array([omega_vert, omega_out, omega_lat], dtype=np.float64)
            limits = np.array([lim_vert, lim_out, lim_lat], dtype=np.float64)
            # ang[0] (rot X) swings tip toward local Z (lateral); ang[1] (rot Z) swings tip toward local X (vertical)
            omega_ang = np.array([0.82 * omega_lat, 0.78 * omega_vert], dtype=np.float64)
            ang_limits = np.array([max_ang_lat_rad, max_ang_vert_rad], dtype=np.float64)
            vert_axis = 0
        else:
            # Standard bone: local X == lateral, local Z == vertical
            omega = np.array([omega_lat, omega_out, omega_vert], dtype=np.float64)
            limits = np.array([lim_lat, lim_out, lim_vert], dtype=np.float64)
            # ang[0] (rot X) swings tip toward local Z (vertical); ang[1] (rot Z) swings tip toward local X (lateral)
            omega_ang = np.array([0.78 * omega_vert, 0.82 * omega_lat], dtype=np.float64)
            ang_limits = np.array([max_ang_vert_rad, max_ang_lat_rad], dtype=np.float64)
            vert_axis = 2

        # World velocity & acceleration of the chest/pelvis anchor
        cur_vel = (anchor_pos - unit.prev_anchor_pos) / dt
        raw_accel_w = (cur_vel - unit.prev_anchor_vel) / dt
        # Include rotational whip when torso/hips twist left-right (drives natural lateral sway!)
        drot = rot_ortho @ unit.prev_anchor_rot.T
        ang_kick_w = np.array([drot[2, 1] - drot[1, 2], drot[0, 2] - drot[2, 0], drot[1, 0] - drot[0, 1]]) * (0.5 / dt)
        tangential_accel_w = np.cross(ang_kick_w, rot_ortho[:, 1] * (0.65 * blen)) / dt
        total_accel_w = (raw_accel_w * (1.0 - immobile)) + tangential_accel_w * (0.65 * (1.0 - immobile * 0.5))

        # Clamp extreme teleport acceleration spikes
        acc_mag = float(np.linalg.norm(total_accel_w))
        if acc_mag > max_accel and acc_mag > 1e-6:
            total_accel_w *= (max_accel / acc_mag)

        unit.prev_anchor_pos = anchor_pos.copy()
        unit.prev_anchor_vel = cur_vel.copy()
        unit.prev_anchor_rot = rot_ortho.copy()

        # Transform inertial driving acceleration (-a_world) and gravity direction into bone local frame
        drive_acc_l = -(rot_ortho.T @ total_accel_w)
        g_local = rot_ortho.T @ g_unit_w
        # Equilibrium gravity sag offset in bone local space (reacts to standing vs leaning forward vs lying down!)
        eq_disp = g_local * grav_sag

        # Inertial torque in local frame:
        # bone +Y points outward; +Z accel pitches around +X; +X accel swings around -Z
        eff_lever = max(blen * 0.88, 0.04)
        drive_torque_xz = np.array([
            drive_acc_l[2] / eff_lever,
            -drive_acc_l[0] / eff_lever,
        ], dtype=np.float64) * rot_inertia
        eq_ang_xz = np.array([
            g_local[2] * (grav_sag / eff_lever) * 1.15,
            -g_local[0] * (grav_sag / eff_lever) * 1.15,
        ], dtype=np.float64)

        # Unconditionally stable implicit Euler substep integration for both linear (3-DoF) and angular (2-DoF)
        disp = unit.disp.copy()
        vel = unit.vel.copy()
        ang = unit.ang.copy()
        ang_vel = unit.ang_vel.copy()

        k_lin = omega * omega
        c_lin = 2.0 * zeta * omega
        denom_lin = 1.0 + sub_dt * c_lin + (sub_dt * sub_dt) * k_lin

        k_ang = omega_ang * omega_ang
        c_ang = 2.0 * zeta * omega_ang
        denom_ang = 1.0 + sub_dt * c_ang + (sub_dt * sub_dt) * k_ang

        # Anatomic inward chest/pelvis wall backstop (allows compression, prevents sinking through ribcage)
        min_inward_y = -0.50 * lim_out

        for _ in range(substeps):
            # Linear implicit step: v_{n+1} = (v_n + h * (a_drive - k*(x - x_eq))) / (1 + h*c + h^2*k)
            rhs_v = vel + sub_dt * (drive_acc_l - k_lin * (disp - eq_disp))
            vel = rhs_v / denom_lin
            disp = disp + sub_dt * vel

            # Angular implicit step with independent vertical-pitch & lateral-yaw frequencies
            rhs_w = ang_vel + sub_dt * (drive_torque_xz - k_ang * (ang - eq_ang_xz))
            ang_vel = rhs_w / denom_ang
            ang = ang + sub_dt * ang_vel

            # Soft-clamp inside ellipsoid and elliptical angular cone (100% linear up to 65%)
            if disp[1] < min_inward_y:
                disp[1] = min_inward_y
                if vel[1] < 0.0:
                    vel[1] *= -0.15
            disp = _soft_clamp_vec3(disp, limits)
            safe_ang_lim = np.maximum(ang_limits, 1e-5)
            norm_ang = ang / safe_ang_lim
            r_ang = float(np.linalg.norm(norm_ang))
            if r_ang > 1e-8:
                r_c = _smooth_soft_clamp_ratio(r_ang, knee=0.65)
                ang = (norm_ang * (r_c / r_ang)) * safe_ang_lim

        # Dynamic limb/external anti-clipping collision pushback (ignoring host torso shells that overlap at rest!)
        center_w = anchor_pos + rot_ortho @ disp
        if use_col and col_push > 1e-4:
            eff_wc = _filter_world_colliders_for_unit(world_colliders, unit.ignored_spheres, unit.ignored_capsules)
            if not eff_wc.is_empty:
                push_w, hit_m, _nrm = col_mod.resolve_points_against_colliders(
                    center_w[None, :], np.array([radius], dtype=np.float64), eff_wc, margin=0.002
                )
                if hit_m[0]:
                    push_l = (rot_ortho.T @ push_w[0]) * col_push
                    disp = _soft_clamp_vec3(disp + push_l, limits)
                    pl_norm = float(np.linalg.norm(push_l))
                    if pl_norm > 1e-6:
                        pn = push_l / pl_norm
                        vn = float(np.dot(vel, pn))
                        if vn < 0.0:
                            vel -= pn * vn
                    center_w = anchor_pos + rot_ortho @ disp

        unit.disp = disp
        unit.vel = vel
        unit.ang = ang
        unit.ang_vel = ang_vel
        unit.world_center = center_w

        # Couple displacement into axial squash-and-stretch with exact volume preservation!
        # Uses true anatomical vertical axis (works identically on 0°-rolled breasts and 90°-rolled glutes!)
        dyn_disp = disp - eq_disp
        vert_sign = -1.0 if float(rot_ortho[2, vert_axis]) < 0.0 else 1.0
        vert_world_delta = (dyn_disp[vert_axis] * vert_sign) / max(lim_vert, 0.005)
        stretch_driver = (dyn_disp[1] / max(lim_out, 0.005)) * 0.65 - vert_world_delta * 0.45
        raw_sy = 1.0 + squash_strength * 0.24 * stretch_driver
        sy = max(max_squish, min(max_stretch, raw_sy))
        if vol_preserve:
            s_rad = 1.0 / math.sqrt(max(sy, 0.2))
        else:
            s_rad = 1.0

        # Apply effective_mix smoothly to output (loc, quat, scale)
        m = max(0.0, min(1.0, float(effective_mix)))
        out_loc = disp * m
        q_sim = _euler_xz_to_quat(float(ang[0]) * m, float(ang[1]) * m)
        if float(np.dot(q_sim, unit.prev_quat)) < 0.0:
            q_sim = -q_sim
        unit.prev_quat = q_sim.copy()
        out_scale = np.array([
            1.0 + (s_rad - 1.0) * m,
            1.0 + (sy - 1.0) * m,
            1.0 + (s_rad - 1.0) * m,
        ], dtype=np.float64)

        results[helper_name] = (out_loc, q_sim, out_scale)

    return results
