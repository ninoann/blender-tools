"""
Nino's Tools - A Blender addon for subdivision surface management and more.
"""

bl_info = {
    "name": "Nino's Tools",
    "author": "Nino",
    "version": (1, 11, 0),
    "blender": (3, 0, 0),
    "location": "View3D > N Panel > Nino's Tools",
    "description": "Collection of helpful modeling tools",
    "category": "3D View",
}

# Blender reloads this module in place, so names from the previous load still exist
_is_reload = "bpy" in locals()

import importlib  # noqa: E402

import bpy  # noqa: E402

from . import (  # noqa: E402
    affinity,
    display,
    keymaps,
    lattice,
    operators,
    paintbuffer,
    pie,
    stamping,
    subd,
    ui,
)

_class_modules = (display, subd, operators, lattice, stamping, pie, paintbuffer, ui)

if _is_reload:
    # affinity first: paintbuffer imports it
    for _module in (affinity, *_class_modules, keymaps):
        importlib.reload(_module)

_all_classes = tuple(cls for module in _class_modules for cls in module.classes)


def register():
    for cls in _all_classes:
        bpy.utils.register_class(cls)

    display.register()
    paintbuffer.register()
    keymaps.register()


def unregister():
    keymaps.unregister()
    paintbuffer.unregister()
    display.unregister()

    for cls in reversed(_all_classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
