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
    "bone-physics-benchmark",
}
READ_ONLY = {"bone-physics-inspect", "bone-physics-benchmark"}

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
    "bone-physics-benchmark": (
        {"rig"},
        {
            "frames",
            "subsurf",
            "preview_guard",
            "preview_guard_subsurf_mode",
            "preview_guard_pause_art_normal",
            "backend",
            "verify_parity",
            "synthetic_motion",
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
    for field in ("start", "end", "preroll", "loop_blend_frames", "frames"):
        if field in parameters and (type(parameters[field]) is not int or abs(parameters[field]) > 100000):
            raise ValueError(f"{field} must be a finite integer")
    if "frames" in parameters and not (4 <= parameters["frames"] <= 240):
        raise ValueError("frames must be between 4 and 240")
    if "start" in parameters and "end" in parameters and parameters["end"] < parameters["start"]:
        raise ValueError("end frame must be >= start frame")
    if "mode" in parameters and parameters["mode"] not in {"adopt", "group", "template"}:
        raise ValueError("mode must be 'adopt', 'group', or 'template'")
    if "backend" in parameters and parameters["backend"] not in {"AUTO", "NATIVE_C_XPBD", "NUMPY_ONLY", "NUMPY_XPBD"}:
        raise ValueError("backend must be 'AUTO', 'NATIVE_C_XPBD', or 'NUMPY_ONLY'")
    if "preview_guard_subsurf_mode" in parameters and parameters["preview_guard_subsurf_mode"] not in {"DROP_1", "DISABLE", "KEEP"}:
        raise ValueError("preview_guard_subsurf_mode must be 'DROP_1', 'DISABLE', or 'KEEP'")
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

    if operation == "bone-physics-benchmark":
        import time
        import numpy as np
        from rigging_workflow.bone_physics import colliders as col_mod
        from rigging_workflow.bone_physics import fast_pose, native_bridge, preview_guard, solver

        n_frames = int(parameters.get("frames", 36))
        subsurf_on = bool(parameters.get("subsurf", False))
        pg_on = bool(parameters.get("preview_guard", False))
        pg_mode = str(parameters.get("preview_guard_subsurf_mode", "DROP_1"))
        pg_pause_an = bool(parameters.get("preview_guard_pause_art_normal", True))
        bk_choice = str(parameters.get("backend", "AUTO"))
        do_parity = bool(parameters.get("verify_parity", False))
        want_synth = bool(parameters.get("synthetic_motion", False))

        if not schema.has_state(rig):
            raise ValueError(f"Rig '{rig.name}' has no bone_physics configuration")

        st_init = schema.read_state(rig)
        reset_frame = int(st_init["global"].get("reset_frame", 1))

        for obj in scene.objects:
            if obj.type == "MESH":
                for m in obj.modifiers:
                    if m.type == "SUBSURF":
                        m.show_viewport = subsurf_on

        has_act = bool(rig.animation_data and rig.animation_data.action)
        if want_synth or not has_act:
            act = bpy.data.actions.new("BP_CLI_Benchmark_Temp")
            slot = act.slots.new(id_type="OBJECT", name=rig.name)
            bag = act.layers.new("Bench").strips.new(type="KEYFRAME").channelbag(slot, ensure=True)
            ad = rig.animation_data_create()
            ad.action = act
            ad.action_slot = slot
            fr = np.arange(reset_frame, reset_frame + n_frames + 1, dtype=np.float64)
            t = (fr - float(reset_frame)) / max(float(scene.render.fps), 1.0)
            ramp = np.clip((fr - float(reset_frame)) / 4.0, 0.0, 1.0)
            head_bn = next((b for b in ("头颅", "控制器-头颅", "head", "Head") if b in rig.pose.bones), None)
            hips_bn = next((b for b in ("控制器-躯干", "躯干", "臀部", "root", "Hips") if b in rig.pose.bones), None)

            def _add_fc(pb, attr, idx, vals):
                fc = bag.fcurves.new(pb.path_from_id(attr), index=idx)
                fc.keyframe_points.add(len(fr))
                fc.keyframe_points.foreach_set("co", np.column_stack((fr, vals)).astype(np.float32).ravel())
                fc.update()

            if hips_bn:
                pb = rig.pose.bones[hips_bn]
                pb.rotation_mode = "QUATERNION"
                _add_fc(pb, "location", 2, 0.07 * np.sin(2.0 * math.pi * 1.6 * t) * ramp)
                ang_y = 0.24 * np.sin(2.0 * math.pi * 0.9 * t) * ramp
                _add_fc(pb, "rotation_quaternion", 0, np.cos(0.5 * ang_y))
                _add_fc(pb, "rotation_quaternion", 2, np.sin(0.5 * ang_y))
            if head_bn:
                pb = rig.pose.bones[head_bn]
                pb.rotation_mode = "QUATERNION"
                yaw = 0.50 * np.sin(2.0 * math.pi * 1.2 * t) * ramp
                _add_fc(pb, "rotation_quaternion", 0, np.cos(0.5 * yaw))
                _add_fc(pb, "rotation_quaternion", 2, np.sin(0.5 * yaw))

        def _set_cfg(**kw):
            st_cur = schema.read_state(rig)
            st_cur["global"].update(kw)
            schema.write_state(rig, st_cur)
            runtime.invalidate_rig(rig)

        def _bench(clear_cache: bool):
            if clear_cache:
                s = runtime.get_session(rig, create=True)
                s.reset_all()
                runtime._LAST_PRE_KEY = None
                runtime._LAST_POST_KEY = None
            scene.frame_set(reset_frame)
            t0 = time.perf_counter()
            for f in range(reset_frame + 1, reset_frame + n_frames + 1):
                scene.frame_set(f)
            dt_s = time.perf_counter() - t0
            return {
                "frames": n_frames,
                "ms_per_frame": round((dt_s / n_frames) * 1000.0, 3),
                "fps": round(n_frames / dt_s, 2) if dt_s > 0 else 0.0,
            }

        try:
            if pg_on:
                _set_cfg(
                    enabled=True,
                    preview_guard_enabled=True,
                    preview_guard_subsurf_mode=pg_mode,
                    preview_guard_pause_art_normal=pg_pause_an,
                )
                preview_guard.engage(scene, [rig], reason="cli_bench")

            _set_cfg(enabled=False, backend=bk_choice)
            r_dis = _bench(False)

            _set_cfg(enabled=True, sync_mode="FAST_SINGLE_PASS", backend=bk_choice)
            r_fc = _bench(True)
            r_fw = _bench(False)

            _set_cfg(enabled=True, sync_mode="EXACT", backend=bk_choice)
            r_ec = _bench(True)
            r_ew = _bench(False)

            parity = None
            if do_parity and native_bridge.is_native_available():
                st_p = schema.read_state(rig)
                p_bones = []
                for g in st_p["groups"]:
                    if g["kind"] == "SOFT_TISSUE":
                        p_bones.extend(sb["deform"] for sb in g["soft_bindings"])
                    else:
                        p_bones.extend(g["bones"])

                def _cap(bk_id):
                    _set_cfg(enabled=True, sync_mode="EXACT", backend=bk_id)
                    s = runtime.get_session(rig, create=True)
                    s.reset_all()
                    runtime._LAST_PRE_KEY = None
                    runtime._LAST_POST_KEY = None
                    pts = {}
                    for f in range(reset_frame, reset_frame + min(n_frames, 30) + 1):
                        scene.frame_set(f)
                        ev = rig.evaluated_get(bpy.context.evaluated_depsgraph_get())
                        pts[f] = {bn: tuple(ev.matrix_world @ ev.pose.bones[bn].tail) for bn in p_bones if bn in ev.pose.bones}
                    return pts

                p_np = _cap("NUMPY_ONLY")
                p_c = _cap("NATIVE_C_XPBD")
                max_err = 0.0
                for f, mp in p_np.items():
                    for bn, pa in mp.items():
                        max_err = max(max_err, math.dist(pa, p_c[f][bn]) * 1000.0)
                parity = {"native_vs_numpy_exact_max_err_mm": round(max_err, 6), "passed": max_err < 0.5}
        finally:
            preview_guard.release("cli_bench")

        st_final = schema.read_state(rig)
        return {
            "rig": rig.name,
            "active_backend": solver.active_backend_name(bk_choice),
            "native_status": native_bridge.native_status(),
            "fast_pose_verified": fast_pose.get_layout(rig).verified,
            "group_count": len(st_final["groups"]),
            "collider_count": len(st_final["colliders"]),
            "settings": {
                "frames": n_frames,
                "subsurf": subsurf_on,
                "preview_guard": pg_on,
                "preview_guard_subsurf_mode": pg_mode,
                "preview_guard_pause_art_normal": pg_pause_an,
            },
            "timings": {
                "physics_disabled": r_dis,
                "fast_single_pass_cold": r_fc,
                "fast_single_pass_warm": r_fw,
                "exact_cold": r_ec,
                "exact_warm": r_ew,
            },
            "parity": parity,
        }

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
