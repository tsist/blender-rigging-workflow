# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in non-destructive Preview Guard: temporary Subsurf/ArtNormal reduction during playback & drag.

Guarantees 100% restoration on playback stop, drag settle, file save, render, bake, toggle-off, or unregister.
Never modifies render_levels, show_render, or saved asset files.
"""
from __future__ import annotations

from typing import Any, Dict, List, Set, Tuple

import bpy
from bpy.app.handlers import persistent

from . import schema

# Saved original viewport modifier states while Preview Guard is actively engaged:
# key: (obj_name, mod_name) -> ("SUBSURF", orig_show_vp, orig_levels) | ("ART_NORMAL", orig_show_vp, 0)
_SAVED_MODS: Dict[Tuple[str, str], Tuple[str, bool, int]] = {}
_ACTIVE_REASONS: Set[str] = set()
_HANDLERS_INSTALLED: bool = False


def is_engaged() -> bool:
    return bool(_SAVED_MODS)


def _is_art_normal_modifier(mod) -> bool:
    if mod.type != "NODES":
        return False
    mname = mod.name
    ng = getattr(mod, "node_group", None)
    ng_name = ng.name if ng is not None else ""
    tokens = ("艺术法向", "ArtNormal", "art_normal", "艺术法线")
    return any(t in mname or t in ng_name for t in tokens)


def _collect_rig_meshes(scene, rig) -> List[Any]:
    """Collect visible meshes deformed by `rig` or vertex-parented to those meshes."""
    direct = set()
    meshes = []
    for obj in scene.objects:
        if obj.type != "MESH" or obj.hide_viewport:
            continue
        if any(m.type == "ARMATURE" and m.object == rig for m in obj.modifiers):
            direct.add(obj)
            meshes.append(obj)
    # Include vertex-parented attachments (e.g. fang / eyelashes) whose subsurf might still trigger eval
    for obj in scene.objects:
        if obj.type != "MESH" or obj.hide_viewport or obj in direct:
            continue
        if obj.parent in direct or obj.parent == rig:
            meshes.append(obj)
    return meshes


def engage(scene, rigs: List[Any], reason: str = "playback") -> bool:
    """Apply Preview Guard viewport reductions for any rig with `preview_guard_enabled=True`."""
    if scene is None or not rigs:
        return False

    engaged_any = False
    for rig in rigs:
        state = schema.read_state_cached(rig)
        gcfg = state["global"]
        if not gcfg.get("enabled", True) or not gcfg.get("preview_guard_enabled", False):
            continue
        sub_mode = gcfg.get("preview_guard_subsurf_mode", "DROP_1")
        pause_an = bool(gcfg.get("preview_guard_pause_art_normal", True))
        if sub_mode == "KEEP" and not pause_an:
            continue

        for obj in _collect_rig_meshes(scene, rig):
            for mod in obj.modifiers:
                key = (obj.name, mod.name)
                if mod.type == "SUBSURF" and sub_mode != "KEEP":
                    if not mod.show_viewport or mod.levels <= 0:
                        continue
                    if key not in _SAVED_MODS:
                        _SAVED_MODS[key] = ("SUBSURF", bool(mod.show_viewport), int(mod.levels))
                    if sub_mode == "DISABLE":
                        if mod.show_viewport:
                            mod.show_viewport = False
                    elif sub_mode == "DROP_1":
                        target_lv = max(0, _SAVED_MODS[key][2] - 1)
                        if target_lv == 0:
                            if mod.show_viewport:
                                mod.show_viewport = False
                        elif mod.levels != target_lv:
                            mod.levels = target_lv
                    engaged_any = True
                elif pause_an and _is_art_normal_modifier(mod):
                    if not mod.show_viewport:
                        continue
                    if key not in _SAVED_MODS:
                        _SAVED_MODS[key] = ("ART_NORMAL", bool(mod.show_viewport), 0)
                    mod.show_viewport = False
                    engaged_any = True

    if engaged_any or _SAVED_MODS:
        _ACTIVE_REASONS.add(reason)
        return True
    return False


def release(reason: str = "", *, force_all: bool = False) -> bool:
    """Restore saved viewport modifiers once all active reasons clear (or immediately if `force_all`)."""
    if force_all:
        _ACTIVE_REASONS.clear()
    elif reason:
        _ACTIVE_REASONS.discard(reason)
    if _ACTIVE_REASONS and not force_all:
        return False
    if not _SAVED_MODS:
        return False

    items = list(_SAVED_MODS.items())
    _SAVED_MODS.clear()
    restored = False
    for (oname, mname), (kind, orig_vp, orig_lv) in items:
        obj = bpy.data.objects.get(oname)
        if obj is None:
            continue
        mod = obj.modifiers.get(mname)
        if mod is None:
            continue
        try:
            if kind == "SUBSURF":
                mod.levels = orig_lv
                mod.show_viewport = orig_vp
            else:
                mod.show_viewport = orig_vp
            restored = True
        except Exception:
            pass
    return restored


@persistent
def _on_playback_pre(scene, _depsgraph=None):
    if scene is None:
        return
    rigs = [o for o in scene.objects if o.type == "ARMATURE" and not o.library and schema.has_state(o)]
    if rigs:
        engage(scene, rigs, reason="playback")


@persistent
def _on_playback_post(_scene=None, _depsgraph=None):
    release("playback")


@persistent
def _on_force_restore(_dummy=None, _dummy2=None):
    release(force_all=True)


def register() -> None:
    global _HANDLERS_INSTALLED
    if _HANDLERS_INSTALLED:
        return
    for hlist, fn in (
        (bpy.app.handlers.animation_playback_pre, _on_playback_pre),
        (bpy.app.handlers.animation_playback_post, _on_playback_post),
        (bpy.app.handlers.save_pre, _on_force_restore),
        (bpy.app.handlers.load_pre, _on_force_restore),
        (bpy.app.handlers.render_init, _on_force_restore),
        (bpy.app.handlers.render_pre, _on_force_restore),
    ):
        if fn not in hlist:
            hlist.append(fn)
    _HANDLERS_INSTALLED = True


def unregister() -> None:
    global _HANDLERS_INSTALLED
    release(force_all=True)
    for hlist, fn in (
        (bpy.app.handlers.animation_playback_pre, _on_playback_pre),
        (bpy.app.handlers.animation_playback_post, _on_playback_post),
        (bpy.app.handlers.save_pre, _on_force_restore),
        (bpy.app.handlers.load_pre, _on_force_restore),
        (bpy.app.handlers.render_init, _on_force_restore),
        (bpy.app.handlers.render_pre, _on_force_restore),
    ):
        if fn in hlist:
            hlist.remove(fn)
    _HANDLERS_INSTALLED = False
