# Nino's Tools

A Blender addon with a collection of helpful modeling tools.

![Nino's Tools Panel](screenshot.png)

## Features

### Wireframe
- Automatically show wireframe overlay on selected objects
- Optionally extend wireframe to the entire hierarchy of selected objects

### Subd Tools
- Set or increment/decrement subdivision surface levels on selected objects
- Toggle edit-mode and on-cage preview
- Toggle subdivision visibility and optimal display
- Subdivide selected geometry (smooth or keep-corners mode)
- Optional auto-creation of subdivision modifiers on objects that don't have one

### Modifier Tools
- Refresh shrinkwrap modifiers by duplicating and re-applying them
- Lattice helper: quickly add a lattice deformer fitted to selected geometry, then apply or discard it
  - Supports local, world, and 3D cursor orientation for the bounding box
  - Adjust lattice divisions (U/V/W) directly from the redo panel

### Image Tools
- Reload all external images in the current file

### Texture Tools
- Stamp `texture_group` custom properties on objects based on their collection membership

### Paint Buffer
Paint a viewport projection in Affinity with reference layers, then project it back onto a texture. Works like Quick Edit, but Affinity gets the surrounding context as separate layers.

1. In the shader editor, add a **Paint Buffer** node (Add menu, or the Nino's Tools sidebar tab). Connect the Image Texture you want to paint on to **Paint** (and its alpha to **Alpha**), and whatever should show behind it to **Background**. The node outputs Paint layered over Background.
2. Select the node and the objects to paint on, and click **Send to Affinity**. The paint will go onto the active object and every selected object that uses the same image; without a selection, onto the active object only. Affinity opens a document with these layers, top to bottom: Wireframe, an empty **Paint** group, the current texture, the background.
3. Paint inside the Paint group, then click **Apply from Affinity**. Only the Paint group is projected onto the image. Each object receives the paint where it was in front when the view was sent, so nothing goes through to objects behind. UDIM tiles are chosen by the objects' UVs; tiles that have no pixels yet are filled with transparency first.

Setup: Affinity 3.3 or later, with the MCP server and its file system access enabled in Affinity's settings (restart Affinity afterwards). The buffer files must live on the Desktop, because that is the only place Affinity's scripts can reach.

Sending again rebuilds the document and empties the Paint group. Projection can only add paint, not erase.

### Smart Delete
- Context-aware delete mapped to Backspace in edit mode: deletes vertices in vertex mode, dissolves edges in edge mode, deletes faces in face mode

### View Pie Menu
Press Z in the 3D viewport. This replaces Blender's built-in shading pie.

| | Left | Middle | Right |
|---|---|---|---|
| **Top** | Material preview | Toggle overlays | Rendered |
| **Middle** | Wireframe | | Solid |
| **Bottom** | Toggle wireframe overlay | Toggle X-ray | Toggle face orientation |

## Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| Cmd+1 | Decrease subd level |
| Cmd+2 | Increase subd level |
| Cmd+3 | Cycle subd edit-mode preview |
| Cmd+Shift+D | Subdivide selection (smooth) |
| Z | View pie menu |
| Backspace | Smart delete (edit mode) |

In Object and Edit Mode, Cmd+1/2/3 override Blender's defaults. Those defaults are still available on Ctrl+1/2/3. Sculpt Mode keeps Blender's own Cmd+1/2/3.

## Installation

1. Download this repository as a ZIP file (Code > Download ZIP on GitHub, or `git archive`)
2. Open Blender and go to Edit > Preferences > Add-ons
3. Click "Install..." and select the downloaded ZIP file
4. Enable the addon by checking the checkbox next to "Nino's Tools"
