# SPDX-License-Identifier: GPL-3.0-or-later
"""Declarative RigUI schema, 4-tier auto-discovery (Stored / Bone Manager / Rigify / Generic) & migration."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import uuid
from typing import Any, Dict, List, Optional, Tuple

import bpy

STATE_KEY = "rigging_rigui_v1"
SCHEMA = "rigging.rigui.v1"
SCHEMA_VERSION = 1

_SKIP_PROP_PREFIXES = ("_", "wiggle_", "constraint_", "rigify_", "HRIG", "c94_", "rigging_")
_TECH_WORDS = ("形变", "机制", "物理", "接续", "弹性", "DEF", "MCH", "ORG", "BP软组织")


def _new_id(prefix: str = "r") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _to_py(val: Any) -> Any:
    if hasattr(val, "to_dict"):
        return {k: _to_py(v) for k, v in val.to_dict().items()}
    if hasattr(val, "to_list"):
        return [_to_py(v) for v in val.to_list()]
    if isinstance(val, list):
        return [_to_py(v) for v in val]
    if isinstance(val, dict):
        return {k: _to_py(v) for k, v in val.items()}
    return val


def default_state(label: str = "角色骨架界面") -> Dict[str, Any]:
    return {
        "schema": SCHEMA,
        "version": SCHEMA_VERSION,
        "label": str(label),
        "template_id": "",
        "editing": False,
        "show_selected_bone_props": True,
        "show_quick_pose_actions": True,
        "collections_grid": [],
        "property_groups": [],
    }


def sanitize_state(raw: Any, fallback_label: str = "角色骨架界面") -> Dict[str, Any]:
    st = default_state(fallback_label)
    if not isinstance(raw, dict):
        return st
    st["label"] = str(raw.get("label") or fallback_label)
    st["template_id"] = str(raw.get("template_id") or "")
    st["editing"] = bool(raw.get("editing", False))
    st["show_selected_bone_props"] = bool(raw.get("show_selected_bone_props", True))
    st["show_quick_pose_actions"] = bool(raw.get("show_quick_pose_actions", True))

    seen_ids = set()

    def _uniq(raw_id: Any, prefix: str) -> str:
        cid = str(raw_id or "").strip()
        if not cid or cid in seen_ids:
            cid = _new_id(prefix)
            while cid in seen_ids:
                cid = _new_id(prefix)
        seen_ids.add(cid)
        return cid

    raw_rows = raw.get("collections_grid", [])
    if isinstance(raw_rows, list):
        for r_idx, row in enumerate(raw_rows):
            if not isinstance(row, dict):
                continue
            items_clean = []
            for item in row.get("items", []) if isinstance(row.get("items"), list) else []:
                if not isinstance(item, dict):
                    continue
                cname = str(item.get("collection") or "").strip()
                if not cname:
                    continue
                try:
                    sx = float(item.get("scale_x", 1.0))
                except (TypeError, ValueError):
                    sx = 1.0
                if not math.isfinite(sx):
                    sx = 1.0
                items_clean.append({
                    "id": _uniq(item.get("id"), "ci"),
                    "collection": cname,
                    "label": str(item.get("label") or cname),
                    "scale_x": max(0.3, min(3.0, round(sx, 4))),
                    "picker": bool(item.get("picker", True)),
                    "separator_after": bool(item.get("separator_after", False)),
                    "visible": bool(item.get("visible", True)),
                })
            if items_clean:
                st["collections_grid"].append({
                    "id": _uniq(row.get("id"), "cr"),
                    "row": int(row.get("row", r_idx)),
                    "separator_after": bool(row.get("separator_after", False)),
                    "visible": bool(row.get("visible", True)),
                    "items": items_clean,
                })

    raw_pgs = raw.get("property_groups", [])
    if isinstance(raw_pgs, list):
        for pg in raw_pgs:
            if not isinstance(pg, dict):
                continue
            gname = str(pg.get("name") or "").strip()
            if not gname:
                continue
            entries_clean = []
            for ent in pg.get("entries", []) if isinstance(pg.get("entries"), list) else []:
                if not isinstance(ent, dict):
                    continue
                bname = str(ent.get("bone") or "").strip()
                pname = str(ent.get("property") or "").strip()
                if not bname or not pname:
                    continue
                entries_clean.append({
                    "id": _uniq(ent.get("id"), "pe"),
                    "label": str(ent.get("label") or pname),
                    "bone": bname,
                    "property": pname,
                    "slider": bool(ent.get("slider", True)),
                    "toggle": bool(ent.get("toggle", False)),
                    "visible": bool(ent.get("visible", True)),
                })
            if entries_clean:
                st["property_groups"].append({
                    "id": _uniq(pg.get("id"), "pg"),
                    "name": gname,
                    "default_closed": bool(pg.get("default_closed", False)),
                    "visible": bool(pg.get("visible", True)),
                    "entries": entries_clean,
                })

    return st


def has_state(rig) -> bool:
    return rig is not None and isinstance(rig.get(STATE_KEY), str) and bool(rig.get(STATE_KEY).strip())


def read_state(rig) -> Dict[str, Any]:
    if rig is None:
        return default_state()
    raw = rig.get(STATE_KEY)
    if not isinstance(raw, str) or not raw.strip():
        return default_state(f"{rig.name}-骨架界面")
    try:
        parsed = json.loads(raw)
    except ValueError:
        return default_state(f"{rig.name}-骨架界面")
    return sanitize_state(parsed, fallback_label=f"{rig.name}-骨架界面")


def write_state(rig, state: Dict[str, Any]) -> Dict[str, Any]:
    clean = sanitize_state(state, fallback_label=f"{rig.name}-骨架界面")
    rig[STATE_KEY] = json.dumps(clean, ensure_ascii=False, allow_nan=False)
    return clean


def state_digest(state: Dict[str, Any]) -> str:
    payload = copy.deepcopy(state)
    payload.pop("editing", None)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _is_scalar_prop(val: Any) -> bool:
    return isinstance(val, (bool, int, float)) and math.isfinite(float(val))


def _ensure_physics_props_in_groups(rig, prop_groups: List[Dict[str, Any]]) -> None:
    """Append bridged chest/glute/hair bone_physics properties if present on settings bone and not yet listed."""
    existing = {
        (e["bone"], e["property"])
        for g in prop_groups
        for e in g.get("entries", [])
    }

    def _find_or_create_group(gname: str) -> Dict[str, Any]:
        for g in prop_groups:
            if g["name"] == gname:
                return g
        g = {"id": _new_id("pg"), "name": gname, "default_closed": False, "visible": True, "entries": []}
        prop_groups.append(g)
        return g

    sb = rig.pose.bones.get("骨架设置")
    if sb is None:
        return

    extra_specs = [
        ("躯干", "骨架设置", "胸部弹性启用", "胸部弹性启用", False, True),
        ("躯干", "骨架设置", "胸部弹性混合", "胸部弹性混合", True, False),
        ("躯干", "骨架设置", "臀部弹性启用", "臀部弹性启用", False, True),
        ("躯干", "骨架设置", "臀部弹性混合", "臀部弹性混合", True, False),
        ("头部", "骨架设置", "前发物理", "前发物理", True, True),
        ("头部", "骨架设置", "后发物理", "后发物理", True, True),
    ]
    for gname, bname, pname, label, slider, toggle in extra_specs:
        if pname in sb and _is_scalar_prop(sb[pname]) and (bname, pname) not in existing:
            grp = _find_or_create_group(gname)
            grp["entries"].append({
                "id": _new_id("pe"),
                "label": label,
                "bone": bname,
                "property": pname,
                "slider": slider,
                "toggle": toggle,
                "visible": True,
            })
            existing.add((bname, pname))


def _label_for_bm_collection(coll) -> str:
    bm = coll.get("bm_data")
    if bm and hasattr(bm, "get") and bm.get("pretty_name"):
        return str(bm.get("pretty_name"))
    if coll.name == "FK控制":
        return "FK"
    if coll.name == "IK控制":
        return "IK"
    title = coll.get("rigify_ui_title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    return coll.name


def _derive_from_bone_manager(rig) -> Optional[Dict[str, Any]]:
    """Zero-script reader for Bone Manager metadata stored directly on `rig.data`."""
    arm = rig.data
    has_bm = bool(arm.get("BM_rig_id")) or bool(arm.get("prop_collection")) or any(
        c.get("bm_data") is not None for c in arm.collections_all
    )
    if not has_bm:
        return None

    # 1. Collections grid from bm_data
    by_row: Dict[int, List[Tuple[int, Dict[str, Any]]]] = {}
    for coll in arm.collections_all:
        bm = coll.get("bm_data")
        if bm is None:
            continue
        bd = _to_py(bm)
        if not isinstance(bd, dict) or not bd.get("is_ui", 0):
            continue
        r_idx = int(bd.get("row_index", 0))
        order = int(bd.get("draw_order", 0))
        scale_x = float(bd.get("ui_scale", 1.0))
        sep = bool(bd.get("ui_separator", 0))
        by_row.setdefault(r_idx, []).append((order, {
            "id": _new_id("ci"),
            "collection": coll.name,
            "label": _label_for_bm_collection(coll),
            "scale_x": scale_x,
            "picker": True,
            "separator_after": sep,
            "visible": True,
        }))

    grid: List[Dict[str, Any]] = []
    sorted_rows = sorted(by_row.keys())
    for idx_pos, r_idx in enumerate(sorted_rows):
        row_items = [item for _, item in sorted(by_row[r_idx], key=lambda x: x[0])]
        # Put a visual row divider between user control rows and technical/deform rows
        is_tech_now = all(any(w in it["collection"] for w in _TECH_WORDS) for it in row_items)
        sep_after = False
        if not is_tech_now and idx_pos + 1 < len(sorted_rows):
            next_items = [item for _, item in by_row[sorted_rows[idx_pos + 1]]]
            next_is_tech = all(any(w in it["collection"] for w in _TECH_WORDS) for it in next_items)
            if next_is_tech:
                sep_after = True
        # Clear trailing separator on last item of row
        if row_items:
            row_items[-1]["separator_after"] = False
        grid.append({
            "id": _new_id("cr"),
            "row": r_idx,
            "separator_after": sep_after,
            "visible": True,
            "items": row_items,
        })

    # 2. Property groups from rig.data['prop_collection']
    prop_groups: List[Dict[str, Any]] = []
    raw_pc = _to_py(arm.get("prop_collection"))
    if isinstance(raw_pc, list):
        for g_item in raw_pc:
            if not isinstance(g_item, dict):
                continue
            gname = str(g_item.get("name") or "").strip()
            if not gname:
                continue
            entries = []
            for ent in g_item.get("entries", []) if isinstance(g_item.get("entries"), list) else []:
                if not isinstance(ent, dict):
                    continue
                bname = str(ent.get("pose_bone") or "").strip()
                pname = str(ent.get("prop_name") or "").strip()
                if not bname or not pname:
                    continue
                pb = rig.pose.bones.get(bname)
                if pb is None or pname not in pb:
                    continue
                # Pretty finger labels like `大拇指IK.R` + `手指IK` -> `大拇指IK`
                if pname == "手指IK" and bname.endswith((".L", ".R")):
                    lbl = bname[:-2]
                else:
                    lbl = pname
                entries.append({
                    "id": _new_id("pe"),
                    "label": lbl,
                    "bone": bname,
                    "property": pname,
                    "slider": True,
                    "toggle": isinstance(pb[pname], bool),
                    "visible": True,
                })
            if entries:
                prop_groups.append({
                    "id": _new_id("pg"),
                    "name": gname,
                    "default_closed": False,
                    "visible": True,
                    "entries": entries,
                })

    _ensure_physics_props_in_groups(rig, prop_groups)

    base_name = rig.name.split("-")[0] if "-" in rig.name else rig.name
    st = default_state(f"{base_name}-骨架界面")
    st["collections_grid"] = grid
    st["property_groups"] = prop_groups
    return sanitize_state(st, fallback_label=f"{base_name}-骨架界面")


def _derive_from_rigify(rig) -> Optional[Dict[str, Any]]:
    """Zero-script reader for native Rigify `rigify_ui_row` metadata & limb IK_FK properties."""
    arm = rig.data
    has_rigify = bool(arm.get("rig_id")) or any(c.get("rigify_ui_row") is not None for c in arm.collections_all)
    if not has_rigify:
        return None

    by_row: Dict[int, List[Dict[str, Any]]] = {}
    for coll in arm.collections_all:
        r = coll.get("rigify_ui_row")
        if r is None or int(r) <= 0:
            continue
        title = str(coll.get("rigify_ui_title") or coll.name)
        by_row.setdefault(int(r), []).append({
            "id": _new_id("ci"),
            "collection": coll.name,
            "label": title,
            "scale_x": 1.0,
            "picker": True,
            "separator_after": False,
            "visible": True,
        })

    grid = [
        {"id": _new_id("cr"), "row": r_idx, "separator_after": False, "visible": True, "items": by_row[r_idx]}
        for r_idx in sorted(by_row.keys())
    ]

    prop_groups: List[Dict[str, Any]] = []
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for pb in rig.pose.bones:
        for k in sorted(pb.keys()):
            if k.startswith(_SKIP_PROP_PREFIXES) or not _is_scalar_prop(pb[k]):
                continue
            low_b = pb.name.lower()
            if "arm" in low_b or "hand" in low_b:
                gname = "左臂" if pb.name.endswith(".L") else ("右臂" if pb.name.endswith(".R") else "手臂")
            elif "thigh" in low_b or "leg" in low_b or "foot" in low_b:
                gname = "左腿" if pb.name.endswith(".L") else ("右腿" if pb.name.endswith(".R") else "腿部")
            elif "head" in low_b or "neck" in low_b or "torso" in low_b or "spine" in low_b:
                gname = "躯干与头颈"
            else:
                gname = "骨架属性"
            buckets.setdefault(gname, []).append({
                "id": _new_id("pe"),
                "label": f"{pb.name} · {k}" if len(buckets.get(gname, ())) < 20 else k,
                "bone": pb.name,
                "property": k,
                "slider": True,
                "toggle": isinstance(pb[k], bool),
                "visible": True,
            })
    for gname, entries in buckets.items():
        prop_groups.append({
            "id": _new_id("pg"),
            "name": gname,
            "default_closed": False,
            "visible": True,
            "entries": entries,
        })
    _ensure_physics_props_in_groups(rig, prop_groups)

    st = default_state(f"{rig.name}-骨架界面")
    st["collections_grid"] = grid
    st["property_groups"] = prop_groups
    return sanitize_state(st, fallback_label=f"{rig.name}-骨架界面")


def _derive_generic(rig) -> Dict[str, Any]:
    """Fallback declarative RigUI for any unmarked external armature."""
    arm = rig.data
    ctrl_cols = []
    tech_cols = []
    for coll in arm.collections_all:
        if len(coll.bones) == 0:
            continue
        if any(w in coll.name for w in _TECH_WORDS):
            tech_cols.append(coll.name)
        else:
            ctrl_cols.append(coll.name)

    grid: List[Dict[str, Any]] = []
    row_no = 0
    for i in range(0, len(ctrl_cols), 2):
        chunk = ctrl_cols[i:i + 2]
        grid.append({
            "id": _new_id("cr"),
            "row": row_no,
            "separator_after": (i + 2 >= len(ctrl_cols) and bool(tech_cols)),
            "visible": True,
            "items": [
                {"id": _new_id("ci"), "collection": cname, "label": cname, "scale_x": 1.0,
                 "picker": True, "separator_after": False, "visible": True}
                for cname in chunk
            ],
        })
        row_no += 1
    for i in range(0, len(tech_cols), 2):
        chunk = tech_cols[i:i + 2]
        grid.append({
            "id": _new_id("cr"),
            "row": row_no,
            "separator_after": False,
            "visible": True,
            "items": [
                {"id": _new_id("ci"), "collection": cname, "label": cname, "scale_x": 1.0,
                 "picker": True, "separator_after": False, "visible": True}
                for cname in chunk
            ],
        })
        row_no += 1

    prop_groups: List[Dict[str, Any]] = []
    for bname in ("骨架设置", "root", "Root", "Properties"):
        pb = rig.pose.bones.get(bname)
        if pb is None:
            continue
        entries = []
        for k in sorted(pb.keys()):
            if k.startswith(_SKIP_PROP_PREFIXES) or not _is_scalar_prop(pb[k]):
                continue
            entries.append({
                "id": _new_id("pe"),
                "label": k,
                "bone": bname,
                "property": k,
                "slider": True,
                "toggle": isinstance(pb[k], bool),
                "visible": True,
            })
        if entries:
            prop_groups.append({
                "id": _new_id("pg"),
                "name": bname,
                "default_closed": False,
                "visible": True,
                "entries": entries,
            })
    _ensure_physics_props_in_groups(rig, prop_groups)

    st = default_state(f"{rig.name}-骨架界面")
    st["collections_grid"] = grid
    st["property_groups"] = prop_groups
    return sanitize_state(st, fallback_label=f"{rig.name}-骨架界面")


def resolve_effective_state(rig) -> Tuple[str, Dict[str, Any]]:
    """Return `(source_tier, state)` without mutating `rig`.

    Tiers: `'stored'` | `'bone_manager'` | `'rigify'` | `'generic'`.
    """
    if rig is None or rig.type != "ARMATURE":
        return "none", default_state()
    if has_state(rig):
        return "stored", read_state(rig)
    bm = _derive_from_bone_manager(rig)
    if bm is not None:
        return "bone_manager", bm
    rf = _derive_from_rigify(rig)
    if rf is not None:
        return "rigify", rf
    return "generic", _derive_generic(rig)


def find_embedded_rigui_scripts() -> List[Dict[str, Any]]:
    """List embedded text blocks that trigger Blender auto-run script prompts or duplicate RigUI/atmos logic."""
    found = []
    for txt in bpy.data.texts:
        name_low = txt.name.lower()
        body = txt.as_string()
        is_rigui = (
            "rigui" in name_low
            or "rig_ui" in name_low
            or "BM_PT_rigui" in body
            or "RigUI Script generated by Bone Manager" in body
        )
        is_atmos_py = (
            txt.name.endswith(".py")
            and ("四氛围切换脚本" in txt.name or "apply_atmosphere" in body)
        )
        if txt.use_module or is_rigui or is_atmos_py:
            found.append({
                "name": txt.name,
                "use_module": bool(txt.use_module),
                "is_rigui": bool(is_rigui),
                "is_atmos_script": bool(is_atmos_py),
                "lines": len(body.splitlines()),
            })
    return found


def detach_embedded_scripts(
    rig=None,
    *,
    remove_scripts: bool = False,
    include_atmos_script: bool = True,
) -> Dict[str, Any]:
    """Disable `use_module` (or remove completely) on embedded RigUI / atmosphere Python scripts."""
    disabled: List[str] = []
    removed: List[str] = []
    for item in find_embedded_rigui_scripts():
        txt = bpy.data.texts.get(item["name"])
        if txt is None:
            continue
        is_target = item["is_rigui"] or (include_atmos_script and item["is_atmos_script"])
        if not is_target:
            continue
        if remove_scripts:
            tname = txt.name
            bpy.data.texts.remove(txt)
            removed.append(tname)
        else:
            if txt.use_module:
                txt.use_module = False
                disabled.append(txt.name)

    if rig is not None:
        if remove_scripts:
            for k in ("asset_rigui_text", "asset_atmos_script"):
                if k in rig and (k != "asset_atmos_script" or include_atmos_script):
                    del rig[k]
        if "rig_ui" in rig and rig.get("rig_ui") is None:
            del rig["rig_ui"]

    remaining_autorun = [t.name for t in bpy.data.texts if t.use_module]
    return {
        "disabled": disabled,
        "removed": removed,
        "remaining_autorun_scripts": remaining_autorun,
    }


def adopt_rig_ui(
    rig,
    *,
    template_id: Optional[str] = None,
    disable_embedded_scripts: bool = True,
    remove_embedded_scripts: bool = False,
    include_atmos_script: bool = True,
) -> Dict[str, Any]:
    """Persist declarative RigUI onto `rig['rigging_rigui_v1']` and neutralize embedded .py prompts."""
    if rig is None or rig.type != "ARMATURE" or rig.library or rig.override_library:
        raise ValueError("请选择当前场景中的本地可写角色骨架")

    if template_id:
        from . import templates as tpl_mod

        tpl = tpl_mod.get_template(template_id)
        st = tpl_mod.instantiate_template_for_rig(rig, tpl)
        source_tier = f"template:{template_id}"
    else:
        source_tier, st = resolve_effective_state(rig)

    clean = write_state(rig, st)
    script_res = {"disabled": [], "removed": [], "remaining_autorun_scripts": [t.name for t in bpy.data.texts if t.use_module]}
    if disable_embedded_scripts or remove_embedded_scripts:
        script_res = detach_embedded_scripts(
            rig,
            remove_scripts=remove_embedded_scripts,
            include_atmos_script=include_atmos_script,
        )

    return {
        "rig": rig.name,
        "source_tier": source_tier,
        "digest": state_digest(clean),
        "collection_rows": len(clean["collections_grid"]),
        "collection_buttons": sum(len(r["items"]) for r in clean["collections_grid"]),
        "property_groups": len(clean["property_groups"]),
        "property_entries": sum(len(g["entries"]) for g in clean["property_groups"]),
        "scripts": script_res,
    }
