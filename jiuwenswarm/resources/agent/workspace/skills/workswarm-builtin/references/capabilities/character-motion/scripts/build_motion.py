# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runs inside Blender: perform a written movement on any rigged two-legged character.

The movement (``motion``) is described in the character's own proportions, so one
file fits a tall fighter and a round toddler. ``setup`` holds corrections for one
character. The rig is read by the staff walk script (``lib`` in the job).

1. Read the rig, clean the arm weights, free sleeves from the clothes.
2. A long skirt or robe that closes around both legs gets a ring of its own
   bones; a floor that seals it to the ankles is removed and the calves go up
   inside. Capes and tails can be given chains in ``setup``.
3. Feet are planned in the room: each step lands on its beat, then stays put.
   The body follows the feet, arms and legs are solved to their targets.
4. Skirt and chains swing as damped strings that the legs push aside.
5. The deformed mesh is measured. Faults are reported, never hidden.
"""

import importlib.util
import json
import math
import sys
import traceback

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector
from mathutils.bvhtree import BVHTree

FPS = 24
RING = 14                       # chains around a skirt
LEVELS = 3                      # bones in each of them
SIDES = (("Left", 1), ("Right", -1))
ARM_BONES = ("Arm", "ForeArm", "Hand")
LEG_BONES = ("UpLeg", "Leg", "Foot", "ToeBase")
SCALARS = ("dip", "lean", "nod", "turn", "look", "tilt", "shift", "forward")
HAND_REST = {"at": [1.35, 0.05, 0.85], "fingers": [0.15, 0.2, -1], "palm": [-1, 0, 0], "elbow": [0.6, -0.7, -0.2]}

# Limits of the measured checks, as shares of the character's height (stretch: ratio).
MAX_FOOT_SLIP = 0.006
MAX_SINK = 0.02
MAX_EDGE_STRETCH = 4.2          # good-looking motions measure up to 3.8, visible tears start at 5
MAX_LIMB_STRETCH = 1.05
MAX_LOOP_GAP = 0.004
MAX_LEG_SHOW = 0.10             # share of the looked-at frames in which a leg cuts through the skirt

rig = None                      # the staff walk module, loaded by main()


class MotionError(Exception):
    """A motion, setup or character that cannot be used; the text says what to change."""


# ---------------------------------------------------------------------------
# 1. the written movement
# ---------------------------------------------------------------------------
def number(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise MotionError(f"{what} must be a number, not {value!r}")
    return float(value)


def triple(value, what):
    if not isinstance(value, list) or len(value) != 3:
        raise MotionError(f"{what} must be three numbers [out, forward, up]")
    return [number(v, what) for v in value]


def known(entry, allowed, what):
    if not isinstance(entry, dict):
        raise MotionError(f"{what} must be an object with named fields, not {entry!r}")
    extra = sorted(set(entry) - set(allowed))
    if extra:
        raise MotionError(f"{what} has unknown fields {extra}; allowed are {sorted(allowed)}")


def read_key(entry, poses, what):
    """One key with its pose filled in: every scalar, and both hands complete."""
    known(entry, {"at", "pose", "mirror", "left", "right", "palms_together", *SCALARS}, what)
    merged = {}
    if entry.get("pose") is not None:
        if entry["pose"] not in poses:
            raise MotionError(f"{what} uses an unknown pose {entry['pose']!r}")
        merged = json.loads(json.dumps(poses[entry["pose"]]))
    if entry.get("mirror"):
        merged["left"], merged["right"] = merged.get("right") or {}, merged.get("left") or {}
        for name in ("turn", "look", "tilt", "shift"):
            merged[name] = -merged.get(name, 0)
    for name, value in entry.items():
        if name in ("left", "right"):
            known(value, HAND_REST, f"{what}: {name}")
            merged[name] = {**(merged.get(name) or {}), **value}
        elif name not in ("at", "pose", "mirror"):
            merged[name] = value
    key = {name: number(merged.get(name, 0), f"{what}: {name}") for name in SCALARS}
    key["palms_together"] = bool(merged.get("palms_together"))
    for side in ("left", "right"):
        hand = merged.get(side) or {}
        known(hand, HAND_REST, f"{what}: {side}")
        key[side] = {name: triple(hand.get(name, rest), f"{what}: {side}.{name}") for name, rest in HAND_REST.items()}
    return key


def read_motion(motion):
    """Check the whole file before any work is done."""
    known(motion, {"name", "tempo", "length", "loop", "in_place", "bounce", "breath", "weight_shift", "poses", "keys", "steps", "about", "sources"}, "motion")
    tempo, length = number(motion.get("tempo", 100), "tempo"), number(motion.get("length"), "length")
    if not 20 <= tempo <= 300:
        raise MotionError("tempo is in beats per minute, 20 to 300")
    if not 0 < length * 60 / tempo <= 90:
        raise MotionError("length is in beats and may last at most 90 seconds")
    poses = motion.get("poses") or {}
    entries, steps = motion.get("keys") or [], motion.get("steps") or []
    if not isinstance(poses, dict) or not isinstance(entries, list) or not isinstance(steps, list) or any(not isinstance(e, dict) for e in [*poses.values(), *entries, *steps]):
        raise MotionError("poses is an object of named poses; keys and steps are lists of objects")
    for name, pose in poses.items():
        if "at" in pose or "pose" in pose:
            raise MotionError(f"pose {name} must not have at or pose")
        read_key(pose, {}, f"pose {name}")
    keys = [(number(k.get("at"), "key at"), read_key(k, poses, f"key at {k.get('at')}")) for k in entries]
    if not keys:
        raise MotionError("a motion needs at least one key")
    times = [t for t, _ in keys]
    if any(b <= a for a, b in zip(times, times[1:])) or times[0] < 0 or times[-1] > length:
        raise MotionError("keys must be in rising order of at, between 0 and length")
    if times[0] > 0:
        keys.insert(0, (0.0, keys[0][1]))
    loop = bool(motion.get("loop", True))
    if times[-1] < length:
        keys.append((length, keys[0][1] if loop else keys[-1][1]))
    for step in steps:
        if "place" in step:
            known(step, {"place"}, "place step")
            known(step["place"], {"forward", "left", "turn", "about"}, "place")
        else:
            known(step, {"at", "foot", "forward", "out", "turn_out", "lift", "toe_down", "take"}, f"step at {step.get('at')}")
            if step.get("foot") not in ("L", "R") or not 0 <= number(step.get("at"), "step at") <= length:
                raise MotionError(f"step {step} needs foot L or R and at between 0 and length")
    frames = max(round(length * 60 / tempo * FPS), 2)                      # whole frames, so the last one is the first one again
    return {"beat": frames / FPS / length, "length": length, "loop": loop, "in_place": bool(motion.get("in_place")), "keys": keys, "steps": steps,
            "bounce": number(motion.get("bounce", 0), "bounce"), "breath": number(motion.get("breath", 1), "breath"),
            "weight_shift": number(motion.get("weight_shift", 0.35), "weight_shift"), "name": str(motion.get("name") or "Motion")}


# ---------------------------------------------------------------------------
# 2. skin: arms, skirt, chains
# ---------------------------------------------------------------------------
def smooth(u):
    u = np.clip(u, 0, 1)
    return u * u * (3 - 2 * u)


def find_skirt(surface, j):
    """Height of the hem when one outline goes around both legs from the hips to below the knees."""
    knee, ankle = (min(j[s + b].z for s, _ in SIDES) for b in ("Leg", "Foot"))
    hem = None
    apart = abs(j["LeftFoot"].x - j["RightFoot"].x)
    for z in np.arange(j["Hips"].z * 0.85, 0.02, -0.008):
        around = [size for centre, size in surface.loops_at(z) if abs(centre[0]) < 0.05 and size > max(1.7 * apart, 0.2)]
        if not around:
            break
        hem = float(z)
    return hem if hem is not None and hem < knee - 0.15 * (knee - ankle) else None


def split_legs(surface, joints, hem):
    """Triangles of the floor that seals a skirt to the ankles, and the points of both lower legs."""
    corner = surface.p[surface.f]
    normal = np.cross(corner[:, 1] - corner[:, 0], corner[:, 2] - corner[:, 0])
    up = normal[:, 2] / np.maximum(np.linalg.norm(normal, axis=1), 1e-12)
    middle = corner.mean(1)[:, 2]
    soles = surface.p[:, 2] < 0.02
    for tilt, band in ((-0.6, 0.02), (-0.6, 0.035), (-0.3, 0.035), (0.0, 0.045)):
        dead = (up < tilt) & (middle > max(hem - band, 0.022)) & (middle < hem + band)
        root = np.arange(len(surface.p))
        live = surface.f[~dead]
        while True:                                                        # connected parts, by smallest index
            low = root[live].min(1)
            fresh = root.copy()
            for k in range(3):
                np.minimum.at(fresh, live[:, k], low)
            fresh = fresh[fresh]
            if (fresh == root).all():
                break
            root = fresh
        legs = np.isin(root, np.unique(root[soles]))
        if legs.any() and surface.p[legs][:, 2].max() < hem + 0.08:
            return dead, legs
    # not sealed: real legs go up inside, or the feet are fused to the cloth
    reach = np.minimum(*(rig.near_segment(surface.p, joints[s + "Foot"], joints[s + "Leg"])[0] for s, _ in SIDES))
    return np.zeros(len(surface.f), bool), surface.flood(soles, (reach < 0.05) | (surface.p[:, 2] < hem - 0.01))


def open_skirt(body, surface, joints, weights, hem):
    """Cut the floor out and carry open ankles up inside the skirt. Returns per-vertex weights and leg mask."""
    dead, legs = split_legs(surface, joints, hem)
    sealed = bool(dead.any())
    mask = legs[surface.inv]
    if not sealed:
        return weights, mask, sealed
    live = surface.f[~dead]
    edges = np.sort(np.concatenate([live[:, [0, 1]], live[:, [1, 2]], live[:, [2, 0]]]), 1)
    pairs, uses = np.unique(edges, axis=0, return_counts=True)
    rim = pairs[(uses == 1) & legs[pairs].all(1)]
    bm = bmesh.new()
    bm.from_mesh(body.data)
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    origin = bm.verts.layers.int.new("origin")
    for v in bm.verts:
        v[origin] = v.index
    uv = bm.loops.layers.uv.active
    colour = {}
    for face in bm.faces:
        for loop in face.loops:
            if uv and not dead[face.index]:
                colour.setdefault(int(surface.inv[loop.vert.index]), loop[uv].uv.copy())
    material = bm.faces[0].material_index if len(bm.faces) else 0
    bmesh.ops.delete(bm, geom=[f for f in bm.faces if dead[f.index]], context="FACES")
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context="VERTS")
    extra, rows = len(weights), []
    top = 5
    for side, sign in SIDES:
        ring = rim[(surface.p[rim][:, :, 0].mean(1) * sign) > 0]
        if not len(ring):
            continue
        names = np.unique(ring)
        base = surface.p[names]
        centre, wide = base.mean(0), np.linalg.norm(base[:, :2] - base[:, :2].mean(0), axis=1)
        rise = 0.5 * (joints[side + "Leg"].z - centre[2])
        knee = np.array(joints[side + "Leg"])
        layers = []
        for k in range(top + 1):
            t = k / top
            axis = centre + (knee - centre) * np.array([0.5 * t, 0.25 * t, 0]) + np.array([0, 0, rise * t])
            spread = (base[:, :2] - centre[:2]) * (1 + (np.median(wide) / np.maximum(wide, 1e-6) - 1) * min(1, 2 * t))[:, None] * (1 - 0.35 * min(1, 2 * t))
            points = np.c_[axis[:2] + spread, np.where(k == 0, base[:, 2], axis[2])]
            made = {}
            for name, point in zip(names, points):
                v = bm.verts.new(point)
                v[origin] = extra
                rows.append(np.eye(len(rig.BONES))[rig.BONES.index(side + "Leg")])
                extra += 1
                made[int(name)] = v
            layers.append(made)
        for low, high in zip(layers, layers[1:]):
            for a, b in ring:
                a, b = int(a), int(b)
                flat = np.array(low[b].co - low[a].co)
                out = np.cross(flat, (0, 0, 1.0)) @ (np.array(low[a].co) - centre)
                order = (low[a], low[b], high[b], high[a]) if out > 0 else (low[b], low[a], high[a], high[b])
                face = bm.faces.new(order)
                face.smooth, face.material_index = True, material
                for loop in face.loops:
                    if uv and a in colour:
                        loop[uv].uv = colour[a]
    keep = np.array([v[origin] for v in bm.verts])
    bm.to_mesh(body.data)
    bm.free()
    for slot in body.data.materials:                 # the inside of an open skirt can be seen
        if slot:
            slot.use_backface_culling = False
    weights = np.r_[weights, np.array(rows).reshape(-1, weights.shape[1])]
    return weights[keep], np.r_[mask, np.ones(len(rows), bool)][keep], sealed


def clean_arms(surface, j, w, col):
    """Arm weights only on the arms; sleeves wholly on them; elbows bend in a curve."""
    p = surface.p
    w[w.sum(1) < 1e-6, col["Spine"]] = 1
    names, share = rig.trunk_share(p[:, 2], j)
    nothing = np.zeros(len(p), bool)
    for side, _ in SIDES:
        shoulder, elbow, wrist = (j[side + b] for b in ARM_BONES)
        thick = rig.arm_thickness(p, elbow, wrist, nothing) * 1.6
        d1, d2 = rig.near_segment(p, shoulder, elbow)[0], rig.near_segment(p, elbow, wrist)[0]
        d3 = rig.near_segment(p, wrist, wrist + (wrist - elbow).normalized() * 0.12)[0]
        cols = [col[side + b] for b in ARM_BONES]
        fore = w[:, cols[1:]].sum(1)
        hand = w[:, cols[2]] > 0.6                                         # a held tool stays with the hand
        zone = (np.minimum(d1, d2) < thick) | (d3 < max(thick, 0.085)) | hand
        arm = surface.flood(np.minimum(d2, d3) < thick, zone)
        keep = arm.astype(float)[:, None]
        for _ in range(9):
            keep = np.maximum(keep, 0.86 * surface.blur(keep))
        keep = np.clip(keep[:, 0] * 1.25, 0, 1)
        lost = (w[:, cols] * (1 - keep)[:, None]).sum(1)
        w[:, cols] *= keep[:, None]
        for k, name in enumerate(names):
            w[:, col[name]] += lost * share[:, k]
        # the underside of a wide sleeve is often half tied to the skirt next to it
        firm = np.clip((np.minimum(fore, w[:, cols[1:]].sum(1)) - 0.22) / 0.2, 0, 1) * keep
        have = w[:, cols].sum(1)
        want = 1 - (1 - firm) * (1 - have)
        rest = np.ones(w.shape[1], bool)
        rest[cols] = False
        up = (firm > 0) & (have > 1e-6)
        w[np.ix_(up, cols)] *= (want[up] / have[up])[:, None]
        w[np.ix_(up, np.nonzero(rest)[0])] *= ((1 - want[up]) / np.maximum(1 - have[up], 1e-9))[:, None]
        line = np.array((wrist - shoulder).normalized())
        bend = 0.17 * (wrist - shoulder).length
        k = smooth(((p - np.array(elbow)) @ line + bend) / (2 * bend))
        both = w[:, cols[0]] + w[:, cols[1]]
        w[:, cols[0]], w[:, cols[1]] = both * (1 - k), both * k
    return w / np.maximum(w.sum(1, keepdims=True), 1e-9)


def skirt_ring(surface, w, col, legs, j, hem):
    """Rest joints of the skirt chains, and weights that hand the skirt over to them."""
    p = surface.p
    arms = w[:, [col[s + b] for s, _ in SIDES for b in ARM_BONES + ("Shoulder",)]].sum(1)
    top = j["Hips"].z * 0.97
    cloth = surface.flood(~legs & (p[:, 2] < hem + 0.03), ~legs & (p[:, 2] < top) & (arms < 0.5))     # long hair next to it stays out
    middle = p[cloth][:, :2].mean(0)
    angle = np.arctan2(p[:, 1] - middle[1], p[:, 0] - middle[0]) % (2 * math.pi)
    radius = np.hypot(p[:, 0] - middle[0], p[:, 1] - middle[1])
    heights = [top - (top - hem) * k / LEVELS for k in range(LEVELS + 1)]
    rest = np.zeros((RING, LEVELS + 1, 3))
    for i in range(RING):
        a = 2 * math.pi * i / RING
        near = cloth & (np.abs((angle - a + math.pi) % (2 * math.pi) - math.pi) < 0.3)
        last = 0.12
        for k, z in enumerate(heights):
            here = near & (np.abs(p[:, 2] - z) < 0.03)
            last = float(np.median(radius[here])) if here.any() else last
            rest[i, k] = (middle[0] + last * math.cos(a), middle[1] + last * math.sin(a), z)
    names = [f"Skirt{i:02d}_{k}" for i in range(RING) for k in range(LEVELS)]
    thighs = [col[s + b] for s, _ in SIDES for b in LEG_BONES]
    lost = np.where(legs, 0, w[:, thighs].sum(1)) * smooth((j["Hips"].z * 1.06 - p[:, 2]) / 0.05)
    keep = 1 - lost / np.maximum(w[:, thighs].sum(1), 1e-9)
    w[:, thighs] *= keep[:, None]
    w[:, col["Hips"]] += lost
    ring = np.zeros((len(p), len(names)))
    left = np.ones(len(p))
    level = np.zeros((len(p), LEVELS + 1))
    span = (top - hem) / LEVELS
    for k in range(LEVELS):
        t = smooth((heights[k] + (0.10 if k == 0 else 0.25) * span - p[:, 2]) / (0.5 * span))
        level[:, k] = left * (1 - t)
        left = left * t
    level[:, LEVELS] = left
    spot = angle / (2 * math.pi / RING)
    chain = np.floor(spot).astype(int) % RING
    part = smooth(spot - np.floor(spot))
    index = np.arange(len(p))
    for k in range(LEVELS):
        ring[index, chain * LEVELS + k] += level[:, k + 1] * (1 - part)
        ring[index, (chain + 1) % RING * LEVELS + k] += level[:, k + 1] * part
    near = cloth.astype(float)[:, None]
    for _ in range(3):
        near = np.maximum(near, surface.blur(near) > 0)
    free = ~legs & (p[:, 2] < top + 0.02) & (near[:, 0] > 0)
    a = np.where(free, np.clip(arms, 0, 1), 1)
    w = w * (a + (1 - a) * level[:, 0])[:, None]
    return rest, names, np.c_[w, ring * (1 - a)[:, None]]


def skin(body, joints, source, setup):
    """All weights on known, skirt and chain bones. Returns surface, weights, bone names and moving parts."""
    surface = rig.Surface(body.data)
    col = {name: k for k, name in enumerate(rig.BONES)}
    w = clean_arms(surface, joints, source[surface.first].copy(), col)
    for fix in setup.get("weights") or []:
        if fix["give"] not in col or any(b not in col for b in fix["take"]):
            raise MotionError("a weights correction names an unknown bone")
        area = rig.in_boxes(surface.p, [fix["box"]])
        taken = [col[b] for b in fix["take"] if b != fix["give"]]
        w[area, col[fix["give"]]] += w[np.ix_(area, taken)].sum(1)
        w[np.ix_(area, taken)] = 0
    for _ in range(4):
        w = 0.5 * w + 0.5 * surface.blur(w)
    choice = setup.get("skirt", "auto")
    if choice not in ("auto", "on", "off"):
        raise MotionError("setup.skirt is auto, on or off")
    hem = None if choice == "off" else setup.get("hem") or find_skirt(surface, joints)
    if choice == "on" and hem is None:
        raise MotionError("no skirt was found; give the height of its hem as setup.hem")
    hem = None if hem is None else number(hem, "setup.hem")
    names, strings, info = list(rig.BONES), [], {"skirt": hem is not None}
    if hem is not None:
        full, legs, sealed = open_skirt(body, surface, joints, w[surface.inv], hem)
        surface = rig.Surface(body.data)
        w, legs = full[surface.first], legs[surface.first]
        for side, sign in SIDES:                                           # shoe on the foot, bending at the ankle
            mine = legs & (surface.p[:, 0] * sign > 0)
            t = smooth((surface.p[mine, 2] - 0.7 * joints[side + "Foot"].z) / (0.5 * joints[side + "Foot"].z))
            w[mine] = 0
            w[mine, col[side + "Foot"]], w[mine, col[side + "Leg"]] = 1 - t, t
        rest, ring, w = skirt_ring(surface, w, col, legs, joints, hem)
        names += ring
        strings.append({"rest": rest, "parent": "Hips", "names": np.array(ring).reshape(RING, LEVELS), "ring": True})
        info.update(hem=round(hem, 3), floor_removed=sealed, hem_width=round(float(np.ptp(rest[:, -1, 0])), 3))
    col = {name: k for k, name in enumerate(names)}
    chains = setup.get("chains") or []
    for chain in chains:
        points = chain.get("points") or []
        fresh = [f"{chain.get('name')}{k + 1}" for k in range(len(points) - 1)]
        if not str(chain.get("name") or "").isalpha() or chain.get("parent") not in rig.BONES or not fresh or not chain.get("boxes") or set(fresh) & set(names):
            raise MotionError("a chain needs a new name (letters only), a parent bone, at least two points, and boxes")
        w = np.c_[w, np.zeros((len(w), len(fresh)))]
        names += fresh
        col.update({name: len(col) + k for k, name in enumerate(fresh)})
        busy = [col[s + b] for s, _ in SIDES for b in ARM_BONES + LEG_BONES[1:]] + [k for n, k in col.items() if n.startswith("Skirt")]
        rig.chain_weights(w, col, surface.p, chain, w[:, busy].sum(1) < 0.5)
        strings.append({"rest": np.array([points], dtype=float), "parent": chain["parent"], "names": np.array([fresh]), "ring": False,
                        "stiff": number(chain.get("stiff", 1), "chain stiff")})
    fourth = np.sort(w, 1)[:, -4][:, None]
    w[w < np.maximum(fourth, 0.004)] = 0
    return surface, w / w.sum(1, keepdims=True), names, strings, info


def build_armature(body, surface, joints, weights, names, strings, height):
    """Mixamo-named skeleton plus skirt and chain bones, at the model's original size."""
    data = bpy.data.armatures.new("CharacterRig")
    armature = bpy.data.objects.new("CharacterRig", data)
    bpy.context.scene.collection.objects.link(armature)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="EDIT")
    follow = {"Hips": "Spine", "Spine": "Spine1", "Spine1": "Spine2", "Spine2": "Neck", "Neck": "Head"}
    for side, _ in SIDES:
        for a, b in (("Shoulder", "Arm"), ("Arm", "ForeArm"), ("ForeArm", "Hand"), ("UpLeg", "Leg"), ("Leg", "Foot"), ("Foot", "ToeBase")):
            follow[side + a] = side + b
    label = {n: rig.MIX + n if n in rig.BONES else n for n in names}
    ends, parents = {}, {}
    for string in strings:
        for row, joint in zip(string["names"], string["rest"]):
            for k, name in enumerate(row):
                ends[name] = (Vector(joint[k]), Vector(joint[k + 1]))
                parents[name] = string["parent"] if k == 0 else row[k - 1]
    for name in names:
        if name in ends:
            head, tail = ends[name]
        else:
            head, parents[name] = Vector(joints[name]), rig.parent_of(name)
            if name in follow and (joints[follow[name]] - head).length > 0.004:
                tail = Vector(joints[follow[name]])
            elif name.endswith("Hand"):
                tail = head + (head - joints[name.replace("Hand", "ForeArm")]).normalized() * 0.07
            elif name.endswith("ToeBase"):
                tail = head + Vector((0, -0.04, 0))
            else:
                tail = head + Vector((0, 0, 0.15 if name == "Head" else 0.03))
        bone = data.edit_bones.new(label[name])
        bone.head, bone.tail = head * height, tail * height
    for name in names:
        if parents[name]:
            data.edit_bones[label[name]].parent = data.edit_bones[label[parents[name]]]
    bpy.ops.object.mode_set(mode="OBJECT")
    body.data.transform(Matrix.Scale(height, 4))
    body.parent = armature
    full = weights[surface.inv]
    for k, name in enumerate(names):
        group = body.vertex_groups.new(name=label[name])
        for i in np.nonzero(full[:, k])[0]:
            group.add([int(i)], float(full[i, k]), "REPLACE")
    body.modifiers.new("Armature", "ARMATURE").object = armature
    return armature


# ---------------------------------------------------------------------------
# 3. proportions, feet and body
# ---------------------------------------------------------------------------
def turned(angle, v):
    c, s = math.cos(angle), math.sin(angle)
    return np.array([v[0] * c - v[1] * s, v[0] * s + v[1] * c])


class Figure:
    """Lengths of one character, in shares of its height; turns written numbers into places."""

    def __init__(self, surface, weights, joints, names):
        self.j = joints
        p, col = surface.p, {n: k for k, n in enumerate(names)}
        self.leg = float(np.mean([(joints[s + "UpLeg"] - joints[s + "Leg"]).length + (joints[s + "Leg"] - joints[s + "Foot"]).length for s, _ in SIDES]))
        self.arm = float(np.mean([(joints[s + "Arm"] - joints[s + "ForeArm"]).length + (joints[s + "ForeArm"] - joints[s + "Hand"]).length for s, _ in SIDES]))
        self.shoulder = float(np.mean([abs(joints[s + "Arm"].x) for s, _ in SIDES]))
        self.shoulder_y = float(np.mean([joints[s + "Arm"].y for s, _ in SIDES]))
        self.levels = [0.0, joints["Hips"].z, float(np.mean([joints[s + "Arm"].z for s, _ in SIDES])), 1.0]
        self.home, self.sole, self.toe, self.finger, self.palm, self.hand, self.thick = {}, {}, {}, {}, {}, {}, {}
        dominant = weights.argmax(1)
        for side, sign in SIDES:
            foot = np.isin(dominant, [col[side + "Foot"], col[side + "ToeBase"]])
            if foot.sum() < 4:
                raise MotionError(f"no surface is tied to the {side.lower()} foot; rig the model again")
            low = p[foot][:, 2].min()
            flat = foot & (p[:, 2] < low + 0.02)
            self.home[side] = p[flat][:, :2].mean(0)
            self.sole[side] = np.nonzero(flat)[0]
            self.toe[side] = float(p[flat][:, 1].min() - self.home[side][1]) * 0.75
            wrist = np.array(joints[side + "Hand"])
            mine = p[dominant == col[side + "Hand"]]
            along = np.array((joints[side + "Hand"] - joints[side + "ForeArm"]).normalized())
            if len(mine) > 12:
                near = mine[np.linalg.norm(mine - wrist, axis=1) < 0.13]
                far = near[(near - wrist) @ along > 0.015] if len(near) > 12 else near
                if len(far) > 12:
                    middle = far.mean(0) - wrist
                    along = 0.5 * along + 0.5 * middle / max(np.linalg.norm(middle), 1e-6)
                    along /= np.linalg.norm(along)
                    spread = np.linalg.eigh(np.cov((far - far.mean(0)).T))[1][:, 0]
                    inward = np.array([-sign, 0.0, -0.8])
                    normal = spread * (1 if spread @ inward > 0 else -1)
                    if normal @ inward < 0.5:                               # a fist or a tool has no clear flat side
                        normal = inward
                else:
                    normal = np.array([-sign, 0.0, -0.8])
                self.hand[side] = float(np.clip(np.percentile((mine - wrist) @ along, 95), 0.03, 0.11))
            else:
                normal, self.hand[side] = np.array([-sign, 0.0, -0.8]), 0.06
            normal = normal - along * (normal @ along)
            normal /= np.linalg.norm(normal)
            self.finger[side], self.palm[side] = Vector(along), Vector(normal)
            inner = (mine - wrist) @ normal if len(mine) else np.array([0.02])
            self.thick[side] = float(np.clip(np.percentile(inner, 75), 0.004, 0.025))
        self.wrap(p, weights, col)

    def wrap(self, p, weights, col):
        """Largest radius of body and clothes by height and direction, so hands stay outside."""
        arms = weights[:, [col[s + b] for s, _ in SIDES for b in ARM_BONES]].sum(1)
        trunk = (arms < 0.3) & (p[:, 2] > 0.25 * self.levels[1])
        self.axis_y = float(np.median(p[trunk][:, 1]))
        self.shell = np.zeros((51, 24))
        q = p[trunk]
        row = np.clip((q[:, 2] * 50).round().astype(int), 0, 50)
        sector = ((np.arctan2(q[:, 1] - self.axis_y, q[:, 0]) + math.pi) / (2 * math.pi) * 24).astype(int) % 24
        np.maximum.at(self.shell, (row, sector), np.hypot(q[:, 0], q[:, 1] - self.axis_y))
        # a cape or tail far behind must not push the hands away
        self.shell = np.minimum(self.shell, 0.34)
        self.shell = np.maximum(self.shell, 0.5 * (np.roll(self.shell, 1, 0) + np.roll(self.shell, -1, 0)))

    def radius(self, x, y, z):
        a = (math.atan2(y - self.axis_y, x) + math.pi) / (2 * math.pi) * 24 - 0.5
        h = min(max(z * 50, 0), 49.999)
        r, s = int(h), math.floor(a)
        u, v = h - r, a - s
        s = int(s)
        g = lambda i, k: self.shell[i, k % 24]
        return (g(r, s) * (1 - v) + g(r, s + 1) * v) * (1 - u) + (g(r + 1, s) * (1 - v) + g(r + 1, s + 1) * v) * u

    def place(self, side, at):
        """[out, forward, up] in proportions -> a point beside the resting body."""
        sign = 1 if side == "Left" else -1
        out, forward, up = at
        reach = abs(out)
        x = min(reach, 1) * self.shoulder + max(reach - 1, 0) * self.arm
        z = float(np.interp(up, range(4), self.levels)) + max(up - 3, 0) * self.arm + min(up, 0) * self.levels[1]
        return Vector((sign * math.copysign(x, out), self.shoulder_y - forward * self.arm, z))

    def clear(self, side, point, finger):
        """Move a hand straight out until wrist, palm and fingertips are outside the clothes."""
        if point.z > 1.02:
            return point
        for _ in range(2):
            for t in (0.0, 0.5, 1.0):
                q = point + finger * (self.hand[side] * t)
                away = Vector((q.x, q.y - self.axis_y, 0))
                room = self.radius(q.x, q.y, q.z) + 0.014 - away.length
                if room > 0 and away.length > 1e-5:
                    point = point + away.normalized() * room
        return point


class Floor:
    """Foot plan in the room: x, y, lift, heading and toe pitch of each foot over time."""

    def __init__(self, figure, plan, stride):
        self.home, self.beat, unit = figure.home, plan["beat"], figure.leg
        self.at, self.heading = np.zeros(2), 0.0
        self.track = {s: [(0.0, *self.home[s], 0.0, 0.0, 0.0)] for s, _ in SIDES}
        for step in plan["steps"]:
            if "place" in step:
                self.move(step["place"], unit * stride)
                continue
            side, sign = ("Left", 1) if step["foot"] == "L" else ("Right", -1)
            get = lambda name, default=0.0: number(step.get(name, default), f"step {name}")
            local = np.array([self.home[side][0] + sign * get("out") * unit, self.home[side][1] - get("forward") * unit * stride])
            spot = self.at + turned(self.heading, local)
            track, end = self.track[side], step["at"] * self.beat
            if end < track[-1][0] - 1e-6:
                raise MotionError(f"steps of foot {step['foot']} must be in rising order of at")
            start = max(end - max(get("take", 0.7), 0.05) * self.beat, track[-1][0])
            track.append((start, *track[-1][1:]))
            track.append((end, *spot, get("lift") * unit, self.heading + sign * math.radians(get("turn_out")), math.radians(get("toe_down"))))

    def move(self, place, unit):
        turn = math.radians(number(place.get("turn", 0), "place turn"))
        shift = np.array([number(place.get("left", 0), "place left") * unit, -number(place.get("forward", 0), "place forward") * unit])
        spot = self.at + turned(self.heading, shift)
        if place.get("about") in ("L", "R"):                               # that foot keeps its spot while the body turns
            home = self.home["Left" if place["about"] == "L" else "Right"]
            spot = spot + turned(self.heading, home) - turned(self.heading + turn, home)
        self.at, self.heading = spot, self.heading + turn

    def get(self, side, t):
        """State of a foot, and how much it is in the air (0..1)."""
        track = self.track[side]
        i = max(int(np.searchsorted([k[0] for k in track], t, "right")) - 1, 0)
        a = np.array(track[i][1:])
        if i == len(track) - 1:
            return a, float(a[2] > 0.004)
        b, h = np.array(track[i + 1][1:]), track[i + 1][0] - track[i][0]
        if h < 1e-6 or np.allclose(a, b):
            return a, float(a[2] > 0.004)
        u = (t - track[i][0]) / h
        e = u * u * (3 - 2 * u)
        v = a + (b - a) * e
        way = np.linalg.norm(a[:2] - b[:2]) + 0.026 * abs(a[3] - b[3])
        if a[2] < 0.004 or b[2] < 0.004:
            v[2] += min(0.03, 0.3 * way) * math.sin(math.pi * u)
        if a[2] < 0.004:
            v[4] += math.radians(9) * math.sin(math.pi * min(1, u * 1.5)) * (u < 0.667)
        return v, float(0 < u < 1 and way > 0.006)

    def planted(self, last):
        """Frame spans in which a foot must not move at all."""
        spans = {}
        for side, track in self.track.items():
            rows = [(a[0], b[0]) for a, b in zip(track, track[1:]) if np.allclose(a[1:], b[1:]) and a[3] < 0.004]
            if track[-1][3] < 0.004:
                rows.append((track[-1][0], last / FPS))
            spans[side] = [(math.ceil(a * FPS - 1e-6), math.floor(b * FPS + 1e-6)) for a, b in rows if b - a > 1.5 / FPS]
        return spans


class Track:
    """Smooth curves through the keys, without overshoot."""

    def __init__(self, plan, figure):
        self.t = np.array([t for t, _ in plan["keys"]]) * plan["beat"]
        self.loop = plan["loop"]
        self.rows = {name: np.array([[k[name]] for _, k in plan["keys"]]) for name in SCALARS}
        for side, sign in SIDES:
            key = side.lower()
            flip = lambda v: Vector((sign * v[0], -v[1], v[2]))
            fingers = [flip(k[key]["fingers"]).normalized() for _, k in plan["keys"]]
            spots = []
            for (_, k), finger in zip(plan["keys"], fingers):
                spot = figure.place(side, k[key]["at"])
                if k["palms_together"]:                                    # the palms meet, whatever the hands' size
                    spot.x = sign * (figure.thick[side] + figure.hand[side] * max(0.0, -sign * finger.x))
                spots.append(figure.clear(side, spot, finger))
            self.rows[side + "at"], self.rows[side + "fingers"] = np.array(spots), np.array(fingers)
            for name in ("palm", "elbow"):
                self.rows[side + name] = np.array([flip(k[key][name]).normalized() for _, k in plan["keys"]])
            self.rows[side + "free"] = np.array([[0.0 if k["palms_together"] else 1.0] for _, k in plan["keys"]])

    def __call__(self, name, t):
        times, rows, last = self.t, self.rows[name], len(self.t) - 1
        if last == 0:
            return rows[0]
        t = min(max(t, 0), times[-1])
        i = min(max(int(np.searchsorted(times, t, "right")) - 1, 0), last - 1)
        h = times[i + 1] - times[i]
        u = (t - times[i]) / h

        def slope(k):
            if k in (0, last):
                if not self.loop:
                    return np.zeros(rows.shape[1])
                a, b = (rows[last] - rows[last - 1]) / (times[last] - times[last - 1]), (rows[1] - rows[0]) / (times[1] - times[0])
            else:
                a, b = (rows[k] - rows[k - 1]) / (times[k] - times[k - 1]), (rows[k + 1] - rows[k]) / (times[k + 1] - times[k])
            return np.where(a * b > 0, 2 * a * b / np.where(a + b == 0, 1, a + b), 0)

        return (rows[i] * (2 * u**3 - 3 * u**2 + 1) + slope(i) * h * (u**3 - 2 * u**2 + u)
                + rows[i + 1] * (-2 * u**3 + 3 * u**2) + slope(i + 1) * h * (u**3 - u**2))


def soften(x, width, loop):
    """Gaussian smoothing over time; a loop continues into itself, carrying its net travel."""
    r = int(4 * width)
    bell = np.exp(-0.5 * (np.arange(-r, r + 1) / width) ** 2)
    bell /= bell.sum()
    n = len(x) - 1
    if loop:
        net = x[-1] - x[0]
        index = np.arange(-r, len(x) + r)
        long = x[index % n] + net * (index // n)[:, None]
    else:
        long = np.concatenate([np.repeat(x[:1], r, 0), x, np.repeat(x[-1:], r, 0)])
    return np.stack([np.convolve(long[:, k], bell, "valid") for k in range(x.shape[1])], 1)


class Performer:
    """Every bone's move from rest, frame by frame."""

    def __init__(self, figure, plan, stride):
        self.fig, self.plan, self.j = figure, plan, figure.j
        self.floor, self.track = Floor(figure, plan, stride), Track(plan, figure)
        self.frames = max(int(round(plan["length"] * plan["beat"] * FPS)), 2)
        n, homes = self.frames + 1, (figure.home["Left"] + figure.home["Right"]) / 2
        path = np.zeros((n, 3))
        for f in range(n):
            (a, up_a), (b, up_b) = self.floor.get("Left", f / FPS), self.floor.get("Right", f / FPS)
            lean = 0.5 + 0.5 * plan["weight_shift"] * (up_b - up_a)
            path[f, :2] = a[:2] * lean + b[:2] * (1 - lean) - turned((a[3] + b[3]) / 2, homes)
            path[f, 2] = (a[3] + b[3]) / 2
        self.path = soften(path, 3.6, plan["loop"])
        self.stretch = {"arm": (0.0, 0.0), "leg": (0.0, 0.0)}
        self.drop = np.zeros(n)
        self.settle()

    def base(self, f):
        """Ground transform of the body, before hips and spine move."""
        t, unit = f / FPS, self.fig.leg
        get = lambda name: float(self.track(name, t)[0])
        beat = self.plan["bounce"] * 0.5 * (1 + math.cos(2 * math.pi * t / self.plan["beat"]))
        ground = Matrix.Translation((*self.path[f, :2], 0)) @ Matrix.Rotation(self.path[f, 2], 4, "Z")
        return ground, Vector((get("shift") * unit, -get("forward") * unit, -(get("dip") + beat) * unit))

    def settle(self):
        """Lower the hips just enough for planted feet to be reached."""
        need = np.zeros(len(self.path))
        for f in range(len(need)):
            ground, move = self.base(f)
            for side, _ in SIDES:
                state, air = self.floor.get(side, f / FPS)
                hip, ankle = ground @ (self.j[side + "UpLeg"] + move), self.foot(side, state) @ self.j[side + "Foot"]
                flat = math.hypot(hip.x - ankle.x, hip.y - ankle.y)
                reach = 0.992 * self.fig.leg
                if air < 0.5 and flat < reach:
                    need[f] = max(need[f], hip.z - ankle.z - math.sqrt(reach**2 - flat**2))
        wide = np.array([need[np.arange(f - 5, f + 6) % self.frames if self.plan["loop"] else np.arange(max(f - 5, 0), min(f + 6, len(need)))].max()
                         for f in range(len(need))])
        self.drop = np.maximum(soften(wide[:, None], 2.0, self.plan["loop"])[:, 0], 0)

    def foot(self, side, state):
        x, y, lift, heading, toe = state
        home = self.fig.home[side]
        ball = Vector((home[0], home[1] + self.fig.toe[side], 0))
        pivot = ball.lerp(self.j[side + "Foot"], min(1.0, lift / (0.15 * self.fig.leg)))     # planted: on the ball; in the air: at the ankle
        return (Matrix.Translation((x, y, lift)) @ Matrix.Rotation(heading, 4, "Z") @ Matrix.Translation((-home[0], -home[1], 0))
                @ rig.about(pivot, Matrix.Rotation(toe, 4, "X")))

    def pose(self, f):
        t, j, fig = f / FPS, self.j, self.fig
        ground, move = self.base(f)
        move.z -= self.drop[f]
        get = lambda name, lead=0.0: float(self.track(name, t + lead)[0])
        turn, lean, tilt, nod, look = get("turn", 0.03), get("lean"), get("tilt"), get("nod"), get("look", 0.05)
        cycles = max(1, round(self.frames / FPS / 3))
        breath = self.plan["breath"] * 0.5 * math.sin(2 * math.pi * cycles * f / self.frames)
        spin = lambda yaw, pitch, roll: rig.rot(yaw, "Z") @ rig.rot(roll, "Y") @ rig.rot(pitch, "X")
        d = {"Hips": ground @ Matrix.Translation(move) @ rig.about(j["Hips"], spin(turn * 0.35, lean * 0.35, tilt * 0.4))}
        above = "Hips"
        for name, share in (("Spine", 0.3), ("Spine1", 0.35), ("Spine2", 0.35)):
            d[name] = d[above] @ rig.about(j[name], spin(turn * 0.65 * share, (lean * 0.65 + breath) * share, tilt * 0.6 * share))
            above = name
        d["Neck"] = d["Spine2"] @ rig.about(j["Neck"], spin((look - turn * 0.8) * 0.35, (nod - lean * 0.4) * 0.35, -tilt * 0.3))
        d["Head"] = d["Neck"] @ rig.about(j["Head"], spin((look - turn * 0.8) * 0.65, (nod - lean * 0.4) * 0.65, -tilt * 0.4))
        for side, sign in SIDES:
            self.leg(d, side, sign, t, self.path[f, 2])
            self.arm(d, side, sign, t)
        return d

    def leg(self, d, side, sign, t, heading):
        j, (state, _) = self.j, self.floor.get(side, t)
        foot = self.foot(side, state)
        hip, ankle = d["Hips"] @ j[side + "UpLeg"], foot @ j[side + "Foot"]
        reach = 0.999 * self.fig.leg
        if state[2] > 0.02 and (ankle - hip).length > reach:               # a high kick ends where the leg ends
            pulled = hip + (ankle - hip).normalized() * reach
            foot, ankle = Matrix.Translation(pulled - ankle) @ foot, pulled
        aim = Matrix.Rotation((state[3] + heading) / 2, 3, "Z")
        line = (j[side + "Foot"] - j[side + "UpLeg"]).normalized()
        front = Vector((sign * 0.1, -1, 0))
        flat = front - line * front.dot(line)
        raised = min(max(((ankle - hip).normalized().z + 0.8) / 0.8, 0), 1)     # the knee of a high leg points up, not ahead
        turn = Matrix.Rotation(-1.4 * raised, 3, aim @ Vector((1, 0, 0))) @ aim
        thigh, shin, used = rig.solve_limb(j[side + "UpLeg"], j[side + "Leg"], j[side + "Foot"], hip, ankle, turn, flat)
        d[side + "UpLeg"], d[side + "Leg"], d[side + "Foot"], d[side + "ToeBase"] = thigh, shin, foot, foot
        self.note("leg", used, t)

    def arm(self, d, side, sign, t):
        j, fig, chest = self.j, self.fig, d["Spine2"]
        finger = Vector(self.track(side + "fingers", t))
        finger = finger.normalized() if finger.length > 1e-4 else Vector((0, 0, -1))
        spot = Vector(self.track(side + "at", t))
        free = float(self.track(side + "free", t)[0])
        spot = spot.lerp(fig.clear(side, spot, finger), free)
        want = chest @ spot
        a, b, c = (j[side + x] for x in ARM_BONES)
        reach = (want - chest @ a).normalized()
        shrug = Quaternion().slerp((chest.to_3x3() @ (c - a)).normalized().rotation_difference(reach), 0.13)
        d[side + "Shoulder"] = rig.about(chest @ j[side + "Shoulder"], shrug.to_matrix().to_4x4()) @ chest
        start = d[side + "Shoulder"] @ a
        far = 0.99 * ((b - a).length + (c - b).length)
        self.note("arm", (want - start).length / far, t)
        want = start + (want - start).normalized() * min((want - start).length, far)
        elbow = chest.to_3x3() @ Vector(self.track(side + "elbow", t))
        line = (c - a).normalized()
        bent = (b - a) - line * (b - a).dot(line)
        natural = Vector((sign * 0.2, 1, -0.2))
        pole = bent if bent.length > 0.03 * (c - a).length and bent.dot(natural) > 0 else natural - line * natural.dot(line)
        along = (want - start).normalized()
        flat = elbow - along * elbow.dot(along)
        flat = flat.normalized() if flat.length > 1e-4 else along.orthogonal().normalized()
        turn = rig.limb_frame(along, flat) @ rig.limb_frame(line, pole).transposed()
        upper, lower, _ = rig.solve_limb(a, b, c, start, want, turn, pole)
        hand = chest.to_3x3() @ rig.limb_frame(finger, Vector(self.track(side + "palm", t))) @ rig.limb_frame(fig.finger[side], fig.palm[side]).transposed()
        # the forearm shares the twist of the hand, as a real one does
        spin = (lower.to_3x3().inverted() @ hand).to_quaternion()
        axis = (c - b).normalized()
        twist = Quaternion((spin.w, *(axis * Vector((spin.x, spin.y, spin.z)).dot(axis))))
        if twist.magnitude > 1e-6:
            twist.normalize()
            twist = Quaternion().slerp(twist if twist.w >= 0 else -twist, 0.4)
            lower = lower @ rig.about(b, twist.to_matrix().to_4x4())
        d[side + "Arm"], d[side + "ForeArm"] = upper, lower
        d[side + "Hand"] = Matrix.Translation(lower @ c) @ hand.to_4x4() @ Matrix.Translation(-c)

    def note(self, limb, value, t):
        if value > self.stretch[limb][0]:
            self.stretch[limb] = (round(float(value), 3), round(t / self.plan["beat"], 1))


# ---------------------------------------------------------------------------
# 4. skirt and chains
# ---------------------------------------------------------------------------
def swing(poses, string, joints, loop, leg_r):
    """Joints of a skirt or chain over time: damped strings pulled to their cut, pushed out by the legs."""
    rest, ring = string["rest"], string["ring"]
    count = rest.shape[1]
    carry = [np.array(d[string["parent"]]) for d in poses]
    goal = np.array([rest @ m[:3, :3].T + m[:3, 3] for m in carry])
    length = np.linalg.norm(rest[:, 1:] - rest[:, :-1], axis=2)
    legs, spread, down = [], [], np.cumsum(length, axis=1)
    for d in poses:
        row, wide = [], 0.0
        for side, _ in SIDES:
            ankle, foot = joints[side + "Foot"], d[side + "Foot"]
            row.append([np.array(v) for v in (d[side + "UpLeg"] @ joints[side + "UpLeg"], d[side + "Leg"] @ joints[side + "Leg"], foot @ ankle,
                                              foot @ Vector((ankle.x, ankle.y - 0.09, 0.03)), foot @ Vector((ankle.x, ankle.y + 0.03, 0.03)))])
            wide = max(wide, math.hypot(*(row[-1][2] - row[-1][0])[:2]) / np.linalg.norm(row[-1][2] - row[-1][0]))
        legs.append(row)
        spread.append(max(0.5, min(wide + 0.15, 0.95)))                    # a skirt rides up only as far as a leg is swung out
    step = np.linspace(0, 1, count)[None, :, None]
    pull = (110 - 85 * step) * string.get("stiff", 1)
    slow = 10 - 5.2 * step
    parts, dt = 6, 1 / FPS / 6
    x, v = goal[0].copy(), np.zeros_like(goal[0])
    out = np.zeros_like(goal)

    def rein(y):
        for k in range(1, count):
            line = y[:, k] - y[:, k - 1]
            y[:, k] = y[:, k - 1] + line * (length[:, k - 1] / np.maximum(np.linalg.norm(line, axis=1), 1e-9))[:, None]

    def push(y, row, centre):
        for hip, knee, ankle, toe, heel in row:
            for a, b, r in ((hip, knee, 1.25 * leg_r), (knee, ankle, 1.1 * leg_r), (heel, toe, 1.1 * leg_r)):
                for k in range(1, count):
                    q = y[:, k]
                    s = np.clip((q - a) @ (b - a) / max((b - a) @ (b - a), 1e-9), 0, 1)[:, None]
                    gap = a + s * (b - a) - q
                    away = q - centre
                    away[:, 2] = 0
                    away /= np.maximum(np.linalg.norm(away, axis=1, keepdims=True), 1e-9)
                    ahead = (gap * away).sum(1)
                    side = np.linalg.norm(gap - ahead[:, None] * away, axis=1)
                    need = ahead + np.sqrt(np.maximum((r + 0.008) ** 2 - side**2, 0))
                    hit = (side < r + 0.008) & (need > 0)
                    y[hit, k] += away[hit] * need[hit][:, None]

    for lap in range(2):
        if lap and loop:                                                   # carry the state from the end back to the start
            back = carry[0] @ np.linalg.inv(carry[-1])
            x, v = x @ back[:3, :3].T + back[:3, 3], v @ back[:3, :3].T
        elif lap:
            x, v = out[0].copy(), np.zeros_like(v)
        for f in range(len(poses)):
            e = max(f - 1, 0)
            for k in range(parts):
                u = (k + 1) / parts
                g = goal[e] * (1 - u) + goal[f] * u
                follow = (goal[f] - goal[e]) * FPS
                v = v + dt * (pull * (g - x) + slow * (0.45 * follow - v))
                y = x + v * dt
                y[:, 0] = g[:, 0]
                row = [[a * (1 - u) + b * u for a, b in zip(p, q)] for p, q in zip(legs[e], legs[f])]
                for _ in range(3):
                    if ring:
                        push(y, row, g[:, 0].mean(0))
                    rein(y)
                    y[:, :, 2] = np.maximum(y[:, :, 2], np.minimum(0.018, rest[:, :, 2]))
                    if ring:
                        for m in range(2, count):
                            off = y[:, m] - g[:, m]
                            y[:, m] = g[:, m] + 0.8 * off + 0.1 * (np.roll(off, 1, 0) + np.roll(off, -1, 0))
                        off = y[:, 1:] - g[:, 1:]
                        size = np.linalg.norm(off[:, :, :2], axis=2)
                        y[:, 1:] -= off * (1 - np.minimum(1, spread[f] * down / np.maximum(size, 1e-9)))[:, :, None]
                rein(y)
                v = np.clip((y - x) / dt, -2.5, 2.5)
                x = y
            out[f] = x
    if loop:                                                               # close what is left of the seam over half a second
        back = carry[-1] @ np.linalg.inv(carry[0])
        miss = out[0] @ back[:3, :3].T + back[:3, 3] - out[-1]
        fade = min(12, len(out) - 1)
        for k in range(fade + 1):
            out[len(out) - 1 - fade + k] += miss * float(smooth(k / fade))
    return out


def move_strings(poses, string, spots):
    """Bone moves that carry each piece from its rest line to its swung line."""
    rest = string["rest"]
    middle = rest[:, 0].mean(0)
    for f, d in enumerate(poses):
        turn = d[string["parent"]].to_3x3()
        for i, row in enumerate(string["names"]):
            side = Vector((rest[i, 0, 0] - middle[0], rest[i, 0, 1] - middle[1], 0)) if string["ring"] else Vector((1, 0, 0))
            for k, name in enumerate(row):
                a, b, p, q = Vector(rest[i, k]), Vector(rest[i, k + 1]), Vector(spots[f, i, k]), Vector(spots[f, i, k + 1])
                spin = rig.limb_frame(q - p, turn @ side) @ rig.limb_frame(b - a, side).transposed()
                d[name] = Matrix.Translation(p) @ spin.to_4x4() @ Matrix.Translation(-a)


# ---------------------------------------------------------------------------
# 5. animation and measured checks
# ---------------------------------------------------------------------------
def bake(armature, poses, height, name):
    """Write every frame of every bone straight into the curves."""
    plain = {b.name: b.name.split(":")[-1] for b in armature.data.bones}
    rest, parent = {}, {}
    for bone in armature.data.bones:
        m = bone.matrix_local.copy()
        m.translation /= height
        rest[bone.name], parent[bone.name] = m, plain[bone.parent.name] if bone.parent else None
    rows = {b: [] for b in rest}
    for d in poses:
        above = {k: m.inverted() for k, m in d.items()}
        for bone, m in rest.items():
            up = above[parent[bone]] if parent[bone] else Matrix()
            loc, q, _ = (m.inverted() @ up @ d[plain[bone]] @ m).decompose()
            if rows[bone] and q.dot(rows[bone][-1][1]) < 0:
                q = -q
            rows[bone].append((loc * height, q))
    armature.animation_data_create()
    action = bpy.data.actions.new(name)
    armature.animation_data.action = action
    for pb in armature.pose.bones:
        pb.rotation_mode = "QUATERNION"
        pb.keyframe_insert("location", frame=0)
        pb.keyframe_insert("rotation_quaternion", frame=0)
    curves = action.fcurves if hasattr(action, "fcurves") else action.layers[0].strips[0].channelbag(action.slots[0]).fcurves
    frames = np.arange(len(poses), dtype=float)
    for curve in curves:
        bone, kind = curve.data_path.split('"')[1], 0 if curve.data_path.endswith("location") else 1
        values = np.array([r[kind][curve.array_index] for r in rows[bone]])
        curve.keyframe_points.add(len(frames) - len(curve.keyframe_points))
        curve.keyframe_points.foreach_set("co", np.stack([frames, values], 1).ravel())
        for point in curve.keyframe_points:
            point.interpolation = "LINEAR"
        curve.update()


def outside(points, legs, cloth, skirt):
    """How many of the leg points have the skirt behind them instead of in front."""
    middle, count = skirt.mean(0), 0
    for i in legs:
        away = Vector((points[i].x - middle[0], points[i].y - middle[1], 0))
        far = away.length
        if far < 1e-4:
            continue
        away.normalize()
        if cloth.ray_cast(points[i] + away * 0.001, away)[0] is None and cloth.ray_cast(points[i] - away * 0.001, -away, far)[0] is not None:
            count += 1
    return count


def inside(point, body):
    """Whether a point is clearly under the surface of body and clothes."""
    spot, normal, _, far = body.find_nearest(point)
    return spot is not None and 0.012 < far < 0.12 and (point - spot).dot(normal) < -0.8 * far


def measure(body, surface, weights, names, performer, drift, height, skirted):
    """Slip, sink, stretch, seam and clothes of the deformed mesh, in shares of the height."""
    scene, n = bpy.context.scene, len(body.data.vertices)
    tri = surface.f
    edges = surface.e
    plain = np.linalg.norm(surface.p[edges[:, 0]] - surface.p[edges[:, 1]], axis=1)
    edges, plain = edges[plain > 0.003], plain[plain > 0.003]
    owner = np.array([names[k] for k in weights.argmax(1)])
    legs = np.array([o.endswith(("Leg", "Foot", "ToeBase")) for o in owner])
    hands = np.array([o.endswith("Hand") for o in owner])
    other = ~np.array([o.endswith(ARM_BONES + ("Shoulder",)) for o in owner])
    pick = lambda mask: [tuple(int(i) for i in t) for t in tri[mask[tri].all(1)]]
    cloth = np.array([o.startswith("Skirt") for o in owner])
    cloth_f, body_f = pick(cloth), pick(other & ~legs)
    leg_i, hand_i = (index[:: max(1, len(index) // 400)] for index in (np.nonzero(legs)[0], np.nonzero(hands)[0]))
    rest_sunk = np.array([inside(q, BVHTree.FromPolygons([Vector(v) for v in surface.p], body_f)) for q in map(Vector, surface.p[hand_i])]) if body_f and len(hand_i) else None
    worst, when, low, first = np.zeros(len(edges)), np.zeros(len(edges), int), (1.0, 0), None
    soles = {s: [] for s in performer.fig.sole}
    looked, shows, dips = 0, [], []
    for f in range(performer.frames + 1):
        scene.frame_set(f)
        shape = body.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        co = np.empty(n * 3)
        shape.vertices.foreach_get("co", co)
        p = co.reshape(-1, 3)[surface.first] / height
        ratio = np.linalg.norm(p[edges[:, 0]] - p[edges[:, 1]], axis=1) / plain
        when[ratio > worst] = f
        worst = np.maximum(worst, ratio)
        if p[:, 2].min() < low[0]:
            low = (float(p[:, 2].min()), f)
        for side, points in performer.fig.sole.items():
            soles[side].append(p[points].mean(0) + np.array([*(drift * f / performer.frames), 0]))
        first, last = p if first is None else first, p
        if f % 5 == 0:
            looked += 1
            points = [Vector(q) for q in p]
            tree = lambda faces: BVHTree.FromPolygons(points, faces) if faces else None
            cloth_t, body_t = tree(cloth_f), tree(body_f)
            if skirted and cloth_t and outside(points, leg_i, cloth_t, p[cloth]) > 0.04 * len(leg_i):
                shows.append(f)
            if body_t and len(hand_i):
                sunk = np.array([inside(points[i], body_t) for i in hand_i])
                if (sunk & ~rest_sunk).sum() > 0.2 * len(hand_i):
                    dips.append(f)
    beat = lambda f: round(f / FPS / performer.plan["beat"], 1)
    slip = (0.0, 0)
    for side, spans in performer.floor.planted(performer.frames).items():
        track = np.array(soles[side])
        for a, b in spans:
            if b > a:
                slip = max(slip, (float(np.ptp(track[a:b + 1], axis=0).max()), a))
    top = int(np.argsort(worst)[-max(1, len(worst) // 1000)])
    report = {
        "foot_slip": round(slip[0], 4), "sink": round(max(0.0, -low[0]), 4), "edge_stretch": round(float(worst[top]), 2),
        "arm_reach": performer.stretch["arm"][0], "leg_stretch": performer.stretch["leg"][0],
        "loop_gap": round(float(np.abs(first - last).max()), 4) if performer.plan["loop"] else None,
        "leg_through_skirt": round(len(shows) / looked, 3) if skirted else None, "hand_in_body": round(len(dips) / looked, 3),
    }
    where = {"foot_slip": beat(slip[1]), "sink": beat(low[1]), "edge_stretch": f"beat {beat(when[top])} at {owner[edges[top, 0]]}",
             "arm_reach": performer.stretch["arm"][1], "leg_stretch": performer.stretch["leg"][1],
             "leg_through_skirt": [beat(f) for f in shows[:: max(1, len(shows) // 8)]], "hand_in_body": [beat(f) for f in dips[:: max(1, len(dips) // 8)]]}
    checks = [
        (report["foot_slip"] <= MAX_FOOT_SLIP, "a planted foot slides"), (report["sink"] <= MAX_SINK, "something goes below the floor"),
        (report["edge_stretch"] <= MAX_EDGE_STRETCH, "the surface is torn"), (report["leg_stretch"] <= MAX_LIMB_STRETCH, "a step is too far for the legs"),
        (report["loop_gap"] is None or report["loop_gap"] <= MAX_LOOP_GAP, "the loop does not close"),
        (not skirted or report["leg_through_skirt"] <= MAX_LEG_SHOW, "a leg cuts through the skirt"),
    ]
    return report, where, [text for ok, text in checks if not ok]


def run(job):
    global rig
    spec = importlib.util.spec_from_file_location("staff_walk", job["lib"])
    rig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rig)
    setup = job.get("setup") or {}
    known(setup, {"joints", "weights", "chains", "skirt", "hem", "stride"}, "setup")
    plan = None if job.get("inspect") else read_motion(job["motion"])
    body, joints, source = rig.load_rig(job["input"])
    joints, height = rig.face_forward(body, joints, setup.get("joints"))
    surface, weights, names, strings, info = skin(body, joints, source, setup)
    figure = Figure(surface, weights, joints, names)
    spot = lambda v: [round(float(c), 3) for c in v]
    facts = {"height": round(height, 3), **info, "leg_length": round(figure.leg, 3), "arm_length": round(figure.arm, 3),
             "shoulder_out": round(figure.shoulder, 3), "levels": {"hips": round(figure.levels[1], 3), "shoulders": round(figure.levels[2], 3)}}
    if job.get("inspect"):
        return {"outputs": [], **facts, "joints": {k: spot(v) for k, v in joints.items()}, "bounds": [spot(surface.p.min(0)), spot(surface.p.max(0))]}
    armature = build_armature(body, surface, joints, weights, names, strings, height)
    performer = Performer(figure, plan, number(setup.get("stride", 1), "setup.stride"))
    poses = [performer.pose(f) for f in range(performer.frames + 1)]
    ankle = min(joints[s + "Foot"].z for s, _ in SIDES)
    leg_r = float(np.clip(0.55 * ankle, 0.028, 0.045))
    for string in strings:
        move_strings(poses, string, swing(poses, string, joints, plan["loop"], leg_r))
    net = performer.path[-1] - performer.path[0]
    drift = net[:2] if plan["in_place"] else np.zeros(2)
    for f, d in enumerate(poses):
        back = Matrix.Translation((*(-drift * f / performer.frames), 0))
        for name in d:
            d[name] = back @ d[name]
    scene = bpy.context.scene
    scene.render.fps = FPS
    scene.frame_start, scene.frame_end = 0, performer.frames
    bake(armature, poses, height, plan["name"])
    report, where, faults = measure(body, surface, weights, names, performer, drift, height, info["skirt"])
    if not plan["in_place"] and plan["loop"] and np.abs(net[:2]).max() > 0.01:
        faults.append("the character ends somewhere else than it started: bring it back, or set in_place")
    scene.frame_set(0)
    for obj in scene.objects:
        obj.select_set(True)
    bpy.ops.export_scene.gltf(filepath=job["outputs"][0], export_format="GLB", export_yup=True, export_animations=True,
                              export_force_sampling=True, export_frame_step=1, export_optimize_animation_size=True)
    seconds = performer.frames / FPS
    return {"outputs": [{"path": job["outputs"][0], "triangles": len(surface.f)}], "clip": plan["name"], "seconds": round(seconds, 2),
            "beat_frames": round(plan["beat"] * FPS, 3), **facts, "speed": round(float(np.hypot(*drift)) / seconds, 3), "qa": report, "where": where, "faults": faults}


def main():
    with open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8") as f:
        job = json.load(f)
    try:
        result = {"ok": True, **run(job)}
    except Exception as exc:  # report, never hang the caller
        plain = isinstance(exc, MotionError) or type(exc).__name__ == "StaffWalkError"
        result = {"ok": False, "error": str(exc) if plain else repr(exc), "trace": traceback.format_exc()}
    with open(job["result"], "w", encoding="utf-8") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main()
