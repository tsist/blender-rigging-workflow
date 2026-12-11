# SPDX-License-Identifier: GPL-3.0-or-later
"""Unified real-time + bakeable Bone Physics subpackage inside rigging_workflow."""
from __future__ import annotations

from . import (
    bake,
    colliders,
    fast_pose,
    native_bridge,
    overlay_gpu,
    presets,
    preview_guard,
    rig_bridge,
    runtime,
    schema,
    soft_tissue,
    solver,
    topology,
)

__all__ = (
    "bake",
    "colliders",
    "fast_pose",
    "native_bridge",
    "overlay_gpu",
    "presets",
    "preview_guard",
    "rig_bridge",
    "runtime",
    "schema",
    "soft_tissue",
    "solver",
    "topology",
    "register",
    "unregister",
)

_REGISTERED_CORE = False


def register() -> None:
    global _REGISTERED_CORE
    if _REGISTERED_CORE:
        return
    preview_guard.register()
    runtime.register()
    overlay_gpu.register()
    _REGISTERED_CORE = True


def unregister() -> None:
    global _REGISTERED_CORE
    overlay_gpu.unregister()
    runtime.unregister()
    preview_guard.unregister()
    _REGISTERED_CORE = False
