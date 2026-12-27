# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runs inside Blender (``blender -b -P staff_walk.py -- job.json``).

Staff walk: give a rigged two-legged character that holds a staff a looping
walk in which the staff is really used.

1. Read the rig: joints and weights of a Tripo or Mixamo/Meshy skeleton in its
   rest pose. The character is turned to face forward (+Z in glTF).
2. Find the staff: horizontal slices of the mesh are searched for a stack of
   small loops on one straight line that runs from a hand down to the floor.
3. Rebuild the skin: the staff moves as one rigid piece with the fist, and
   arm weights are taken off surfaces that are not the arm (capes, coats).
4. Walk: the staff is planted together with the opposite foot, its tip stays
   on one ground point while the body passes it, then it is lifted forward.
   Legs and the staff arm are solved to those contacts.
5. Measure the deformed mesh. A walk that slips, sinks or tears is refused.

The script never runs caller code; ``game_item_blender.py`` writes the job.

Job keys:
    input: rigged GLB. outputs: one GLB path. result: JSON path.
    staff_walk: hand (auto/left/right), seconds (per two steps),
        stride (half stride as a share of the leg length).
    inspect: true only reports joints and the staff (no output is written).
    fixes: corrections for characters the measurements get wrong. The lab card
        never sends them; the ``staff-walk-rigging`` skill does. Coordinates
        are in the working frame: height 1, feet on z=0, facing -Y, hips at
        x=0, his left side is +X.
        joints: {bone: [x, y, z]}, replacing measured joints.
        staff: {hand, bottom: [x, y, z], top: [x, y, z], radius}.
        weights: [{box: [[x, y, z], [x, y, z]], take: [bones], give: bone}].
        chains: [{name, parent, points: [[x, y, z], ...], boxes, sway, lift, lag}]:
            hanging parts (cape, tail) on bones of their own, swaying in degrees.
"""

import json
import math
import sys
import traceback

import bpy
import numpy as np
from mathutils import Matrix, Vector

FPS = 24
DUTY = 0.62             # share of the cycle a foot or the staff stays on the ground
TAU = 2 * math.pi
MIX = "mixamorig:"
CORE = ["Hips", "Spine", "Spine1", "Spine2", "Neck", "Head"]
LIMBS = ["Shoulder", "Arm", "ForeArm", "Hand", "UpLeg", "Leg", "Foot", "ToeBase"]
BONES = CORE + [side + limb for side in ("Left", "Right") for limb in LIMBS]
PARENT = {
    "Hips": None, "Spine": "Hips", "Spine1": "Spine", "Spine2": "Spine1", "Neck": "Spine2", "Head": "Neck",
    "Shoulder": "Spine2", "Arm": "Shoulder", "ForeArm": "Arm", "Hand": "ForeArm",
    "UpLeg": "Hips", "Leg": "UpLeg", "Foot": "Leg", "ToeBase": "Foot",
}
TRIPO = {
    "Hip": "Hips", "Pelvis": "Hips", "Waist": "Spine", "Spine01": "Spine1", "Spine02": "Spine2",
    "NeckTwist01": "Neck", "Head": "Head",
}
for _short, _side in (("L", "Left"), ("R", "Right")):
    TRIPO.update({
        f"{_short}_Clavicle": f"{_side}Shoulder", f"{_short}_Upperarm": f"{_side}Arm", f"{_short}_Forearm": f"{_side}ForeArm",
        f"{_short}_Hand": f"{_side}Hand", f"{_short}_Thigh": f"{_side}UpLeg", f"{_short}_Calf": f"{_side}Leg",
        f"{_short}_Foot": f"{_side}Foot", f"{_short}_ToeBase": f"{_side}ToeBase",
    })

GRIP = 0.075            # half height of the fist around the palm
SLICE = 0.02            # distance between the slices searched for the staff
PALM_REACH = 0.12       # auto-riggers put the wrist up to this far from the staff

# Limits of the measured checks, as shares of the character's height (stretch: ratio).
MAX_STAFF_SLIP = 0.006
MAX_FOOT_SLIP = 0.012
MAX_SINK = 0.02
MAX_EDGE_STRETCH = 3.5
MAX_LIMB_STRETCH = 1.08


class StaffWalkError(Exception):
    """A character this card cannot handle; the text is shown on the card."""


def in_boxes(p, boxes):
    inside = np.zeros(len(p), dtype=bool)
    for low, high in boxes:
        low, high = np.minimum(low, high), np.maximum(low, high)
        inside |= ((p >= low) & (p <= high)).all(1)
    return inside


def parent_of(name):
    for side in ("Left", "Right"):
        if name.startswith(side):
            parent = PARENT[name[len(side):]]
            return parent if parent in CORE else side + parent
    return PARENT[name]


# ---------------------------------------------------------------------------
# 1. the source rig
# ---------------------------------------------------------------------------
def canonical(bone):
    """Name of the nearest known bone at or above ``bone`` (fingers count as the hand)."""
    while bone is not None:
        name = bone.name.split(":", 1)[1] if bone.name.startswith("mixamorig") and ":" in bone.name else None
        if name in BONES:
            return name
        if bone.name in TRIPO:
            return TRIPO[bone.name]
        bone = bone.parent
    return None


def load_rig(path):
    """Import the model; returns the joined mesh, joints (name -> Vector) and weights per known bone."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=path)
    scene = bpy.context.scene
    armature = next((o for o in scene.objects if o.type == "ARMATURE"), None)
    skins = [o for o in scene.objects if o.type == "MESH" and o.vertex_groups]
    if armature is None or not skins:
        raise StaffWalkError("模型没有骨骼，请先做「自动绑定」或「Meshy 绑定」再连到这张卡片")
    armature.data.pose_position = "REST"
    bpy.context.view_layer.update()
    joints, mapping = {}, {}
    for bone in armature.data.bones:
        name = canonical(bone)
        mapping[bone.name] = name
        if name and name not in joints:
            joints[name] = armature.matrix_world @ bone.head_local
    optional = ("Spine1", "Spine2", "Neck")
    needed = [b for b in BONES if b not in optional and not b.endswith(("ToeBase", "Shoulder"))]
    if any(b not in joints for b in needed):
        raise StaffWalkError("骨架不是完整的双足人形，这张卡片只支持有双臂双腿的角色")
    bpy.ops.object.select_all(action="DESELECT")
    for obj in skins:
        obj.data.transform(obj.matrix_world)
        obj.parent = None
        obj.matrix_world = Matrix()
        obj.modifiers.clear()
        obj.select_set(True)
    bpy.context.view_layer.objects.active = skins[0]
    if len(skins) > 1:
        bpy.ops.object.join()
    body = bpy.context.view_layer.objects.active
    weights = np.zeros((len(body.data.vertices), len(BONES)))
    column = [BONES.index(mapping[g.name]) if mapping.get(g.name) else -1 for g in body.vertex_groups]
    for v in body.data.vertices:
        for g in v.groups:
            if column[g.group] >= 0:
                weights[v.index, column[g.group]] += g.weight
    body.vertex_groups.clear()
    for obj in list(scene.objects):
        if obj is not body:
            bpy.data.objects.remove(obj, do_unlink=True)
    for action in list(bpy.data.actions):
        bpy.data.actions.remove(action)
    return body, joints, weights


def fill_joints(j):
    """Rigs without a second spine joint, neck, clavicle or toes get one in between."""
    j.setdefault("Spine1", j["Spine"].lerp(j["Head"], 0.33))
    j.setdefault("Spine2", j["Spine"].lerp(j["Head"], 0.6))
    j.setdefault("Neck", j["Spine2"].lerp(j["Head"], 0.6))
    for side in ("Left", "Right"):
        j.setdefault(side + "Shoulder", j["Spine2"].lerp(j[side + "Arm"], 0.35))
        j.setdefault(side + "ToeBase", j[side + "Foot"] + Vector((0, -0.06, -0.6 * j[side + "Foot"].z)))


def check_fit(j):
    """Auto-riggers sometimes put a skeleton sideways or cross the hands; refuse those."""
    ok = all(j[s + "UpLeg"].z > j[s + "Leg"].z > j[s + "Foot"].z > -0.05 for s in ("Left", "Right"))
    ok = ok and j["Head"].z > j["Spine2"].z > j["Hips"].z
    ok = ok and all(j["Left" + b].x > j["Right" + b].x + 0.01 for b in ("Arm", "ForeArm", "Hand", "UpLeg", "Leg", "Foot"))
    forward = sum(j[s + "ToeBase"].y - j[s + "Foot"].y for s in ("Left", "Right"))
    if not ok or forward > 0.01:
        raise StaffWalkError("骨架和模型对不上（左右手交叉或朝向不对）。请先用「模型清理」把模型转到正面，再重新绑定")


def face_forward(body, joints, corrected):
    """Turn to face -Y, stand on z=0, scale to height 1. Returns the joints and the original height."""
    left = joints["LeftUpLeg"] - joints["RightUpLeg"] + joints["LeftArm"] - joints["RightArm"]
    left.z = 0
    if left.length < 1e-6:
        raise StaffWalkError("骨架左右重叠，绑定可能不正确，请重新绑定")
    turn = Matrix.Rotation(-math.atan2(left.y, left.x), 4, "Z")
    n = len(body.data.vertices)
    co = np.empty(n * 3)
    body.data.vertices.foreach_get("co", co)
    z = co.reshape(-1, 3)[:, 2]
    low, height = float(z.min()), float(np.ptp(z))
    if height < 1e-6:
        raise StaffWalkError("模型没有高度")
    hips = turn @ joints["Hips"]
    fit = Matrix.Scale(1 / height, 4) @ Matrix.Translation((-hips.x, 0, -low)) @ turn
    body.data.transform(fit)
    body.data.update()
    joints = {k: fit @ v for k, v in joints.items()}
    for name, spot in (corrected or {}).items():
        if name not in BONES:
            raise StaffWalkError(f"未知的关节 {name}")
        joints[name] = Vector(spot)
    fill_joints(joints)
    check_fit(joints)
    return joints, height


# ---------------------------------------------------------------------------
# 2. the welded surface and the staff
# ---------------------------------------------------------------------------
class Surface:
    """The mesh with split vertices welded: points, triangles and neighbours."""

    def __init__(self, me):
        n = len(me.vertices)
        co = np.empty(n * 3)
        me.vertices.foreach_get("co", co)
        self.raw = co.reshape(-1, 3)
        self.p, inv = np.unique(self.raw.round(5), axis=0, return_inverse=True)
        self.inv = inv.ravel()                      # mesh vertex -> welded point
        self.first = np.zeros(len(self.p), dtype=np.int64)
        self.first[self.inv[::-1]] = np.arange(n)[::-1]   # welded point -> one of its mesh vertices
        me.calc_loop_triangles()
        tri = np.empty(len(me.loop_triangles) * 3, dtype=np.int64)
        me.loop_triangles.foreach_get("vertices", tri)
        self.f = self.inv[tri].reshape(-1, 3)
        e = np.concatenate([self.f[:, [0, 1]], self.f[:, [1, 2]], self.f[:, [2, 0]]])
        e = np.unique(np.sort(e, 1), axis=0)
        self.e = e[e[:, 0] != e[:, 1]]
        self.i, self.j = np.r_[self.e[:, 0], self.e[:, 1]], np.r_[self.e[:, 1], self.e[:, 0]]
        self.deg = np.maximum(np.bincount(self.i, minlength=len(self.p)), 1)

    def blur(self, w):
        """Mean of the neighbours, per column."""
        return np.stack([np.bincount(self.i, w[self.j, k], len(self.p)) for k in range(w.shape[1])], 1) / self.deg[:, None]

    def flood(self, seed, allowed):
        """Points connected to ``seed`` through ``allowed`` points."""
        reached = seed & allowed
        while True:
            grown = reached.copy()
            grown[self.j[reached[self.i]]] = True
            grown &= allowed
            if grown.sum() == reached.sum():
                return reached
            reached = grown

    def loops_at(self, z):
        """Outlines of the horizontal slice at ``z``: list of (centre, size)."""
        h = self.p[self.f][:, :, 2] - z
        cut = (h.min(1) < 0) & (h.max(1) >= 0)
        points, links = {}, []
        for tri, d in zip(self.f[cut], h[cut]):
            ends = []
            for a, b in ((0, 1), (1, 2), (2, 0)):
                if (d[a] < 0) != (d[b] < 0):
                    key = (min(tri[a], tri[b]), max(tri[a], tri[b]))
                    if key not in points:
                        points[key] = self.p[tri[a]] + (self.p[tri[b]] - self.p[tri[a]]) * (d[a] / (d[a] - d[b]))
                    ends.append(key)
            if len(ends) == 2:
                links.append(ends)
        root = {k: k for k in points}

        def find(k):
            while root[k] != k:
                root[k] = root[root[k]]
                k = root[k]
            return k

        for a, b in links:
            root[find(a)] = find(b)
        groups = {}
        for k in points:
            groups.setdefault(find(k), []).append(points[k])
        loops = []
        for pts in groups.values():
            pts = np.array(pts)
            low, high = pts.min(0), pts.max(0)
            loops.append(((low + high) / 2, float(np.hypot(*(high - low)[:2]))))
        return loops


def near_segment(p, a, b):
    """Distance of points to the segment a-b, and the position along it (0..1)."""
    a, b = np.array(a), np.array(b)
    u = b - a
    t = np.clip((p - a) @ u / max(u @ u, 1e-12), 0, 1)
    return np.linalg.norm(p - a - t[:, None] * u, axis=1), t


def near_line(p, origin, d):
    """Distance of points to a line, and the position along it."""
    t = (p - origin) @ d
    return np.linalg.norm(p - origin - t[:, None] * d, axis=1), t


def find_staff(surface, joints, hand):
    """The straight rod with the most slices through a hand. Returns a dict or None."""
    levels = np.arange(0.015, 0.97, SLICE)
    shins = [(joints[s + a], joints[s + b]) for s in ("Left", "Right") for a, b in (("UpLeg", "Leg"), ("Leg", "Foot"), ("Foot", "ToeBase"))]
    small = []
    for k, z in enumerate(levels):
        for centre, size in surface.loops_at(float(z)):
            if size < 0.10 and min(near_segment(centre[None], a, b)[0][0] for a, b in shins) > 0.035:
                small.append((k, *centre, size))
    small = np.array(small).reshape(-1, 5)
    best = None
    for side in ("Left", "Right") if hand == "auto" else (hand.capitalize(),):
        wrist, elbow = np.array(joints[side + "Hand"]), np.array(joints[side + "ForeArm"])
        palm = wrist + (wrist - elbow) / max(np.linalg.norm(wrist - elbow), 1e-6) * 0.045
        pool = small[np.linalg.norm(small[:, 1:3] - palm[:2], axis=1) < 0.45]
        for a in range(len(pool)):
            for b in range(a + 1, len(pool)):
                if pool[b, 0] - pool[a, 0] < 3:
                    continue
                d = pool[b, 1:4] - pool[a, 1:4]
                d /= np.linalg.norm(d)
                if d[2] < 0.7 or near_line(palm[None], pool[a, 1:4], d)[0][0] > PALM_REACH:
                    continue
                on = near_line(pool[:, 1:4], pool[a, 1:4], d)[0] < 0.012
                rows = np.unique(pool[on, 0]).astype(int)
                below = rows[levels[rows] < palm[2]]
                if len(below) < 3:
                    continue
                lowest = float(levels[below[0]])
                expected = max(1, round((palm[2] - 0.05 - lowest) / SLICE))
                if len(below) / expected < 0.6:       # gaps: scattered bits, not one rod
                    continue
                if best is None or len(rows) > best["score"]:
                    best = {"score": len(rows), "side": side, "palm": palm, "points": pool[on, 1:4], "sizes": pool[on, 4], "lowest": lowest}
    if best is None:
        return None
    # refine the axis on the thin loops only (ornaments and grips are wider)
    middle = float(np.median(best["sizes"]))
    thin = best["points"][best["sizes"] < middle * 1.4]
    centre = thin.mean(0)
    _, _, vt = np.linalg.svd(thin - centre, full_matrices=False)
    d = vt[0] * (1 if vt[0][2] > 0 else -1)
    origin = centre - d * (centre[2] / d[2])
    best.update(axis=d, origin=origin, radius=max(middle / 2 / math.sqrt(2), 0.004), palm_t=float((best["palm"] - origin) @ d))
    return best


def given_staff(joints, fix):
    """The staff from a correction instead of the search."""
    bottom, top = np.array(fix["bottom"], dtype=float), np.array(fix["top"], dtype=float)
    side = str(fix.get("hand") or "right").capitalize()
    d = (top - bottom) / max(np.linalg.norm(top - bottom), 1e-6)
    if side not in ("Left", "Right") or d[2] < 0.5:
        raise StaffWalkError("手杖修正无效：hand 只能是 left / right，top 要在 bottom 上方")
    wrist, elbow = np.array(joints[side + "Hand"]), np.array(joints[side + "ForeArm"])
    palm = wrist + (wrist - elbow) / max(np.linalg.norm(wrist - elbow), 1e-6) * 0.045
    origin = bottom - d * (bottom[2] / d[2])
    return {"side": side, "palm": palm, "points": np.stack([bottom, top]), "lowest": float(bottom[2]), "axis": d, "origin": origin,
            "radius": float(fix.get("radius") or 0.015), "palm_t": float((palm - origin) @ d)}


def staff_mask(surface, staff):
    """Points of the staff with its ornaments, without the fist; also their distance to the axis."""
    r, t = near_line(surface.p, staff["origin"], staff["axis"])
    fist = np.abs(t - staff["palm_t"]) < GRIP
    rod = r < staff["radius"] * 1.25
    # both ends of the rod, and a separate head (spear point, lantern) sitting on its axis
    top = float(((staff["points"] - staff["origin"]) @ staff["axis"]).max())
    core = (r < staff["radius"] * 1.5) & ~fist & (t > -0.05) & (t < top + 0.15)
    reach = 0.22
    grown = surface.flood(core, np.where(fist, rod, r < reach))
    # a staff that touches the body floods into it: keep to the bare rod then
    leaked = bool(grown.mean() > 0.3 or (r[grown] > reach * 0.97).any())
    if leaked:
        grown = surface.flood(core, np.where(fist, rod, r < staff["radius"] * 2.2))
    if grown.sum() < 6:
        raise StaffWalkError("找到了手杖，但没法把它和身体分开")
    staff.update(tip_t=float(t[grown].min()), leaked=leaked)
    return grown, r


# ---------------------------------------------------------------------------
# 3. weights and skeleton
# ---------------------------------------------------------------------------
def arm_thickness(p, elbow, wrist, skip):
    """Radius of the forearm: the nearest surface in each direction around its middle."""
    dist, t = near_segment(p, elbow, wrist)
    ring = (t > 0.25) & (t < 0.75) & ~skip
    axis = np.array((wrist - elbow).normalized())
    ref = np.cross(axis, (0, 0, 1.0))
    ref /= max(np.linalg.norm(ref), 1e-6)
    rel = p[ring] - np.array(elbow)
    sector = ((np.arctan2(rel @ np.cross(axis, ref), rel @ ref) + math.pi) / TAU * 8).astype(int) % 8
    nearest = [dist[ring][sector == k].min() for k in range(8) if (sector == k).any()]
    return float(np.clip(np.median(nearest) if nearest else 0.04, 0.02, 0.07))


def trunk_share(z, joints):
    """How much Hips, Spine, Spine1 and Spine2 carry a surface that hangs at height ``z``."""
    names = ["Hips", "Spine", "Spine1", "Spine2"]
    level = np.maximum.accumulate([joints[n].z + 1e-4 * k for k, n in enumerate(names)])
    return names, np.stack([np.interp(z, level, np.eye(4)[k]) for k in range(4)], 1)


def chain_weights(w, col, p, chain, free):
    """Hand a hanging part over to its own bones, fading in along the first one."""
    points = [np.array(q, dtype=float) for q in chain["points"]]
    mine = in_boxes(p, chain["boxes"]) & free
    if not mine.any():
        raise StaffWalkError(f"链条 {chain['name']} 的 boxes 里没有顶点")
    dist, spot = [], []
    for k in range(len(points) - 1):
        d, t = near_segment(p, points[k], points[k + 1])
        dist.append(d)
        spot.append(k + t)
    along = np.array(spot)[np.argmin(dist, 0), np.arange(len(p))]      # 0 at the root, one per bone
    take = np.where(mine, np.clip(along / 0.7, 0, 1), 0)
    w *= (1 - take)[:, None]
    knots = np.arange(len(points) - 1) + 0.5
    for k in range(len(points) - 1):
        w[:, col[f"{chain['name']}{k + 1}"]] += take * np.interp(along, knots, np.eye(len(knots))[k])


def rebuild_weights(surface, joints, source, staff, on_staff, staff_r, fixes, extra):
    """The rig's own weights, with the staff made rigid and arm weights kept on the arms."""
    p = surface.p
    col = {name: k for k, name in enumerate(BONES + extra + ["Staff"])}
    w = np.c_[source[surface.first], np.zeros((len(p), len(extra) + 1))]
    w[w.sum(1) < 1e-6, col["Spine"]] = 1
    names, share = trunk_share(p[:, 2], joints)
    for side in ("Left", "Right"):
        shoulder, elbow, wrist = joints[side + "Arm"], joints[side + "ForeArm"], joints[side + "Hand"]
        thick = arm_thickness(p, elbow, wrist, on_staff) * 1.6
        d1, d2 = near_segment(p, shoulder, elbow)[0], near_segment(p, elbow, wrist)[0]
        d3 = near_segment(p, wrist, wrist + (wrist - elbow).normalized() * 0.12)[0]
        zone = (np.minimum(d1, d2) < thick) | (d3 < max(thick, 0.085))
        arm = surface.flood((np.minimum(d2, d3) < thick) & ~on_staff, zone & ~on_staff)
        # the weight fades over the skin next to the arm (armpit, collar) and is gone on a cape behind it
        keep = arm.astype(float)[:, None]
        for _ in range(9):
            keep = np.maximum(keep, 0.86 * np.where(on_staff[:, None], 0, surface.blur(keep)))
        keep = np.clip(keep[:, 0] * 1.25, 0, 1)
        cols = [col[side + x] for x in ("Arm", "ForeArm", "Hand")]
        lost = (w[:, cols] * (1 - keep)[:, None]).sum(1)
        w[:, cols] *= keep[:, None]
        for k, name in enumerate(names):
            w[:, col[name]] += lost * share[:, k]
    for fix in fixes.get("weights") or []:
        if fix["give"] not in col or any(b not in col for b in fix["take"]):
            raise StaffWalkError("权重修正里有未知的骨骼名")
        area, taken = in_boxes(p, [fix["box"]]), [col[b] for b in fix["take"]]
        w[area, col[fix["give"]]] += w[np.ix_(area, taken)].sum(1)
        w[np.ix_(area, [c for c in taken if c != col[fix["give"]]])] = 0
    limbs = [col[side + x] for side in ("Left", "Right") for x in ("Arm", "ForeArm", "Hand", "Leg", "Foot", "ToeBase")]
    for chain in fixes.get("chains") or []:
        chain_weights(w, col, p, chain, (w[:, limbs].sum(1) < 0.5) & ~on_staff)
    # the hand closes around the staff as one piece
    _, t = near_line(p, staff["origin"], staff["axis"])
    grip = (np.abs(t - staff["palm_t"]) < GRIP) & (staff_r < staff["radius"] + 0.03) & ~on_staff
    w[grip | on_staff] = 0
    w[grip, col[staff["side"] + "Hand"]] = 1
    w[on_staff, col["Staff"]] = 1
    w /= w.sum(1, keepdims=True)
    pinned, fixed = on_staff | grip, w.copy()
    for _ in range(8):
        w = 0.5 * w + 0.5 * surface.blur(w)
        w[pinned] = fixed[pinned]
        w[~on_staff, col["Staff"]] = 0
        w /= np.maximum(w.sum(1, keepdims=True), 1e-9)
    fourth = np.sort(w, 1)[:, -4][:, None]
    w[w < np.maximum(fourth, 0.004)] = 0
    return w / w.sum(1, keepdims=True)


def build_armature(body, surface, joints, weights, staff, height, chains):
    """A Mixamo-named skeleton plus staff and chain bones, at the model's original size."""
    links = {}                                       # chain bone -> (parent, end point)
    for chain in chains:
        for k, end in enumerate(chain["points"][1:]):
            links[f"{chain['name']}{k + 1}"] = (chain["parent"] if k == 0 else f"{chain['name']}{k}", Vector(end))
    names = BONES + list(links) + ["Staff"]
    label = {n: MIX + n if n in BONES else n for n in names}
    data = bpy.data.armatures.new("StaffWalkRig")
    rig = bpy.data.objects.new("StaffWalkRig", data)
    bpy.context.scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    follow = {"Hips": "Spine", "Spine": "Spine1", "Spine1": "Spine2", "Spine2": "Neck", "Neck": "Head"}
    for side in ("Left", "Right"):
        for a, b in (("Shoulder", "Arm"), ("Arm", "ForeArm"), ("ForeArm", "Hand"), ("UpLeg", "Leg"), ("Leg", "Foot"), ("Foot", "ToeBase")):
            follow[side + a] = side + b
    for name in names:
        head = Vector(joints[name])
        if name in follow and (joints[follow[name]] - head).length > 0.004:
            tail = Vector(joints[follow[name]])
        elif name in links:
            tail = links[name][1]
        elif name.endswith("Hand"):
            tail = head + (head - joints[name.replace("Hand", "ForeArm")]).normalized() * 0.07
        elif name.endswith("ToeBase"):
            tail = head + Vector((0, -0.04, 0))
        elif name == "Staff":
            tail = head + Vector(staff["axis"]) * 0.2
        else:
            tail = head + Vector((0, 0, 0.15 if name == "Head" else 0.03))
        bone = data.edit_bones.new(label[name])
        bone.head, bone.tail = head * height, tail * height
    for name in names:
        parent = staff["side"] + "Hand" if name == "Staff" else links[name][0] if name in links else parent_of(name)
        if parent:
            data.edit_bones[label[name]].parent = data.edit_bones[label[parent]]
    bpy.ops.object.mode_set(mode="OBJECT")
    body.data.transform(Matrix.Scale(height, 4))
    body.parent = rig
    full = weights[surface.inv]
    for k, name in enumerate(names):
        group = body.vertex_groups.new(name=label[name])
        for i in np.nonzero(full[:, k])[0]:
            group.add([int(i)], float(full[i, k]), "REPLACE")
    body.modifiers.new("Armature", "ARMATURE").object = rig
    return rig


# ---------------------------------------------------------------------------
# 4. the walk
# ---------------------------------------------------------------------------
def rot(deg, axis):
    return Matrix.Rotation(math.radians(deg), 4, axis)


def about(point, matrix):
    return Matrix.Translation(point) @ matrix @ Matrix.Translation(-point)


def ease(a, b, x):
    t = min(max((x - a) / (b - a), 0), 1)
    return t * t * (3 - 2 * t)


def travel(phase, half):
    """Ground path of a contact: constant speed while down, a smooth return in the air. -> (y, lift 0..1)"""
    phase %= 1
    if phase <= DUTY:
        return -half + 2 * half * phase / DUTY, 0.0
    u = (phase - DUTY) / (1 - DUTY)
    v = 2 * half / DUTY * (1 - DUTY)
    y = half * (2 * u ** 3 - 3 * u ** 2 + 1) + v * (u ** 3 - 2 * u ** 2 + u)
    y += -half * (-2 * u ** 3 + 3 * u ** 2) + v * (u ** 3 - u ** 2)
    return y, math.sin(math.pi * u) ** 1.5


def limb_frame(direction, pole):
    x = direction.normalized()
    y = pole - x * pole.dot(x)
    y = y.normalized() if y.length > 1e-6 else x.orthogonal().normalized()
    return Matrix((x, y, x.cross(y))).transposed()


def solve_limb(s0, e0, w0, s1, w1, turn, default_pole):
    """Two-bone limb from rest joints to posed ends; returns both bone moves and the stretch used."""
    l1, l2 = (e0 - s0).length, (w0 - e0).length
    line = (w0 - s0).normalized()
    pole = (e0 - s0) - line * (e0 - s0).dot(line)
    if pole.length < 0.02 * (l1 + l2) or pole.dot(default_pole) < 0:
        pole = default_pole - line * default_pole.dot(line)
    pole.normalize()
    posed_pole = turn @ pole
    reach = w1 - s1
    stretch = max(1.0, reach.length / ((l1 + l2) * 0.999))
    a, b = l1 * stretch, l2 * stretch
    d = max(reach.length, abs(a - b) + 1e-4)
    cos = min(1, max(-1, (a * a + d * d - b * b) / (2 * a * d)))
    u = reach.normalized()
    side = posed_pole - u * posed_pole.dot(u)
    side = side.normalized() if side.length > 1e-6 else u.orthogonal().normalized()
    e1 = s1 + u * (a * cos) + side * (a * math.sqrt(1 - cos * cos))

    def move(h0, t0, h1, t1):
        spin = limb_frame(t1 - h1, posed_pole) @ limb_frame(t0 - h0, pole).transposed()
        return Matrix.Translation(h1) @ spin.to_4x4() @ Matrix.Translation(-h0)

    return move(s0, e0, s1, e1), move(e0, w0, e1, w1), stretch


class Walker:
    """The walk as rest-to-posed matrices; phase 0 is the staff landing with the opposite foot."""

    def __init__(self, joints, staff, soles, stride, chains):
        self.j = joints
        self.chains = chains
        self.staff_side = staff["side"]
        self.free_side = "Left" if self.staff_side == "Right" else "Right"
        self.sg = 1 if self.staff_side == "Right" else -1     # +1: his right hand (-X) holds the staff
        self.soles = soles
        self.leg = sum((joints[s + "UpLeg"] - joints[s + "Leg"]).length + (joints[s + "Leg"] - joints[s + "Foot"]).length
                       for s in ("Left", "Right")) / 2
        self.half = stride * self.leg
        self.k = self.leg / 0.235                              # motion sizes were tuned on this leg length
        self.drop = 0.0
        self.stretch = {"leg": 1.0, "arm": 1.0}
        axis, origin = Vector(staff["axis"]), Vector(staff["origin"])
        self.tip0 = origin + axis * staff["tip_t"]
        self.grip0 = origin + axis * staff["palm_t"]
        self.axis0 = axis
        # the tip lands under the hand with the staff's own lean (at most 15 degrees), clear of the foot
        lean = min(axis.angle(Vector((0, 0, 1))), math.radians(15))
        flat = Vector((axis.x, axis.y, 0))
        flat = flat.normalized() if flat.length > 1e-6 else flat
        length = staff["palm_t"] - staff["tip_t"]
        self.spot = self.grip0 - (flat * math.sin(lean) + Vector((0, 0, math.cos(lean)))) * length
        clear = soles[self.staff_side]["outer"] + staff["radius"] + 0.012
        self.spot.x = -self.sg * max(-self.sg * self.spot.x, clear)
        self.spot.z = 0.004
        # an arm held out sideways is lowered part of the way
        arm = joints[self.free_side + "Hand"] - joints[self.free_side + "Arm"]
        below = math.degrees(math.asin(max(-1, min(1, -arm.normalized().z))))
        self.lower = min(25.0, max(0.0, 50 - below) * 0.5)

    def pose(self, ph):
        j, k, sg, out = self.j, self.k, self.sg, {}
        c1, st = math.cos(TAU * ph), math.cos(TAU * (ph - DUTY / 2))
        bob = -(0.013 * k + self.drop) - 0.006 * k * math.cos(2 * TAU * (ph - 0.06))
        out["Hips"] = Matrix.Translation((0.012 * k * sg * st, 0, bob)) @ about(
            j["Hips"], rot(-4 * sg * c1, "Z") @ rot(1.8 * sg * st, "Y") @ rot(1.5, "X"))
        last = "Hips"
        for name in ("Spine", "Spine1", "Spine2"):
            out[name] = out[last] @ about(j[name], rot(3 * sg * c1, "Z") @ rot(-0.6 * sg * st, "Y") @ rot(0.4, "X"))
            last = name
        chest = out["Spine2"]
        out["Neck"] = chest @ about(j["Neck"], rot(-2.2 * sg * c1, "Z") @ rot(-0.6 * sg * st, "Y"))
        nod = -2 + 1.4 * math.cos(2 * TAU * (ph - 0.14))
        out["Head"] = out["Neck"] @ about(j["Head"], rot(-2.2 * sg * c1, "Z") @ rot(-0.5 * sg * st, "Y") @ rot(nod, "X"))
        self._step(out, self.free_side, ph % 1)
        self._step(out, self.staff_side, (ph + 0.5) % 1)
        self._staff_arm(out, chest, ph, c1)
        self._free_arm(out, chest, ph, c1)
        for chain in self.chains:
            self._hang(out, chain, ph)
        return out

    def _hang(self, out, chain, ph):
        count, last = len(chain["points"]) - 1, chain["parent"]
        sway, lift, lag = float(chain.get("sway", 6)), float(chain.get("lift", 3)), float(chain.get("lag", 0.1))
        down = abs(chain["points"][-1][2] - chain["points"][0][2]) > abs(chain["points"][-1][1] - chain["points"][0][1])
        for k in range(count):
            name, late = f"{chain['name']}{k + 1}", lag * (k + 1)
            part = (k + 1) / count
            side = sway * part * math.sin(TAU * (ph - late))            # a cape swings about Y, a tail about Z
            back = lift / count + 0.5 * lift * part * math.sin(2 * TAU * (ph - late))
            out[name] = out[last] @ about(self.j[name], rot(side, "Y" if down else "Z") @ rot(back, "X"))
            last = name

    def _step(self, out, side, f):
        j, sole = self.j, self.soles[side]
        y, lift = travel(f, self.half)
        toe = 9 * (1 - ease(0, 0.10, f)) if f < DUTY else 9 * ease(0.80, 1, f)
        heel = 15 * ease(0.44, DUTY, f) if f < DUTY else 15 * (1 - ease(DUTY, 0.82, f))
        x = j[side + "Foot"].x
        foot = Matrix.Translation((0, y, 0.17 * self.leg * lift)) @ about(Vector((x, sole["front"], 0)), rot(heel, "X"))
        foot = foot @ about(Vector((x, sole["back"], 0)), rot(-toe, "X"))
        hips = out["Hips"]
        upper, lower, used = solve_limb(j[side + "UpLeg"], j[side + "Leg"], j[side + "Foot"], hips @ j[side + "UpLeg"],
                                        foot @ j[side + "Foot"], hips.to_3x3(), Vector((0, -1, 0)))
        self.stretch["leg"] = max(self.stretch["leg"], used)
        out[side + "UpLeg"], out[side + "Leg"], out[side + "Foot"], out[side + "ToeBase"] = upper, lower, foot, foot

    def _staff_arm(self, out, chest, ph, c1):
        j, side = self.j, self.staff_side
        y, lift = travel(ph, self.half)
        tip = self.spot + Vector((0, y, 0.145 * self.leg * lift))
        want = chest @ self.grip0 + Vector((0, 0.28 * y, 0.058 * self.leg * lift))
        lean = self.axis0.rotation_difference((want - tip).normalized())
        staff = Matrix.Translation(tip) @ lean.to_matrix().to_4x4() @ Matrix.Translation(-self.tip0)
        out["Staff"] = out[side + "Hand"] = staff
        wrist = staff @ j[side + "Hand"]
        pull = wrist - chest @ j[side + "Hand"]
        out[side + "Shoulder"] = Matrix.Translation(pull * 0.30) @ chest @ about(j[side + "Shoulder"], rot(2.5 * self.sg * c1, "Z"))
        upper, lower, used = solve_limb(j[side + "Arm"], j[side + "ForeArm"], j[side + "Hand"], out[side + "Shoulder"] @ j[side + "Arm"],
                                        wrist, chest.to_3x3(), Vector((0, 1, -0.2)))
        self.stretch["arm"] = max(self.stretch["arm"], used)
        out[side + "Arm"], out[side + "ForeArm"] = upper, lower

    def _free_arm(self, out, chest, ph, c1):
        j, side, sg = self.j, self.free_side, self.sg
        out[side + "Shoulder"] = chest @ about(j[side + "Shoulder"], rot(2 * sg * c1, "Z"))
        along = (j[side + "Hand"] - j[side + "Arm"]).normalized()
        hinge = along.cross(Vector((0, -1, 0))).normalized()   # turning about it swings the arm forward
        swing = Matrix.Rotation(math.radians(-10 * c1 + 2), 4, hinge)
        out[side + "Arm"] = out[side + "Shoulder"] @ about(j[side + "Arm"], swing @ rot(sg * self.lower, "Y"))
        bend = Matrix.Rotation(math.radians(7 - 6 * math.cos(TAU * (ph - 0.06))), 4, hinge)
        out[side + "ForeArm"] = out[side + "Arm"] @ about(j[side + "ForeArm"], bend)
        relax = Matrix.Rotation(math.radians(-5 * math.cos(TAU * (ph - 0.12))), 4, hinge)
        out[side + "Hand"] = out[side + "ForeArm"] @ about(j[side + "Hand"], relax)

    def settle(self):
        """Lower the hips just enough for both legs to reach every contact."""
        for _ in range(40):
            self.stretch = {"leg": 1.0, "arm": 1.0}
            for f in range(24):
                self.pose(f / 24)
            if self.stretch["leg"] <= 1.0005:
                return
            self.drop += 0.02 * self.leg


def animate(rig, walker, height, frames):
    rig.animation_data_create()
    rig.animation_data.action = bpy.data.actions.new("walk")
    plain = {b.name: b.name.split(":")[-1] for b in rig.data.bones}
    rest = {plain[b.name]: b.matrix_local.copy() for b in rig.data.bones}
    parent = {plain[b.name]: plain[b.parent.name] if b.parent else None for b in rig.data.bones}
    for m in rest.values():
        m.translation /= height
    last = {}
    for f in range(frames + 1):
        moves = walker.pose((f % frames) / frames)
        for pb in rig.pose.bones:
            name = plain[pb.name]
            above = moves[parent[name]].inverted() if parent[name] else Matrix()
            loc, q, _ = (rest[name].inverted() @ above @ moves[name] @ rest[name]).decompose()
            if name in last and q.dot(last[name]) < 0:
                q = -q
            last[name] = q
            pb.rotation_mode = "QUATERNION"
            pb.location, pb.rotation_quaternion = loc * height, q
            pb.keyframe_insert("location", frame=f)
            pb.keyframe_insert("rotation_quaternion", frame=f)


# ---------------------------------------------------------------------------
# 5. measured checks
# ---------------------------------------------------------------------------
def sole_of(surface, weights, side):
    """Front, back, outer edge and height of the foot's flat underside."""
    cols = [BONES.index(side + "Foot"), BONES.index(side + "ToeBase")]
    mine = weights[:, cols].sum(1) > 0.6
    if mine.sum() < 4:
        raise StaffWalkError("脚部没有绑定到骨骼，请重新绑定")
    p = surface.p[mine]
    floor = float(p[:, 2].min())
    flat = p[p[:, 2] < floor + 0.02]
    points = np.nonzero(mine & (surface.p[:, 2] < floor + 0.02))[0]
    middle = (flat[:, 1].min() + flat[:, 1].max()) / 2
    centre = points[np.abs(surface.p[points, 1] - middle) < 0.04]
    return {"front": float(flat[:, 1].min()), "back": float(flat[:, 1].max()), "outer": float(np.abs(flat[:, 0]).max()),
            "points": centre if len(centre) else points}


def slip(points, frames, speed, offset, start, stop):
    """How far a planted contact strays from the ground moving under it."""
    rows = [(points[f], (f / frames + offset) % 1) for f in range(frames)]
    rows = [(p, ph) for p, ph in rows if start <= ph <= stop]
    p = np.array([a for a, _ in rows])
    drift = p[:, 1] - speed * frames * np.array([b for _, b in rows])
    return float(max(np.ptp(drift), np.ptp(p[:, 0]), np.ptp(p[:, 2])))


def measure_walk(body, surface, walker, staff, on_staff, height, frames):
    """Slip, sink and stretch of the deformed mesh, in shares of the character's height."""
    _, t = near_line(surface.p, staff["origin"], staff["axis"])
    spots = {"staff": np.nonzero(on_staff & (t < staff["tip_t"] + 0.012))[0]}
    spots.update({side: walker.soles[side]["points"] for side in ("Left", "Right")})
    e = surface.e
    rest = np.linalg.norm(surface.p[e[:, 0]] - surface.p[e[:, 1]], axis=1)
    big = rest > 0.003
    path = {k: [] for k in spots}
    stretch, lowest, start = 0.0, 0.0, None
    for f in range(frames + 1):
        bpy.context.scene.frame_set(f)
        posed = body.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        q = np.empty(len(posed.vertices) * 3)
        posed.vertices.foreach_get("co", q)
        q = q.reshape(-1, 3)[surface.first] / height
        start = q if start is None else start
        for k, idx in spots.items():
            path[k].append(q[idx].mean(0))
        lowest = min(lowest, float(q[:, 2].min()))
        now = np.linalg.norm(q[e[:, 0]] - q[e[:, 1]], axis=1)[big] / rest[big]
        stretch = max(stretch, float(np.percentile(now, 99.9)))
    speed = 2 * walker.half / (DUTY * frames)
    report = {
        "staff_slip": slip(path["staff"], frames, speed, 0, 0, DUTY),
        "foot_slip": max(slip(path[walker.free_side], frames, speed, 0, 0.11, 0.44),
                         slip(path[walker.staff_side], frames, speed, 0.5, 0.11, 0.44)),
        "sink": -lowest,
        "edge_stretch": stretch,
        "arm_stretch": walker.stretch["arm"],
        "leg_stretch": walker.stretch["leg"],
        "loop_gap": float(np.abs(q - start).max()),
    }
    report = {k: round(v, 4) for k, v in report.items()}
    checks = [
        (report["staff_slip"] <= MAX_STAFF_SLIP, "手杖着地时打滑"),
        (report["foot_slip"] <= MAX_FOOT_SLIP, "脚底打滑"),
        (report["sink"] <= MAX_SINK, "身体穿到地面以下"),
        (report["edge_stretch"] <= MAX_EDGE_STRETCH, "表面被拉扯变形"),
        (max(report["arm_stretch"], report["leg_stretch"]) <= MAX_LIMB_STRETCH, "手臂或腿够不到位置"),
        (report["loop_gap"] <= 0.002, "动作首尾接不上"),
    ]
    return report, [text for ok, text in checks if not ok]


def check_chains(chains):
    """Names of the chain bones, after checking the chains make sense."""
    names = []
    for chain in chains:
        ok = str(chain.get("name") or "").isalpha() and chain.get("parent") in BONES and len(chain.get("points") or []) >= 2 and chain.get("boxes")
        fresh = [f"{chain.get('name')}{k + 1}" for k in range(len(chain.get("points") or []) - 1)]
        if not ok or set(fresh) & set(names + BONES + ["Staff"]):
            raise StaffWalkError("链条修正无效：需要字母名称（不重复）、已有的 parent 骨骼、至少两个 points 和 boxes")
        names += fresh
    return names


def describe(surface, joints, staff, height):
    """What the measurements see, in the working frame."""
    spot = lambda v: [round(float(c), 3) for c in v]
    found = None
    if staff is not None:
        t = (staff["points"] - staff["origin"]) @ staff["axis"]
        found = {"hand": staff["side"].lower(), "bottom": spot(staff["origin"] + staff["axis"] * t.min()),
                 "top": spot(staff["origin"] + staff["axis"] * t.max()), "radius": round(staff["radius"], 4)}
    return {"outputs": [], "height": round(height, 4), "joints": {k: spot(v) for k, v in joints.items()}, "staff": found,
            "bounds": [spot(surface.p.min(0)), spot(surface.p.max(0))]}


def run(job):
    options = job.get("staff_walk") or {}
    hand = str(options.get("hand") or "auto").lower()
    seconds = float(options.get("seconds") or 1.25)
    stride = float(options.get("stride") or 0.36)
    fixes = job.get("fixes") or {}
    chains = fixes.get("chains") or []

    body, joints, source = load_rig(job["input"])
    joints, height = face_forward(body, joints, fixes.get("joints"))
    surface = Surface(body.data)
    staff = given_staff(joints, fixes["staff"]) if fixes.get("staff") else find_staff(surface, joints, hand)
    if job.get("inspect"):
        return describe(surface, joints, staff, height)
    if staff is None:
        raise StaffWalkError("没有找到握在手里、一直伸到地面附近的手杖（短刀、扳手等短道具不适用）；也可以换一只手再试")
    if staff["lowest"] > 0.16:
        raise StaffWalkError("手里的道具太短，够不到地面，没法当手杖用")
    on_staff, staff_r = staff_mask(surface, staff)
    extra = check_chains(chains)
    weights = rebuild_weights(surface, joints, source, staff, on_staff, staff_r, fixes, extra)
    for chain in chains:
        joints.update({f"{chain['name']}{k + 1}": Vector(q) for k, q in enumerate(chain["points"][:-1])})
    joints["Staff"] = Vector(staff["origin"] + staff["axis"] * staff["palm_t"])
    soles = {side: sole_of(surface, weights, side) for side in ("Left", "Right")}
    rig = build_armature(body, surface, joints, weights, staff, height, chains)

    frames = max(int(round(seconds * FPS)), 12)
    scene = bpy.context.scene
    scene.render.fps = FPS
    scene.frame_start, scene.frame_end = 0, frames
    walker = Walker(joints, staff, soles, stride, chains)
    walker.settle()
    animate(rig, walker, height, frames)
    qa, faults = measure_walk(body, surface, walker, staff, on_staff, height, frames)
    if faults:
        raise StaffWalkError("行走检查没有通过：" + "、".join(faults) + f"（{json.dumps(qa)}）")
    scene.frame_set(0)
    for obj in scene.objects:
        obj.select_set(True)
    bpy.ops.export_scene.gltf(filepath=job["outputs"][0], export_format="GLB", export_yup=True, export_animations=True,
                              export_force_sampling=True, export_frame_step=1, export_optimize_animation_size=False)
    return {
        "outputs": [{"path": job["outputs"][0], "triangles": len(surface.f)}],
        "hand": staff["side"].lower(),
        "seconds": frames / FPS,
        "stride": stride,
        "speed": round(2 * walker.half / (DUTY * frames / FPS), 3),
        "staff_points": int(on_staff.sum()),
        "staff_touches_body": staff["leaked"],
        "qa": qa,
    }


def main():
    with open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8") as f:
        job = json.load(f)
    try:
        result = {"ok": True, **run(job)}
    except StaffWalkError as exc:
        result = {"ok": False, "error": str(exc)}
    except Exception as exc:  # report, never hang the card
        result = {"ok": False, "error": repr(exc), "trace": traceback.format_exc()}
    with open(job["result"], "w", encoding="utf-8") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main()
