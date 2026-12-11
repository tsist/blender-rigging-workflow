# SPDX-License-Identifier: GPL-3.0-or-later
"""Vectorized analytic primitive colliders (Sphere/Capsule/Box/Plane), BVHTree mesh fallback and self-collision."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


@dataclass
class WorldColliders:
    """Packed world-space primitive arrays for a single simulation step."""
    # Spheres: (S, 3) center, (S,) radius
    sph_c: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    sph_r: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.float64))
    # Capsules: (C, 3) a, b, ab, (C,) ab_len2, r
    cap_a: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    cap_b: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    cap_ab: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    cap_ab2: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.float64))
    cap_r: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.float64))
    # Oriented Boxes: (B, 3) center, (B, 3, 3) world_axes (columns), (B, 3) half_extents
    box_c: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    box_axes: np.ndarray = field(default_factory=lambda: np.zeros((0, 3, 3), dtype=np.float64))
    box_ext: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    # Planes: (P, 3) point, normal (unit)
    pln_p: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    pln_n: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    # Optional BVHTree mesh fallbacks: list of (bvh, world_mat_np4, inv_mat_np4, margin)
    meshes: List[Tuple[Any, np.ndarray, np.ndarray, float]] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return (
            len(self.sph_r) == 0
            and len(self.cap_r) == 0
            and len(self.box_c) == 0
            and len(self.pln_p) == 0
            and len(self.meshes) == 0
        )


def _match_group(groups: List[str], group_name: str) -> bool:
    return "*" in groups or group_name in groups


@dataclass
class CompiledColliderBank:
    """Pre-packed collider templates per shape so per-frame world transform is a single vectorized matmul."""
    sph_bones: List[str] = field(default_factory=list)
    sph_head: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    sph_rad: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.float64))
    cap_bones: List[str] = field(default_factory=list)
    cap_head: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    cap_tail: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    cap_rad: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.float64))
    box_bones: List[str] = field(default_factory=list)
    box_head: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    box_ext: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    pln_bones: List[str] = field(default_factory=list)
    pln_head: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    pln_nrm: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))


def compile_collider_bank(collider_specs: List[Dict[str, Any]], group_name: str) -> CompiledColliderBank:
    """Compile matching enabled colliders for a group once on config change."""
    sb, sh, sr = [], [], []
    cb, ch, ct, cr = [], [], [], []
    bb, bh, be = [], [], []
    pb, ph, pn = [], [], []
    for spec in collider_specs:
        if not spec.get("enabled", True):
            continue
        if not _match_group(spec.get("groups", ["*"]), group_name):
            continue
        bname = spec.get("bone", "")
        shape = spec.get("shape", "CAPSULE")
        hl = spec.get("head_offset", [0.0, 0.0, 0.0])
        if shape == "SPHERE":
            sb.append(bname)
            sh.append(hl)
            sr.append(float(spec.get("radius", 0.05)))
        elif shape == "CAPSULE":
            cb.append(bname)
            ch.append(hl)
            ct.append(spec.get("tail_offset", [0.0, 0.1, 0.0]))
            cr.append(float(spec.get("radius", 0.05)))
        elif shape == "BOX":
            bb.append(bname)
            bh.append(hl)
            be.append(spec.get("extents", [0.06, 0.06, 0.06]))
        elif shape == "PLANE":
            pb.append(bname)
            ph.append(hl)
            pn.append(spec.get("normal", [0.0, -1.0, 0.0]))
    bank = CompiledColliderBank(sph_bones=sb, cap_bones=cb, box_bones=bb, pln_bones=pb)
    if sb:
        bank.sph_head = np.ascontiguousarray(sh, dtype=np.float64)
        bank.sph_rad = np.ascontiguousarray(sr, dtype=np.float64)
    if cb:
        bank.cap_head = np.ascontiguousarray(ch, dtype=np.float64)
        bank.cap_tail = np.ascontiguousarray(ct, dtype=np.float64)
        bank.cap_rad = np.ascontiguousarray(cr, dtype=np.float64)
    if bb:
        bank.box_head = np.ascontiguousarray(bh, dtype=np.float64)
        bank.box_ext = np.ascontiguousarray(be, dtype=np.float64)
    if pb:
        bank.pln_head = np.ascontiguousarray(ph, dtype=np.float64)
        bank.pln_nrm = np.ascontiguousarray(pn, dtype=np.float64)
    return bank


def build_world_colliders_from_bank(
    bank: CompiledColliderBank,
    bone_world_mats: Dict[str, np.ndarray],
    rig_world_mat: np.ndarray,
    group_name: str,
    mesh_fallbacks: Optional[List[Tuple[Any, np.ndarray, np.ndarray, float, List[str]]]] = None,
) -> WorldColliders:
    """Vectorized per-frame collider transform using precompiled bank (~20x faster than dict loop)."""
    wc = WorldColliders()

    if bank.sph_bones:
        mats = np.array([bone_world_mats.get(bn, rig_world_mat) for bn in bank.sph_bones], dtype=np.float64)
        rot = mats[:, :3, :3]
        pos = mats[:, :3, 3]
        col_scales = np.sqrt(np.sum(rot * rot, axis=1))  # (S, 3)
        avg_s = np.where(np.all(col_scales > 1e-8, axis=1), np.mean(col_scales, axis=1), 1.0)
        wc.sph_c = np.ascontiguousarray(np.einsum("nij,nj->ni", rot, bank.sph_head) + pos, dtype=np.float64)
        wc.sph_r = np.ascontiguousarray(bank.sph_rad * avg_s, dtype=np.float64)

    if bank.cap_bones:
        mats = np.array([bone_world_mats.get(bn, rig_world_mat) for bn in bank.cap_bones], dtype=np.float64)
        rot = mats[:, :3, :3]
        pos = mats[:, :3, 3]
        col_scales = np.sqrt(np.sum(rot * rot, axis=1))
        avg_s = np.where(np.all(col_scales > 1e-8, axis=1), np.mean(col_scales, axis=1), 1.0)
        wc.cap_a = np.ascontiguousarray(np.einsum("nij,nj->ni", rot, bank.cap_head) + pos, dtype=np.float64)
        wc.cap_b = np.ascontiguousarray(np.einsum("nij,nj->ni", rot, bank.cap_tail) + pos, dtype=np.float64)
        wc.cap_ab = np.ascontiguousarray(wc.cap_b - wc.cap_a, dtype=np.float64)
        wc.cap_ab2 = np.ascontiguousarray(np.sum(wc.cap_ab * wc.cap_ab, axis=1) + 1e-12, dtype=np.float64)
        wc.cap_r = np.ascontiguousarray(bank.cap_rad * avg_s, dtype=np.float64)

    if bank.box_bones:
        mats = np.array([bone_world_mats.get(bn, rig_world_mat) for bn in bank.box_bones], dtype=np.float64)
        rot = mats[:, :3, :3]
        pos = mats[:, :3, 3]
        col_scales = np.sqrt(np.sum(rot * rot, axis=1))
        wc.box_c = np.ascontiguousarray(np.einsum("nij,nj->ni", rot, bank.box_head) + pos, dtype=np.float64)
        wc.box_axes = np.ascontiguousarray(rot / np.maximum(col_scales[:, None, :], 1e-8), dtype=np.float64)
        wc.box_ext = np.ascontiguousarray(bank.box_ext * col_scales, dtype=np.float64)

    if bank.pln_bones:
        mats = np.array([bone_world_mats.get(bn, rig_world_mat) for bn in bank.pln_bones], dtype=np.float64)
        rot = mats[:, :3, :3]
        pos = mats[:, :3, 3]
        col_scales = np.sqrt(np.sum(rot * rot, axis=1))
        axes = rot / np.maximum(col_scales[:, None, :], 1e-8)
        n_w = np.einsum("nij,nj->ni", axes, bank.pln_nrm)
        n_l = np.sqrt(np.sum(n_w * n_w, axis=1))
        valid = n_l > 1e-8
        if np.any(valid):
            p_w = np.einsum("nij,nj->ni", rot[valid], bank.pln_head[valid]) + pos[valid]
            wc.pln_p = np.ascontiguousarray(p_w, dtype=np.float64)
            wc.pln_n = np.ascontiguousarray(n_w[valid] / n_l[valid, None], dtype=np.float64)

    if mesh_fallbacks:
        for bvh, m_w, m_inv, margin, groups in mesh_fallbacks:
            if _match_group(groups, group_name):
                wc.meshes.append((bvh, m_w, m_inv, margin))
    return wc


def build_world_colliders(
    collider_specs: List[Dict[str, Any]],
    bone_world_mats: Dict[str, np.ndarray],
    rig_world_mat: np.ndarray,
    group_name: str,
    mesh_fallbacks: Optional[List[Tuple[Any, np.ndarray, np.ndarray, float, List[str]]]] = None,
) -> WorldColliders:
    """Transform enabled collider specs into packed NumPy world-space arrays."""
    sph_c, sph_r = [], []
    cap_a, cap_b, cap_r = [], [], []
    box_c, box_axes, box_ext = [], [], []
    pln_p, pln_n = [], []

    for spec in collider_specs:
        if not spec.get("enabled", True):
            continue
        if not _match_group(spec.get("groups", ["*"]), group_name):
            continue
        bname = spec.get("bone", "")
        mat = bone_world_mats.get(bname, rig_world_mat)
        rot = mat[:3, :3]
        pos = mat[:3, 3]
        # Average linear scale factor for radius scaling
        col_scales = np.linalg.norm(rot, axis=0)
        avg_scale = float(np.mean(col_scales)) if np.all(col_scales > 1e-8) else 1.0
        # Orthonormal axes for box / plane normals
        axes = rot / np.maximum(col_scales[None, :], 1e-8)

        shape = spec.get("shape", "CAPSULE")
        h_loc = np.asarray(spec.get("head_offset", [0.0, 0.0, 0.0]), dtype=np.float64)
        h_w = rot @ h_loc + pos

        if shape == "SPHERE":
            sph_c.append(h_w)
            sph_r.append(float(spec.get("radius", 0.05)) * avg_scale)
        elif shape == "CAPSULE":
            t_loc = np.asarray(spec.get("tail_offset", [0.0, 0.1, 0.0]), dtype=np.float64)
            t_w = rot @ t_loc + pos
            cap_a.append(h_w)
            cap_b.append(t_w)
            cap_r.append(float(spec.get("radius", 0.05)) * avg_scale)
        elif shape == "BOX":
            ext = np.asarray(spec.get("extents", [0.06, 0.06, 0.06]), dtype=np.float64) * col_scales
            box_c.append(h_w)
            box_axes.append(axes)
            box_ext.append(ext)
        elif shape == "PLANE":
            n_loc = np.asarray(spec.get("normal", [0.0, -1.0, 0.0]), dtype=np.float64)
            n_w = axes @ n_loc
            n_len = float(np.linalg.norm(n_w))
            if n_len > 1e-8:
                pln_p.append(h_w)
                pln_n.append(n_w / n_len)

    wc = WorldColliders()
    if sph_c:
        wc.sph_c = np.asarray(sph_c, dtype=np.float64)
        wc.sph_r = np.asarray(sph_r, dtype=np.float64)
    if cap_a:
        wc.cap_a = np.asarray(cap_a, dtype=np.float64)
        wc.cap_b = np.asarray(cap_b, dtype=np.float64)
        wc.cap_ab = wc.cap_b - wc.cap_a
        wc.cap_ab2 = np.sum(wc.cap_ab * wc.cap_ab, axis=1) + 1e-12
        wc.cap_r = np.asarray(cap_r, dtype=np.float64)
    if box_c:
        wc.box_c = np.asarray(box_c, dtype=np.float64)
        wc.box_axes = np.asarray(box_axes, dtype=np.float64)
        wc.box_ext = np.asarray(box_ext, dtype=np.float64)
    if pln_p:
        wc.pln_p = np.asarray(pln_p, dtype=np.float64)
        wc.pln_n = np.asarray(pln_n, dtype=np.float64)
    if mesh_fallbacks:
        for bvh, m_w, m_inv, margin, groups in mesh_fallbacks:
            if _match_group(groups, group_name):
                wc.meshes.append((bvh, m_w, m_inv, margin))
    return wc


def resolve_points_against_colliders(
    sample_pts: np.ndarray,
    radii: np.ndarray,
    colliders: WorldColliders,
    margin: float = 0.0,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute pushout displacement and contact normals for N sample points against all colliders.

    Returns:
        push: (N, 3) accumulated pushout vector
        hit_mask: (N,) bool mask where contact occurred
        hit_normal: (N, 3) average unit contact normal at hit points
    """
    n = len(sample_pts)
    push = np.zeros((n, 3), dtype=np.float64)
    hit_normal = np.zeros((n, 3), dtype=np.float64)
    hit_mask = np.zeros((n,), dtype=bool)
    if n == 0 or colliders.is_empty:
        return push, hit_mask, hit_normal

    eff_r = radii + float(margin)

    # 1. Spheres
    if len(colliders.sph_r) > 0:
        diff = sample_pts[:, None, :] - colliders.sph_c[None, :, :]  # (N, S, 3)
        dist2 = (diff * diff).sum(axis=2)  # (N, S)
        min_d = eff_r[:, None] + colliders.sph_r[None, :]
        hits = dist2 < (min_d * min_d)
        if hits.any():
            ni, si = np.nonzero(hits)
            d = np.sqrt(np.maximum(dist2[ni, si], 1e-12))
            pen = (min_d[ni, si] - d)[:, None]
            nrm = diff[ni, si] / d[:, None]
            zero_d = d < 1e-6
            if zero_d.any():
                nrm[zero_d] = np.array([0.0, -1.0, 0.0])
            np.add.at(push, ni, nrm * pen)
            np.add.at(hit_normal, ni, nrm)
            hit_mask[ni] = True

    # 2. Capsules
    if len(colliders.cap_r) > 0:
        ap = sample_pts[:, None, :] - colliders.cap_a[None, :, :]  # (N, C, 3)
        t_c = np.clip(
            (ap * colliders.cap_ab[None, :, :]).sum(axis=2) / colliders.cap_ab2[None, :],
            0.0,
            1.0,
        )
        closest = colliders.cap_a[None, :, :] + t_c[:, :, None] * colliders.cap_ab[None, :, :]
        diff = sample_pts[:, None, :] - closest
        dist2 = (diff * diff).sum(axis=2)
        min_d = eff_r[:, None] + colliders.cap_r[None, :]
        hits = dist2 < (min_d * min_d)
        if hits.any():
            ni, ci = np.nonzero(hits)
            d = np.sqrt(np.maximum(dist2[ni, ci], 1e-12))
            pen = (min_d[ni, ci] - d)[:, None]
            nrm = diff[ni, ci] / d[:, None]
            zero_d = d < 1e-6
            if zero_d.any():
                nrm[zero_d] = np.array([0.0, -1.0, 0.0])
            np.add.at(push, ni, nrm * pen)
            np.add.at(hit_normal, ni, nrm)
            hit_mask[ni] = True

    # 3. Oriented Boxes
    if len(colliders.box_c) > 0:
        rel = sample_pts[:, None, :] - colliders.box_c[None, :, :]  # (N, B, 3)
        # Project onto box local axes: local = rel @ axes -> (N, B, 3)
        local = np.einsum("nbi,bij->nbj", rel, colliders.box_axes)
        ext = colliders.box_ext[None, :, :]
        clamped = np.clip(local, -ext, ext)
        delta_loc = local - clamped
        dist2 = np.sum(delta_loc * delta_loc, axis=2)  # (N, B)
        # Exterior spheres overlapping box surface OR interior point (dist2 == 0)
        inside = dist2 <= 1e-12
        hits = inside | (dist2 < (eff_r[:, None] ** 2))
        if np.any(hits):
            ni, bi = np.nonzero(hits)
            for idx_k in range(len(ni)):
                i = int(ni[idx_k])
                b = int(bi[idx_k])
                r_i = float(eff_r[i])
                if inside[i, b]:
                    # Push out along nearest face
                    gap = colliders.box_ext[b] - np.abs(local[i, b])
                    axis_idx = int(np.argmin(gap))
                    sign = 1.0 if local[i, b, axis_idx] >= 0.0 else -1.0
                    n_loc = np.zeros(3, dtype=np.float64)
                    n_loc[axis_idx] = sign
                    n_w = colliders.box_axes[b] @ n_loc
                    pen_val = float(gap[axis_idx]) + r_i
                else:
                    d_val = float(np.sqrt(dist2[i, b]))
                    n_loc = delta_loc[i, b] / max(d_val, 1e-12)
                    n_w = colliders.box_axes[b] @ n_loc
                    pen_val = r_i - d_val
                push[i] += n_w * pen_val
                hit_normal[i] += n_w
                hit_mask[i] = True

    # 4. Planes (half-space: keep dot(p - pln_p, n) >= eff_r)
    if len(colliders.pln_p) > 0:
        rel = sample_pts[:, None, :] - colliders.pln_p[None, :, :]
        signed_d = np.sum(rel * colliders.pln_n[None, :, :], axis=2)  # (N, P)
        hits = signed_d < eff_r[:, None]
        if np.any(hits):
            ni, pi = np.nonzero(hits)
            pen = (eff_r[ni] - signed_d[ni, pi])[:, None]
            nrm = colliders.pln_n[pi]
            np.add.at(push, ni, nrm * pen)
            np.add.at(hit_normal, ni, nrm)
            hit_mask[ni] = True

    # 5. Optional BVHTree Mesh Fallbacks
    if colliders.meshes:
        from mathutils import Vector

        for bvh, m_w, m_inv, m_margin in colliders.meshes:
            rot_w = m_w[:3, :3]
            inv_rot = m_inv[:3, :3]
            inv_pos = m_inv[:3, 3]
            local_pts = (sample_pts @ inv_rot.T) + inv_pos[None, :]
            for i in range(n):
                r_total = float(eff_r[i]) + float(m_margin)
                loc, nrm_l, _idx, dist = bvh.find_nearest(Vector(local_pts[i]), r_total * 2.5)
                if loc is None:
                    continue
                n_l = np.array([nrm_l.x, nrm_l.y, nrm_l.z], dtype=np.float64)
                p_l = local_pts[i] - np.array([loc.x, loc.y, loc.z], dtype=np.float64)
                signed = float(np.dot(p_l, n_l))
                if signed < r_total:
                    n_w = rot_w @ n_l
                    nl = float(np.linalg.norm(n_w))
                    if nl > 1e-8:
                        n_w /= nl
                        push[i] += n_w * (r_total - signed)
                        hit_normal[i] += n_w
                        hit_mask[i] = True

    # Normalize accumulated contact normals
    if np.any(hit_mask):
        hl = np.linalg.norm(hit_normal[hit_mask], axis=1, keepdims=True)
        hit_normal[hit_mask] = hit_normal[hit_mask] / np.maximum(hl, 1e-8)

    return push, hit_mask, hit_normal


def resolve_self_collision(
    pos: np.ndarray,
    radii: np.ndarray,
    pair_i: np.ndarray,
    pair_j: np.ndarray,
    radius_scale: float = 0.9,
    stiffness: float = 0.5,
) -> None:
    """In-place inter-chain self-collision pushout with AABB broad-phase skip."""
    if len(pair_i) == 0:
        return
    r_eff = radii * float(radius_scale)
    diff = pos[pair_j] - pos[pair_i]
    min_d = r_eff[pair_i] + r_eff[pair_j]
    # Fast L-inf broad-phase filter before computing dot products
    close = np.all(np.abs(diff) < min_d[:, None], axis=1)
    if not np.any(close):
        return
    ci = pair_i[close]
    cj = pair_j[close]
    cd = diff[close]
    cm = min_d[close]
    d2 = np.sum(cd * cd, axis=1)
    hits = d2 < (cm * cm)
    if not np.any(hits):
        return
    hi = ci[hits]
    hj = cj[hits]
    hd = cd[hits]
    hm = cm[hits]
    dist = np.sqrt(np.maximum(d2[hits], 1e-12))
    pen = ((hm - dist) * 0.5 * float(stiffness))[:, None]
    nrm = hd / dist[:, None]
    np.add.at(pos, hi, -nrm * pen)
    np.add.at(pos, hj, nrm * pen)
