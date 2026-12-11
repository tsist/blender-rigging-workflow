# SPDX-License-Identifier: GPL-3.0-or-later
"""Public Win53 CLI operations for Zero-Script Universal RigUI."""
from __future__ import annotations

from pathlib import Path

OPERATIONS = {
    "rig-ui-inspect",
    "rig-ui-adopt",
}
READ_ONLY = {"rig-ui-inspect"}

FIELDS = {
    "rig-ui-inspect": ({"rig"}, {"include_templates"}),
    "rig-ui-adopt": (
        {"rig"},
        {
            "template_id",
            "template_file",
            "disable_embedded_scripts",
            "remove_embedded_scripts",
            "include_atmos_script",
            "save_template_id",
            "save_template_label",
            "save_template_file",
        },
    ),
}


def validate(operation, parameters):
    required, optional = FIELDS[operation]
    if (
        not isinstance(parameters, dict)
        or not required <= parameters.keys() <= required | optional
        or not isinstance(parameters.get("rig"), str)
        or not parameters["rig"].strip()
    ):
        raise ValueError(f"{operation} requires {sorted(required)} and allows {sorted(optional)}")
    if "template_id" in parameters and "template_file" in parameters:
        raise ValueError("Provide either template_id or template_file, not both")
    for flag in ("include_templates", "disable_embedded_scripts", "remove_embedded_scripts", "include_atmos_script"):
        if flag in parameters and not isinstance(parameters[flag], bool):
            raise ValueError(f"{flag} must be a boolean")


def guard_inputs(operation, parameters, held):
    from material_draft_handoff import guard_file

    params = dict(parameters)
    if "template_file" in params and params["template_file"]:
        params["template_file"] = str(guard_file(Path(params["template_file"]).absolute(), held))
    return params


def _rig(bpy, name):
    rig = bpy.context.view_layer.objects.get(name)
    if rig is None or rig.type != "ARMATURE" or rig.library or rig.override_library:
        raise ValueError("Choose an exact local armature from the specified view layer")
    return rig


def execute(bpy, operation, parameters, _job):
    from rigging_workflow.rig_ui import schema, templates

    rig = _rig(bpy, parameters["rig"])

    if operation == "rig-ui-inspect":
        tier, st = schema.resolve_effective_state(rig)
        embedded = schema.find_embedded_rigui_scripts()
        out = {
            "rig": rig.name,
            "has_stored_state": schema.has_state(rig),
            "source_tier": tier,
            "digest": schema.state_digest(st),
            "label": st.get("label", ""),
            "template_id": st.get("template_id", ""),
            "collection_rows": len(st.get("collections_grid", [])),
            "collection_buttons": sum(len(r.get("items", [])) for r in st.get("collections_grid", [])),
            "property_groups": [
                {"name": pg["name"], "count": len(pg.get("entries", []))}
                for pg in st.get("property_groups", [])
            ],
            "property_entries": sum(len(pg.get("entries", [])) for pg in st.get("property_groups", [])),
            "embedded_scripts": embedded,
            "remaining_autorun_scripts": [t.name for t in bpy.data.texts if t.use_module],
        }
        if parameters.get("include_templates"):
            out["available_templates"] = [
                {
                    "id": t["id"],
                    "label": t.get("label", t["id"]),
                    "body_type": t.get("body_type", ""),
                    "file": t.get("file", ""),
                }
                for t in templates.list_templates()
            ]
        return out

    if operation == "rig-ui-adopt":
        disable_py = bool(parameters.get("disable_embedded_scripts", True))
        remove_py = bool(parameters.get("remove_embedded_scripts", False))
        include_atmos = bool(parameters.get("include_atmos_script", True))

        if parameters.get("template_file"):
            tpl = templates.load_template_file(parameters["template_file"])
            st = templates.instantiate_template_for_rig(rig, tpl)
            clean = schema.write_state(rig, st)
            script_res = {
                "disabled": [],
                "removed": [],
                "remaining_autorun_scripts": [t.name for t in bpy.data.texts if t.use_module],
            }
            if disable_py or remove_py:
                script_res = schema.detach_embedded_scripts(
                    rig,
                    remove_scripts=remove_py,
                    include_atmos_script=include_atmos,
                )
            res = {
                "rig": rig.name,
                "source_tier": f"template_file:{tpl.get('id', '')}",
                "digest": schema.state_digest(clean),
                "collection_rows": len(clean["collections_grid"]),
                "collection_buttons": sum(len(r["items"]) for r in clean["collections_grid"]),
                "property_groups": len(clean["property_groups"]),
                "property_entries": sum(len(g["entries"]) for g in clean["property_groups"]),
                "scripts": script_res,
            }
        else:
            res = schema.adopt_rig_ui(
                rig,
                template_id=parameters.get("template_id"),
                disable_embedded_scripts=disable_py,
                remove_embedded_scripts=remove_py,
                include_atmos_script=include_atmos,
            )

        if parameters.get("save_template_id"):
            tpl_path = templates.save_rig_ui_template(
                parameters["save_template_id"],
                parameters.get("save_template_label") or parameters["save_template_id"],
                rig,
                filepath=parameters.get("save_template_file"),
            )
            res["saved_template"] = str(tpl_path)
        return res

    raise ValueError(f"Unsupported operation: {operation}")


def verify(bpy, operation, parameters, authored):
    from rigging_workflow.rig_ui import schema

    rig = _rig(bpy, parameters["rig"])
    if operation != "rig-ui-adopt":
        raise ValueError(f"Unexpected verify operation: {operation}")
    if not schema.has_state(rig):
        raise ValueError("Cold reopen lost rigging_rigui_v1 state")
    st = schema.read_state(rig)
    digest = schema.state_digest(st)
    if digest != authored["digest"]:
        raise ValueError(f"Cold reopen RigUI digest mismatch: {digest} != {authored['digest']}")
    remaining = [t.name for t in bpy.data.texts if t.use_module]
    if remaining != authored["scripts"]["remaining_autorun_scripts"]:
        raise ValueError(f"Remaining autorun scripts changed after cold reopen: {remaining}")
    return {
        "rig": rig.name,
        "digest_verified": True,
        "digest": digest,
        "collection_rows": len(st["collections_grid"]),
        "collection_buttons": sum(len(r["items"]) for r in st["collections_grid"]),
        "property_groups": len(st["property_groups"]),
        "property_entries": sum(len(g["entries"]) for g in st["property_groups"]),
        "remaining_autorun_scripts": remaining,
    }
