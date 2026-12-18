"""Keyboard shortcuts for Nino's Tools.

Blender checks the keymap of the current mode ("Object Mode", "Mesh", ...) before
the general "3D View" one, and the first match wins. Within a single keymap, addon
shortcuts come before Blender's defaults. So to override a default, a shortcut has
to be registered in the same keymap as that default.
"""

from typing import Any, Literal, NamedTuple

import bpy
from bpy.types import KeyMap, KeyMapItem

Key = Literal["ONE", "TWO", "THREE", "D", "Z", "BACK_SPACE"]


class Shortcut(NamedTuple):
    idname: str
    key: Key
    keymaps: tuple[str, ...]
    cmd: bool = False
    shift: bool = False
    properties: dict[str, Any] = {}


# Object Mode and Mesh are needed to override Blender's own Cmd+1/2/3 (set subd
# level and switch select mode). 3D View covers the other modes.
_SUBD_KEYMAPS = ("Object Mode", "Mesh", "3D View")

SHORTCUTS = (
    Shortcut("nino.decrease_subsurf_level", "ONE", _SUBD_KEYMAPS, cmd=True),
    Shortcut("nino.increase_subsurf_level", "TWO", _SUBD_KEYMAPS, cmd=True),
    Shortcut("nino.cycle_subsurf_preview", "THREE", _SUBD_KEYMAPS, cmd=True),
    Shortcut("nino.subdivide_selection", "D", ("3D View",), cmd=True, shift=True),
    Shortcut("nino.smart_delete", "BACK_SPACE", ("Mesh",)),
    Shortcut(
        "wm.call_menu_pie", "Z", ("3D View",), properties={"name": "NINO_MT_view_pie"}
    ),
)

_registered: list[tuple[KeyMap, KeyMapItem]] = []


def register():
    """Add all shortcuts to Blender's addon keyconfig."""
    wm = bpy.context.window_manager
    assert wm is not None
    keyconfig = wm.keyconfigs.addon
    if keyconfig is None:  # Background mode
        return

    for shortcut in SHORTCUTS:
        for name in shortcut.keymaps:
            space_type = "VIEW_3D" if name == "3D View" else "EMPTY"
            km = keyconfig.keymaps.new(name=name, space_type=space_type)
            kmi = km.keymap_items.new(
                shortcut.idname,
                type=shortcut.key,
                value="PRESS",
                oskey=shortcut.cmd,
                shift=shortcut.shift,
            )
            for prop, value in shortcut.properties.items():
                setattr(kmi.properties, prop, value)
            _registered.append((km, kmi))


def unregister():
    """Remove all shortcuts added by register()."""
    for km, kmi in _registered:
        km.keymap_items.remove(kmi)
    _registered.clear()
