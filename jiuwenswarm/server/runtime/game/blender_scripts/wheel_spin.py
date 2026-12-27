# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runs inside Blender (``blender -b -P wheel_spin.py -- job.json``).

Ferris wheel spin: measure a generated Ferris wheel model, replace its wheel
with a cleanly built one and make it turn.

1. Measure: the wheel plane (PCA of the upper vertices; the axle is its
   normal and must be roughly horizontal), the hub (circle fit), the rim and
   capsule radii (radial profile) and how many capsules the model shows
   (angular spacing in the capsule band).
2. Remove the old wheel: faces inside the wheel slab, above the base and not
   green/brown (trees stay), sparing the legs just outside the rim below the
   hub.
3. Build the wheel, scaled to the measured size: hub and flanges, crossed
   cable spokes, a double-rim truss and a fork for every capsule. One capsule
   cut from the model is reused for every capsule (shared mesh).
4. Animate: the wheel turns once per ``period`` seconds about the axle; with
   ``level`` each capsule counter-turns so it stays upright.

The script never runs caller code; ``game_item_blender.py`` writes the job.

Job keys:
    input: GLB path. outputs: one GLB path. result: JSON path.
    spin: capsules (0 = as in the model), period (seconds), level (bool).
"""

import json
import math
import sys
import traceback

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

FPS = 24
KEY_STEPS = 12  # keys per turn; linear interpolation keeps the speed constant

# Wheel proportions relative to the capsule radius (measured on a Singapore
# Flyer model: capsule ring 0.408, outer rim 0.357, mid ring 0.322, inner ring 0.240).
INNER, MID, OUTER = 0.588, 0.789, 0.875
DEPTH = 0.0735        # rim planes at +-DEPTH (axle direction)
FORK = 0.105          # capsule fork arms just outside the capsule
HUB_R, HUB_LEN, FLANGE_R = 0.064, 0.127, 0.113


class SpinError(Exception):
    pass


def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def load_body(path):
    bpy.ops.import_scene.gltf(filepath=path)
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise SpinError("模型里没有网格")
    if any(o.find_armature() for o in meshes) or any(o.type == "ARMATURE" for o in bpy.context.scene.objects):
        raise SpinError("模型已绑定骨骼，请用未绑定的模型")
    bpy.ops.object.select_all(action="DESELECT")
    for o in meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    if len(meshes) > 1:
        bpy.ops.object.join()
    body = bpy.context.view_layer.objects.active
    for o in list(bpy.context.scene.objects):
        if o is not body:
            bpy.data.objects.remove(o, do_unlink=True)
    body.parent = None
    return body


def base_color_image(me):
    for mat in me.materials:
        if not mat or not mat.node_tree:
            continue
        for n in mat.node_tree.nodes:
            if n.type == "BSDF_PRINCIPLED":
                link = n.inputs["Base Color"].links
                if link and link[0].from_node.type == "TEX_IMAGE" and link[0].from_node.image:
                    return link[0].from_node.image
    return None


def face_colors(me):
    """sRGB base colour per face (texel under the face's mean UV); grey when untextured."""
    nf = len(me.polygons)
    img = base_color_image(me)
    if img is None or not me.uv_layers:
        return np.full((nf, 3), 0.8, dtype=np.float32)
    w, h = img.size
    px = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    px = px.reshape(h, w, 4)
    uv = np.empty(len(me.loops) * 2, dtype=np.float32)
    me.uv_layers.active.data.foreach_get("uv", uv)
    uv = uv.reshape(-1, 2)
    starts = np.empty(nf, dtype=np.int64)
    totals = np.empty(nf, dtype=np.int64)
    me.polygons.foreach_get("loop_start", starts)
    me.polygons.foreach_get("loop_total", totals)
    first3 = starts[:, None] + np.minimum(np.arange(3)[None, :], totals[:, None] - 1)
    fu = uv[first3].mean(1)
    xs = np.clip((fu[:, 0] % 1.0) * (w - 1), 0, w - 1).astype(int)
    ys = np.clip((fu[:, 1] % 1.0) * (h - 1), 0, h - 1).astype(int)
    return px[ys, xs, :3]


def measure(co):
    """Wheel frame and sizes from vertex positions (N x 3, world, Z up)."""
    z = co[:, 2]
    zmin, zmax = float(z.min()), float(z.max())
    height = zmax - zmin
    upper = co[z > zmin + 0.55 * height]
    if len(upper) < 500:
        raise SpinError("模型上半部分太少，找不到转轮")
    c = upper.mean(0)
    _, _, vt = np.linalg.svd(upper - c, full_matrices=False)
    axis = vt[2]
    if abs(axis[2]) > 0.35:
        raise SpinError("没有找到竖直的转轮（转轮面不是竖直的）")
    axis[2] = 0.0
    axis /= np.linalg.norm(axis)
    side = np.cross(np.array([0.0, 0.0, 1.0]), axis)
    side /= np.linalg.norm(side)
    up = np.array([0.0, 0.0, 1.0])

    u = (co - c) @ axis
    s = (co - c) @ side
    u0 = float(np.median(u[z > zmin + 0.55 * height]))
    uu = u - u0
    upper_u = np.abs(uu[z > zmin + 0.55 * height])
    slab = float(np.percentile(upper_u, 92)) * 1.05

    sel = (np.abs(uu) < slab) & (z > zmin + 0.3 * height)
    hs, hz = s[sel], z[sel]
    r0 = (hs.max() - hs.min()) / 2
    cs, cz = float((hs.max() + hs.min()) / 2), float(hz.max() - r0)
    radius = r0
    for _ in range(4):
        r = np.hypot(hs - cs, hz - cz)
        band = (r > 0.7 * radius) & (r < 1.15 * radius)
        if band.sum() < 100:
            break
        A = np.c_[2 * hs[band], 2 * hz[band], np.ones(band.sum())]
        b = hs[band] ** 2 + hz[band] ** 2
        cs, cz, k = np.linalg.lstsq(A, b, rcond=None)[0]
        radius = math.sqrt(max(k + cs ** 2 + cz ** 2, 1e-9))
    # second pass on the rim alone: the densest ring is a clean circle
    r = np.hypot(hs - cs, hz - cz)
    rh, re_ = np.histogram(r[(r > 0.5 * radius) & (r < 1.05 * radius)], bins=80, range=(0.5 * radius, 1.05 * radius))
    rim_guess = float(re_[int(np.argmax(rh))])
    for _ in range(4):
        r = np.hypot(hs - cs, hz - cz)
        band = np.abs(r - rim_guess) < 0.035 * radius
        if band.sum() < 100:
            break
        A = np.c_[2 * hs[band], 2 * hz[band], np.ones(band.sum())]
        b = hs[band] ** 2 + hz[band] ** 2
        cs, cz, k = np.linalg.lstsq(A, b, rcond=None)[0]
        rim_guess = math.sqrt(max(k + cs ** 2 + cz ** 2, 1e-9))
    # the hub disc is the densest spot near the centre: mean-shift onto it,
    # ignoring the legs (just outside the rim depth) and anything off the slab
    core = (np.abs(uu) < 0.6 * slab)
    cs2, cz2 = float(cs), float(cz)
    for _ in range(15):
        near = core & (np.hypot(s - cs2, z - cz2) < 0.13 * rim_guess)
        if near.sum() < 50:
            break
        cs2, cz2 = float(np.mean(s[near])), float(np.mean(z[near]))
    if math.hypot(cs2 - cs, cz2 - cz) < 0.15 * rim_guess:
        cs, cz = cs2, cz2
    hub = c + axis * u0 + side * cs
    hub[2] = cz

    rel = co - hub
    U = rel @ axis
    S = rel @ side
    Z = rel[:, 2]
    R = np.hypot(S, Z)
    ANG = np.degrees(np.arctan2(Z, S))
    in_slab = np.abs(U) < slab * 1.35
    above = Z > 0
    r_out = float(np.percentile(R[in_slab & above], 99.5))
    # rim = densest radius in the outer half
    hist, edges = np.histogram(R[in_slab & above & (R > 0.5 * r_out)], bins=60, range=(0.5 * r_out, r_out))
    rim = float(edges[int(np.argmax(hist))])
    return {
        "axis": axis, "side": side, "up": up, "hub": hub, "slab": slab, "r_out": r_out,
        "rim": rim,
        "zmin": zmin, "U": U, "S": S, "Z": Z, "R": R, "ANG": ANG,
    }


def tube(bm, p1, p2, r, seg=6):
    d = p2 - p1
    if d.length < 1e-7:
        return
    q = d.normalized().to_track_quat("Z", "Y")
    m = Matrix.Translation((p1 + p2) / 2) @ q.to_matrix().to_4x4()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=seg, radius1=r, radius2=r, depth=d.length, matrix=m)


def circle(radius, x, n, phase=0.0):
    # local frame: X = axle, Y = side, Z = up, hub at the origin
    return [Vector((x, radius * math.cos(phase + 2 * math.pi * i / n), radius * math.sin(phase + 2 * math.pi * i / n))) for i in range(n)]


def torus(bm, radius, x, r, n=192, m=12):
    grid = []
    for i in range(n):
        a = 2 * math.pi * i / n
        d = Vector((0, math.cos(a), math.sin(a)))
        grid.append([bm.verts.new(Vector((x + r * math.sin(2 * math.pi * j / m), 0, 0)) + d * (radius + r * math.cos(2 * math.pi * j / m))) for j in range(m)])
    for i in range(n):
        for j in range(m):
            bm.faces.new((grid[i][j], grid[(i + 1) % n][j], grid[(i + 1) % n][(j + 1) % m], grid[i][(j + 1) % m]))


def build_wheel(rc, n_caps):
    """Wheel mesh in the local frame, scaled to capsule radius ``rc``."""
    k = rc / 0.408
    depth = DEPTH * rc
    bm = bmesh.new()
    for sx in (-1, 1):
        torus(bm, INNER * rc, sx * depth, 0.0045 * k)
        torus(bm, MID * rc, sx * depth, 0.0065 * k)
        torus(bm, OUTER * rc, sx * depth * 0.85, 0.010 * k)
    bays = 2 * max(n_caps, 12)
    inner = {sx: circle(INNER * rc, sx * depth, bays) for sx in (-1, 1)}
    mid = {sx: circle(MID * rc, sx * depth, bays) for sx in (-1, 1)}
    outer = {sx: circle(OUTER * rc, sx * depth * 0.85, bays) for sx in (-1, 1)}
    for sx in (-1, 1):
        for i in range(bays):
            j = (i + 1) % bays
            tube(bm, inner[sx][i], mid[sx][j if i % 2 == 0 else i], 0.0028 * k)
            tube(bm, inner[sx][i], mid[sx][i], 0.0028 * k)
            tube(bm, mid[sx][i], outer[sx][i], 0.0034 * k)
    for i in range(bays):
        tube(bm, inner[-1][i], inner[1][i], 0.0024 * k)
        tube(bm, mid[-1][i], mid[1][i], 0.0024 * k)
        if i % 2 == 0:
            tube(bm, inner[-1][i], mid[1][(i + 1) % bays], 0.0020 * k)
    tube(bm, Vector((-HUB_LEN * rc / 2, 0, 0)), Vector((HUB_LEN * rc / 2, 0, 0)), HUB_R * rc, seg=24)
    for sx in (-1, 1):
        tube(bm, Vector((sx * 0.088 * rc, 0, 0)), Vector((sx * 0.113 * rc, 0, 0)), FLANGE_R * rc, seg=32)
    spokes = bays
    for sx in (-1, 1):
        fl = circle(0.103 * rc, sx * 0.1 * rc, spokes, phase=(0 if sx < 0 else math.pi / spokes))
        rim = circle(INNER * rc, -sx * depth, spokes, phase=(math.pi / spokes if sx < 0 else 0) + sx * 6 * math.pi / spokes)
        for a, b in zip(fl, rim):
            tube(bm, a, b, 0.0016 * k, seg=5)
    angles = [math.pi / 2 + 2 * math.pi * i / n_caps for i in range(n_caps)] if n_caps else []
    for a in angles:
        d = Vector((0, math.cos(a), math.sin(a)))
        for sx in (-1, 1):
            p_rim = d * OUTER * rc + Vector((sx * depth * 0.85, 0, 0))
            p_pin = d * rc + Vector((sx * FORK * rc, 0, 0))
            tube(bm, p_rim, p_pin, 0.0032 * k)
            tube(bm, p_pin - Vector((sx * 0.01 * rc, 0, 0)), p_pin + Vector((sx * 0.007 * rc, 0, 0)), 0.006 * k, seg=10)
    me = bpy.data.meshes.new("WheelFrame")
    bm.to_mesh(me)
    bm.free()
    for p in me.polygons:
        p.use_smooth = True
    return me, angles


def set_linear(obj):
    act = obj.animation_data.action
    curves = getattr(act, "fcurves", None)
    if curves is None:
        curves = [fc for layer in act.layers for strip in layer.strips for bag in strip.channelbags for fc in bag.fcurves]
    for fc in curves:
        for kp in fc.keyframe_points:
            kp.interpolation = "LINEAR"


def run(job):
    spin = job.get("spin") or {}
    want_caps = int(spin.get("capsules") or 0)
    period = float(spin.get("period") or 20)
    level = spin.get("level", True) is not False

    reset_scene()
    body = load_body(job["input"])
    me = body.data
    n = len(me.vertices)
    co = np.empty(n * 3)
    me.vertices.foreach_get("co", co)
    m = measure(co.reshape(-1, 3))
    axis, side, up, hub = m["axis"], m["side"], m["up"], m["hub"]

    # ---- classify faces in the wheel frame ----------------------------------
    nf = len(me.polygons)
    cen = np.empty(nf * 3)
    me.polygons.foreach_get("center", cen)
    rel = cen.reshape(-1, 3) - hub
    U, S, Z = rel @ axis, rel @ side, rel[:, 2]
    R = np.hypot(S, Z)
    col = face_colors(me)
    mx, mn = col.max(1), col.min(1)
    sat = (mx - mn) / np.maximum(mx, 1e-4)
    green = (col[:, 1] > col[:, 0] * 1.08) & (col[:, 1] > col[:, 2] * 1.08)
    brown = (col[:, 0] > col[:, 1]) & (col[:, 1] > col[:, 2]) & (sat > 0.3) & (mx < 0.55)
    keep_colour = green | brown
    d0, r_out0 = m["slab"], m["r_out"]
    slab_f = np.abs(U) < 1.33 * d0
    rim_f = slab_f & (Z > 0) & (np.abs(R - m["rim"]) < 0.03 * r_out0)
    frame_srgb = np.median(col[rim_f], 0) if rim_f.sum() else np.array([0.85, 0.85, 0.87])
    # capsules: outer-band faces whose colour differs from the frame
    caps_f = slab_f & (R > m["rim"]) & (R < r_out0 * 1.03) & ~keep_colour & (np.linalg.norm(col - frame_srgb, axis=1) > 0.18) & (sat > 0.2)
    upper_caps = caps_f & (Z > 0)
    capsules_model, rc = 0, 0.917 * r_out0
    if upper_caps.sum() > 300:
        rc = float(np.median(R[upper_caps]))
        a_ = np.degrees(np.arctan2(Z[upper_caps], S[upper_caps]))
        ah, _ = np.histogram(a_, bins=360, range=(0, 180))
        spec = np.abs(np.fft.rfft(ah - ah.mean()))
        best_p = 0.0
        for n_ in range(8, 49, 2):  # half circle: a full-circle count N appears at N/2
            if n_ // 2 < len(spec) and spec[n_ // 2] > best_p:
                capsules_model, best_p = n_, float(spec[n_ // 2])
    n_caps = want_caps or capsules_model
    d = m["slab"]
    r_out = m["r_out"]
    leg = (np.abs(S) < 0.07 * r_out) & (Z < 0) & (np.abs(U) > 0.69 * d) & (np.abs(U) < 1.4 * d)
    above_base = Z > -0.92 * r_out
    ring_zone = (np.abs(U) < 1.33 * d) & (R > 0.48 * r_out) & (R < 1.06 * r_out)
    inner_zone = (np.abs(U) < 0.69 * d) & (R <= 0.48 * r_out)
    spoke_zone = (np.abs(U) < 1.33 * d) & (R > 0.13 * r_out) & (R <= 0.48 * r_out)
    kill = above_base & (ring_zone | inner_zone | spoke_zone) & ~leg & ~keep_colour

    # ---- capsule template: the top capsule -------------------------------
    ang = np.degrees(np.arctan2(Z, S))
    half = min(6.5, 0.45 * 360 / max(capsules_model or n_caps or 24, 8))
    # the capsule nearest the top: densest angle among capsule faces between 70 and 110 degrees
    band = caps_f
    ah, ae = np.histogram(ang[band & (ang > 70) & (ang < 110)], bins=40, range=(70, 110))
    top_angle = float(ae[int(np.argmax(np.convolve(ah, np.ones(5) / 5, "same")))] + 0.5) if ah.sum() else 90.0
    near_top = band & (np.abs(ang - top_angle) < half)
    if near_top.sum() > 30:
        lo_r, hi_r = np.percentile(R[near_top], [5, 99.5])
        mid_r = float(np.median(R[near_top]))
        frame_like = (np.linalg.norm(col - frame_srgb, axis=1) < 0.12) | ((sat < 0.15) & (mx > 0.45))
        # frame-coloured faces on the hub side of the capsule are old rim, not capsule
        rim_bits = frame_like & (R < mid_r - 0.25 * (hi_r - lo_r))
        top = (np.abs(U) < 1.33 * d) & ~keep_colour & ~rim_bits & (np.abs(ang - top_angle) < half) & (R > lo_r - 0.004 * r_out) & (R < hi_r + 0.004 * r_out)
    else:
        top = near_top
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    cap_me = None
    if n_caps and top.sum() > 50:
        uvl = bm.loops.layers.uv.active
        cb = bmesh.new()
        cuv = cb.loops.layers.uv.new("UVMap") if uvl else None
        vmap = {}
        for i in np.nonzero(top)[0]:
            f = bm.faces[int(i)]
            vs = []
            for v in f.verts:
                if v.index not in vmap:
                    vmap[v.index] = cb.verts.new(v.co)
                vs.append(vmap[v.index])
            try:
                nfc = cb.faces.new(vs)
            except ValueError:
                continue
            if cuv:
                for a_, b_ in zip(nfc.loops, f.loops):
                    a_[cuv].uv = b_[uvl].uv
        pts = np.array([v.co for v in cb.verts])
        centre = Vector(pts.mean(0))
        rc = float(np.hypot((np.array(centre) - hub) @ side, centre.z - hub[2]))
        # local frame: X axle, Y side, Z up; capsule stays as modelled (upright at the top)
        to_local = Matrix(((*axis, 0), (*side, 0), (*up, 0), (0, 0, 0, 1)))
        bmesh.ops.translate(cb, verts=cb.verts, vec=-centre)
        bmesh.ops.transform(cb, matrix=to_local, verts=cb.verts)
        cap_me = bpy.data.meshes.new("Capsule")
        cb.to_mesh(cap_me)
        cb.free()
        for mat in me.materials:
            cap_me.materials.append(mat)
    elif n_caps:
        n_caps = 0

    removed = int(kill.sum())
    bmesh.ops.delete(bm, geom=[bm.faces[int(i)] for i in np.nonzero(kill)[0]], context="FACES")
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context="VERTS")
    bm.to_mesh(me)
    bm.free()
    body.name = "Structure"

    # frame colour: median of removed light faces (sRGB -> linear)
    light = kill & (sat < 0.25) & (mx > 0.4)
    srgb = np.median(col[light], 0) if light.sum() else np.array([0.88, 0.88, 0.9])
    lin = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
    frame = bpy.data.materials.new("WheelFrame")
    frame.use_nodes = True
    bsdf = frame.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (*[float(c) for c in lin], 1)
    bsdf.inputs["Roughness"].default_value = 0.42
    bsdf.inputs["Metallic"].default_value = 0.15

    wheel_me, angles = build_wheel(rc, n_caps)
    wheel_me.materials.append(frame)

    scene = bpy.context.scene
    basis = Matrix(((axis[0], side[0], up[0], hub[0]), (axis[1], side[1], up[1], hub[1]),
                    (axis[2], side[2], up[2], hub[2]), (0, 0, 0, 1)))
    holder = bpy.data.objects.new("WheelAxle", None)
    holder.matrix_world = basis
    scene.collection.objects.link(holder)
    pivot = bpy.data.objects.new("WheelPivot", None)
    scene.collection.objects.link(pivot)
    pivot.parent = holder
    wheel = bpy.data.objects.new("Wheel", wheel_me)
    scene.collection.objects.link(wheel)
    wheel.parent = pivot
    caps = []
    for i, a in enumerate(angles):
        c = bpy.data.objects.new(f"Capsule_{i:02d}", cap_me)
        scene.collection.objects.link(c)
        c.parent = pivot
        c.location = Vector((0, rc * math.cos(a), rc * math.sin(a)))
        caps.append(c)

    scene.render.fps = FPS
    frames = max(int(round(period * FPS)), 24)
    scene.frame_start, scene.frame_end = 0, frames
    for s_ in range(KEY_STEPS + 1):
        f = frames * s_ / KEY_STEPS
        t = 2 * math.pi * s_ / KEY_STEPS
        pivot.rotation_euler = (t, 0, 0)
        pivot.keyframe_insert("rotation_euler", index=0, frame=f)
        if level:
            for c in caps:
                c.rotation_euler = (-t, 0, 0)
                c.keyframe_insert("rotation_euler", index=0, frame=f)
    set_linear(pivot)
    if level:
        for c in caps:
            set_linear(c)

    tris = sum(len(p.vertices) - 2 for p in me.polygons) + sum(len(p.vertices) - 2 for p in wheel_me.polygons)
    if cap_me:
        tris += len(caps) * sum(len(p.vertices) - 2 for p in cap_me.polygons)
    for o in scene.objects:
        o.select_set(True)
    bpy.ops.export_scene.gltf(filepath=job["outputs"][0], export_format="GLB", export_animations=True,
                              export_yup=True, export_animation_mode="SCENE", export_force_sampling=True,
                              export_frame_step=2)
    return {
        "outputs": [{"path": job["outputs"][0], "triangles": tris}],
        "capsules_model": int(capsules_model),
        "capsules": int(n_caps),
        "hub": [round(float(v), 4) for v in hub],
        "axis": [round(float(v), 4) for v in axis],
        "capsule_radius": round(float(rc), 4),
        "removed_faces": removed,
        "period": period,
        "level": level,
    }


def main():
    job_path = sys.argv[sys.argv.index("--") + 1]
    with open(job_path, encoding="utf-8") as f:
        job = json.load(f)
    try:
        result = {"ok": True, **run(job)}
    except SpinError as exc:
        result = {"ok": False, "error": str(exc)}
    except Exception as exc:  # report, never hang the card
        result = {"ok": False, "error": repr(exc), "trace": traceback.format_exc()}
    with open(job["result"], "w", encoding="utf-8") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main()
