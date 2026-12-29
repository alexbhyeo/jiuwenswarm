# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runs inside Blender: pictures of a motion (``-- job.json``).

The job lists shots: ``{"file", "frame", "view", "focus", "scale"}``. The camera
turns with the character, so ``front`` always shows the face. ``fixed`` keeps the
camera in the room instead (for a preview film). A pair is always seen from the room.
"""

import json
import math
import sys

import bpy
from mathutils import Matrix, Vector

VIEWS = {"front": (0, -1, 0.12), "three-quarter": (0.7, -1, 0.2), "left": (1, 0, 0.1), "right": (-1, 0, 0.1), "back": (0, 1, 0.15)}
FOCUS = {"body": (None, 1.45), "feet": ("floor", 0.55), "left_hand": ("LeftHand", 0.34), "right_hand": ("RightHand", 0.34),
         "hands": ("Spine1", 0.6), "face": ("Head", 0.6), "waist": ("Hips", 0.6)}


def main():
    with open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8") as f:
        job = json.load(f)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=job["model"])
    scene = bpy.context.scene
    rig = next(o for o in scene.objects if o.type == "ARMATURE")
    bone = lambda name: rig.pose.bones["mixamorig:" + name]
    rest = {n: rig.matrix_world @ rig.data.bones["mixamorig:" + n].head_local for n in ("LeftUpLeg", "RightUpLeg")}
    meshes = [o for o in scene.objects if o.type == "MESH" and o.vertex_groups]
    height = max((o.matrix_world @ v.co).z for o in meshes for v in o.data.vertices)
    scene.render.engine = "BLENDER_EEVEE"
    scene.view_settings.view_transform = "Standard"
    scene.render.resolution_x = scene.render.resolution_y = job["size"]
    world = bpy.data.worlds.new("sheet")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs[0].default_value = (0.55, 0.6, 0.67, 1)
    scene.world = world
    sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
    sun.data.energy, sun.rotation_euler = 1.9, (0.8, 0.3, 0.5)
    scene.collection.objects.link(sun)
    bpy.ops.mesh.primitive_plane_add(size=30 * height)
    ground = bpy.data.materials.new("ground")
    ground.use_nodes = True
    ground.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.3, 0.35, 0.42, 1)
    ground.node_tree.nodes["Principled BSDF"].inputs["Roughness"].default_value = 1
    ground.node_tree.nodes["Principled BSDF"].inputs["Specular IOR Level"].default_value = 0
    bpy.context.object.data.materials.append(ground)
    camera = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    camera.data.type, camera.data.clip_end = "ORTHO", 60 * height
    scene.collection.objects.link(camera)
    scene.camera = camera
    partner = rig.pose.bones.get("Partner_mixamorig:Hips")
    side = rest["LeftUpLeg"] - rest["RightUpLeg"]
    for shot in job["shots"]:
        scene.frame_set(shot["frame"])
        d = Vector(VIEWS[shot["view"]])
        spot, scale = FOCUS[shot["focus"]]
        hips = rig.matrix_world @ bone("Hips").head
        fixed = shot.get("fixed") or partner is not None
        if partner is not None:
            hips = (hips + rig.matrix_world @ partner.head) / 2
            scale *= 1.25 if spot is None else 1.5
        if not fixed:
            now = rig.matrix_world @ bone("LeftUpLeg").head - rig.matrix_world @ bone("RightUpLeg").head
            d = Matrix.Rotation(math.atan2(now.y, now.x) - math.atan2(side.y, side.x), 3, "Z") @ d
        if spot is None:
            centre = Vector((0, 0, 0.52 * height)) if fixed else Vector((hips.x, hips.y, 0.52 * height))
        elif spot == "floor":
            centre = Vector((hips.x, hips.y, 0.13 * height))
        else:
            centre = rig.matrix_world @ bone(spot).head
        d.normalize()
        camera.data.ortho_scale = scale * height * shot.get("zoom", 1)
        camera.location = centre + d * 10 * height
        camera.rotation_euler = (-d).to_track_quat("-Z", "Y").to_euler()
        scene.render.filepath = shot["file"]
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
