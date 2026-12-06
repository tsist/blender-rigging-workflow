# SPDX-License-Identifier: GPL-3.0-or-later
"""Zero-script Universal RigUI operators and drawer integrated into R·绑定 → 控制."""
from __future__ import annotations

import json
from typing import Any, List, Tuple

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty

from . import schema, templates

OPTIONS = "rigging_rigui_ui_v1"
_REGISTERED: List[Any] = []
_TPL_ENUM_CACHE: List[Tuple[str, str, str]] = []


def _target_rig(context):
    from .. import workflow_navigation as nav

    rig, _warn = nav.current_target(context)
    if rig is not None and rig.type == "ARMATURE":
        return rig
    act = getattr(context, "active_object", None)
    if act is not None and act.type == "ARMATURE":
        return act
    return None


def _tpl_items(_self, _context):
    global _TPL_ENUM_CACHE
    _TPL_ENUM_CACHE = templates.enum_items()
    return _TPL_ENUM_CACHE


class RIGUI_Options(bpy.types.PropertyGroup):
    template_id: EnumProperty(name="界面模板", items=_tpl_items)
    save_template_id: StringProperty(name="模板编号", default="mu_female_base_rigui", maxlen=48)
    save_template_label: StringProperty(name="模板名称", default="MU标准体型女性素模 · 骨架界面", maxlen=64)
    remove_embedded_py: BoolProperty(
        name="固化时移除冗余内嵌脚本",
        description="开启后将删除冗余的 *_rigui.py 与四氛围切换 .py（保留纯文本说明和 JSON 配置）；关闭则仅取消自动运行",
        default=True,
    )


class RIGUI_OT_CollectionSelect(bpy.types.Operator):
    bl_idname = "rigging_ui.collection_select"
    bl_label = "选择集合内骨骼"
    bl_description = "选中该骨集合里的全部骨骼（按住 Shift 加选，按住 Alt 减选；物体模式下自动切入姿态模式）"
    bl_options = {"REGISTER", "UNDO"}

    collection_name: StringProperty(name="集合名称", default="")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._shift = False
        self._alt = False

    def invoke(self, context, event):
        self._shift = bool(event.shift)
        self._alt = bool(event.alt)
        return self.execute(context)

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            self.report({"ERROR"}, "请先激活目标角色骨架")
            return {"CANCELLED"}
        arm = rig.data
        bcoll = arm.collections_all.get(self.collection_name)
        if bcoll is None:
            self.report({"ERROR"}, f"骨集合不存在：{self.collection_name}")
            return {"CANCELLED"}
        if not rig.visible_get():
            try:
                rig.hide_set(False)
            except Exception:
                pass
        if rig.mode != "POSE":
            if context.object and context.object.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
            for obj in context.view_layer.objects:
                obj.select_set(obj == rig)
            context.view_layer.objects.active = rig
            bpy.ops.object.mode_set(mode="POSE")
        bcoll.is_visible = True
        parent = bcoll.parent
        while parent is not None:
            parent.is_visible = True
            parent = parent.parent

        pb_map = rig.pose.bones
        if self._alt:
            for bone in bcoll.bones:
                pb = pb_map.get(bone.name)
                if pb is not None:
                    pb.select = False
                if hasattr(bone, "select"):
                    bone.select = False
        else:
            if not self._shift:
                for pb in pb_map:
                    pb.select = False
                for b in arm.bones:
                    if hasattr(b, "select"):
                        b.select = False
            first_bone = None
            for bone in bcoll.bones:
                if hasattr(bone, "hide"):
                    bone.hide = False
                pb = pb_map.get(bone.name)
                if pb is not None:
                    if hasattr(pb, "hide"):
                        pb.hide = False
                    pb.select = True
                if hasattr(bone, "select"):
                    bone.select = True
                if first_bone is None:
                    first_bone = bone
            if first_bone is not None:
                arm.bones.active = first_bone
        return {"FINISHED"}


class RIGUI_OT_PoseQuickAction(bpy.types.Operator):
    bl_idname = "rigging_ui.pose_quick_action"
    bl_label = "快捷姿态操作"
    bl_description = "进入姿态模式，或对当前选中姿态骨执行复位 / 插关键帧 / 删除关键帧"
    bl_options = {"REGISTER", "UNDO"}

    action: EnumProperty(
        items=(
            ("ENTER_POSE", "进入姿态模式", "切换到姿态模式"),
            ("RESET", "复位选中骨", "复位当前选中的非形变控制骨变换"),
            ("KEY", "插关键帧", "为当前选中姿态骨插入变换关键帧"),
            ("DELETE_KEY", "删关键帧", "删除当前帧选中姿态骨的变换关键帧"),
        ),
        default="ENTER_POSE",
    )

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            self.report({"ERROR"}, "请先激活目标角色骨架")
            return {"CANCELLED"}
        if self.action == "ENTER_POSE":
            if context.object and context.object.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
            for obj in context.view_layer.objects:
                obj.select_set(obj == rig)
            context.view_layer.objects.active = rig
            bpy.ops.object.mode_set(mode="POSE")
            return {"FINISHED"}

        selected = [pb for pb in rig.pose.bones if pb.select]
        if not selected:
            self.report({"WARNING"}, "请先在姿态模式下选中至少一根控制骨骼")
            return {"CANCELLED"}

        if self.action == "RESET":
            for pb in selected:
                for i in range(3):
                    if not pb.lock_location[i]:
                        pb.location[i] = 0.0
                    if not pb.lock_scale[i]:
                        pb.scale[i] = 1.0
                if pb.rotation_mode == "QUATERNION":
                    if not any(pb.lock_rotation):
                        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
                elif pb.rotation_mode == "AXIS_ANGLE":
                    if not any(pb.lock_rotation):
                        pb.rotation_axis_angle = (0.0, 0.0, 1.0, 0.0)
                else:
                    for i in range(3):
                        if not pb.lock_rotation[i]:
                            pb.rotation_euler[i] = 0.0
            rig.update_tag()
            self.report({"INFO"}, f"已复位 {len(selected)} 根控制骨")
            return {"FINISHED"}

        frame = context.scene.frame_current + context.scene.frame_subframe
        changed = 0
        for pb in selected:
            rot_path = (
                "rotation_quaternion"
                if pb.rotation_mode == "QUATERNION"
                else ("rotation_axis_angle" if pb.rotation_mode == "AXIS_ANGLE" else "rotation_euler")
            )
            for path in ("location", rot_path, "scale"):
                if self.action == "KEY":
                    if pb.keyframe_insert(data_path=path, frame=frame):
                        changed += 1
                elif rig.animation_data and rig.animation_data.action:
                    try:
                        if pb.keyframe_delete(data_path=path, frame=frame):
                            changed += 1
                    except RuntimeError:
                        pass
        self.report({"INFO"}, f"{'已插入' if self.action == 'KEY' else '已删除'} {changed} 组变换关键帧")
        return {"FINISHED"}


class RIGUI_OT_AdoptAndDetach(bpy.types.Operator):
    bl_idname = "rigging_ui.adopt_and_detach"
    bl_label = "固化 RigUI 并停用内嵌脚本"
    bl_description = "把当前骨架的界面布局与属性分组保存进插件纯数据字段，并停用或移除内嵌 *_rigui.py，彻底消除重开弹窗"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            self.report({"ERROR"}, "请先激活本地角色骨架")
            return {"CANCELLED"}
        opts = getattr(context.scene, OPTIONS, None)
        remove_py = bool(opts.remove_embedded_py) if opts else True
        try:
            res = schema.adopt_rig_ui(
                rig,
                disable_embedded_scripts=True,
                remove_embedded_scripts=remove_py,
                include_atmos_script=True,
            )
            n_rem = len(res["scripts"]["removed"])
            n_dis = len(res["scripts"]["disabled"])
            self.report(
                {"INFO"},
                f"已固化 RigUI（{res['collection_buttons']} 集合按钮、{res['property_groups']} 属性组），"
                f"移除 {n_rem} 个 / 停用 {n_dis} 个内嵌脚本",
            )
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class RIGUI_OT_ApplyTemplate(bpy.types.Operator):
    bl_idname = "rigging_ui.apply_template"
    bl_label = "套用骨架界面模板"
    bl_description = "按所选跨角色模板生成当前骨架的纯数据 RigUI（自动过滤不存在的集合与属性）"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        opts = getattr(context.scene, OPTIONS, None)
        if opts is None or not opts.template_id or opts.template_id == "__NONE__":
            self.report({"ERROR"}, "当前没有可用的骨架界面模板")
            return {"CANCELLED"}
        try:
            res = schema.adopt_rig_ui(
                rig,
                template_id=opts.template_id,
                disable_embedded_scripts=True,
                remove_embedded_scripts=False,
            )
            self.report(
                {"INFO"},
                f"已套用模板 {opts.template_id}：{res['collection_buttons']} 按钮，{res['property_groups']} 属性组",
            )
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class RIGUI_OT_SaveTemplate(bpy.types.Operator):
    bl_idname = "rigging_ui.save_template"
    bl_label = "保存为通用骨架界面模板"
    bl_description = "把当前骨架的 RigUI 布局另存为跨角色可复用的 JSON 模板"

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        opts = getattr(context.scene, OPTIONS, None)
        if opts is None:
            return {"CANCELLED"}
        try:
            path = templates.save_rig_ui_template(opts.save_template_id, opts.save_template_label, rig)
            self.report({"INFO"}, f"已保存骨架界面模板：{path}")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class RIGUI_OT_EditLayout(bpy.types.Operator):
    bl_idname = "rigging_ui.edit_layout"
    bl_label = "编辑 RigUI 布局"
    bl_options = {"REGISTER", "UNDO"}

    target_kind: EnumProperty(
        items=(("MODE", "模式", ""), ("ROW", "集合行", ""), ("PROP_GROUP", "属性组", "")),
        default="MODE",
    )
    item_id: StringProperty(default="")
    action: EnumProperty(
        items=(("TOGGLE_EDIT", "切换编辑", ""), ("UP", "上移", ""), ("DOWN", "下移", ""), ("TOGGLE_VIS", "显隐", "")),
        default="TOGGLE_EDIT",
    )

    def execute(self, context):
        rig = _target_rig(context)
        if rig is None:
            return {"CANCELLED"}
        # Ensure stored state exists before editing
        _tier, st = schema.resolve_effective_state(rig)
        if self.action == "TOGGLE_EDIT":
            st["editing"] = not st.get("editing", False)
            schema.write_state(rig, st)
            return {"FINISHED"}

        arr = st["collections_grid"] if self.target_kind == "ROW" else st["property_groups"]
        idx = next((i for i, x in enumerate(arr) if x.get("id") == self.item_id), None)
        if idx is None:
            return {"CANCELLED"}
        if self.action == "UP" and idx > 0:
            arr[idx - 1], arr[idx] = arr[idx], arr[idx - 1]
        elif self.action == "DOWN" and idx + 1 < len(arr):
            arr[idx + 1], arr[idx] = arr[idx], arr[idx + 1]
        elif self.action == "TOGGLE_VIS":
            arr[idx]["visible"] = not arr[idx].get("visible", True)
        schema.write_state(rig, st)
        return {"FINISHED"}


def _draw_collections_grid(layout, rig, state, edit: bool) -> None:
    bcolls = rig.data.collections_all
    grid = state.get("collections_grid", [])
    if not grid:
        layout.label(text="当前骨架未检出骨集合", icon="INFO")
        return

    col = layout.column(align=True)
    for row_cfg in grid:
        if not row_cfg.get("visible", True) and not edit:
            continue
        items = [it for it in row_cfg.get("items", []) if it.get("collection") in bcolls and (it.get("visible", True) or edit)]
        if not items:
            continue
        row = col.row(align=True)
        if edit:
            ed = row.row(align=True)
            op_u = ed.operator(RIGUI_OT_EditLayout.bl_idname, text="", icon="TRIA_UP")
            op_u.target_kind, op_u.item_id, op_u.action = "ROW", row_cfg["id"], "UP"
            op_d = ed.operator(RIGUI_OT_EditLayout.bl_idname, text="", icon="TRIA_DOWN")
            op_d.target_kind, op_d.item_id, op_d.action = "ROW", row_cfg["id"], "DOWN"
            op_v = ed.operator(
                RIGUI_OT_EditLayout.bl_idname,
                text="",
                icon="HIDE_OFF" if row_cfg.get("visible", True) else "HIDE_ON",
            )
            op_v.target_kind, op_v.item_id, op_v.action = "ROW", row_cfg["id"], "TOGGLE_VIS"

        for it in items:
            slot = row.row(align=True)
            slot.enabled = row_cfg.get("visible", True) and it.get("visible", True)
            btn = slot.row(align=True)
            btn.scale_x = float(it.get("scale_x", 1.0))
            btn.prop(bcolls[it["collection"]], "is_visible", toggle=True, text=it.get("label") or it["collection"])
            if it.get("picker", True):
                pick = slot.row(align=True)
                pick.scale_x = 0.72
                op = pick.operator(RIGUI_OT_CollectionSelect.bl_idname, text="", icon="RESTRICT_SELECT_OFF")
                op.collection_name = it["collection"]
            if it.get("separator_after", False):
                slot.separator(factor=1.2)
        if row_cfg.get("separator_after", False):
            col.separator(factor=1.1)


def _draw_property_groups(layout, rig, state, edit: bool) -> None:
    pgs = state.get("property_groups", [])
    if not pgs:
        return
    pbones = rig.pose.bones
    for pg in pgs:
        if not pg.get("visible", True) and not edit:
            continue
        valid_entries = [
            e for e in pg.get("entries", [])
            if e.get("visible", True) and e.get("bone") in pbones and e.get("property") in pbones[e["bone"]]
        ]
        if not valid_entries and not edit:
            continue
        safe_id = "".join(ch if (ch.isascii() and (ch.isalnum() or ch == "_")) else "_" for ch in str(pg["id"]))[:48]
        header, body = layout.panel(f"RIGUI_PG_{safe_id}", default_closed=bool(pg.get("default_closed", False)))
        header.label(text=pg["name"])
        if edit:
            op_u = header.operator(RIGUI_OT_EditLayout.bl_idname, text="", icon="TRIA_UP")
            op_u.target_kind, op_u.item_id, op_u.action = "PROP_GROUP", pg["id"], "UP"
            op_d = header.operator(RIGUI_OT_EditLayout.bl_idname, text="", icon="TRIA_DOWN")
            op_d.target_kind, op_d.item_id, op_d.action = "PROP_GROUP", pg["id"], "DOWN"
            op_v = header.operator(
                RIGUI_OT_EditLayout.bl_idname,
                text="",
                icon="HIDE_OFF" if pg.get("visible", True) else "HIDE_ON",
            )
            op_v.target_kind, op_v.item_id, op_v.action = "PROP_GROUP", pg["id"], "TOGGLE_VIS"
        if body is not None:
            box = body.box()
            box.enabled = pg.get("visible", True)
            for ent in valid_entries:
                pb = pbones[ent["bone"]]
                prop_key = ent["property"]
                row = box.row(align=True)
                split = row.split(factor=0.52, align=True)
                split.label(text=ent.get("label") or prop_key)
                data_key = "[" + json.dumps(prop_key, ensure_ascii=False) + "]"
                is_bool = isinstance(pb[prop_key], bool)
                split.prop(
                    pb,
                    data_key,
                    text="",
                    emboss=True,
                    toggle=bool(ent.get("toggle", is_bool)),
                    slider=(not is_bool and bool(ent.get("slider", True))),
                )


def _draw_selected_bone_props(layout, context, rig) -> None:
    selected = list(context.selected_pose_bones or ())
    if not selected:
        return
    rna_skip = {p.identifier for p in bpy.types.PoseBone.bl_rna.properties if p.is_runtime}
    rows_to_draw = []
    for pb in selected:
        if pb.id_data != rig:
            continue
        keys = [
            k for k in sorted(pb.keys())
            if k not in rna_skip and not k.startswith(schema._SKIP_PROP_PREFIXES) and schema._is_scalar_prop(pb[k])
        ]
        if keys:
            rows_to_draw.append((pb, keys))
    if not rows_to_draw:
        return
    header, body = layout.panel("RIGUI_SELECTED_BONE_PROPS", default_closed=True)
    header.label(text=f"当前选中骨属性（{len(rows_to_draw)} 骨）", icon="BONE_DATA")
    if body is not None:
        for pb, keys in rows_to_draw:
            box = body.box()
            box.label(text=pb.name, icon="BONE_DATA")
            for k in keys:
                row = box.row(align=True)
                sp = row.split(factor=0.55, align=True)
                sp.label(text=k, translate=False)
                sp.prop(pb, "[" + json.dumps(k, ensure_ascii=False) + "]", text="", slider=not isinstance(pb[k], bool))


def draw_rig_ui(layout, context, rig, *, advanced: bool = False) -> None:
    """Unified zero-script RigUI drawer embedded directly in `R·绑定 → 控制`."""
    if rig is None or rig.type != "ARMATURE":
        return
    opts = getattr(context.scene, OPTIONS, None)
    tier, st = schema.resolve_effective_state(rig)
    embedded_autorun = [item for item in schema.find_embedded_rigui_scripts() if item["use_module"]]
    edit = bool(advanced and st.get("editing", False))

    # Compact Header + Quick Pose Bar
    hdr = layout.box()
    r_top = hdr.row(align=True)
    tier_tag = {
        "stored": "已固化",
        "bone_manager": "直读 Bone Manager",
        "rigify": "直读 Rigify",
        "generic": "自动识别",
    }.get(tier, tier)
    r_top.label(text=f"{st.get('label') or rig.name} · {tier_tag}", icon="OUTLINER_OB_ARMATURE")
    if advanced:
        op_e = r_top.operator(
            RIGUI_OT_EditLayout.bl_idname,
            text="完成" if edit else "改布局",
            icon="CHECKMARK" if edit else "PREFERENCES",
        )
        op_e.target_kind, op_e.action = "MODE", "TOGGLE_EDIT"

    if st.get("show_quick_pose_actions", True):
        rq = hdr.row(align=True)
        if rig.mode != "POSE":
            rq.operator(RIGUI_OT_PoseQuickAction.bl_idname, text="姿态模式", icon="POSE_HLT").action = "ENTER_POSE"
        rq.operator(RIGUI_OT_PoseQuickAction.bl_idname, text="复位", icon="LOOP_BACK").action = "RESET"
        rq.operator(RIGUI_OT_PoseQuickAction.bl_idname, text="K帧", icon="KEY_HLT").action = "KEY"
        rq.operator(RIGUI_OT_PoseQuickAction.bl_idname, text="删帧", icon="KEY_DEHLT").action = "DELETE_KEY"

    # Quick bone-physics & Preview Guard strip (surfaced right at top of R·绑定 → 控制 when physics is configured)
    from ..bone_physics import bone_physics_ui as bp_ui, preview_guard as bp_pg, schema as bp_schema
    if bp_schema.has_state(rig):
        bp_props = getattr(context.scene, bp_ui.OPTIONS, None)
        if bp_props is not None:
            r_bp = hdr.row(align=True)
            r_bp.prop(bp_props, "global_enabled", text="物理", toggle=True, icon="PHYSICS")
            r_bp.prop(bp_props, "preview_guard_enabled", text="预览护航", toggle=True, icon="MOD_TIME")
            r_bp.prop(bp_props, "pause_drag_recoil", text="暂停拖骨", toggle=True, icon="HAND")
            if bp_props.preview_guard_enabled:
                r_pg = hdr.row(align=True)
                r_pg.prop(bp_props, "preview_guard_subsurf_mode", text="")
                r_pg.prop(bp_props, "preview_guard_pause_art_normal", toggle=True)
                if bp_pg.is_engaged():
                    hdr.label(text="预览护航生效中（停播/保存自动还原）", icon="INFO")

    # One-click migration banner whenever RigUI is not yet stored OR auto-run .py scripts still exist
    if tier != "stored" or embedded_autorun:
        mig = hdr.box()
        if embedded_autorun:
            mig.label(text=f"检测到 {len(embedded_autorun)} 个自启脚本，固化后重开不再弹窗", icon="INFO")
        if opts is not None and advanced:
            mig.prop(opts, "remove_embedded_py")
        mig.operator(RIGUI_OT_AdoptAndDetach.bl_idname, icon="CHECKMARK")

    # Section 1: Multi-column Bone Collections Visibility + Selection Grid
    h_col, b_col = layout.panel("RIGUI_SEC_COLLECTIONS", default_closed=False)
    h_col.label(text="骨骼集合显隐与框选", icon="GROUP_BONE")
    if b_col is not None:
        _draw_collections_grid(b_col, rig, st, edit)

    # Section 2: Collapsible Dynamic Properties Groups
    if st.get("property_groups"):
        h_prp, b_prp = layout.panel("RIGUI_SEC_DYN_PROPS", default_closed=False)
        h_prp.label(text="动态属性开关", icon="PROPERTIES")
        if b_prp is not None:
            _draw_property_groups(b_prp, rig, st, edit)

    # Section 3: Selected Bone Custom Properties
    if st.get("show_selected_bone_props", True):
        _draw_selected_bone_props(layout, context, rig)

    # Section 4: Advanced Template Management
    if advanced and opts is not None:
        h_tpl, b_tpl = layout.panel("RIGUI_SEC_TEMPLATES", default_closed=True)
        h_tpl.label(text="跨角色 RigUI 模板", icon="PRESET")
        if b_tpl is not None:
            rt = b_tpl.row(align=True)
            rt.prop(opts, "template_id", text="")
            rt.operator(RIGUI_OT_ApplyTemplate.bl_idname, text="套用模板", icon="IMPORT")
            b_tpl.separator()
            rs = b_tpl.row(align=True)
            rs.prop(opts, "save_template_id", text="编号")
            rs.prop(opts, "save_template_label", text="名称")
            b_tpl.operator(RIGUI_OT_SaveTemplate.bl_idname, icon="FILE_TICK")


_CLASSES = (
    RIGUI_Options,
    RIGUI_OT_CollectionSelect,
    RIGUI_OT_PoseQuickAction,
    RIGUI_OT_AdoptAndDetach,
    RIGUI_OT_ApplyTemplate,
    RIGUI_OT_SaveTemplate,
    RIGUI_OT_EditLayout,
)


def register() -> None:
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
        _REGISTERED.append(cls)
    setattr(bpy.types.Scene, OPTIONS, bpy.props.PointerProperty(type=RIGUI_Options))


def unregister() -> None:
    if hasattr(bpy.types.Scene, OPTIONS):
        delattr(bpy.types.Scene, OPTIONS)
    for cls in reversed(_REGISTERED):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    _REGISTERED.clear()
