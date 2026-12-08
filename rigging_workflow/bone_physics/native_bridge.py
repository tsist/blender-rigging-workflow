# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional native C99 DLL loader & ctypes bindings with transparent pure-NumPy fallback."""
from __future__ import annotations

import ctypes
import platform
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np

from . import colliders as col_mod
from . import schema

_C_DOUBLE_P = ctypes.POINTER(ctypes.c_double)
_C_INT32_P = ctypes.POINTER(ctypes.c_int32)
_C_UINT8_P = ctypes.POINTER(ctypes.c_uint8)


class _BPColliders(ctypes.Structure):
    _fields_ = [
        ("n_sph", ctypes.c_int),
        ("sph_c", _C_DOUBLE_P),
        ("sph_r", _C_DOUBLE_P),
        ("n_cap", ctypes.c_int),
        ("cap_a", _C_DOUBLE_P),
        ("cap_ab", _C_DOUBLE_P),
        ("cap_ab2", _C_DOUBLE_P),
        ("cap_r", _C_DOUBLE_P),
        ("n_box", ctypes.c_int),
        ("box_c", _C_DOUBLE_P),
        ("box_axes", _C_DOUBLE_P),
        ("box_ext", _C_DOUBLE_P),
        ("n_pln", ctypes.c_int),
        ("pln_p", _C_DOUBLE_P),
        ("pln_n", _C_DOUBLE_P),
    ]


class _BPChainConfig(ctypes.Structure):
    _fields_ = [
        ("n_bones", ctypes.c_int),
        ("n_ext_anchors", ctypes.c_int),
        ("n_links", ctypes.c_int),
        ("n_self_pairs", ctypes.c_int),
        ("substeps", ctypes.c_int),
        ("use_backstop", ctypes.c_int),
        ("use_links", ctypes.c_int),
        ("use_col", ctypes.c_int),
        ("use_self_col", ctypes.c_int),
        ("initialized", ctypes.c_int),
        ("dt", ctypes.c_double),
        ("effective_mix", ctypes.c_double),
        ("world_inertia", ctypes.c_double),
        ("local_inertia", ctypes.c_double),
        ("world_damping_loc", ctypes.c_double),
        ("world_damping_rot", ctypes.c_double),
        ("max_world_speed", ctypes.c_double),
        ("gravity_falloff", ctypes.c_double),
        ("stretch_stiffness", ctypes.c_double),
        ("bs_dist", ctypes.c_double),
        ("bs_rad", ctypes.c_double),
        ("link_stiff", ctypes.c_double),
        ("link_max_stretch", ctypes.c_double),
        ("col_friction", ctypes.c_double),
        ("col_margin", ctypes.c_double),
        ("self_rad_scale", ctypes.c_double),
        ("gravity", ctypes.c_double * 3),
        ("wind_dir", ctypes.c_double * 3),
        ("wind_strength", ctypes.c_double),
        ("wind_turb", ctypes.c_double),
        ("wind_freq", ctypes.c_double),
    ]


class _BPSoftUnitConfig(ctypes.Structure):
    _fields_ = [
        ("substeps", ctypes.c_int),
        ("swap_xz", ctypes.c_int),
        ("vol_preserve", ctypes.c_int),
        ("use_col", ctypes.c_int),
        ("dt", ctypes.c_double),
        ("effective_mix", ctypes.c_double),
        ("omega_lat", ctypes.c_double),
        ("omega_out", ctypes.c_double),
        ("omega_vert", ctypes.c_double),
        ("zeta", ctypes.c_double),
        ("g_unit_w", ctypes.c_double * 3),
        ("grav_sag", ctypes.c_double),
        ("rot_inertia", ctypes.c_double),
        ("lim_lat", ctypes.c_double),
        ("lim_out", ctypes.c_double),
        ("lim_vert", ctypes.c_double),
        ("max_ang_vert_rad", ctypes.c_double),
        ("max_ang_lat_rad", ctypes.c_double),
        ("squash_strength", ctypes.c_double),
        ("max_stretch", ctypes.c_double),
        ("max_squish", ctypes.c_double),
        ("immobile", ctypes.c_double),
        ("max_accel", ctypes.c_double),
        ("radius", ctypes.c_double),
        ("col_push", ctypes.c_double),
        ("bone_length", ctypes.c_double),
    ]


_LIB: Optional[ctypes.CDLL] = None
_TRIED: bool = False
_LIB_PATH: str = ""
_LOAD_ERR: str = ""


def _candidate_lib_path() -> Optional[Path]:
    native_dir = Path(__file__).resolve().parent / "_native"
    mach = platform.machine().lower()
    if sys.platform == "win32" and mach in ("amd64", "x86_64"):
        p = native_dir / "bp_kernel_win64.dll"
        return p if p.is_file() else None
    if sys.platform == "linux" and mach in ("x86_64", "amd64"):
        # build_native.py emits the unprefixed name; retain older lib-prefixed installs.
        for name in ("bp_kernel_linux64.so", "libbp_kernel_linux64.so"):
            p = native_dir / name
            if p.is_file():
                return p
        return None
    if sys.platform == "darwin":
        p = native_dir / "libbp_kernel_macos.dylib"
        return p if p.is_file() else None
    return None


def load_native_lib() -> Optional[ctypes.CDLL]:
    global _LIB, _TRIED, _LIB_PATH, _LOAD_ERR
    if _TRIED:
        return _LIB
    _TRIED = True
    path = _candidate_lib_path()
    if path is None:
        _LOAD_ERR = "native library not present (using optimized NumPy fallback)"
        return None
    try:
        lib = ctypes.CDLL(str(path))
        lib.bp_kernel_abi_version.restype = ctypes.c_int
        lib.bp_kernel_abi_version.argtypes = []
        if int(lib.bp_kernel_abi_version()) != 1:
            _LOAD_ERR = "native ABI version mismatch"
            return None

        lib.bp_step_chain_group.restype = ctypes.c_int
        lib.bp_step_chain_group.argtypes = [
            ctypes.POINTER(_BPChainConfig),
            _C_INT32_P, _C_INT32_P, _C_INT32_P, _C_UINT8_P,
            _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P,
            _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P,
            _C_INT32_P, _C_INT32_P, _C_DOUBLE_P,
            _C_INT32_P, _C_INT32_P,
            _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P,
            ctypes.POINTER(_BPColliders),
            _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P,
            _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P,
            _C_DOUBLE_P,
        ]

        lib.bp_step_soft_tissue_unit.restype = None
        lib.bp_step_soft_tissue_unit.argtypes = [
            ctypes.POINTER(_BPSoftUnitConfig),
            _C_DOUBLE_P,
            ctypes.POINTER(_BPColliders),
            _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P,
            _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P,
            _C_DOUBLE_P, _C_DOUBLE_P, _C_DOUBLE_P,
        ]
        _LIB = lib
        _LIB_PATH = str(path)
        _LOAD_ERR = ""
        return _LIB
    except Exception as exc:
        _LOAD_ERR = f"{type(exc).__name__}: {exc}"
        _LIB = None
        return None


def is_native_available() -> bool:
    return load_native_lib() is not None


def native_status() -> Dict[str, Any]:
    lib = load_native_lib()
    return {
        "available": lib is not None,
        "path": _LIB_PATH,
        "error": _LOAD_ERR,
    }


def _dptr(arr: Optional[np.ndarray]) -> _C_DOUBLE_P:
    if arr is None or arr.size == 0:
        return _C_DOUBLE_P()
    return arr.ctypes.data_as(_C_DOUBLE_P)


def _iptr(arr: Optional[np.ndarray]) -> _C_INT32_P:
    if arr is None or arr.size == 0:
        return _C_INT32_P()
    return arr.ctypes.data_as(_C_INT32_P)


def _u8ptr(arr: Optional[np.ndarray]) -> _C_UINT8_P:
    if arr is None or arr.size == 0:
        return _C_UINT8_P()
    return arr.ctypes.data_as(_C_UINT8_P)


def pack_colliders_struct(wc: col_mod.WorldColliders) -> Tuple[_BPColliders, Tuple[np.ndarray, ...]]:
    """Build _BPColliders referencing contiguous float64 NumPy buffers (keep refs alive during call)."""
    refs = []

    def _c64(a: np.ndarray) -> np.ndarray:
        if a.size == 0:
            return a
        c = np.ascontiguousarray(a, dtype=np.float64)
        refs.append(c)
        return c

    sph_c = _c64(wc.sph_c)
    sph_r = _c64(wc.sph_r)
    cap_a = _c64(wc.cap_a)
    cap_ab = _c64(wc.cap_ab)
    cap_ab2 = _c64(wc.cap_ab2)
    cap_r = _c64(wc.cap_r)
    box_c = _c64(wc.box_c)
    box_axes = _c64(wc.box_axes)
    box_ext = _c64(wc.box_ext)
    pln_p = _c64(wc.pln_p)
    pln_n = _c64(wc.pln_n)

    cs = _BPColliders(
        n_sph=int(len(wc.sph_r)),
        sph_c=_dptr(sph_c),
        sph_r=_dptr(sph_r),
        n_cap=int(len(wc.cap_r)),
        cap_a=_dptr(cap_a),
        cap_ab=_dptr(cap_ab),
        cap_ab2=_dptr(cap_ab2),
        cap_r=_dptr(cap_r),
        n_box=int(len(wc.box_c)),
        box_c=_dptr(box_c),
        box_axes=_dptr(box_axes),
        box_ext=_dptr(box_ext),
        n_pln=int(len(wc.pln_p)),
        pln_p=_dptr(pln_p),
        pln_n=_dptr(pln_n),
    )
    return cs, tuple(refs)


def call_step_chain_native(
    topo,
    state,
    params: Dict[str, Any],
    global_cfg: Dict[str, Any],
    ext_mats: np.ndarray,
    base_quats: np.ndarray,
    base_locs: np.ndarray,
    base_scales: np.ndarray,
    world_colliders: col_mod.WorldColliders,
    dt: float,
    effective_mix: float,
) -> np.ndarray:
    lib = load_native_lib()
    if lib is None:
        raise RuntimeError("Native C kernel not available")

    n = len(topo.bone_names)
    n_anc = len(topo.external_parents) + 1
    n_links = int(len(topo.link_i))

    # Ensure persistent state buffers exist and are C-contiguous float64
    if (not state.initialized) or len(state.pos) != n or len(state.vel) != n:
        state.pos = np.zeros((n, 3), dtype=np.float64)
        state.vel = np.zeros((n, 3), dtype=np.float64)
        state.prev_pos = np.zeros((n, 3), dtype=np.float64)
        state.heads = np.zeros((n, 3), dtype=np.float64)
        state.prev_quats = np.zeros((n, 4), dtype=np.float64)
        state.prev_quats[:, 0] = 1.0
        state.link_stretch_ratios = np.ones((n_links,), dtype=np.float64)
        state.native_ext_pos = np.zeros((n_anc, 3), dtype=np.float64)
        state.native_ext_rot = np.zeros((n_anc, 3, 3), dtype=np.float64)
        state.initialized = False
    elif state.native_ext_pos is None or len(state.native_ext_pos) != n_anc:
        state.native_ext_pos = np.zeros((n_anc, 3), dtype=np.float64)
        state.native_ext_rot = np.zeros((n_anc, 3, 3), dtype=np.float64)
        state.initialized = False

    if (
        state.link_stretch_ratios is None
        or len(state.link_stretch_ratios) != n_links
        or not state.link_stretch_ratios.flags["C_CONTIGUOUS"]
    ):
        state.link_stretch_ratios = np.ones((n_links,), dtype=np.float64)

    # Use prebaked curve arrays on topology if available for these params, else compute once
    curves = topo.ensure_baked_curves(params)

    grav = global_cfg.get("gravity", (0.0, 0.0, -9.81))
    wdir = global_cfg.get("wind_dir", (1.0, 0.0, 0.0))
    wind_strength = float(global_cfg.get("wind_strength", 0.0)) * float(params.get("wind_scale", 0.0))

    cfg = _BPChainConfig(
        n_bones=n,
        n_ext_anchors=n_anc,
        n_links=n_links,
        n_self_pairs=int(len(topo.self_pair_i)),
        substeps=int(params.get("substeps", 4)),
        use_backstop=1 if params.get("backstop_enabled", False) else 0,
        use_links=1 if (params.get("lateral_links_enabled", False) and n_links > 0) else 0,
        use_col=1 if (params.get("collision_enabled", True) and not world_colliders.is_empty) else 0,
        use_self_col=1 if (params.get("self_collision_enabled", False) and len(topo.self_pair_i) > 0) else 0,
        initialized=1 if state.initialized else 0,
        dt=float(dt),
        effective_mix=float(effective_mix),
        world_inertia=float(params["world_inertia"]),
        local_inertia=float(params["local_inertia"]),
        world_damping_loc=float(params["world_damping_loc"]),
        world_damping_rot=float(params["world_damping_rot"]),
        max_world_speed=float(params["max_world_speed"]),
        gravity_falloff=float(params.get("gravity_falloff", 0.45)),
        stretch_stiffness=float(params.get("stretch_stiffness", 0.98)),
        bs_dist=float(params.get("backstop_distance", 0.008)),
        bs_rad=float(params.get("backstop_radius", 0.06)),
        link_stiff=float(params.get("lateral_stiffness", 0.35)),
        link_max_stretch=float(params.get("lateral_max_stretch", 1.35)),
        col_friction=float(params.get("collision_friction", 0.28)),
        col_margin=float(params.get("collision_margin", 0.003)),
        self_rad_scale=float(params.get("self_collision_radius_scale", 0.9)),
        gravity=(float(grav[0]), float(grav[1]), float(grav[2])),
        wind_dir=(float(wdir[0]), float(wdir[1]), float(wdir[2])),
        wind_strength=wind_strength,
        wind_turb=float(global_cfg.get("wind_turbulence", 0.35)),
        wind_freq=float(global_cfg.get("wind_freq", 1.6)),
    )

    col_s, _col_refs = pack_colliders_struct(world_colliders)

    ext_c = np.ascontiguousarray(ext_mats, dtype=np.float64)
    bq_c = np.ascontiguousarray(base_quats, dtype=np.float64)
    bl_c = np.ascontiguousarray(base_locs, dtype=np.float64)
    bs_c = np.ascontiguousarray(base_scales, dtype=np.float64)
    out_q = state.out_quats_buf
    if out_q is None or len(out_q) != n:
        out_q = np.empty((n, 4), dtype=np.float64)
        state.out_quats_buf = out_q
    sim_time_arr = np.array([float(state.sim_time)], dtype=np.float64)

    ret = lib.bp_step_chain_group(
        ctypes.byref(cfg),
        _iptr(topo.parent_idx),
        _iptr(topo.ext_parent_idx),
        _iptr(topo.root_anchor_idx),
        _u8ptr(topo.pinned_u8),
        _dptr(topo.rel_mats),
        _dptr(topo.rest_lengths),
        _dptr(topo.chain_t),
        _dptr(topo.outward_local),
        _dptr(curves["stiff"]),
        _dptr(curves["angle_stiff"]),
        _dptr(curves["damp"]),
        _dptr(curves["grav"]),
        _dptr(curves["radii"]),
        _dptr(curves["cos_lim"]),
        _dptr(curves["sin_lim"]),
        _iptr(topo.link_i),
        _iptr(topo.link_j),
        _dptr(topo.link_rest),
        _iptr(topo.self_pair_i),
        _iptr(topo.self_pair_j),
        _dptr(ext_c),
        _dptr(bq_c),
        _dptr(bl_c),
        _dptr(bs_c),
        ctypes.byref(col_s),
        _dptr(state.pos),
        _dptr(state.vel),
        _dptr(state.prev_pos),
        _dptr(state.heads),
        _dptr(state.prev_quats),
        _dptr(state.native_ext_pos),
        _dptr(state.native_ext_rot),
        _dptr(state.link_stretch_ratios),
        _dptr(sim_time_arr),
        _dptr(out_q),
    )
    if ret < 0:
        raise MemoryError("Native C kernel scratch allocation failed")
    state.initialized = True
    state.sim_time = float(sim_time_arr[0])
    return out_q
