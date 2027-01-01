"""Optional Blender host check. Launch only as documented in tools/blender-update.md."""
from pathlib import Path
import sys
import tempfile

import bpy


def verify(names):
    # Never keep RNA handles across open_mainfile.
    a, b = [bpy.data.objects[n] for n in names[:2]]
    assert a.data == b.data
    assert (a.material_slots[0].link, b.material_slots[0].link) == ("OBJECT", "DATA")
    assert (a.active_material.name, b.active_material.name) == (names[3], names[2])
    assert a.active_material.diffuse_color[:] != b.active_material.diffuse_color[:]
    graph = bpy.context.evaluated_depsgraph_get()
    evaluated = a.evaluated_get(graph)
    mesh = evaluated.to_mesh()
    try:
        counts = len(a.data.vertices), len(mesh.vertices), len(b.evaluated_get(graph).data.vertices)
        assert counts == (8, 26, 8), counts
    finally:
        evaluated.to_mesh_clear()
    assert len(a.animation_data.action.slots) == 1
    for frame, value in ((1, 0.0), (11, 2.0)):
        bpy.context.scene.frame_set(frame)
        assert abs(a.location.x - value) < 1e-6 and b.location.x == 3.0


def main():
    required = {"--background", "--factory-startup", "--disable-autoexec", "--offline-mode"}
    if (not __debug__ or not bpy.app.background or bpy.data.filepath
            or not required.issubset(sys.argv[:sys.argv.index("--python")])):
        raise RuntimeError("Expected a new offline factory-startup process with assertions on")
    a = bpy.context.active_object
    assert a.name == "Cube" and a.type == "MESH" and len(a.data.vertices) == 8
    b = a.copy()
    bpy.context.collection.objects.link(b)
    b.location.x += 3.0
    source = bpy.data.materials.new("Source")
    a.data.materials.clear()
    a.data.materials.append(source)
    assert a.material_slots[0].link == b.material_slots[0].link == "DATA"
    tint = source.copy()
    tint.diffuse_color = (0.3, 0.7, 0.2, 1)
    a.material_slots[0].link = "OBJECT"
    a.material_slots[0].material = tint
    names = a.name, b.name, source.name, tint.name
    sub = a.modifiers.new("Single level", "SUBSURF")
    sub.levels = sub.render_levels = 1
    a.keyframe_insert(data_path="location", index=0, frame=1)
    a.location.x += 2.0
    a.keyframe_insert(data_path="location", index=0, frame=11)
    verify(names)
    with tempfile.TemporaryDirectory(prefix="blender-check-") as tmp:
        path = str(Path(tmp) / "shared.blend")
        saved = bpy.ops.wm.save_as_mainfile(filepath=path)
        assert saved == {"FINISHED"}
        opened = bpy.ops.wm.open_mainfile(filepath=path, load_ui=False, use_scripts=False)
        assert opened == {"FINISHED"}
        verify(names)
    print("PASS", bpy.app.version_string, "shared mesh, evaluation, keyframes and reopen")


if __name__ == "__main__":
    main()
