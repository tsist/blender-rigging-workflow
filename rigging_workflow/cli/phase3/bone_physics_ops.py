# SPDX-License-Identifier: GPL-3.0-or-later
"""Public Win53 CLI operations for the unified real-time + bakeable Bone Physics system."""
from __future__ import annotations

import math
from pathlib import Path

OPERATIONS = {
    "bone-physics-inspect",
    "bone-physics-setup",
    "bone-physics-tune",
    "bone-physics-bake",
    "bone-physics-export-copy",
}
READ_ONLY = {"bone-physics-inspect"}

FIELDS = {
    "bone-physics-inspect": ({"rig"}, {"include_presets"}),
    "bone-physics-setup": (
        {"rig"},
        {
            "mode",
            "include_hair",
            "include_soft_tissue",
            "fit_colliders",
            "prefer_existing_shells",
            "mute_legacy_cloth",
            "cleanup_legacy",
            "optimize_subsurf",
            "disable_viewport_limit_surface",
            "group_name",
            "preset_id",
            "template_id",
            "template_file",
            "refit_colliders",
            "bones",
            "pinned_bones",
            "auto_links",
            "bridge",
        },
    ),
    "bone-physics-tune": (
        {"rig"},
        {
            "global",
            "group_name",
            "preset_id",
            "preset_file",
            "template_id",
            "template_file",
            "params",
            "enabled",
            "rebuild_links",
            "colliders",
            "unbake",
        },
    ),
    "bone-physics-bake": (
        {"rig", "start", "end"},
        {
            "preroll",
            "seamless_loop",
            "loop_blend_frames",
            "groups",
            "action_name",
            "mute_live_after_bake",
        },
    ),
    "bone-physics-export-copy": (
        {"rig", "start", "end"},
        {
            "copy_name",
            "bake_deform_only",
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
    for field in ("start", "end", "preroll", "loop_blend_frames"):
        if field in parameters and (type(parameters[field]) is not int or abs(parameters[field]) > 100000):
            raise ValueError(f"{field} must be a finite integer")
    if "start" in parameters and "end" in parameters and parameters["end"] < parameters["start"]:
        raise ValueError("end frame must be >= start frame")
    if "mode" in parameters and parameters["mode"] not in {"adopt", "group", "template"}:
        raise ValueError("mode must be 'adopt', 'group', or 'template'")
    if operation == "bone-physics-setup" and parameters.get("mode") == "template":
        if not parameters.get("template_id") and not parameters.get("template_file"):
            raise ValueError("mode='template' requires template_id or template_file")
    if operation == "bone-physics-setup" and parameters.get("mode") == "group":
        for req in ("group_name", "preset_id", "bones"):
            if req not in parameters:
                raise ValueError(f"mode='group' requires {req}")
        if not isinstance(parameters["bones"], list) or not parameters["bones"]:
            raise ValueError("bones must be a non-empty list of bone names")


def guard_inputs(operation, parameters, held):
    from material_draft_handoff import guard_file

    params = dict(parameters)
    if "preset_file" in params and params["preset_file"]:
        params["preset_file"] = str(guard_file(Path(params["preset_file"]).absolute(), held))
    if "template_file" in params and params["template_file"]:
        params["template_file"] = str(guard_file(Path(params["template_file"]).absolute(), held))
    return params


def _rig(bpy, name):
    rig = bpy.context.view_layer.objects.get(name)
    if rig is None or rig.type != "ARMATURE" or rig.library or rig.override_library:
        raise ValueError("Choose an exact local armature from the specified view layer")
    return rig


def _sample_world_tails(bpy, rig, frames, bone_names):
    scene = bpy.context.scene
    old = (scene.frame_current, scene.frame_subframe)
    samples = []
    try:
        for f in frames:
            scene.frame_set(int(f))
            ev = rig.evaluated_get(bpy.context.evaluated_depsgraph_get())
            samples.append([list(ev.matrix_world @ ev.pose.bones[bn].tail) for bn in bone_names if bn in ev.pose.bones])
    finally:
        scene.frame_set(old[0], subframe=old[1])
    return samples


def _select_verify_frames(start, end):
    if end - start <= 8:
        return list(range(start, end + 1))
    mid = (start + end) // 2
    q1 = start + (end - start) // 4
    q3 = start + (3 * (end - start)) // 4
    return sorted({start, q1, mid, q3, end})


def execute(bpy, operation, parameters, _job_dir):
    from rigging_workflow.bone_physics import bake, presets, rig_bridge, runtime, schema, topology

    rig = _rig(bpy, parameters["rig"])
    scene = bpy.context.scene

    if operation == "bone-physics-inspect":
        state = schema.read_state(rig)
        bridge_live = {
            g["name"]: {"active": rig_bridge.evaluate_group_bridge(rig, g)[0], "mix": rig_bridge.evaluate_group_bridge(rig, g)[1]}
            for g in state["groups"]
        }
        out = {
            "rig": rig.name,
            "configured": schema.has_state(rig),
            "digest": schema.state_digest(state),
            "state": state,
            "bridge_live": bridge_live,
        }
        if parameters.get("include_presets", False):
            out["presets"] = [{"id": p["id"], "label": p["label"], "kind": p["kind"]} for p in presets.list_presets()]
            out["templates"] = [
                {
                    "id": t["id"],
                    "label": t.get("label", t["id"]),
                    "body_type": t.get("body_type", ""),
                    "clothing_state": t.get("clothing_state", ""),
                    "roles": sorted(t.get("roles", {}).keys()),
                }
                for t in presets.list_templates()
            ]
        return out

    if operation == "bone-physics-setup":
        mode = parameters.get("mode", "template" if (parameters.get("template_id") or parameters.get("template_file")) else "adopt")
        out = {"mode": mode}
        if mode == "template":
            tpl = (
                presets.load_template_file(parameters["template_file"])
                if parameters.get("template_file")
                else presets.get_template(parameters["template_id"])
            )
            out["template"] = rig_bridge.apply_rig_template(
                rig,
                tpl,
                scene=scene,
                adopt_if_missing=True,
                refit_colliders=bool(parameters.get("refit_colliders", False)),
                prefer_existing_shells=bool(parameters.get("prefer_existing_shells", True)),
                mute_legacy_cloth=bool(parameters.get("mute_legacy_cloth", True)),
                cleanup_legacy=bool(parameters.get("cleanup_legacy", False)),
                optimize_subsurf=bool(parameters.get("optimize_subsurf", False)),
                disable_viewport_limit_surface=bool(parameters.get("disable_viewport_limit_surface", True)),
            )
        elif mode == "adopt":
            out["adopt"] = rig_bridge.adopt_rig_with_presets(
                rig,
                scene=scene,
                include_hair=bool(parameters.get("include_hair", True)),
                include_soft_tissue=bool(parameters.get("include_soft_tissue", True)),
                fit_colliders=bool(parameters.get("fit_colliders", True)),
                prefer_existing_shells=bool(parameters.get("prefer_existing_shells", True)),
                mute_legacy_cloth=bool(parameters.get("mute_legacy_cloth", True)),
            )
            if parameters.get("cleanup_legacy", False):
                out["cleanup"] = rig_bridge.cleanup_legacy_physics(rig, scene=scene)
            if parameters.get("optimize_subsurf", False):
                out["subsurf_opt"] = rig_bridge.optimize_viewport_subsurf(
                    rig,
                    scene=scene,
                    fix_subsurf_before_armature=True,
                    disable_viewport_limit_surface=bool(parameters.get("disable_viewport_limit_surface", True)),
                )
        else:
            grp = rig_bridge.setup_group_from_preset(
                rig,
                parameters["group_name"],
                parameters["preset_id"],
                parameters["bones"],
                pinned_bones=parameters.get("pinned_bones", ()),
                auto_links=bool(parameters.get("auto_links", True)),
                bridge=parameters.get("bridge"),
                replace_existing=True,
            )
            out["group"] = {"name": grp["name"], "kind": grp["kind"], "bone_count": len(grp["bones"]), "link_count": len(grp["lateral_links"])}
            if parameters.get("fit_colliders", False):
                st = schema.read_state(rig)
                st["colliders"] = topology.auto_fit_colliders(
                    rig, scene=scene, prefer_existing_shells=bool(parameters.get("prefer_existing_shells", True))
                )
                schema.write_state(rig, st)
                out["colliders_fitted"] = len(st["colliders"])
            if parameters.get("cleanup_legacy", False):
                out["cleanup"] = rig_bridge.cleanup_legacy_physics(rig, scene=scene)
            if parameters.get("optimize_subsurf", False):
                out["subsurf_opt"] = rig_bridge.optimize_viewport_subsurf(
                    rig,
                    scene=scene,
                    fix_subsurf_before_armature=True,
                    disable_viewport_limit_surface=bool(parameters.get("disable_viewport_limit_surface", True)),
                )
        runtime.reset_rig_pose(rig)
        st = schema.read_state(rig)
        out["digest"] = schema.state_digest(st)
        out["group_count"] = len(st["groups"])
        out["collider_count"] = len(st["colliders"])
        return out

    if operation == "bone-physics-tune":
        if parameters.get("unbake", False):
            bake.unbake_nla(rig)
        if parameters.get("template_id") or parameters.get("template_file"):
            tpl = (
                presets.load_template_file(parameters["template_file"])
                if parameters.get("template_file")
                else presets.get_template(parameters["template_id"])
            )
            rig_bridge.apply_rig_template(rig, tpl, scene=scene, adopt_if_missing=False)
        state = schema.read_state(rig)
        if isinstance(parameters.get("global"), dict):
            state["global"].update(parameters["global"])
        if isinstance(parameters.get("colliders"), list):
            state["colliders"] = parameters["colliders"]
        gname = parameters.get("group_name")
        if gname:
            idx, grp = schema.find_group(state, gname)
            if grp is None:
                raise ValueError(f"Group not found: {gname}")
            if parameters.get("preset_id"):
                grp = presets.apply_preset_to_group(grp, parameters["preset_id"])
            if parameters.get("preset_file"):
                pdata = presets.load_preset_file(parameters["preset_file"])
                grp["params"].update(pdata["params"])
                grp["preset_id"] = pdata.get("id", "custom")
            if isinstance(parameters.get("params"), dict):
                grp["params"].update(parameters["params"])
            if "enabled" in parameters:
                grp["enabled"] = bool(parameters["enabled"])
            if parameters.get("rebuild_links", False) and grp["kind"] != "SOFT_TISSUE":
                grp["lateral_links"] = topology.generate_lateral_links(
                    rig,
                    grp["bones"],
                    pinned_bones=grp.get("pinned_bones", ()),
                    max_distance=float(grp["params"].get("lateral_max_distance", 0.085)),
                    closed_ring=(grp["kind"] == "SKIRT_CAPE"),
                )
                grp["params"]["lateral_links_enabled"] = bool(grp["lateral_links"])
            state["groups"][idx] = schema.sanitize_group(grp)
        clean = schema.write_state(rig, state)
        runtime.invalidate_rig(rig)
        return {
            "digest": schema.state_digest(clean),
            "group_count": len(clean["groups"]),
            "collider_count": len(clean["colliders"]),
        }

    if operation == "bone-physics-bake":
        res = bake.bake_to_nla(
            rig,
            scene=scene,
            frame_start=parameters["start"],
            frame_end=parameters["end"],
            preroll=int(parameters.get("preroll", 12)),
            seamless_loop=bool(parameters.get("seamless_loop", False)),
            loop_blend_frames=int(parameters.get("loop_blend_frames", 6)),
            group_names=parameters.get("groups"),
            action_name=parameters.get("action_name"),
            mute_live_after_bake=bool(parameters.get("mute_live_after_bake", True)),
        )
        # Sample deformed/physics bones for cold-reopen parity verification
        st = schema.read_state(rig)
        check_bones = []
        for grp in st["groups"]:
            if grp["name"] in res["groups"]:
                if grp["kind"] == "SOFT_TISSUE":
                    check_bones.extend(sb["deform"] for sb in grp["soft_bindings"])
                else:
                    # Pick up to 16 evenly spaced bones from each chain group
                    bns = grp["bones"]
                    step = max(1, len(bns) // 16)
                    check_bones.extend(bns[::step][:16])
        vframes = _select_verify_frames(parameters["start"], parameters["end"])
        res["verify_frames"] = vframes
        res["verify_bones"] = check_bones
        res["sample_points"] = _sample_world_tails(bpy, rig, vframes, check_bones)
        res["digest"] = schema.state_digest(st)
        return res

    if operation == "bone-physics-export-copy":
        res = bake.create_export_copy(
            rig,
            scene=scene,
            frame_start=parameters["start"],
            frame_end=parameters["end"],
            copy_name=parameters.get("copy_name"),
            bake_deform_only=bool(parameters.get("bake_deform_only", True)),
            return_source_samples=True,
        )
        src_tails_by_frame = res.pop("_source_world_tails", {})
        exp_rig = bpy.data.objects[res["export_rig"]]
        deforms = [b.name for b in exp_rig.data.bones if b.use_deform]
        step = max(1, len(deforms) // 24)
        check_bones = deforms[::step][:24]
        # Ensure representative spine/head/soft-tissue/hair bones are included when present
        for must_bn in ("形变-脊柱1", "形变-胸腔1", "形变-头颅", "形变-胸部.L", "形变-臀部.L", "形变-后发-07", "形变-前发-04"):
            if must_bn in exp_rig.data.bones and must_bn not in check_bones:
                check_bones.append(must_bn)
        vframes = _select_verify_frames(parameters["start"], parameters["end"])
        res["verify_frames"] = vframes
        res["verify_bones"] = check_bones
        res["sample_points"] = _sample_world_tails(bpy, exp_rig, vframes, check_bones)
        res["source_sample_points"] = [
            [src_tails_by_frame[int(f)][bn] for bn in check_bones if bn in src_tails_by_frame.get(int(f), {})]
            for f in vframes
        ]
        # Immediate in-process world-space parity check against source evaluated rig
        src_err = 0.0
        for f_src, f_exp in zip(res["source_sample_points"], res["sample_points"], strict=True):
            for p_src, p_exp in zip(f_src, f_exp, strict=True):
                src_err = max(src_err, math.dist(p_src, p_exp))
        src_err *= bpy.context.scene.unit_settings.scale_length
        res["source_vs_export_error_meters"] = src_err
        if src_err >= 2e-3:
            raise ValueError(f"Export copy world-space pose drifted from source rig by {src_err:.6g} m")
        return res

    raise ValueError(f"Unsupported bone physics operation: {operation}")


def verify(bpy, operation, parameters, result):
    from rigging_workflow.bone_physics import schema

    if operation in {"bone-physics-setup", "bone-physics-tune"}:
        rig = _rig(bpy, parameters["rig"])
        st = schema.read_state(rig)
        if schema.state_digest(st) != result["digest"]:
            raise ValueError("Cold reopen bone physics state digest mismatch")
        return {"digest_verified": True, "group_count": len(st["groups"]), "collider_count": len(st["colliders"])}

    if operation == "bone-physics-bake":
        rig = _rig(bpy, parameters["rig"])
        actual = _sample_world_tails(bpy, rig, result["verify_frames"], result["verify_bones"])
        expected = result["sample_points"]
        err = 0.0
        for f_exp, f_act in zip(expected, actual, strict=True):
            for p_exp, p_act in zip(f_exp, f_act, strict=True):
                err = max(err, math.dist(p_exp, p_act))
        err *= bpy.context.scene.unit_settings.scale_length
        if err >= 1e-4:
            raise ValueError(f"Cold reopen baked physics pose drifted by {err:.6g} m")
        return {"max_pose_error_meters": err, "frames_checked": len(actual)}

    if operation == "bone-physics-export-copy":
        exp_rig = _rig(bpy, result["export_rig"])
        actual = _sample_world_tails(bpy, exp_rig, result["verify_frames"], result["verify_bones"])
        expected = result["sample_points"]
        err = 0.0
        for f_exp, f_act in zip(expected, actual, strict=True):
            for p_exp, p_act in zip(f_exp, f_act, strict=True):
                err = max(err, math.dist(p_exp, p_act))
        err *= bpy.context.scene.unit_settings.scale_length
        if err >= 1e-4:
            raise ValueError(f"Cold reopen export copy drifted by {err:.6g} m")
        src_err = 0.0
        for f_src, f_act in zip(result.get("source_sample_points", []), actual, strict=True):
            for p_src, p_act in zip(f_src, f_act, strict=True):
                src_err = max(src_err, math.dist(p_src, p_act))
        src_err *= bpy.context.scene.unit_settings.scale_length
        if src_err >= 2e-3:
            raise ValueError(f"Cold reopen export copy drifted from source rig by {src_err:.6g} m")
        return {
            "max_pose_error_meters": err,
            "max_source_world_error_meters": src_err,
            "frames_checked": len(actual),
        }

    return {"verified": True}
