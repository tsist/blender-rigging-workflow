# SPDX-License-Identifier: GPL-3.0-or-later
"""Arbitrary armature topology extraction, chain/tree packing, lateral link generation & auto-collider fitting."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import schema


@dataclass
class PackedChainTopology:
    """Topological NumPy representation of a bone chain/tree group."""
    group_name: str
    bone_names: List[str]
    pinned_mask: np.ndarray              # (N,) bool
    pinned_u8: np.ndarray                # (N,) uint8 C-contiguous for native C kernel
    parent_names: List[Optional[str]]    # Blender parent bone name or None
    parent_idx: np.ndarray               # (N,) int32, -1 if external parent
    external_parents: List[str]          # unique non-group parent bone names
    ext_parent_idx: np.ndarray           # (N,) int32 index in 0..E (E == __RIG__)
    root_anchor_idx: np.ndarray          # (N,) int32 root external anchor index in 0..E
    anchor_bone_groups: List[Tuple[int, np.ndarray]]  # (anchor_idx, int32 bone indices)
    level_indices: List[np.ndarray]      # per-depth bone indices
    level_parents: List[np.ndarray]      # per-depth parent_idx
    level_specs: List[Tuple[Any, ...]]   # precomputed per-level mask flags
    rel_mats: np.ndarray                 # (N, 4, 4) B_parent^-1 @ B_bone (or B_bone if root)
    rest_lengths: np.ndarray             # (N,) float64
    chain_t: np.ndarray                  # (N,) float64 in [0, 1] root->tip
    outward_local: np.ndarray            # (N, 3) float64 outward direction in zero-rot bone local space (for Backstop)
    link_i: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.int32))
    link_j: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.int32))
    link_rest: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.float64))
    link_valid: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=bool))
    li_v: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.int32))
    lj_v: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.int32))
    wi_v: np.ndarray = field(default_factory=lambda: np.zeros((0, 1), dtype=np.float64))
    wj_v: np.ndarray = field(default_factory=lambda: np.zeros((0, 1), dtype=np.float64))
    self_pair_i: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.int32))
    self_pair_j: np.ndarray = field(default_factory=lambda: np.zeros((0,), dtype=np.int32))
    _curves_key: Tuple[Any, ...] = ()
    _curves_cache: Dict[str, np.ndarray] = field(default_factory=dict)

    def ensure_baked_curves(self, params: Dict[str, Any]) -> Dict[str, np.ndarray]:
        """Prebake per-bone curve arrays once per parameter snapshot (eliminates 5x np.interp per frame)."""
        key = (
            float(params["stiffness"]),
            float(params["angle_stiffness"]),
            float(params["damping"]),
            float(params["gravity_scale"]),
            float(params["bone_radius"]),
            float(params["max_angle_deg"]),
            tuple(params["stiffness_curve"]),
            tuple(params["damping_curve"]),
            tuple(params["gravity_curve"]),
            tuple(params["radius_curve"]),
            tuple(params["angle_limit_curve"]),
        )
        if self._curves_key == key and self._curves_cache:
            return self._curves_cache
        t = self.chain_t
        sc_stiff = schema.sample_curve4(params["stiffness_curve"], t)
        stiff = np.ascontiguousarray(np.clip(float(params["stiffness"]) * sc_stiff, 0.0, 1.0), dtype=np.float64)
        angle_stiff = np.ascontiguousarray(
            np.clip(float(params["angle_stiffness"]) * sc_stiff, 0.0, 1.0), dtype=np.float64
        )
        damp = np.ascontiguousarray(
            np.clip(float(params["damping"]) * schema.sample_curve4(params["damping_curve"], t), 0.0, 0.98),
            dtype=np.float64,
        )
        grav = np.ascontiguousarray(
            float(params["gravity_scale"]) * schema.sample_curve4(params["gravity_curve"], t), dtype=np.float64
        )
        radii = np.ascontiguousarray(
            np.maximum(float(params["bone_radius"]) * schema.sample_curve4(params["radius_curve"], t), 0.001),
            dtype=np.float64,
        )
        max_ang_rad = np.radians(
            np.clip(float(params["max_angle_deg"]) * schema.sample_curve4(params["angle_limit_curve"], t), 1.0, 178.0)
        )
        cos_lim = np.ascontiguousarray(np.cos(max_ang_rad), dtype=np.float64)
        sin_lim = np.ascontiguousarray(np.sin(max_ang_rad), dtype=np.float64)
        self._curves_cache = {
            "stiff": stiff,
            "angle_stiff": angle_stiff,
            "damp": damp,
            "grav": grav,
            "radii": radii,
            "cos_lim": cos_lim,
            "sin_lim": sin_lim,
        }
        self._curves_key = key
        return self._curves_cache


def _bone_depth_in_set(bone, member_set: set) -> int:
    d = 0
    p = bone.parent
    while p is not None and p.name in member_set:
        d += 1
        p = p.parent
    return d


def _subtree_max_depth(bone, member_set: set, cache: Dict[str, int]) -> int:
    if bone.name in cache:
        return cache[bone.name]
    best = 0
    for ch in bone.children:
        if ch.name in member_set:
            best = max(best, 1 + _subtree_max_depth(ch, member_set, cache))
    cache[bone.name] = best
    return best


def pack_chain_topology(rig, group: Dict[str, Any]) -> PackedChainTopology:
    """Compile a group's bone list into depth-ordered NumPy arrays for vectorized solving."""
    raw_names = [b for b in group.get("bones", []) if b in rig.data.bones]
    seen = set()
    ordered_names = []
    for nm in raw_names:
        if nm not in seen:
            seen.add(nm)
            ordered_names.append(nm)

    member_set = set(ordered_names)
    bones = [rig.data.bones[nm] for nm in ordered_names]

    # Topological sort by depth within group (ties broken deterministically by original order)
    depth_map = {b.name: _bone_depth_in_set(b, member_set) for b in bones}
    bones.sort(key=lambda b: (depth_map[b.name], ordered_names.index(b.name)))
    sorted_names = [b.name for b in bones]
    idx_map = {nm: i for i, nm in enumerate(sorted_names)}
    n = len(bones)

    pinned_set = set(group.get("pinned_bones", []))
    pinned_mask = np.array([nm in pinned_set for nm in sorted_names], dtype=bool)

    parent_names: List[Optional[str]] = []
    parent_idx = np.full(n, -1, dtype=np.int32)
    ext_parents_set = set()
    rel_mats = np.zeros((n, 4, 4), dtype=np.float64)
    rest_lengths = np.zeros((n,), dtype=np.float64)

    # Compute armature-space reference center (head/centroid of roots) for Backstop outward normal
    root_heads = []
    for b in bones:
        if depth_map[b.name] == 0:
            root_heads.append(np.array(b.head_local, dtype=np.float64))
    ref_center = np.mean(root_heads, axis=0) if root_heads else np.zeros(3, dtype=np.float64)
    # Shift ref center slightly inward toward body centerline X=0
    ref_center_axis = np.array([0.0, ref_center[1], ref_center[2]], dtype=np.float64)

    outward_local = np.zeros((n, 3), dtype=np.float64)
    sub_cache: Dict[str, int] = {}
    chain_t = np.zeros((n,), dtype=np.float64)
    levels_dict: Dict[int, List[int]] = {}

    for i, b in enumerate(bones):
        d = depth_map[b.name]
        levels_dict.setdefault(d, []).append(i)
        rem = _subtree_max_depth(b, member_set, sub_cache)
        total_span = d + rem
        chain_t[i] = float(d) / float(total_span) if total_span > 0 else 1.0

        b_mat = np.array(b.matrix_local, dtype=np.float64)
        rest_lengths[i] = max(float(b.length), 1e-5)
        if b.parent is not None:
            parent_names.append(b.parent.name)
            p_mat = np.array(b.parent.matrix_local, dtype=np.float64)
            try:
                rel_mats[i] = np.linalg.inv(p_mat) @ b_mat
            except np.linalg.LinAlgError:
                rel_mats[i] = np.eye(4, dtype=np.float64)
            if b.parent.name in idx_map:
                parent_idx[i] = idx_map[b.parent.name]
            else:
                ext_parents_set.add(b.parent.name)
        else:
            parent_names.append(None)
            rel_mats[i] = b_mat

        # Compute outward vector perpendicular to bone +Y axis in armature space, then transform to bone local
        tail_arm = np.array(b.tail_local, dtype=np.float64)
        head_arm = np.array(b.head_local, dtype=np.float64)
        mid_arm = 0.5 * (head_arm + tail_arm)
        out_arm = mid_arm - np.array([ref_center_axis[0], ref_center_axis[1], mid_arm[2]], dtype=np.float64)
        b_rot = b_mat[:3, :3]
        y_arm = b_rot[:, 1]
        y_arm = y_arm / max(float(np.linalg.norm(y_arm)), 1e-8)
        out_arm = out_arm - float(np.dot(out_arm, y_arm)) * y_arm
        ol = float(np.linalg.norm(out_arm))
        if ol < 1e-5:
            out_arm = b_rot[:, 2]  # fallback to bone +Z
            ol = max(float(np.linalg.norm(out_arm)), 1e-8)
        out_arm /= ol
        try:
            out_loc = np.linalg.inv(b_rot) @ out_arm
        except np.linalg.LinAlgError:
            out_loc = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        ol2 = float(np.linalg.norm(out_loc))
        outward_local[i] = out_loc / ol2 if ol2 > 1e-8 else np.array([0.0, 0.0, 1.0])

    level_indices = [np.array(levels_dict[k], dtype=np.int32) for k in sorted(levels_dict)]
    level_parents = [parent_idx[arr] for arr in level_indices]

    # Lateral links
    li, lj, lr = [], [], []
    for item in group.get("lateral_links", []):
        if len(item) >= 3 and item[0] in idx_map and item[1] in idx_map:
            ia, ib = idx_map[item[0]], idx_map[item[1]]
            if ia != ib and not (pinned_mask[ia] and pinned_mask[ib]):
                li.append(ia)
                lj.append(ib)
                lr.append(float(item[2]))

    # Precompute non-adjacent self-collision pairs (exclude same chain ancestor/descendant within 2 hops)
    chain_root = np.zeros(n, dtype=np.int32)
    for lvl_arr in level_indices:
        for i in lvl_arr:
            pi = int(parent_idx[i])
            chain_root[i] = i if pi < 0 else chain_root[pi]

    spi, spj = [], []
    if group.get("params", {}).get("self_collision_enabled", False) and n > 1:
        for i in range(n):
            if pinned_mask[i]:
                continue
            for j in range(i + 1, n):
                if pinned_mask[j]:
                    continue
                if parent_idx[i] == j or parent_idx[j] == i:
                    continue
                # Skip direct siblings on same chain within 1 step
                if chain_root[i] == chain_root[j] and abs(depth_map[sorted_names[i]] - depth_map[sorted_names[j]]) <= 2:
                    continue
                spi.append(i)
                spj.append(j)

    ext_parents_sorted = sorted(ext_parents_set)
    ext_idx_map = {nm: idx for idx, nm in enumerate(ext_parents_sorted)}
    rig_slot = len(ext_parents_sorted)

    ext_parent_idx = np.full(n, rig_slot, dtype=np.int32)
    root_anchor_idx = np.full(n, rig_slot, dtype=np.int32)
    for lvl_arr, p_arr in zip(level_indices, level_parents):
        for bi_v, pi_v in zip(lvl_arr, p_arr):
            bi = int(bi_v)
            pi = int(pi_v)
            if pi >= 0:
                root_anchor_idx[bi] = root_anchor_idx[pi]
            else:
                pn = parent_names[bi]
                slot = ext_idx_map.get(pn, rig_slot) if pn else rig_slot
                ext_parent_idx[bi] = slot
                root_anchor_idx[bi] = slot

    anchor_groups_dict: Dict[int, List[int]] = {}
    for i in range(n):
        anchor_groups_dict.setdefault(int(root_anchor_idx[i]), []).append(i)
    anchor_bone_groups = [
        (akey, np.ascontiguousarray(idxs, dtype=np.int32))
        for akey, idxs in sorted(anchor_groups_dict.items())
    ]

    level_specs = []
    for lvl_arr, p_arr in zip(level_indices, level_parents):
        in_p = p_arr >= 0
        all_in = bool(np.all(in_p))
        any_in = bool(np.any(in_p))
        pin_l = pinned_mask[lvl_arr]
        has_pin = bool(np.any(pin_l))
        level_specs.append((lvl_arr, p_arr, in_p, all_in, any_in, pin_l, has_pin))

    link_i_arr = np.ascontiguousarray(li, dtype=np.int32)
    link_j_arr = np.ascontiguousarray(lj, dtype=np.int32)
    link_rest_arr = np.ascontiguousarray(lr, dtype=np.float64)
    if len(link_i_arr) > 0:
        wi = np.where(pinned_mask[link_i_arr], 0.0, 1.0)
        wj = np.where(pinned_mask[link_j_arr], 0.0, 1.0)
        wsum = wi + wj
        link_valid = wsum > 1e-6
        li_v = np.ascontiguousarray(link_i_arr[link_valid], dtype=np.int32)
        lj_v = np.ascontiguousarray(link_j_arr[link_valid], dtype=np.int32)
        wi_v = np.ascontiguousarray((wi[link_valid] / wsum[link_valid])[:, None], dtype=np.float64)
        wj_v = np.ascontiguousarray((wj[link_valid] / wsum[link_valid])[:, None], dtype=np.float64)
    else:
        link_valid = np.zeros((0,), dtype=bool)
        li_v = np.zeros((0,), dtype=np.int32)
        lj_v = np.zeros((0,), dtype=np.int32)
        wi_v = np.zeros((0, 1), dtype=np.float64)
        wj_v = np.zeros((0, 1), dtype=np.float64)

    return PackedChainTopology(
        group_name=group["name"],
        bone_names=sorted_names,
        pinned_mask=np.ascontiguousarray(pinned_mask, dtype=bool),
        pinned_u8=np.ascontiguousarray(pinned_mask.astype(np.uint8)),
        parent_names=parent_names,
        parent_idx=np.ascontiguousarray(parent_idx, dtype=np.int32),
        external_parents=ext_parents_sorted,
        ext_parent_idx=np.ascontiguousarray(ext_parent_idx, dtype=np.int32),
        root_anchor_idx=np.ascontiguousarray(root_anchor_idx, dtype=np.int32),
        anchor_bone_groups=anchor_bone_groups,
        level_indices=level_indices,
        level_parents=level_parents,
        level_specs=level_specs,
        rel_mats=np.ascontiguousarray(rel_mats, dtype=np.float64),
        rest_lengths=np.ascontiguousarray(rest_lengths, dtype=np.float64),
        chain_t=np.ascontiguousarray(chain_t, dtype=np.float64),
        outward_local=np.ascontiguousarray(outward_local, dtype=np.float64),
        link_i=link_i_arr,
        link_j=link_j_arr,
        link_rest=link_rest_arr,
        link_valid=link_valid,
        li_v=li_v,
        lj_v=lj_v,
        wi_v=wi_v,
        wj_v=wj_v,
        self_pair_i=np.ascontiguousarray(spi, dtype=np.int32),
        self_pair_j=np.ascontiguousarray(spj, dtype=np.int32),
    )


def generate_lateral_links(
    rig,
    bone_names: Sequence[str],
    pinned_bones: Sequence[str] = (),
    max_distance: float = 0.085,
    max_neighbors_per_bone: int = 2,
    closed_ring: bool = False,
) -> List[List[Any]]:
    """Auto-generate horizontal XPBD BoneConstraint links between adjacent sibling strands at matching depths."""
    member_set = {b for b in bone_names if b in rig.data.bones}
    pinned_set = set(pinned_bones)
    if len(member_set) < 2:
        return []

    depth_buckets: Dict[int, List[Tuple[str, np.ndarray, str]]] = {}
    root_cache: Dict[str, str] = {}

    def _root_of(bn: str) -> str:
        if bn in root_cache:
            return root_cache[bn]
        b = rig.data.bones[bn]
        cur = b
        while cur.parent and cur.parent.name in member_set:
            cur = cur.parent
        root_cache[bn] = cur.name
        return cur.name

    for bn in sorted(member_set):
        if bn in pinned_set:
            continue
        b = rig.data.bones[bn]
        d = _bone_depth_in_set(b, member_set)
        # World-scale tail coordinate in armature space (scale applied via rig.matrix_world)
        mw = np.array(rig.matrix_world, dtype=np.float64)
        tail_w = mw[:3, :3] @ np.array(b.tail_local, dtype=np.float64) + mw[:3, 3]
        depth_buckets.setdefault(d, []).append((bn, tail_w, _root_of(bn)))

    links_map: Dict[Tuple[str, str], float] = {}
    for d, items in sorted(depth_buckets.items()):
        if len(items) < 2:
            continue
        for idx_a, (na, pa, ra) in enumerate(items):
            candidates = []
            for idx_b, (nb, pb, rb) in enumerate(items):
                if idx_a == idx_b or ra == rb:
                    continue
                dist = float(np.linalg.norm(pb - pa))
                if 1e-4 < dist <= max_distance:
                    candidates.append((dist, nb))
            candidates.sort(key=lambda x: x[0])
            for dist, nb in candidates[:max_neighbors_per_bone]:
                key = (na, nb) if na < nb else (nb, na)
                if key not in links_map:
                    links_map[key] = round(dist, 6)

    # For skirts/capes forming a closed ring, ensure first & last connect if within 1.5x threshold
    if closed_ring:
        for d, items in sorted(depth_buckets.items()):
            if len(items) >= 3:
                pts = np.array([it[1] for it in items])
                center = np.mean(pts, axis=0)
                angles = [math.atan2(it[1][1] - center[1], it[1][0] - center[0]) for it in items]
                order = np.argsort(angles)
                for k in range(len(order)):
                    ia = int(order[k])
                    ib = int(order[(k + 1) % len(order)])
                    na, pa, ra = items[ia]
                    nb, pb, rb = items[ib]
                    if ra == rb:
                        continue
                    dist = float(np.linalg.norm(pb - pa))
                    if 1e-4 < dist <= max_distance * 1.6:
                        key = (na, nb) if na < nb else (nb, na)
                        links_map[key] = round(dist, 6)

    return [[k[0], k[1], v] for k, v in sorted(links_map.items())]


def expand_bone_chains(rig, seed_bones: Sequence[str], include_descendants: bool = True) -> List[str]:
    """Collect seed bones and optionally all their descendants in topological order."""
    out = []
    seen = set()

    def _visit(bone):
        if bone.name in seen:
            return
        seen.add(bone.name)
        out.append(bone.name)
        if include_descendants:
            for ch in bone.children:
                _visit(ch)

    for nm in seed_bones:
        b = rig.data.bones.get(nm)
        if b is not None:
            _visit(b)
    return out


def find_mirror_bone_name(name: str) -> Optional[str]:
    """Return left/right mirror bone name if standard .L/.R/_L/_R/左/右 convention matches."""
    swaps = [
        (r"\.L$", ".R"),
        (r"\.R$", ".L"),
        (r"_L$", "_R"),
        (r"_R$", "_L"),
        (r"\.l$", ".r"),
        (r"\.r$", ".l"),
        (r"^左", "右"),
        (r"^右", "左"),
        (r"-左", "-右"),
        (r"-右", "-左"),
    ]
    for pat, repl in swaps:
        if re.search(pat, name):
            return re.sub(pat, repl, name, count=1)
    return None


def detect_hair_groups(rig) -> List[Dict[str, Any]]:
    """Auto-detect hair bone groups on both internal and unmarked external rigs (including Anon)."""
    # 1. Check dedicated `物理-*` hair chains (like Chihaya Anon / C94 style)
    phys_bones = [b for b in rig.data.bones if b.name.startswith("物理-")]
    if phys_bones:
        # Check which `物理-*` bones are actually referenced by downstream control COPY_ROTATION constraints
        referenced = set()
        for pb in rig.pose.bones:
            if pb.name.startswith("物理-"):
                continue
            for c in pb.constraints:
                if c.type in ("COPY_ROTATION", "COPY_TRANSFORMS", "DAMPED_TRACK") and getattr(c, "target", None) == rig:
                    st = getattr(c, "subtarget", "")
                    if st.startswith("物理-"):
                        referenced.add(st)

        front_bones = []
        rear_bones = []
        for b in phys_bones:
            # Skip pure carrier anchor bones with no physics constraints and multiple unconnected children
            if b.name in ("物理-侧发", "物理-前发"):
                continue
            nm = b.name
            pb = rig.pose.bones.get(nm)
            # Prefer exact target mesh hint if legacy Cloth constraints exist
            cloth_target = ""
            if pb is not None:
                for c in pb.constraints:
                    tgt = getattr(c, "target", None)
                    if tgt is not None and tgt.type == "MESH" and ("前发" in tgt.name or "后发" in tgt.name):
                        cloth_target = tgt.name
                        break
            if "前发" in cloth_target:
                is_rear = False
            elif "后发" in cloth_target:
                is_rear = True
            else:
                is_rear = (("后发" in nm) and ("侧后发" not in nm)) or ("左侧发" in nm) or ("右侧发" in nm)
            if is_rear:
                rear_bones.append(nm)
            else:
                front_bones.append(nm)

        def _detect_pinned_roots(bnames: List[str]) -> List[str]:
            """Only auto-pin root/upper-trunk bones not copied by downstream controls; never pin leaf tips."""
            if not referenced:
                return []
            bset = set(bnames)
            pinned_out: List[str] = []
            # Walk in topological depth order so we only pin roots or children of already-pinned roots
            depth_ord = sorted(bnames, key=lambda n: _bone_depth_in_set(rig.data.bones[n], bset))
            pinned_set = set()
            for n in depth_ord:
                bone = rig.data.bones[n]
                has_in_children = any(ch.name in bset for ch in bone.children)
                if not has_in_children:
                    continue  # Never auto-pin leaf tip bones
                parent_in = bone.parent.name if (bone.parent and bone.parent.name in bset) else None
                if (parent_in is None or parent_in in pinned_set) and (n not in referenced):
                    pinned_out.append(n)
                    pinned_set.add(n)
            return pinned_out

        front_pinned = _detect_pinned_roots(front_bones)
        rear_pinned = _detect_pinned_roots(rear_bones)

        groups = []
        if front_bones:
            groups.append({
                "name": "前发物理",
                "preset_id": "hair_bangs",
                "bones": front_bones,
                "pinned_bones": front_pinned,
                "bridge": {"settings_bone": "骨架设置", "enable_prop": "前发物理", "mix_prop": ""},
            })
        if rear_bones:
            groups.append({
                "name": "后发物理",
                "preset_id": "hair_long",
                "bones": rear_bones,
                "pinned_bones": rear_pinned,
                "bridge": {"settings_bone": "骨架设置", "enable_prop": "后发物理", "mix_prop": ""},
            })
        if groups:
            return groups

    # 2. Generic fallback: search for hair-named bone chains (deform or control chains under head)
    hair_keywords = ("hair", "bang", "ponytail", "twin", "发", "刘海", "马尾", "鬓")
    candidates = [
        b.name for b in rig.data.bones
        if any(k in b.name.lower() for k in hair_keywords)
        and not b.name.startswith(("形变-", "DEF-", "MCH-", "机制-"))
    ]
    if not candidates:
        candidates = [
            b.name for b in rig.data.bones
            if any(k in b.name.lower() for k in hair_keywords) and b.use_deform
        ]
    if not candidates:
        return []
    return [{
        "name": "头发物理",
        "preset_id": "hair_long",
        "bones": candidates,
        "pinned_bones": [],
        "bridge": {"settings_bone": "", "enable_prop": "", "mix_prop": ""},
    }]


def detect_soft_tissue_groups(rig) -> List[Dict[str, Any]]:
    """Auto-detect breast and glute deform bones across C94, Modular, Rigify and external rigs."""
    groups = []
    breast_deforms = []
    glute_deforms = []
    exclude_tokens = ("控制器", "ctrl", "control", "target", "ik", "mch", "机制", "矫正", "弹性输出", "bp软组织", "stretch", "拉伸")
    for b in rig.data.bones:
        if not b.use_deform:
            continue
        low = b.name.lower()
        if any(tok in low for tok in exclude_tokens):
            continue
        if any(k in low for k in ("胸部", "breast", "boob", "bust", "oppai", "chest_soft")):
            breast_deforms.append(b.name)
        elif any(k in low for k in ("臀部", "glute", "butt", "hip_soft", "尻")):
            glute_deforms.append(b.name)

    settings_bone = "骨架设置" if "骨架设置" in rig.pose.bones else ("root" if "root" in rig.pose.bones else "")
    if breast_deforms:
        groups.append({
            "name": "胸部软组织",
            "preset_id": "soft_breast",
            "deforms": sorted(breast_deforms),
            "bridge": {
                "settings_bone": settings_bone,
                "enable_prop": "胸部弹性启用",
                "mix_prop": "胸部弹性混合",
            },
        })
    if glute_deforms:
        groups.append({
            "name": "臀部软组织",
            "preset_id": "soft_glute",
            "deforms": sorted(glute_deforms),
            "bridge": {
                "settings_bone": settings_bone,
                "enable_prop": "臀部弹性启用",
                "mix_prop": "臀部弹性混合",
            },
        })
    return groups


def _fit_primitive_to_mesh_in_bone_space(mesh_obj, bone_world_mat: np.ndarray, cid: str, cname: str, bone_name: str) -> Dict[str, Any]:
    """Fit a tight analytic Sphere or Capsule to an existing collision shell mesh in parent-bone local space."""
    mw = np.array(mesh_obj.matrix_world, dtype=np.float64)
    verts_w = np.array([mw[:3, :3] @ np.array(v.co, dtype=np.float64) + mw[:3, 3] for v in mesh_obj.data.vertices], dtype=np.float64)
    inv_b = np.linalg.inv(bone_world_mat)
    verts_l = (verts_w @ inv_b[:3, :3].T) + inv_b[:3, 3][None, :]

    center = np.mean(verts_l, axis=0)
    centered = verts_l - center[None, :]
    # PCA principal axes
    cov = (centered.T @ centered) / max(len(centered), 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = np.argsort(eigvals)[::-1]
    eigvals = eigvals[order]
    eigvecs = eigvecs[:, order]
    major_axis = eigvecs[:, 0]

    proj = centered @ major_axis
    p_min, p_max = float(np.min(proj)), float(np.max(proj))
    half_len = 0.5 * (p_max - p_min)
    # Perpendicular radial distances from principal axis (use 72nd percentile * 0.90 to avoid bloating flat shells)
    perp = centered - proj[:, None] * major_axis[None, :]
    rad_perp = np.linalg.norm(perp, axis=1)
    radius = float(np.percentile(rad_perp, 72)) * 0.90 if len(rad_perp) > 4 else float(np.max(rad_perp)) * 0.85
    radius = max(radius, 0.012)

    # If nearly spherical (aspect ratio < 1.32), fit SPHERE; else CAPSULE
    if half_len <= radius * 1.32:
        rad_sph = float(np.percentile(np.linalg.norm(centered, axis=1), 75)) * 0.92
        col = schema.default_collider(cid, cname, shape="SPHERE", bone=bone_name)
        col["head_offset"] = [round(float(x), 5) for x in center]
        col["radius"] = round(max(rad_sph, 0.012), 5)
        return col

    seg_half = max(half_len - radius * 0.85, 0.005)
    mid_shift = 0.5 * (p_min + p_max)
    c_mid = center + major_axis * mid_shift
    head_l = c_mid - major_axis * seg_half
    tail_l = c_mid + major_axis * seg_half
    col = schema.default_collider(cid, cname, shape="CAPSULE", bone=bone_name)
    col["head_offset"] = [round(float(x), 5) for x in head_l]
    col["tail_offset"] = [round(float(x), 5) for x in tail_l]
    col["radius"] = round(radius, 5)
    return col


def auto_fit_colliders(rig, scene=None, prefer_existing_shells: bool = True) -> List[Dict[str, Any]]:
    """Auto-fit anatomical analytic colliders from existing collision shells OR directly from the armature."""
    import bpy

    if scene is None:
        scene = bpy.context.scene

    rig_mw = np.array(rig.matrix_world, dtype=np.float64)

    def _rest_bone_world(bname: str) -> np.ndarray:
        b = rig.data.bones.get(bname)
        if b is None:
            return rig_mw
        return rig_mw @ np.array(b.matrix_local, dtype=np.float64)

    # Strategy 1: Fit tight analytic primitives from existing `碰撞-*` mesh shells targeting this rig
    if prefer_existing_shells:
        shells = []
        for obj in scene.objects:
            if obj.type != "MESH" or not obj.data or len(obj.data.vertices) < 6:
                continue
            is_shell = obj.name.startswith(("碰撞-", "COL_", "Collider_")) or any(
                m.type == "COLLISION" for m in obj.modifiers
            )
            if not is_shell:
                continue
            parent_bone = ""
            if obj.parent == rig and obj.parent_bone:
                parent_bone = obj.parent_bone
            else:
                for c in obj.constraints:
                    if c.type == "CHILD_OF" and c.target == rig and c.subtarget:
                        parent_bone = c.subtarget
                        break
            if parent_bone and parent_bone in rig.data.bones:
                shells.append((obj, parent_bone))

        if shells:
            colliders = []
            for idx, (obj, pb_name) in enumerate(sorted(shells, key=lambda x: x[0].name)):
                cid = f"auto_{idx:02d}"
                col = _fit_primitive_to_mesh_in_bone_space(obj, _rest_bone_world(pb_name), cid, obj.name, pb_name)
                # Host torso / breast shells are for hair & garment chains, NOT pushing soft tissue off the ribcage at rest!
                low_name = obj.name.lower()
                if any(k in low_name for k in ("胸部", "胸腔", "腹部", "肩膀", "骨盆", "chest", "breast", "abdomen", "pelvis", "torso")):
                    col["groups"] = ["前发物理", "后发物理", "头发物理", "裙摆物理", "披风物理"]
                colliders.append(col)
            return calibrate_colliders_rest_clearance(rig, colliders)

    # Strategy 2: Pure skeleton-based anatomical auto-fitting (works on ANY humanoid / modular / Rigify rig)
    anatomical_specs = [
        # (id, label, candidate bone patterns, shape, head_ratio, tail_ratio, radius_ratio_of_len, min_r, max_r)
        ("head", "头部碰撞球", ("头颅", "DEF-spine.006", "head", "Head", "头"), "SPHERE", 0.55, 0.55, 0.68, 0.085, 0.13),
        ("neck", "颈部碰撞胶囊", ("颈椎", "DEF-spine.004", "neck", "Neck"), "CAPSULE", 0.05, 0.95, 0.45, 0.042, 0.068),
        ("chest", "胸腔碰撞胶囊", ("胸腔2", "胸腔1", "DEF-spine.003", "chest", "spine.003", "UpperChest"), "CAPSULE", 0.10, 0.90, 0.72, 0.095, 0.155),
        ("abdomen", "腹部碰撞胶囊", ("脊柱2", "DEF-spine.001", "spine.001", "Spine"), "CAPSULE", 0.10, 0.90, 0.65, 0.085, 0.14),
        ("shoulder_l", "左肩臂碰撞胶囊", ("机制-大臂.L", "DEF-upper_arm.L", "upper_arm.L", "LeftArm", "大臂.L"), "CAPSULE", 0.0, 0.85, 0.24, 0.042, 0.075),
        ("shoulder_r", "右肩臂碰撞胶囊", ("机制-大臂.R", "DEF-upper_arm.R", "upper_arm.R", "RightArm", "大臂.R"), "CAPSULE", 0.0, 0.85, 0.24, 0.042, 0.075),
        ("pelvis", "骨盆碰撞球", ("臀部", "DEF-spine", "hips", "Hips", "pelvis"), "SPHERE", 0.45, 0.45, 0.78, 0.095, 0.16),
        ("thigh_l", "左大腿碰撞胶囊", ("形变-大腿.L", "DEF-thigh.L", "thigh.L", "LeftUpLeg", "大腿.L"), "CAPSULE", 0.08, 0.90, 0.22, 0.058, 0.10),
        ("thigh_r", "右大腿碰撞胶囊", ("形变-大腿.R", "DEF-thigh.R", "thigh.R", "RightUpLeg", "大腿.R"), "CAPSULE", 0.08, 0.90, 0.22, 0.058, 0.10),
    ]

    colliders = []
    for cid, label, patterns, shape, h_fac, t_fac, r_fac, r_min, r_max in anatomical_specs:
        found = None
        for pat in patterns:
            if pat in rig.data.bones:
                found = rig.data.bones[pat]
                break
        if found is None:
            for pat in patterns:
                pl = pat.lower()
                for b in rig.data.bones:
                    if b.name.lower() == pl:
                        found = b
                        break
                if found is not None:
                    break
        if found is None:
            continue
        blen = max(float(found.length), 0.05)
        rad = max(r_min, min(r_max, blen * r_fac))
        col = schema.default_collider(cid, label, shape=shape, bone=found.name)
        col["head_offset"] = [0.0, round(blen * h_fac, 5), 0.0]
        col["tail_offset"] = [0.0, round(blen * t_fac, 5), 0.0]
        col["radius"] = round(rad, 5)
        if cid in ("chest", "abdomen", "pelvis"):
            col["groups"] = ["前发物理", "后发物理", "头发物理", "裙摆物理", "披风物理"]
        colliders.append(col)
    return calibrate_colliders_rest_clearance(rig, colliders)


def calibrate_colliders_rest_clearance(
    rig,
    colliders: List[Dict[str, Any]],
    min_scale: float = 0.62,
    pad: float = 0.008,
) -> List[Dict[str, Any]]:
    """Shrink any auto-fitted collider radius that overlaps rest-pose hair/skirt bones (prevents Frame-1 puffing)."""
    if not colliders:
        return colliders
    rig_mw = np.array(rig.matrix_world, dtype=np.float64)
    # Collect rest midpoints & tails of candidate dynamic chain bones (exclude pinned anchors & deform body bones)
    sample_pts = []
    for b in rig.data.bones:
        nm = b.name
        if nm in ("物理-侧发", "物理-前发"):
            continue
        if nm.startswith("物理-") or any(k in nm.lower() for k in ("skirt", "cape", "裙", "披风")):
            h_w = rig_mw[:3, :3] @ np.array(b.head_local, dtype=np.float64) + rig_mw[:3, 3]
            t_w = rig_mw[:3, :3] @ np.array(b.tail_local, dtype=np.float64) + rig_mw[:3, 3]
            sample_pts.append(0.5 * (h_w + t_w))
            sample_pts.append(t_w)
    if not sample_pts:
        return colliders
    pts = np.asarray(sample_pts, dtype=np.float64)

    for col in colliders:
        shape = col.get("shape")
        if shape not in ("SPHERE", "CAPSULE"):
            continue
        b = rig.data.bones.get(col.get("bone", ""))
        bmat = (rig_mw @ np.array(b.matrix_local, dtype=np.float64)) if b is not None else rig_mw
        rot = bmat[:3, :3]
        pos = bmat[:3, 3]
        h_w = rot @ np.asarray(col["head_offset"], dtype=np.float64) + pos
        orig_r = float(col["radius"])
        if shape == "SPHERE":
            dists = np.linalg.norm(pts - h_w[None, :], axis=1)
        else:
            t_w = rot @ np.asarray(col["tail_offset"], dtype=np.float64) + pos
            ab = t_w - h_w
            ab2 = float(np.dot(ab, ab)) + 1e-12
            tc = np.clip(np.sum((pts - h_w[None, :]) * ab[None, :], axis=1) / ab2, 0.0, 1.0)
            closest = h_w[None, :] + tc[:, None] * ab[None, :]
            dists = np.linalg.norm(pts - closest, axis=1)
        # Find points currently inside the collider radius + hair pad
        inside = dists < (orig_r + pad)
        if np.any(inside):
            # Target clearance at 10th percentile of penetrating points (avoids 1 stray bone collapsing whole head)
            target_r = float(np.percentile(dists[inside], 15)) - pad
            safe_r = max(orig_r * min_scale, min(orig_r, target_r))
            col["radius"] = round(max(safe_r, 0.010), 5)
    return colliders
