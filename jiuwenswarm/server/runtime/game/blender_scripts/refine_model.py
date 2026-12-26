# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runs inside Blender (``blender -b -P refine_model.py -- job.json``).

The job file is written by ``game_item_blender.py``; this script only does
the fixed operations below and writes a result file. It is never imported
by the server (``bpy`` only exists inside Blender).

Job keys:
    op: ``cleanup``.
    input: GLB path.
    outputs: GLB paths to write (one).
    result: JSON path for the result.
    cleanup: height (m, 0 keeps), rotate_deg, ground, center, repair.
"""

import json
import math
import sys
import traceback

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

# Fragments smaller than this share of a mesh's faces are dropped by repair.
LOOSE_PART_RATIO = 0.002
# Vertices closer than this share of the model's size are merged by repair.
MERGE_DISTANCE_RATIO = 1e-5


def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def import_glb(path):
    bpy.ops.import_scene.gltf(filepath=path)
    for arm in armatures():
        arm.data.pose_position = "REST"


def export_glb(path):
    for arm in armatures():
        arm.data.pose_position = "POSE"
    bpy.ops.export_scene.gltf(filepath=path, export_format="GLB", export_animations=True, export_yup=True)


def meshes():
    return [o for o in bpy.context.scene.objects if o.type == "MESH"]


def armatures():
    return [o for o in bpy.context.scene.objects if o.type == "ARMATURE"]


def triangle_count():
    total = 0
    for obj in meshes():
        obj.data.calc_loop_triangles()
        total += len(obj.data.loop_triangles)
    return total


def world_bounds():
    depsgraph = bpy.context.evaluated_depsgraph_get()
    chunks = []
    for obj in meshes():
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        co = np.empty(len(mesh.vertices) * 3, dtype=np.float64)
        mesh.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        mat = np.array(evaluated.matrix_world, dtype=np.float64)
        chunks.append(co @ mat[:3, :3].T + mat[:3, 3])
        evaluated.to_mesh_clear()
    points = np.vstack(chunks) if chunks else np.empty((0, 3))
    if len(points) == 0:
        raise RuntimeError("no mesh in model")
    return Vector(points.min(axis=0).tolist()), Vector(points.max(axis=0).tolist())


def repair_mesh(obj, merge_dist):
    """Merge duplicate vertices, drop tiny loose parts, fix face directions."""
    mesh = obj.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    before = len(bm.verts)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=merge_dist)
    merged = before - len(bm.verts)
    bm.faces.ensure_lookup_table()
    seen = set()
    islands = []
    for face in bm.faces:
        if face.index in seen:
            continue
        stack = [face]
        seen.add(face.index)
        island = []
        while stack:
            current = stack.pop()
            island.append(current)
            for edge in current.edges:
                for other in edge.link_faces:
                    if other.index not in seen:
                        seen.add(other.index)
                        stack.append(other)
        islands.append(island)
    limit = max(1, int(len(bm.faces) * LOOSE_PART_RATIO))
    small = [f for island in islands if len(island) < limit for f in island]
    removed_parts = sum(1 for island in islands if len(island) < limit)
    if small and len(small) < len(bm.faces):
        bmesh.ops.delete(bm, geom=small, context="FACES")
    loose_verts = [v for v in bm.verts if not v.link_faces]
    if loose_verts:
        bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()
    return merged, removed_parts


def cleanup(job):
    settings = job.get("cleanup") or {}
    reset_scene()
    import_glb(job["input"])
    before = triangle_count()
    lo, hi = world_bounds()
    merged = 0
    removed_parts = 0
    if settings.get("repair", True):
        merge_dist = max((hi - lo).length * MERGE_DISTANCE_RATIO, 1e-7)
        for obj in meshes():
            m, r = repair_mesh(obj, merge_dist)
            merged += m
            removed_parts += r

    angle = math.radians(float(settings.get("rotate_deg") or 0))
    rot = Matrix.Rotation(angle, 4, "Z")
    lo, hi = world_bounds()
    corners = [rot @ Vector((x, y, z)) for x in (lo.x, hi.x) for y in (lo.y, hi.y) for z in (lo.z, hi.z)]
    size_z = max(c.z for c in corners) - min(c.z for c in corners)
    height = float(settings.get("height") or 0)
    scale = height / size_z if height > 0 and size_z > 1e-9 else 1.0
    base = Matrix.Scale(scale, 4) @ rot
    top_level = [o for o in bpy.context.scene.objects if o.parent is None]
    for obj in top_level:
        obj.matrix_world = base @ obj.matrix_world
    bpy.context.view_layer.update()
    lo, hi = world_bounds()
    offset = Vector((0.0, 0.0, 0.0))
    if settings.get("center", True):
        offset.x = -(lo.x + hi.x) / 2
        offset.y = -(lo.y + hi.y) / 2
    if settings.get("ground", True):
        offset.z = -lo.z
    for obj in top_level:
        obj.matrix_world = Matrix.Translation(offset) @ obj.matrix_world
    bpy.context.view_layer.update()
    # Bake the transform into unrigged meshes so the GLB has clean nodes.
    if not armatures():
        bpy.ops.object.select_all(action="DESELECT")
        for obj in meshes():
            obj.select_set(True)
        if meshes():
            bpy.context.view_layer.objects.active = meshes()[0]
            bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    for obj in meshes():
        try:
            with bpy.context.temp_override(object=obj, active_object=obj, selected_objects=[obj]):
                bpy.ops.object.shade_smooth_by_angle(angle=math.radians(40))
        except (AttributeError, RuntimeError, TypeError):
            pass
    lo, hi = world_bounds()
    export_glb(job["outputs"][0])
    return {
        "outputs": [{
            "path": job["outputs"][0],
            "triangles": triangle_count(),
            "triangles_before": before,
            "merged_vertices": merged,
            "removed_parts": removed_parts,
            "height": round(hi.z - lo.z, 4),
        }],
    }


def main():
    job_path = sys.argv[sys.argv.index("--") + 1]
    with open(job_path, encoding="utf-8") as fh:
        job = json.load(fh)
    try:
        ops = {"cleanup": cleanup}
        result = ops[job["op"]](job)
        result["ok"] = True
    except Exception as exc:  # report every failure through the result file
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-2000:]}
    result["blender_version"] = bpy.app.version_string
    with open(job["result"], "w", encoding="utf-8") as fh:
        json.dump(result, fh)


main()
