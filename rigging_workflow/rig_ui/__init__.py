# SPDX-License-Identifier: GPL-3.0-or-later
"""Universal zero-script declarative RigUI package for rigging_workflow."""
from __future__ import annotations

from . import rig_ui_panel, schema, templates

__all__ = ["schema", "templates", "rig_ui_panel", "register", "unregister"]

_REGISTERED = False


def register() -> None:
    global _REGISTERED
    if _REGISTERED:
        return
    rig_ui_panel.register()
    _REGISTERED = True


def unregister() -> None:
    global _REGISTERED
    if not _REGISTERED:
        return
    rig_ui_panel.unregister()
    _REGISTERED = False
