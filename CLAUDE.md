# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

"Nino's Tools" — a Blender addon (Python) providing modeling utilities: subdivision surface management, wireframe display, shrinkwrap refresh, image reload, smart delete, lattice helper, view pie menu, texture group stamping, and an Affinity paint buffer. Lives in the N-panel under "Nino's Tools".

## Maintenance

This addon is fully written and maintained by Claude. You are always allowed to do any cleanup or refactoring that seems useful, without asking first.

## Commands

- **Package for install:** `just package` — zips all `.py` files into `nino-tools.zip`
- **Lint:** `uv run ruff check .`
- **Format:** `uv run ruff format .`
- **Type check:** `uv run pyright`

There are no automated tests. The addon is tested manually inside Blender.

## Architecture

This is a standard Blender addon using the `bpy` API. All source files are in the repo root (no `src/` directory).

- `__init__.py` — Addon entry point. Registers all classes from submodules and handles Blender's module reload protocol.
- `display.py` — `NinoToolsSettings` PropertyGroup (scene-level settings for all tools) and the wireframe auto-display depsgraph handler. Also owns `register()`/`unregister()` for the scene property and handler.
- `keymaps.py` — All keyboard shortcuts, in one `SHORTCUTS` table.
- `pie.py` — View pie menu (Z): shading modes plus overlay, X-ray, wireframe, and face orientation toggles.
- `subd.py` — Subdivision surface operators (increase/decrease/set level, toggle visibility, toggle optimal display, cycle preview, subdivide selection via geometry nodes).
- `operators.py` — Standalone operators: shrinkwrap refresh, image reload, smart delete.
- `lattice.py` — Lattice helper operators (add, apply, discard).
- `stamping.py` — Stamps `texture_group` custom properties on objects based on a hardcoded collection-name-to-group mapping.
- `paintbuffer.py` — Paint buffer: the Paint Buffer node group, and the operators that send reference layers of the current view to Affinity and project the painted result back (a Quick Edit with context).
- `affinity.py` — Talks to Affinity's local MCP server and holds the JavaScript that builds the buffer document and exports the Paint group. Must not import `bpy`.
- `ui.py` — All N-panel UI classes. Each feature section is a sub-panel under the main `NINO_PT_tools_panel`.

### Conventions

- Each module exports a `classes` tuple used by `__init__.py` for registration.
- Bump the version in both `bl_info` (`__init__.py`) and `blender_manifest.toml`.
- Operator `bl_idname` uses the `nino.` prefix (e.g., `nino.decrease_subsurf_level`).
- Panel `bl_idname` uses the `NINO_PT_` prefix; operators use `NINO_OT_`, menus use `NINO_MT_`.
- `OperatorReturnItems` is a Literal type alias defined in modules that have operators.
- `scripts.py` and `hello.py` are standalone utility scripts, not part of the addon.

### Blender API notes

- Mode keymaps (`Object Mode`, `Mesh`) are checked before `3D View`, so a shortcut only overrides a Blender default if it is registered in the same keymap as that default.
- To test shortcuts with real key events, run a separate Blender with `--factory-startup --enable-event-simulate` and a temporary `BLENDER_USER_RESOURCES`, then use `window.event_simulate()`. Open a `.blend` file on launch, because the splash screen swallows events.
- `paint.project_image` crashes Blender unless the object is in Texture Paint mode.
- `paint.project_image` only paints the active object, only checks that object for occlusion, and silently skips UDIM tiles without pixels (`tile.size == (0, 0)`). `image.save()` leaves unchanged tiles' files alone, so stale files can fake a passing test.
- `GPUOffScreen.draw_view3d` does not draw solid-mode surfaces; `paint.image_from_view` does, with flat lighting and object colours. Only black and white come out exact there: scenes with another OCIO config (ACES) shift every other colour, even with the Raw view transform.
- `paint.image_from_view` only lines up with the projection when `screen_grab_size` has the viewport's aspect ratio. It stores the view matrices on the image as `view_data`, which other renders can reuse to match it exactly.
- Affinity's MCP server (`localhost:6767`, HTTP+SSE, protocol `2025-11-25`) only runs scripts in a session that has read its `preamble` topic, and scripts can only touch files on the Desktop. New `PixelBuffer`s are not cleared. Its script library is readable at `/Applications/Affinity.app/Contents/Resources/JSLib/`.
- To test the paint buffer end to end, run a separate Blender with `--factory-startup --python <script>` that registers the addon, runs the operators from a timer, and quits; Affinity must be running.
- Type stubs come from `fake-bpy-module-latest` (dev dependency). Pyright uses these for type checking.
- The addon targets Blender 3.0+ (`bl_info`) / 4.2+ (`blender_manifest.toml`).
