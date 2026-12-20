"""Paint buffer: paint a viewport projection in Affinity with reference layers, then project it back.

A "Paint Buffer" node group marks what to paint: its Paint input comes from the image
texture to paint onto, its Background input from whatever should show behind it.
Sending captures the current view of both (plus a wireframe) into an Affinity document;
applying projects the document's Paint group onto the image, like Quick Edit does.
"""

import os
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from typing import Literal

import bpy
import gpu
import numpy as np
from bpy.types import Context
from mathutils import Matrix

from . import affinity

OperatorReturnItems = Literal[
    "RUNNING_MODAL",
    "CANCELLED",
    "FINISHED",
    "PASS_THROUGH",
    "INTERFACE",
]

GROUP_NAME = "Paint Buffer"
GROUP_TAG = "nino_paint_buffer"
VIEW_IMAGE_NAME = "Paint Buffer View"
IDS_IMAGE_NAME = "Paint Buffer Objects"
MAX_CAPTURE_SIZE = 8192

BACKGROUND_FILE = "background.png"
CURRENT_FILE = "current.png"
WIREFRAME_FILE = "wireframe.png"

# Overlays that would clutter the wireframe reference layer
_HIDDEN_OVERLAYS = (
    "show_floor",
    "show_axis_x",
    "show_axis_y",
    "show_axis_z",
    "show_cursor",
    "show_object_origins",
    "show_extras",
    "show_outline_selected",
    "show_relationship_lines",
    "show_text",
    "show_stats",
    "show_annotation",
    "show_bones",
    "show_motion_paths",
)


class PaintBufferError(Exception):
    """Something about the scene prevents sending or applying; the message is shown to the user."""


# Node group


def _socket(sockets, identifier):
    return next(s for s in sockets if s.identifier == identifier)


def ensure_node_group():
    """Return the Paint Buffer node group, creating it on first use."""
    for tree in bpy.data.node_groups:
        if tree.get(GROUP_TAG):
            return tree

    tree = bpy.data.node_groups.new(GROUP_NAME, "ShaderNodeTree")
    tree[GROUP_TAG] = True
    interface = tree.interface
    interface.new_socket("Color", in_out="OUTPUT", socket_type="NodeSocketColor")
    interface.new_socket("Paint", in_out="INPUT", socket_type="NodeSocketColor")
    alpha = interface.new_socket("Alpha", in_out="INPUT", socket_type="NodeSocketFloat")
    alpha.subtype = "FACTOR"
    alpha.min_value = 0.0
    alpha.max_value = 1.0
    alpha.default_value = 1.0
    interface.new_socket("Background", in_out="INPUT", socket_type="NodeSocketColor")

    # The group layers Paint over Background, so it works as a real node too
    group_in = tree.nodes.new("NodeGroupInput")
    group_in.location = (-300, 0)
    mix = tree.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    group_out = tree.nodes.new("NodeGroupOutput")
    group_out.location = (300, 0)
    links = tree.links
    links.new(group_in.outputs["Alpha"], _socket(mix.inputs, "Factor_Float"))
    links.new(group_in.outputs["Background"], _socket(mix.inputs, "A_Color"))
    links.new(group_in.outputs["Paint"], _socket(mix.inputs, "B_Color"))
    links.new(_socket(mix.outputs, "Result_Color"), group_out.inputs["Color"])
    return tree


def _is_paint_buffer_node(node):
    return (
        node.type == "GROUP"
        and node.node_tree is not None
        and bool(node.node_tree.get(GROUP_TAG))
    )


def find_paint_buffer_node(obj):
    """The active Paint Buffer node of the object's active material, or the only one in it."""
    material = obj.active_material if obj else None
    if material is None or material.node_tree is None:
        return None
    nodes = material.node_tree.nodes
    if nodes.active is not None and _is_paint_buffer_node(nodes.active):
        return nodes.active
    candidates = [node for node in nodes if _is_paint_buffer_node(node)]
    return candidates[0] if len(candidates) == 1 else None


def _source_socket(socket):
    """The output socket feeding an input, looking through reroutes."""
    while socket.is_linked:
        source = socket.links[0].from_socket
        if source.node.type != "REROUTE":
            return source
        socket = source.node.inputs[0]
    return None


# Viewport capture


def _find_view3d(context):
    """Context override for a 3D viewport: the current area if it is one, else the largest on screen."""
    area = context.area
    if area is None or area.type != "VIEW_3D":
        areas = [a for a in context.window.screen.areas if a.type == "VIEW_3D"]
        if not areas:
            raise PaintBufferError("No 3D viewport is open")
        area = max(areas, key=lambda a: a.width * a.height)
    region = next(r for r in area.regions if r.type == "WINDOW")
    return {"window": context.window, "area": area, "region": region}


@contextmanager
def _preserved(target, *names):
    """Restore the named attributes of `target` afterwards."""
    saved = []
    for name in names:
        if hasattr(target, name):
            value = getattr(target, name)
            saved.append((name, value if isinstance(value, str) else _copied(value)))
    try:
        yield
    finally:
        for name, value in saved:
            setattr(target, name, value)


def _copied(value):
    try:
        return tuple(value)
    except TypeError:
        return value


@contextmanager
def _emission_preview(tree):
    """Temporarily replace the material's surface with an emission shader.

    Yields a function that shows a given output socket through it.
    """
    output = tree.get_output_node("EEVEE") or tree.get_output_node("ALL")
    if output is None:
        raise PaintBufferError("The material has no output node")
    surface = output.inputs["Surface"]
    previous = surface.links[0].from_socket if surface.is_linked else None
    emission = tree.nodes.new("ShaderNodeEmission")
    tree.links.new(emission.outputs["Emission"], surface)
    try:
        yield lambda socket: tree.links.new(socket, emission.inputs["Color"])
    finally:
        tree.nodes.remove(emission)
        if previous is not None:
            tree.links.new(previous, surface)


def _grab_view():
    """Capture the viewport like Quick Edit does. The image remembers the view it was taken from."""
    for image in bpy.data.images:
        image.tag = True
    bpy.ops.paint.image_from_view()
    return next(image for image in bpy.data.images if not image.tag)


def _pixels(image):
    width, height = image.size
    pixels = np.empty(width * height * 4, dtype=np.float32)
    image.pixels.foreach_get(pixels)
    return pixels.reshape(height, width, 4)


def _save_png(image, path):
    image.filepath_raw = path
    image.file_format = "PNG"
    image.save()


def _save_pixels(pixels, path):
    height, width = pixels.shape[:2]
    image = bpy.data.images.new("Paint Buffer Temp", width, height, alpha=True)
    try:
        image.pixels.foreach_set(pixels.ravel())
        _save_png(image, path)
    finally:
        bpy.data.images.remove(image)


def _view_matrices(view_image):
    """The window and view matrices Quick Edit stored on a captured image."""
    data = list(view_image["view_data"])
    window = Matrix([data[i : i + 4] for i in range(0, 16, 4)]).transposed()
    view = Matrix([data[i : i + 4] for i in range(16, 32, 4)]).transposed()
    return window, view


def _render_wireframe(context, view_image):
    """Render hidden-line wireframes of the scene from the captured view, on transparency."""
    space = context.space_data
    width, height = view_image.size
    window_matrix, view_matrix = _view_matrices(view_image)
    selected = list(context.selected_objects)
    with ExitStack() as stack:
        stack.enter_context(_preserved(space.shading, "type", "show_xray_wireframe"))
        stack.enter_context(
            _preserved(space.overlay, "show_overlays", *_HIDDEN_OVERLAYS)
        )
        space.shading.type = "WIREFRAME"
        space.shading.show_xray_wireframe = False
        space.overlay.show_overlays = True
        for name in _HIDDEN_OVERLAYS:
            if hasattr(space.overlay, name):
                setattr(space.overlay, name, False)
        # Selected objects would draw in the selection colour
        for obj in selected:
            obj.select_set(False)
        context.view_layer.update()
        offscreen = gpu.types.GPUOffScreen(width, height)  # pyright: ignore[reportCallIssue]
        try:
            offscreen.draw_view3d(
                context.scene,
                context.view_layer,
                space,
                context.region,
                view_matrix,
                window_matrix,
                do_color_management=True,
                draw_background=False,
            )
            buffer = offscreen.texture_color.read()
        finally:
            offscreen.free()
            for obj in selected:
                obj.select_set(True)
    buffer.dimensions = width * height * 4
    pixels = np.array(buffer, dtype=np.float32).reshape(height, width, 4)
    if pixels.max() > 1.0:
        pixels /= 255.0
    return pixels


MAX_OBJECTS = 2**16 - 1


def _ids_image(ids):
    """Store per-pixel object indices in an image, so they survive until the paint is applied."""
    height, width = ids.shape
    image = bpy.data.images.new(IDS_IMAGE_NAME, width, height, alpha=True, is_data=True)
    pixels = np.ones((height, width, 4), dtype=np.float32)
    pixels[..., 0] = (ids & 255) / 255.0
    pixels[..., 1] = (ids >> 8) / 255.0
    image.pixels.foreach_set(pixels.ravel())
    return image


def _object_ids(image):
    """The 1-based object index per pixel stored by `_ids_image`, 0 for none."""
    values = np.rint(_pixels(image)[..., :2] * 255.0).astype(np.int32)
    return values[..., 0] + (values[..., 1] << 8)


def _grab_object_ids(context, objects):
    """Capture which of the objects is in front at each pixel of the view, as 1-based indices.

    Projection only checks whether an object hides itself, so this is what keeps paint
    from going through to the objects behind. Each capture shows one bit of the indices in
    black and white, because colour management can shift any other colours.
    """
    shading = context.space_data.shading
    view_objects = list(context.view_layer.objects)
    colors = [tuple(obj.color) for obj in view_objects]
    selected = list(context.selected_objects)
    index_of = {obj: index for index, obj in enumerate(objects, 1)}
    with _preserved(
        shading,
        "type",
        "light",
        "color_type",
        "show_xray",
        "show_shadows",
        "show_cavity",
        "show_object_outline",
        "use_dof",
    ):
        shading.type = "SOLID"
        shading.light = "FLAT"
        shading.color_type = "OBJECT"
        shading.show_xray = False
        shading.show_shadows = False
        shading.show_cavity = False
        shading.show_object_outline = False
        shading.use_dof = False
        planes = []
        opaque = np.bool_(True)
        try:
            for obj in selected:
                obj.select_set(False)
            for bit in range(len(objects).bit_length()):
                for obj in view_objects:
                    on = float(index_of.get(obj, 0) >> bit & 1)
                    obj.color = (on, on, on, 1.0)
                image = _grab_view()
                pixels = _pixels(image)
                bpy.data.images.remove(image)
                planes.append(pixels[..., 0].copy())
                opaque = pixels[..., 3] >= 0.99
        finally:
            for obj, color in zip(view_objects, colors, strict=True):
                obj.color = color
            for obj in selected:
                obj.select_set(True)

    white = max(float(plane.max()) for plane in planes)
    ids = np.zeros(planes[0].shape, dtype=np.int32)
    # Antialiased edge pixels are neither black nor white, so they belong to nobody
    valid = opaque
    for bit, plane in enumerate(planes):
        on = plane >= 0.9 * white
        valid &= on | (plane <= 0.05 * white)
        ids |= on.astype(np.int32) << bit
    ids[~valid] = 0
    return ids


def _capture_size(region, scale):
    longest = max(region.width, region.height) * scale
    scale *= min(1.0, MAX_CAPTURE_SIZE / longest)
    return int(region.width * scale), int(region.height * scale)


def _capture_layers(
    context, tree, paint_socket, alpha_socket, background_socket, objects
):
    """Capture the reference layers from the current view.

    Returns (view image, current texture pixels, background image or None, wireframe pixels,
    object index per pixel). Must run with a 3D viewport context.
    """
    scene = context.scene
    space = context.space_data
    image_paint = scene.tool_settings.image_paint
    view_settings = scene.view_settings
    settings = scene.nino_tools_settings

    with ExitStack() as stack:
        stack.enter_context(_preserved(image_paint, "screen_grab_size"))
        stack.enter_context(_preserved(space.shading, "type", "render_pass"))
        stack.enter_context(
            _preserved(
                view_settings,
                "view_transform",
                "look",
                "exposure",
                "gamma",
                "use_curve_mapping",
            )
        )
        show = stack.enter_context(_emission_preview(tree))

        image_paint.screen_grab_size = _capture_size(
            context.region, float(settings.paint_buffer_scale)
        )
        space.shading.type = "MATERIAL"
        space.shading.render_pass = "COMBINED"
        # Show texture values as they are, without tone mapping
        view_settings.view_transform = "Standard"
        view_settings.look = "None"
        view_settings.exposure = 0.0
        view_settings.gamma = 1.0
        view_settings.use_curve_mapping = False

        show(paint_socket)
        view_image = _grab_view()
        current = _pixels(view_image)

        background_image = None
        if background_socket is not None:
            show(background_socket)
            background_image = _grab_view()

        if alpha_socket is not None:
            show(alpha_socket)
            try:
                view_settings.view_transform = "Raw"
                alpha_is_linear = True
            except TypeError:
                alpha_is_linear = False
            alpha_image = _grab_view()
            alpha = _pixels(alpha_image)[..., 0]
            bpy.data.images.remove(alpha_image)
            if not alpha_is_linear:
                alpha = np.where(
                    alpha <= 0.04045, alpha / 12.92, ((alpha + 0.055) / 1.055) ** 2.4
                )
            current[..., 3] *= alpha

        ids = _grab_object_ids(context, objects)

    wireframe = _render_wireframe(context, view_image)
    return view_image, current, background_image, wireframe, ids


def _buffer_folder(settings):
    return os.path.abspath(os.path.expanduser(settings.paint_buffer_folder))


# Operators


class NINO_OT_add_paint_buffer_node(bpy.types.Operator):
    """Add a Paint Buffer node: connect the image to paint on and the background to show behind it"""

    bl_idname = "nino.add_paint_buffer_node"
    bl_label = "Paint Buffer"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: Context) -> bool:
        space = context.space_data
        return (
            space is not None
            and space.type == "NODE_EDITOR"
            and space.tree_type == "ShaderNodeTree"
            and space.edit_tree is not None
        )

    def execute(self, context: Context) -> set[OperatorReturnItems]:
        group = ensure_node_group()
        # Blender's own operator places the node under the cursor and starts moving it
        bpy.ops.node.add_node(
            "INVOKE_DEFAULT",
            type="ShaderNodeGroup",
            use_transform=True,
            settings=[  # pyright: ignore[reportArgumentType]
                {"name": "node_tree", "value": f"bpy.data.node_groups[{group.name!r}]"}
            ],
        )
        return {"FINISHED"}


class NINO_OT_paint_buffer_send(bpy.types.Operator):
    """Send the current view of the active Paint Buffer node to Affinity for painting. The paint will go onto the active object and the selected objects that use the same image"""

    bl_idname = "nino.paint_buffer_send"
    bl_label = "Send to Affinity"
    bl_options = {"REGISTER"}

    def execute(self, context: Context) -> set[OperatorReturnItems]:
        try:
            reused = self._send(context)
        except (PaintBufferError, affinity.AffinityError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        if sys.platform == "darwin":
            subprocess.run(["open", "-a", "Affinity"], check=False)
        self.report(
            {"INFO"},
            "Updated the paint buffer in Affinity"
            if reused
            else "Created the paint buffer in Affinity",
        )
        return {"FINISHED"}

    def _send(self, context):
        settings = context.scene.nino_tools_settings
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            raise PaintBufferError("Select the mesh object to paint on")
        node = find_paint_buffer_node(obj)
        if node is None:
            raise PaintBufferError(
                "Select a Paint Buffer node in the object's active material"
            )
        paint_socket = _source_socket(node.inputs["Paint"])
        if (
            paint_socket is None
            or paint_socket.node.type != "TEX_IMAGE"
            or paint_socket.node.image is None
        ):
            raise PaintBufferError(
                "Connect an Image Texture node to the Paint Buffer's Paint input"
            )
        texture_node = paint_socket.node
        target = texture_node.image
        alpha_socket = texture_node.outputs["Alpha"] if target.channels == 4 else None
        background_socket = _source_socket(node.inputs["Background"])
        objects = [obj] + [
            other
            for other in context.selected_objects
            if other != obj and other.type == "MESH" and _uses_image(other, target)
        ]
        if len(objects) > MAX_OBJECTS:
            raise PaintBufferError(f"Select at most {MAX_OBJECTS} objects")

        folder = _buffer_folder(settings)
        os.makedirs(folder, exist_ok=True)

        with context.temp_override(**_find_view3d(context)):
            view_image, current, background_image, wireframe, ids = _capture_layers(
                bpy.context,
                obj.active_material.node_tree,
                paint_socket,
                alpha_socket,
                background_socket,
                objects,
            )

        layers = []
        if background_image is not None:
            _save_png(background_image, os.path.join(folder, BACKGROUND_FILE))
            bpy.data.images.remove(background_image)
            layers.append(("Background", BACKGROUND_FILE, False))
        _save_pixels(current, os.path.join(folder, CURRENT_FILE))
        layers.append(("Current texture", CURRENT_FILE, False))
        _save_pixels(wireframe, os.path.join(folder, WIREFRAME_FILE))
        layers.append(("Wireframe", WIREFRAME_FILE, True))

        # The view image carries the projection; applying loads the paint into it
        for previous in (settings.paint_buffer_view, settings.paint_buffer_ids):
            if previous is not None:
                bpy.data.images.remove(previous)
        view_image.name = VIEW_IMAGE_NAME
        settings.paint_buffer_view = view_image
        settings.paint_buffer_ids = _ids_image(ids)
        settings.paint_buffer_target = target
        settings.paint_buffer_objects.clear()
        for item in objects:
            settings.paint_buffer_objects.add().object = item

        width, height = view_image.size
        result = affinity.send_layers(folder, width, height, layers)
        return bool(result.get("reused"))


class NINO_OT_paint_buffer_apply(bpy.types.Operator):
    """Project what was painted in Affinity's Paint group onto the image, on the objects the view was sent for"""

    bl_idname = "nino.paint_buffer_apply"
    bl_label = "Apply from Affinity"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: Context) -> bool:
        settings = context.scene.nino_tools_settings
        return (
            settings.paint_buffer_view is not None
            and settings.paint_buffer_ids is not None
            and settings.paint_buffer_target is not None
        )

    def execute(self, context: Context) -> set[OperatorReturnItems]:
        try:
            message = self._apply(context)
        except (PaintBufferError, affinity.AffinityError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, message)
        return {"FINISHED"}

    def _apply(self, context):
        settings = context.scene.nino_tools_settings
        view_image = settings.paint_buffer_view
        target = settings.paint_buffer_target

        path = affinity.export_paint(_buffer_folder(settings))
        if path is None:
            raise PaintBufferError("The Paint group in Affinity is empty")

        size = tuple(view_image.size)
        view_image.filepath_raw = path
        view_image.source = "FILE"
        view_image.reload()
        if tuple(view_image.size) != size:
            raise PaintBufferError(
                "The Affinity document's size changed; send the view again"
            )

        # Each object gets the part of the paint where it is the one in front
        paint = _pixels(view_image)
        ids = _object_ids(settings.paint_buffer_ids)
        painted = set(np.unique(ids[paint[..., 3] > 0]).tolist())
        view_objects = context.view_layer.objects
        parts = [
            (item.object, ids == index)
            for index, item in enumerate(settings.paint_buffer_objects, 1)
            if index in painted
            and item.object is not None
            and item.object.name in view_objects
        ]
        if not parts:
            raise PaintBufferError("None of the paint is on the objects that were sent")

        filled = _fill_empty_tiles(context, target, [obj for obj, _ in parts])
        with context.temp_override(**_find_view3d(context)):
            project_paint(bpy.context, parts, view_image, paint, target)

        message = f"Projected paint onto {target.name}"
        if len(parts) > 1:
            message += f" on {len(parts)} objects"
        if filled:
            message += f", filling empty tiles {', '.join(map(str, filled))}"
        return message


# Projection


def _uses_image(obj, image):
    return any(
        node.type == "TEX_IMAGE" and node.image == image
        for slot in obj.material_slots
        if slot.material is not None and slot.material.node_tree is not None
        for node in slot.material.node_tree.nodes
    )


def _uv_tiles(obj):
    """Numbers of the UDIM tiles the object's active UV map touches."""
    layer = obj.data.uv_layers.active
    if layer is None or len(layer.uv) == 0:
        return set()
    uv = np.empty(len(layer.uv) * 2, dtype=np.float32)
    layer.uv.foreach_get("vector", uv)
    column, row = np.floor(uv.reshape(-1, 2)).astype(int).T
    valid = (column >= 0) & (column < 10) & (row >= 0)
    return set((1001 + column[valid] + 10 * row[valid]).tolist())


def _fill_empty_tiles(context, image, objects):
    """Give the tiles the objects use a transparent pixel buffer if they have none.

    Blender skips tiles without pixels when painting. Returns the numbers of the filled tiles.
    """
    if image.source != "TILED":
        return []
    used = set().union(*(_uv_tiles(obj) for obj in objects))
    empty = [t for t in image.tiles if t.number in used and t.size[0] == 0]
    if not empty:
        return []
    width, height = next((t.size for t in image.tiles if t.size[0] > 0), (1024, 1024))
    is_float = image.is_float
    active = image.tiles.active
    numbers = [tile.number for tile in empty]
    with context.temp_override(edit_image=image):
        for number in numbers:
            image.tiles.active = image.tiles.get(number)
            bpy.ops.image.tile_fill(
                color=(0.0, 0.0, 0.0, 0.0),
                generated_type="BLANK",
                width=width,
                height=height,
                float=is_float,
                alpha=True,
            )
    if active is not None:
        image.tiles.active = image.tiles.get(active.number)
    return numbers


def project_paint(context, parts, view_image, paint, target):
    """Project the paint onto the target image, through each object in turn.

    `parts` pairs each object with the mask of the paint pixels meant for it. Blender only
    projects onto the active object. Must run with a 3D viewport context.
    """
    view_layer = context.view_layer
    active = view_layer.objects.active
    mode = active.mode if active is not None else "OBJECT"
    if mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    image_paint = context.scene.tool_settings.image_paint
    with _preserved(image_paint, "mode"):
        canvas = image_paint.canvas
        try:
            image_paint.mode = "IMAGE"
            image_paint.canvas = target
            for obj, mask in parts:
                view_image.pixels.foreach_set((paint * mask[..., None]).ravel())
                view_image.update()
                view_layer.objects.active = obj
                # Projecting outside texture paint mode crashes Blender
                bpy.ops.object.mode_set(mode="TEXTURE_PAINT")
                try:
                    bpy.ops.paint.project_image(image=view_image.name)
                finally:
                    bpy.ops.object.mode_set(mode="OBJECT")
        finally:
            image_paint.canvas = canvas
            if active is not None:
                view_layer.objects.active = active
                if mode != "OBJECT":
                    bpy.ops.object.mode_set(mode=mode)


def _draw_add_menu(self, context):
    if context.space_data.tree_type == "ShaderNodeTree":
        self.layout.operator(NINO_OT_add_paint_buffer_node.bl_idname, icon="BRUSH_DATA")


def register():
    bpy.types.NODE_MT_add.append(_draw_add_menu)


def unregister():
    bpy.types.NODE_MT_add.remove(_draw_add_menu)


classes = (
    NINO_OT_add_paint_buffer_node,
    NINO_OT_paint_buffer_send,
    NINO_OT_paint_buffer_apply,
)
