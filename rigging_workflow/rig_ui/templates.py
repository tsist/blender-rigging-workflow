# SPDX-License-Identifier: GPL-3.0-or-later
"""Reusable cross-character RigUI template storage and instantiation (`rigging.rigui-template.v1`)."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from . import schema

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def list_templates() -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if TEMPLATES_DIR.is_dir():
        for path in sorted(TEMPLATES_DIR.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if (
                    isinstance(data, dict)
                    and data.get("schema") == "rigging.rigui-template.v1"
                    and data.get("id")
                ):
                    item = copy.deepcopy(data)
                    item["file"] = str(path)
                    items.append(item)
            except (OSError, ValueError):
                continue
    priority = {"mu_female_base_rigui": 0}
    items.sort(key=lambda x: (priority.get(x["id"], 99), x["id"]))
    return items


def get_template(template_id: str) -> Dict[str, Any]:
    for item in list_templates():
        if item.get("id") == template_id:
            return item
    raise ValueError(f"未找到骨架界面模板：{template_id}")


def load_template_file(filepath: str | Path) -> Dict[str, Any]:
    path = Path(filepath)
    if not path.is_file():
        raise ValueError(f"骨架界面模板文件不存在：{path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != "rigging.rigui-template.v1":
        raise ValueError(f"骨架界面模板格式无效：{path}")
    return data


def save_rig_ui_template(
    template_id: str,
    label: str,
    rig,
    *,
    description: str = "",
    body_type: str = "MU标准体型女性素模",
    filepath: str | Path | None = None,
) -> Path:
    clean_id = "".join(ch for ch in str(template_id).strip() if ch.isalnum() or ch in ("_", "-"))
    if not clean_id:
        raise ValueError("模板编号不能为空且仅限字母、数字、下划线或短横线")
    _tier, st = schema.resolve_effective_state(rig)
    payload = {
        "schema": "rigging.rigui-template.v1",
        "id": clean_id,
        "label": str(label or clean_id),
        "description": str(description),
        "body_type": str(body_type),
        "source_rig": rig.name,
        "show_selected_bone_props": bool(st.get("show_selected_bone_props", True)),
        "show_quick_pose_actions": bool(st.get("show_quick_pose_actions", True)),
        "collections_grid": copy.deepcopy(st.get("collections_grid", [])),
        "property_groups": copy.deepcopy(st.get("property_groups", [])),
    }
    if filepath is not None:
        out_path = Path(filepath)
    else:
        TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
        out_path = TEMPLATES_DIR / f"{clean_id}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out_path


def instantiate_template_for_rig(rig, template: Dict[str, Any]) -> Dict[str, Any]:
    """Filter a RigUI template cleanly against target `rig`'s actual bone collections & pose bone props."""
    bcolls = rig.data.collections_all
    pbones = rig.pose.bones

    grid = []
    for row in template.get("collections_grid", []):
        items = []
        for it in row.get("items", []):
            cname = it.get("collection", "")
            if cname in bcolls:
                items.append(copy.deepcopy(it))
        if items:
            items[-1]["separator_after"] = False
            grid.append({
                "id": row.get("id") or schema._new_id("cr"),
                "row": int(row.get("row", len(grid))),
                "separator_after": bool(row.get("separator_after", False)),
                "visible": bool(row.get("visible", True)),
                "items": items,
            })

    prop_groups = []
    for pg in template.get("property_groups", []):
        entries = []
        for ent in pg.get("entries", []):
            bn = ent.get("bone", "")
            pn = ent.get("property", "")
            pb = pbones.get(bn)
            if pb is not None and pn in pb:
                entries.append(copy.deepcopy(ent))
        if entries:
            prop_groups.append({
                "id": pg.get("id") or schema._new_id("pg"),
                "name": pg.get("name", "属性"),
                "default_closed": bool(pg.get("default_closed", False)),
                "visible": bool(pg.get("visible", True)),
                "entries": entries,
            })

    base_name = rig.name.split("-")[0] if "-" in rig.name else rig.name
    st = schema.default_state(f"{base_name}-骨架界面")
    st["template_id"] = str(template.get("id") or "")
    st["show_selected_bone_props"] = bool(template.get("show_selected_bone_props", True))
    st["show_quick_pose_actions"] = bool(template.get("show_quick_pose_actions", True))
    st["collections_grid"] = grid
    st["property_groups"] = prop_groups
    return schema.sanitize_state(st, fallback_label=f"{base_name}-骨架界面")


def enum_items() -> List[Tuple[str, str, str]]:
    items = list_templates()
    if not items:
        return [("__NONE__", "（暂无骨架界面模板）", "请先在进阶区保存或放置 RigUI 模板 JSON")]
    return [(t["id"], t.get("label", t["id"]), t.get("description", "")) for t in items]
