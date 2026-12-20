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


def _capture_size(region, scale):
    longest = max(region.width, region.height) * scale
    scale *= min(1.0, MAX_CAPTURE_SIZE / longest)
    return int(region.width * scale), int(region.height * scale)


def _capture_layers(context, tree, paint_socket, alpha_socket, background_socket):
    """Capture the reference layers from the current view.

    Returns (view image, current texture pixels, background image or None, wireframe pixels).
    Must run with a 3D viewport context.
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

    wireframe = _render_wireframe(context, view_image)
    return view_image, current, background_image, wireframe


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
    """Send the current view of the active Paint Buffer node to Affinity for painting"""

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

        folder = _buffer_folder(settings)
        os.makedirs(folder, exist_ok=True)

        with context.temp_override(**_find_view3d(context)):
            view_image, current, background_image, wireframe = _capture_layers(
                bpy.context,
                obj.active_material.node_tree,
                paint_socket,
                alpha_socket,
                background_socket,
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
        previous = settings.paint_buffer_view
        if previous is not None:
            bpy.data.images.remove(previous)
        view_image.name = VIEW_IMAGE_NAME
        settings.paint_buffer_view = view_image
        settings.paint_buffer_target = target
        settings.paint_buffer_object = obj

        width, height = view_image.size
        result = affinity.send_layers(folder, width, height, layers)
        return bool(result.get("reused"))


class NINO_OT_paint_buffer_apply(bpy.types.Operator):
    """Project what was painted in Affinity's Paint group onto the image"""

    bl_idname = "nino.paint_buffer_apply"
    bl_label = "Apply from Affinity"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: Context) -> bool:
        settings = context.scene.nino_tools_settings
        return (
            settings.paint_buffer_view is not None
            and settings.paint_buffer_target is not None
            and settings.paint_buffer_object is not None
        )

    def execute(self, context: Context) -> set[OperatorReturnItems]:
        try:
            self._apply(context)
        except (PaintBufferError, affinity.AffinityError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        settings = context.scene.nino_tools_settings
        self.report(
            {"INFO"}, f"Projected paint onto {settings.paint_buffer_target.name}"
        )
        return {"FINISHED"}

    def _apply(self, context):
        settings = context.scene.nino_tools_settings
        view_image = settings.paint_buffer_view
        obj = settings.paint_buffer_object
        if obj.name not in context.view_layer.objects:
            raise PaintBufferError(f"{obj.name} is not in the current view layer")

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

        with context.temp_override(**_find_view3d(context)):
            self._project(bpy.context, obj, view_image, settings.paint_buffer_target)

    @staticmethod
    def _project(context, obj, view_image, target):
        view_layer = context.view_layer
        active = view_layer.objects.active
        if active is not None and active != obj and active.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        view_layer.objects.active = obj
        mode = obj.mode
        image_paint = context.scene.tool_settings.image_paint
        with _preserved(image_paint, "mode"):
            canvas = image_paint.canvas
            try:
                # Projecting outside texture paint mode crashes Blender
                if mode != "TEXTURE_PAINT":
                    bpy.ops.object.mode_set(mode="TEXTURE_PAINT")
                image_paint.mode = "IMAGE"
                image_paint.canvas = target
                bpy.ops.paint.project_image(image=view_image.name)
            finally:
                image_paint.canvas = canvas
                if obj.mode != mode:
                    bpy.ops.object.mode_set(mode=mode)
                if active is not None:
                    view_layer.objects.active = active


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
