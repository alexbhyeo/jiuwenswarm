# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runs inside Blender: put two finished motions side by side in one file.

Both clips must last equally long. The result has one skeleton and one clip, so
players that know a single character can show the pair. The first performer keeps
the plain bone names; those of the partner start with ``Partner_``.
"""

import json
import sys
import traceback

import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

FPS = 24
MAX_CROSSING = 10                # touching triangles; feet that meet touch lightly, limbs that cut touch a lot
MARK = "Partner_"


def curves_of(action):
    return action.fcurves if hasattr(action, "fcurves") else action.layers[0].strips[0].channelbag(action.slots[0]).fcurves


def load(path, x, prefix):
    """Import one performer, move it aside and take its curves off."""
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    fresh = [o for o in bpy.data.objects if o not in before]
    armature = next(o for o in fresh if o.type == "ARMATURE")
    meshes = [o for o in fresh if o.type == "MESH" and o.vertex_groups]
    for o in fresh:
        if o.type == "MESH" and o not in meshes:
            bpy.data.objects.remove(o)
    action = armature.animation_data.action
    rows = []
    for curve in curves_of(action):
        points = np.empty(len(curve.keyframe_points) * 2)
        curve.keyframe_points.foreach_get("co", points)
        _, bone, field = curve.data_path.split('"')
        rows.append((prefix + bone, field, curve.array_index, points.reshape(-1, 2)))
    armature.animation_data_clear()
    bpy.data.actions.remove(action)                                        # or it is exported as a second clip
    for bone in armature.pose.bones:
        bone.matrix_basis = Matrix()
    height = max((o.matrix_world @ v.co).z for o in meshes for v in o.data.vertices)
    if prefix:
        for bone in armature.data.bones:
            bone.name = prefix + bone.name
        for o in meshes:
            for group in o.vertex_groups:
                if not group.name.startswith(prefix):
                    group.name = prefix + group.name
    armature.matrix_world = Matrix.Translation((x, 0, 0)) @ armature.matrix_world
    bpy.context.view_layer.update()
    return armature, meshes, rows, height


def merge(one, two):
    """One armature that moves both meshes, wherever they stand."""
    places = [(o, o.matrix_world.copy()) for o in two[1]]
    bpy.ops.object.select_all(action="DESELECT")
    two[0].select_set(True)
    one[0].select_set(True)
    bpy.context.view_layer.objects.active = one[0]
    bpy.ops.object.join()
    for o, place in places:
        o.parent = one[0]
        o.matrix_world = place
        for modifier in o.modifiers:
            if modifier.type == "ARMATURE":
                modifier.object = one[0]
    bpy.context.view_layer.update()
    return one[0]


def write(armature, rows, name):
    armature.animation_data_create()
    action = bpy.data.actions.new(name)
    armature.animation_data.action = action
    for bone in armature.pose.bones:
        bone.rotation_mode = "QUATERNION"
        bone.keyframe_insert("location", frame=0)
        bone.keyframe_insert("rotation_quaternion", frame=0)
    curves = {(c.data_path, c.array_index): c for c in curves_of(action)}
    last = 0
    for bone, field, index, points in rows:
        curve = curves.get((f'pose.bones["{bone}"{field}', index))
        if curve is None:
            if field.endswith("scale"):                                    # scale never moves
                continue
            raise ValueError(f"the movement of {bone} was lost while joining the two; bones: {[b.name for b in armature.pose.bones][-3:]}")
        curve.keyframe_points.add(len(points) - len(curve.keyframe_points))
        curve.keyframe_points.foreach_set("co", points.ravel())
        for point in curve.keyframe_points:
            point.interpolation = "LINEAR"
        curve.update()
        last = max(last, float(points[-1, 0]))
    return round(last)


def between(first, second, last, height):
    """Smallest gap between the two bodies, and the moments in which they cut into each other."""
    closest, crossing = (9.0, 0), []
    for f in range(0, last + 1, 3):
        bpy.context.scene.frame_set(f)
        graph = bpy.context.evaluated_depsgraph_get()
        sides = []
        for meshes in (first, second):
            points, faces = [], []
            for o in meshes:
                shape = o.evaluated_get(graph).data
                shape.calc_loop_triangles()
                start = len(points)
                points += [o.matrix_world @ v.co for v in shape.vertices]
                faces += [tuple(start + i for i in t.vertices) for t in shape.loop_triangles]
            sides.append((points, BVHTree.FromPolygons(points, faces)))
        if len(sides[0][1].overlap(sides[1][1])) > MAX_CROSSING:
            crossing.append(f)
        for points, tree in ((sides[0][0], sides[1][1]), (sides[1][0], sides[0][1])):
            for p in points[::6]:
                hit = tree.find_nearest(p, closest[0])
                if hit[0] is not None and hit[3] < closest[0]:
                    closest = (hit[3], f)
    return closest[0] / height, closest[1], crossing


def run(job):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.render.fps = FPS
    one = load(job["input"], 0, "")
    two = load(job["partner"], job["apart"] * one[3], MARK)
    ends = [max(r[3][-1, 0] for r in side[2]) for side in (one, two)]
    if abs(ends[0] - ends[1]) > 0.5:
        raise ValueError(f"the two motions last {ends[0] / FPS:.2f} and {ends[1] / FPS:.2f} seconds; give them the same tempo and length")
    armature = merge(one, two)
    middle = Vector((job["apart"] * one[3] / 2, 0, 0))
    armature.matrix_world = Matrix.Translation(-middle) @ armature.matrix_world
    last = write(armature, one[2] + two[2], job["clip"])
    scene = bpy.context.scene
    scene.frame_start, scene.frame_end = 0, last
    gap, when, crossing = between(one[1], two[1], last, one[3])
    scene.frame_set(0)
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.export_scene.gltf(filepath=job["outputs"][0], export_format="GLB", export_yup=True, export_animations=True,
                              export_force_sampling=True, export_frame_step=1, export_optimize_animation_size=True)
    beat = lambda f: round(f / job["beat_frames"], 1)
    triangles = sum(len(p.vertices) - 2 for o in one[1] + two[1] for p in o.data.polygons)
    return {"outputs": [{"path": job["outputs"][0], "triangles": triangles}], "clip": job["clip"], "seconds": round(last / FPS, 2),
            "beat_frames": job["beat_frames"], "height": round(one[3], 3), "pair": True, "apart": job["apart"],
            "qa": {"closest": round(gap, 4)}, "where": {"closest": beat(when), "crossing": [beat(f) for f in crossing]},
            "faults": ["the two bodies cut into each other"] if crossing else []}


def main():
    with open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8") as f:
        job = json.load(f)
    try:
        result = {"ok": True, **run(job)}
    except Exception as exc:  # report, never hang the caller
        result = {"ok": False, "error": str(exc) if isinstance(exc, ValueError) else repr(exc), "trace": traceback.format_exc()}
    with open(job["result"], "w", encoding="utf-8") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main()
