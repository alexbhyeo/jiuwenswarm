# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runs inside Blender: tiles for a contact sheet (``-- model.glb folder inspect|walk staff_walk.py``).

``inspect`` shows the rest pose in the staff walk's working frame with a
coordinate grid; ``walk`` shows six moments of the clip from four sides.
"""

import importlib.util
import json
import sys
from pathlib import Path

import bpy
from mathutils import Vector

WIDTH, HEIGHT = 340, 400
VIEWS = {"front": (0, -1, 0), "left side": (1, 0, 0), "three-quarter": (0.7, -1, 0.25), "back": (0, 1, 0), "right side": (-1, 0, 0)}
MOMENTS = 6


def set_up(width, height):
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.view_settings.view_transform = "Standard"
    scene.render.resolution_x, scene.render.resolution_y = width, height
    world = bpy.data.worlds.new("sheet")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs[0].default_value = (0.75, 0.78, 0.82, 1)
    scene.world = world
    sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
    sun.data.energy = 2
    sun.rotation_euler = (0.8, 0.3, 0.5)
    scene.collection.objects.link(sun)
    camera = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    camera.data.type = "ORTHO"
    scene.collection.objects.link(camera)
    scene.camera = camera
    return scene, camera


def shoot(scene, camera, view, centre, scale, path):
    d = Vector(VIEWS[view]).normalized()
    camera.data.ortho_scale = scale
    camera.location = centre + d * scale * 5
    camera.data.clip_end = scale * 20
    camera.rotation_euler = (-d).to_track_quat("-Z", "Y").to_euler()
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)


def grid(view, size, scale):
    """Pixel lines every 0.1 of the character's height, labelled with working-frame coordinates."""
    lines, unit = [], size / scale
    across = {"front": ("x", 1), "back": ("x", -1), "left side": ("y", 1), "right side": ("y", -1)}[view]
    for k in range(0, 11):
        y = size / 2 - (k / 10 - 0.5) * unit
        lines.append({"from": [0, y], "to": [size, y], "at": [2, y], "label": f"z{k / 10:.1f}", "colour": "#7a86ff"})
    for k in range(-6, 7):
        x = size / 2 + across[1] * k / 10 * unit
        if 0 <= x <= size:
            lines.append({"from": [x, 0], "to": [x, size], "at": [x + 2, 2], "label": f"{across[0]}{k / 10:.1f}", "colour": "#e07a7a"})
    return lines


def inspect(model, folder, script):
    spec = importlib.util.spec_from_file_location("staff_walk", script)
    staff_walk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(staff_walk)
    body, joints, _ = staff_walk.load_rig(model)
    staff_walk.face_forward(body, joints, None)
    size, scale = 620, 1.15
    scene, camera = set_up(size, size)
    row = []
    for view in ("front", "left side", "back", "right side"):
        name = f"{view.replace(' ', '_')}.png"
        shoot(scene, camera, view, Vector((0, 0, 0.5)), scale, folder / name)
        row.append({"file": name, "title": view, "grid": grid(view, size, scale)})
    return {"rows": [row[:2], row[2:]], "width": size, "height": size}


def walk(model, folder):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=model)
    scene, camera = set_up(WIDTH, HEIGHT)
    meshes = [o for o in scene.objects if o.type == "MESH" and o.vertex_groups]
    end = max((a.frame_range[1] for a in bpy.data.actions), default=0)
    graph = bpy.context.evaluated_depsgraph_get()
    points = [o.matrix_world @ v.co for o in meshes for v in o.evaluated_get(graph).data.vertices]
    low = Vector([min(p[k] for p in points) for k in range(3)])
    high = Vector([max(p[k] for p in points) for k in range(3)])
    rows = []
    for view in ("front", "left side", "three-quarter", "back"):
        row = []
        for k in range(MOMENTS):
            scene.frame_set(round(end * k / MOMENTS))
            name = f"{view.replace(' ', '_')}_{k}.png"
            shoot(scene, camera, view, (low + high) / 2, (high.z - low.z) * 1.45, folder / name)
            row.append({"file": name, "title": f"{view}  {k + 1}/{MOMENTS}"})
        rows.append(row)
    return {"rows": rows, "width": WIDTH, "height": HEIGHT}


def main():
    model, folder, kind, script = sys.argv[sys.argv.index("--") + 1:][:4]
    folder = Path(folder)
    info = inspect(model, folder, script) if kind == "inspect" else walk(model, folder)
    (folder / "info.json").write_text(json.dumps(info), encoding="utf-8")


if __name__ == "__main__":
    main()
