# SPDX-License-Identifier: GPL-3.0-or-later
"""Lightweight Blender 5.3 GPU translucent wireframe debug overlay (zero outliner objects)."""
from __future__ import annotations

import math
from typing import List, Tuple

import bpy
import numpy as np

from . import runtime, schema

_DRAW_HANDLE = None


def _circle_segments(center: np.ndarray, axis_u: np.ndarray, axis_v: np.ndarray, radius: float, segs: int = 20) -> List[Tuple[float, float, float]]:
    pts = []
    out = []
    for i in range(segs):
        a = (2.0 * math.pi * i) / segs
        p = center + (math.cos(a) * axis_u + math.sin(a) * axis_v) * radius
        pts.append((float(p[0]), float(p[1]), float(p[2])))
    for i in range(segs):
        out.append(pts[i])
        out.append(pts[(i + 1) % segs])
    return out


def _orthonormal_basis(axis: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = np.linalg.norm(axis)
    z = axis / n if n > 1e-8 else np.array([0.0, 0.0, 1.0], dtype=np.float64)
    ref = np.array([1.0, 0.0, 0.0], dtype=np.float64) if abs(z[0]) < 0.9 else np.array([0.0, 1.0, 0.0], dtype=np.float64)
    u = np.cross(z, ref)
    u /= max(float(np.linalg.norm(u)), 1e-8)
    v = np.cross(z, u)
    return u, v, z


def _sphere_wire(center: np.ndarray, radius: float, segs: int = 20) -> List[Tuple[float, float, float]]:
    ex = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    ey = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    ez = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    lines: List[Tuple[float, float, float]] = []
    lines.extend(_circle_segments(center, ex, ey, radius, segs))
    lines.extend(_circle_segments(center, ey, ez, radius, segs))
    lines.extend(_circle_segments(center, ez, ex, radius, segs))
    return lines


def _capsule_wire(a: np.ndarray, b: np.ndarray, radius: float, segs: int = 18) -> List[Tuple[float, float, float]]:
    ab = b - a
    if float(np.linalg.norm(ab)) < 1e-5:
        return _sphere_wire(a, radius, segs)
    u, v, z = _orthonormal_basis(ab)
    lines: List[Tuple[float, float, float]] = []
    lines.extend(_circle_segments(a, u, v, radius, segs))
    lines.extend(_circle_segments(b, u, v, radius, segs))
    # 4 longitudinal ribs
    for dir_v in (u, -u, v, -v):
        pa = a + dir_v * radius
        pb = b + dir_v * radius
        lines.append((float(pa[0]), float(pa[1]), float(pa[2])))
        lines.append((float(pb[0]), float(pb[1]), float(pb[2])))
    # End hemisphere arcs
    half = segs // 2
    for base, sign in ((a, -1.0), (b, 1.0)):
        for plane_axis in (u, v):
            prev = None
            for i in range(half + 1):
                ang = (math.pi * i) / half
                p = base + (math.cos(ang) * plane_axis + sign * math.sin(ang) * z) * radius
                pt = (float(p[0]), float(p[1]), float(p[2]))
                if prev is not None:
                    lines.append(prev)
                    lines.append(pt)
                prev = pt
    return lines


def _box_wire(center: np.ndarray, axes: np.ndarray, ext: np.ndarray) -> List[Tuple[float, float, float]]:
    ux = axes[:, 0] * ext[0]
    uy = axes[:, 1] * ext[1]
    uz = axes[:, 2] * ext[2]
    corners = []
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            for sz in (-1.0, 1.0):
                p = center + sx * ux + sy * uy + sz * uz
                corners.append((float(p[0]), float(p[1]), float(p[2])))
    edges = (
        (0, 1), (2, 3), (4, 5), (6, 7),
        (0, 2), (1, 3), (4, 6), (5, 7),
        (0, 4), (1, 5), (2, 6), (3, 7),
    )
    out = []
    for i, j in edges:
        out.append(corners[i])
        out.append(corners[j])
    return out


def _plane_wire(point: np.ndarray, normal: np.ndarray, size: float = 0.22) -> List[Tuple[float, float, float]]:
    u, v, z = _orthonormal_basis(normal)
    c0 = point + (-u - v) * size
    c1 = point + (u - v) * size
    c2 = point + (u + v) * size
    c3 = point + (-u + v) * size
    pts = [tuple(float(k) for k in c) for c in (c0, c1, c2, c3)]
    out = [
        pts[0], pts[1], pts[1], pts[2], pts[2], pts[3], pts[3], pts[0],
        tuple(float(k) for k in point), tuple(float(k) for k in (point + z * (size * 0.6))),
    ]
    return out


def _draw_lines(shader, verts: List[Tuple[float, float, float]], color: Tuple[float, float, float, float], width: float = 1.5) -> None:
    if not verts:
        return
    import gpu
    from gpu_extras.batch import batch_for_shader

    gpu.state.line_width_set(width)
    batch = batch_for_shader(shader, "LINES", {"pos": verts})
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)


def _draw_callback() -> None:
    import gpu

    ctx = bpy.context
    scene = getattr(ctx, "scene", None)
    if scene is None:
        return

    # Find active armature (or any visible armature with overlay enabled)
    rigs = []
    active = getattr(ctx, "active_object", None)
    if active and active.type == "ARMATURE" and schema.has_state(active):
        rigs.append(active)
    else:
        for obj in scene.objects:
            if obj.type == "ARMATURE" and not obj.hide_viewport and schema.has_state(obj):
                rigs.append(obj)
    if not rigs:
        return

    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    gpu.state.blend_set("ALPHA")
    gpu.state.depth_test_set("LESS_EQUAL")

    try:
        ui_opts = getattr(scene, "rigging_bone_physics_ui_v1", None)
        selected_cid = getattr(ui_opts, "active_collider_id", "") if ui_opts else ""

        for rig in rigs:
            state = schema.read_state_cached(rig)
            gcfg = state["global"]
            if not gcfg.get("overlay_enabled", False):
                continue
            alpha = float(gcfg.get("overlay_alpha", 0.65))
            rig_mw = np.array(rig.matrix_world, dtype=np.float64)

            # 1. Analytic Colliders
            if gcfg.get("overlay_colliders", True):
                col_verts: List[Tuple[float, float, float]] = []
                sel_verts: List[Tuple[float, float, float]] = []
                for spec in state.get("colliders", []):
                    if not spec.get("enabled", True):
                        continue
                    pb = rig.pose.bones.get(spec.get("bone", ""))
                    mat = (rig_mw @ np.array(pb.matrix, dtype=np.float64)) if pb is not None else rig_mw
                    rot = mat[:3, :3]
                    pos = mat[:3, 3]
                    scales = np.linalg.norm(rot, axis=0)
                    avg_s = float(np.mean(scales)) if np.all(scales > 1e-8) else 1.0
                    axes = rot / np.maximum(scales[None, :], 1e-8)
                    h_w = rot @ np.asarray(spec["head_offset"], dtype=np.float64) + pos
                    shape = spec["shape"]
                    rad = float(spec["radius"]) * avg_s
                    if shape == "SPHERE":
                        segs = _sphere_wire(h_w, rad, 18)
                    elif shape == "CAPSULE":
                        t_w = rot @ np.asarray(spec["tail_offset"], dtype=np.float64) + pos
                        segs = _capsule_wire(h_w, t_w, rad, 16)
                    elif shape == "BOX":
                        ext = np.asarray(spec["extents"], dtype=np.float64) * scales
                        segs = _box_wire(h_w, axes, ext)
                    else:
                        n_w = axes @ np.asarray(spec["normal"], dtype=np.float64)
                        segs = _plane_wire(h_w, n_w)
                    if spec["id"] == selected_cid:
                        sel_verts.extend(segs)
                    else:
                        col_verts.extend(segs)
                _draw_lines(shader, col_verts, (0.20, 0.85, 0.95, alpha * 0.72), 1.4)
                _draw_lines(shader, sel_verts, (1.00, 0.62, 0.15, min(1.0, alpha + 0.25)), 2.4)

            # 2. Bone Chain Envelopes & Lateral Links
            sess = runtime.get_session(rig, create=False)
            chain_verts: List[Tuple[float, float, float]] = []
            link_ok: List[Tuple[float, float, float]] = []
            link_warn: List[Tuple[float, float, float]] = []
            link_over: List[Tuple[float, float, float]] = []
            soft_verts: List[Tuple[float, float, float]] = []

            for grp in state.get("groups", []):
                if not grp.get("enabled", True):
                    continue
                if grp["kind"] == "SOFT_TISSUE":
                    if not gcfg.get("overlay_soft_tissue", True):
                        continue
                    rad = float(grp["params"].get("bone_radius", 0.045))
                    for sb in grp.get("soft_bindings", []):
                        pb = rig.pose.bones.get(sb["deform"])
                        if pb is None:
                            continue
                        m = rig_mw @ np.array(pb.matrix, dtype=np.float64)
                        c = m[:3, 3] + m[:3, 1] * (0.6 * float(pb.bone.length))
                        soft_verts.extend(_sphere_wire(c, rad, 14))
                    continue

                if gcfg.get("overlay_chains", True):
                    rad_base = float(grp["params"].get("bone_radius", 0.014))
                    for bn in grp.get("bones", []):
                        pb = rig.pose.bones.get(bn)
                        if pb is None:
                            continue
                        h_w = rig_mw @ np.array(pb.head, dtype=np.float64)
                        t_w = rig_mw @ np.array(pb.tail, dtype=np.float64)
                        chain_verts.append((float(h_w[0]), float(h_w[1]), float(h_w[2])))
                        chain_verts.append((float(t_w[0]), float(t_w[1]), float(t_w[2])))
                        u, v, _ = _orthonormal_basis(t_w - h_w)
                        chain_verts.extend(_circle_segments(t_w, u, v, rad_base, 10))

                if gcfg.get("overlay_links", True) and grp["params"].get("lateral_links_enabled", False):
                    ratios = None
                    if sess is not None and grp["name"] in sess.chain_states:
                        ratios = sess.chain_states[grp["name"]].link_stretch_ratios
                    for idx_l, item in enumerate(grp.get("lateral_links", [])):
                        pa = rig.pose.bones.get(item[0])
                        pb = rig.pose.bones.get(item[1])
                        if pa is None or pb is None:
                            continue
                        ta = rig_mw @ np.array(pa.tail, dtype=np.float64)
                        tb = rig_mw @ np.array(pb.tail, dtype=np.float64)
                        p1 = (float(ta[0]), float(ta[1]), float(ta[2]))
                        p2 = (float(tb[0]), float(tb[1]), float(tb[2]))
                        ratio = float(ratios[idx_l]) if (ratios is not None and idx_l < len(ratios)) else 1.0
                        if ratio > 1.25:
                            link_over.extend((p1, p2))
                        elif ratio > 1.08:
                            link_warn.extend((p1, p2))
                        else:
                            link_ok.extend((p1, p2))

            _draw_lines(shader, chain_verts, (0.55, 0.90, 0.55, alpha * 0.55), 1.2)
            _draw_lines(shader, link_ok, (0.25, 0.95, 0.55, alpha * 0.85), 1.8)
            _draw_lines(shader, link_warn, (1.00, 0.82, 0.20, alpha * 0.92), 2.2)
            _draw_lines(shader, link_over, (1.00, 0.25, 0.25, min(1.0, alpha + 0.25)), 2.8)
            _draw_lines(shader, soft_verts, (0.98, 0.45, 0.82, alpha * 0.82), 1.8)
    except Exception:
        pass
    finally:
        gpu.state.line_width_set(1.0)
        gpu.state.depth_test_set("NONE")
        gpu.state.blend_set("NONE")


def register() -> None:
    global _DRAW_HANDLE
    if bpy.app.background or _DRAW_HANDLE is not None:
        return
    _DRAW_HANDLE = bpy.types.SpaceView3D.draw_handler_add(_draw_callback, (), "WINDOW", "POST_VIEW")


def unregister() -> None:
    global _DRAW_HANDLE
    if _DRAW_HANDLE is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_DRAW_HANDLE, "WINDOW")
        except Exception:
            pass
        _DRAW_HANDLE = None
