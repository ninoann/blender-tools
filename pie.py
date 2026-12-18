"""Viewport shading pie menu, bound to Z in place of Blender's built-in one."""

from bpy.types import Context, Menu, SpaceView3D


def _is_xray_on(context: Context, view: SpaceView3D) -> bool:
    """Whether X-ray is on. The toggle acts on a different setting per mode."""
    in_pose_mode = context.mode == "POSE" or (
        context.mode == "PAINT_WEIGHT" and context.pose_object is not None
    )
    if in_pose_mode:
        return view.overlay.show_xray_bone
    if view.shading.type == "WIREFRAME":
        return view.shading.show_xray_wireframe
    return view.shading.show_xray


class NINO_MT_view_pie(Menu):
    bl_label = "View"
    bl_idname = "NINO_MT_view_pie"

    @classmethod
    def poll(cls, context: Context) -> bool:
        return isinstance(context.space_data, SpaceView3D)

    def draw(self, context: Context) -> None:
        view = context.space_data
        assert isinstance(view, SpaceView3D)
        shading = view.shading
        overlay = view.overlay

        # Blender fills pie slots in this fixed order:
        # left, right, bottom, top, top-left, top-right, bottom-left, bottom-right
        pie = self.layout.menu_pie()
        pie.prop_enum(shading, "type", value="WIREFRAME")
        pie.prop_enum(shading, "type", value="SOLID")
        pie.operator(
            "view3d.toggle_xray",
            text="Toggle X-Ray",
            icon="XRAY",
            depress=_is_xray_on(context, view),
        )
        pie.prop(overlay, "show_overlays", text="Toggle Overlays", icon="OVERLAY")
        pie.prop_enum(shading, "type", value="MATERIAL")
        pie.prop_enum(shading, "type", value="RENDERED")
        pie.prop(
            overlay, "show_wireframes", text="Toggle Wireframe", icon="MOD_WIREFRAME"
        )
        pie.prop(
            overlay,
            "show_face_orientation",
            text="Toggle Face Orientation",
            icon="NORMALS_FACE",
        )


classes = (NINO_MT_view_pie,)
