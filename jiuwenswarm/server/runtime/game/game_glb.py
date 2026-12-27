# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Pure-Python GLB tools for the model refining cards.

These run without Blender, so the refining cards keep working on machines
where it is not installed:

- ``merge_actions``: copy the animation clips of several GLBs that share a
  skeleton (bones matched by node name) into the first one, so a character
  ships as one file with every clip. Mesh, textures and skin of the first
  GLB are kept byte for byte. When a bone's parent sits differently in the
  two files (Meshy's action-library GLBs rotate the armature 90° about X,
  its motion GLBs do not), that bone's keys are converted into the first
  file's parent frame so the clip plays in the same place.
- ``normalize_transform``: stand a model on the ground, centred, turned
  and scaled to a height, by wrapping the scene in one new root node. The
  mesh data is not touched, so it works on rigged and animated models too.
- ``glb_stats``: triangles, vertices, joints and clips, for the card.
- ``rename_clips``: give animation clips readable names (Meshy names motion
  clips after its task ids).
- ``clip_info`` / ``edit_clips``: list clips with their length; rename, drop
  and reorder them, and make a clip play "in place" (no forward travel).

Only binary glTF 2.0 with one embedded buffer is handled, which is what
Meshy, Tripo and Blender write.
"""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

_MAGIC = b"glTF"
_CHUNK_JSON = 0x4E4F534A
_CHUNK_BIN = 0x004E4942
_COMPONENT_DTYPES = {
    5120: np.int8,
    5121: np.uint8,
    5122: np.int16,
    5123: np.uint16,
    5125: np.uint32,
    5126: np.float32,
}
_TYPE_SIZES = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
ROOT_NODE_NAME = "JiuwenRefineRoot"


class GlbError(Exception):
    """A GLB that these tools cannot read, or inputs that cannot be merged."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class Glb:
    """A parsed GLB: the JSON document and its single binary buffer."""

    doc: dict[str, Any]
    bin: bytearray = field(default_factory=bytearray)


def read_glb(path: str | Path) -> Glb:
    data = Path(path).read_bytes()
    if len(data) < 20 or data[:4] != _MAGIC:
        raise GlbError("INVALID_MODEL", f"不是 GLB 文件: {Path(path).name}")
    version, total = struct.unpack_from("<II", data, 4)
    if version != 2:
        raise GlbError("INVALID_MODEL", f"只支持 glTF 2.0: {Path(path).name}")
    offset = 12
    doc: dict[str, Any] | None = None
    binary = bytearray()
    while offset + 8 <= min(total, len(data)):
        length, kind = struct.unpack_from("<II", data, offset)
        chunk = data[offset + 8:offset + 8 + length]
        if kind == _CHUNK_JSON:
            doc = json.loads(chunk.decode("utf-8"))
        elif kind == _CHUNK_BIN and not binary:
            binary = bytearray(chunk)
        offset += 8 + length
    if doc is None:
        raise GlbError("INVALID_MODEL", f"GLB 缺少 JSON 块: {Path(path).name}")
    buffers = doc.get("buffers") or []
    if len(buffers) > 1 or any(b.get("uri") for b in buffers):
        raise GlbError("INVALID_MODEL", "只支持单个内嵌缓冲区的 GLB")
    return Glb(doc=doc, bin=binary)


def write_glb(glb: Glb, path: str | Path) -> None:
    if glb.bin:
        _pad(glb.bin, 0)
        glb.doc["buffers"] = [{"byteLength": len(glb.bin)}]
    js = bytearray(json.dumps(glb.doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    _pad(js, 0x20)
    total = 12 + 8 + len(js) + (8 + len(glb.bin) if glb.bin else 0)
    out = bytearray(_MAGIC + struct.pack("<II", 2, total))
    out += struct.pack("<II", len(js), _CHUNK_JSON) + js
    if glb.bin:
        out += struct.pack("<II", len(glb.bin), _CHUNK_BIN) + glb.bin
    Path(path).write_bytes(bytes(out))


def _pad(buf: bytearray, fill: int) -> None:
    while len(buf) % 4:
        buf.append(fill)


def _accessor_raw(glb: Glb, index: int) -> bytes:
    """An accessor's elements packed tightly (strides removed)."""
    acc = glb.doc["accessors"][index]
    if acc.get("sparse"):
        raise GlbError("INVALID_MODEL", "不支持稀疏 accessor")
    dtype = np.dtype(_COMPONENT_DTYPES[acc["componentType"]])
    comps = _TYPE_SIZES[acc["type"]]
    elem = dtype.itemsize * comps
    count = int(acc["count"])
    if "bufferView" not in acc:
        return bytes(elem * count)
    view = glb.doc["bufferViews"][acc["bufferView"]]
    start = int(view.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    stride = int(view.get("byteStride", 0) or elem)
    if stride == elem:
        return bytes(glb.bin[start:start + elem * count])
    return b"".join(bytes(glb.bin[start + i * stride:start + i * stride + elem]) for i in range(count))


def _accessor_array(glb: Glb, index: int) -> np.ndarray:
    acc = glb.doc["accessors"][index]
    dtype = np.dtype(_COMPONENT_DTYPES[acc["componentType"]])
    comps = _TYPE_SIZES[acc["type"]]
    arr = np.frombuffer(_accessor_raw(glb, index), dtype=dtype).reshape(int(acc["count"]), comps)
    if acc.get("normalized") and dtype.kind in "iu":
        return arr.astype(np.float64) / float(np.iinfo(dtype).max)
    return arr.astype(np.float64)


def _append_accessor(glb: Glb, src: Glb, index: int) -> int:
    """Copy accessor ``index`` of ``src`` into ``glb``; returns the new index."""
    acc = dict(src.doc["accessors"][index])
    raw = _accessor_raw(src, index)
    _pad(glb.bin, 0)
    views = glb.doc.setdefault("bufferViews", [])
    views.append({"buffer": 0, "byteOffset": len(glb.bin), "byteLength": len(raw)})
    glb.bin += raw
    acc.pop("byteOffset", None)
    acc["bufferView"] = len(views) - 1
    accessors = glb.doc.setdefault("accessors", [])
    accessors.append(acc)
    return len(accessors) - 1


@dataclass
class MergeResult:
    clips: list[str]
    skipped_channels: int


def _quat_from_matrix(m: np.ndarray) -> np.ndarray:
    """Rotation part of a 3x3 matrix as an (x, y, z, w) quaternion."""
    r = m / np.linalg.norm(m, axis=0)
    w = math.sqrt(max(0.0, 1.0 + r[0, 0] + r[1, 1] + r[2, 2])) / 2
    x = math.copysign(math.sqrt(max(0.0, 1.0 + r[0, 0] - r[1, 1] - r[2, 2])) / 2, r[2, 1] - r[1, 2])
    y = math.copysign(math.sqrt(max(0.0, 1.0 - r[0, 0] + r[1, 1] - r[2, 2])) / 2, r[0, 2] - r[2, 0])
    z = math.copysign(math.sqrt(max(0.0, 1.0 - r[0, 0] - r[1, 1] + r[2, 2])) / 2, r[1, 0] - r[0, 1])
    q = np.array([x, y, z, w])
    return q / np.linalg.norm(q)


def _quat_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """a * b for (x, y, z, w) quaternions; ``b`` may be an (n, 4) array."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b[..., 0], b[..., 1], b[..., 2], b[..., 3]
    return np.stack([
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ], axis=-1)


def _parent_worlds(doc: dict[str, Any]) -> dict[str, np.ndarray]:
    """World matrix of each named node's parent (identity at the scene root)."""
    world = _world_matrices(doc)
    parent: dict[int, int] = {}
    for i, node in enumerate(doc.get("nodes") or []):
        for child in node.get("children") or []:
            parent[int(child)] = i
    out = {}
    for i, node in enumerate(doc.get("nodes") or []):
        name = str(node.get("name") or "")
        if name:
            out[name] = world.get(parent[i], np.eye(4)) if i in parent else np.eye(4)
    return out


def _convert_keys(model: Glb, accessor: int, path: str, change: np.ndarray, cubic: bool) -> int:
    """Rewrite translation/rotation keys from one parent frame into another
    (``change`` = inverse(new parent world) @ old parent world). Returns the
    new accessor index; scale keys are left alone."""
    values = _accessor_array(model, accessor)
    if path == "translation":
        linear = change[:3, :3]
        out = values @ linear.T
        if cubic:
            out = out.reshape(-1, 3, 3)
            out[:, 1] += change[:3, 3]
            out = out.reshape(-1, 3)
        else:
            out += change[:3, 3]
    else:
        out = _quat_mul(_quat_from_matrix(change[:3, :3]), values)
    out = np.ascontiguousarray(out, dtype=np.float32)
    raw = out.tobytes()
    _pad(model.bin, 0)
    views = model.doc.setdefault("bufferViews", [])
    views.append({"buffer": 0, "byteOffset": len(model.bin), "byteLength": len(raw)})
    model.bin += raw
    acc: dict[str, Any] = {"bufferView": len(views) - 1, "componentType": 5126, "count": len(out),
                           "type": "VEC3" if path == "translation" else "VEC4"}
    if path == "translation":
        acc.update({"min": out.min(axis=0).tolist(), "max": out.max(axis=0).tolist()})
    model.doc["accessors"].append(acc)
    return len(model.doc["accessors"]) - 1


def merge_actions(paths: list[str], out_path: str, *, clip_labels: list[list[str]] | None = None) -> MergeResult:
    """Put every clip of ``paths[1:]`` into ``paths[0]`` and write ``out_path``.

    Channels are re-targeted by node name. Clip names are kept and made
    unique; an empty name takes the matching entry of ``clip_labels``.

    Raises:
        GlbError: Fewer than two inputs, unreadable files, or no clip whose
            bones exist on the first model.
    """
    if len(paths) < 2:
        raise GlbError("INVALID_PARAMS", "动作合并至少需要两个模型")
    base = read_glb(paths[0])
    if not base.doc.get("skins"):
        raise GlbError("INVALID_PARAMS", "第一个模型没有骨骼，请先绑定再合并动作")
    base_nodes = {str(n.get("name") or ""): i for i, n in enumerate(base.doc.get("nodes") or []) if n.get("name")}
    base_parents = _parent_worlds(base.doc)
    animations = base.doc.setdefault("animations", [])
    used = {str(a.get("name") or "") for a in animations}
    for i, anim in enumerate(animations):
        if not anim.get("name"):
            anim["name"] = _unique(_label(clip_labels, 0, i, "Clip"), used)
    skipped = 0
    added = 0
    for file_index, path in enumerate(paths[1:], start=1):
        src = read_glb(path)
        src_nodes = src.doc.get("nodes") or []
        src_parents = _parent_worlds(src.doc)
        # Bones whose parent frame differs between the files need converting.
        changes: dict[str, np.ndarray] = {}
        for name, src_world in src_parents.items():
            if name in base_parents:
                change = np.linalg.inv(base_parents[name]) @ src_world
                if not np.allclose(change, np.eye(4), atol=1e-5):
                    changes[name] = change
        for anim_index, anim in enumerate(src.doc.get("animations") or []):
            copied: dict[int, int] = {}
            samplers: list[dict[str, Any]] = []
            channels: list[dict[str, Any]] = []
            sampler_map: dict[int, int] = {}
            for channel in anim.get("channels") or []:
                target = channel.get("target") or {}
                node_index = target.get("node")
                name = str(src_nodes[node_index].get("name") or "") if isinstance(node_index, int) else ""
                if name not in base_nodes:
                    skipped += 1
                    continue
                s_index = int(channel["sampler"])
                change = changes.get(name)
                if change is not None and target.get("path") in ("translation", "rotation"):
                    # Converted keys are specific to this channel; give it its own sampler.
                    sampler = dict(anim["samplers"][s_index])
                    in_acc = int(sampler["input"])
                    if in_acc not in copied:
                        copied[in_acc] = _append_accessor(base, src, in_acc)
                    sampler["input"] = copied[in_acc]
                    out_index = _append_accessor(base, src, int(sampler["output"]))
                    sampler["output"] = _convert_keys(base, out_index, target["path"], change,
                                                      sampler.get("interpolation") == "CUBICSPLINE")
                    samplers.append(sampler)
                    channels.append({"sampler": len(samplers) - 1,
                                     "target": {"node": base_nodes[name], "path": target.get("path")}})
                    continue
                if s_index not in sampler_map:
                    sampler = dict(anim["samplers"][s_index])
                    for key in ("input", "output"):
                        acc = int(sampler[key])
                        if acc not in copied:
                            copied[acc] = _append_accessor(base, src, acc)
                        sampler[key] = copied[acc]
                    sampler_map[s_index] = len(samplers)
                    samplers.append(sampler)
                channels.append({
                    "sampler": sampler_map[s_index],
                    "target": {"node": base_nodes[name], "path": target.get("path")},
                })
            if not channels:
                continue
            name = str(anim.get("name") or "") or _label(clip_labels, file_index, anim_index, f"Clip {added + 1}")
            animations.append({"name": _unique(name, used), "samplers": samplers, "channels": channels})
            added += 1
    if added == 0:
        raise GlbError("SKELETON_MISMATCH", "没有能合并的动作：其它模型的骨骼名称和第一个模型对不上")
    write_glb(base, out_path)
    return MergeResult(clips=[str(a.get("name")) for a in animations], skipped_channels=skipped)


def rename_clips(path: str, names: list[str]) -> list[str]:
    """Rename the file's clips in order (extra clips keep their names).

    Returns the clip names after renaming.

    Raises:
        GlbError: The file is not a readable GLB.
    """
    model = read_glb(path)
    animations = model.doc.get("animations") or []
    used: set[str] = set()
    for i, anim in enumerate(animations):
        wanted = names[i].strip() if i < len(names) and names[i].strip() else str(anim.get("name") or f"Clip {i + 1}")
        anim["name"] = _unique(wanted, used)
    write_glb(model, path)
    return [str(a["name"]) for a in animations]


def merge_clips(path: str, out_path: str, name: str) -> int:
    """Join all of the file's clips into one clip called ``name``.

    Blender writes one clip per animated object; viewers and the game play a
    single clip, so a multi-part motion (a wheel and its capsules) has to be
    one clip. Returns how many clips were joined.

    Raises:
        GlbError: The file is not a readable GLB or has no clips.
    """
    model = read_glb(path)
    animations = model.doc.get("animations") or []
    if not animations:
        raise GlbError("NO_CLIPS", "模型没有动作")
    channels: list[dict[str, Any]] = []
    samplers: list[dict[str, Any]] = []
    for anim in animations:
        base = len(samplers)
        samplers.extend(anim.get("samplers") or [])
        channels.extend({**ch, "sampler": int(ch["sampler"]) + base} for ch in anim.get("channels") or [])
    model.doc["animations"] = [{"name": name, "channels": channels, "samplers": samplers}]
    write_glb(model, out_path)
    return len(animations)


def clip_info(path: str) -> list[dict[str, Any]]:
    """Each clip's name and length in seconds, in file order."""
    model = read_glb(path)
    accessors = model.doc.get("accessors") or []
    clips = []
    for anim in model.doc.get("animations") or []:
        length = 0.0
        for sampler in anim.get("samplers") or []:
            top = (accessors[int(sampler["input"])].get("max") or [0.0])[0]
            length = max(length, float(top))
        clips.append({"name": str(anim.get("name") or ""), "duration": round(length, 3)})
    return clips


@dataclass
class ClipPlan:
    """One clip to keep: its index in the source file, new name and whether
    to remove its forward travel."""

    index: int
    name: str
    in_place: bool = False


def _skeleton_roots(doc: dict[str, Any]) -> set[int]:
    """Joints with no joint above them (the hips of a humanoid rig)."""
    joints = {int(j) for skin in doc.get("skins") or [] for j in skin.get("joints") or []}
    parent: dict[int, int] = {}
    for i, node in enumerate(doc.get("nodes") or []):
        for child in node.get("children") or []:
            parent[int(child)] = i
    roots = set()
    for joint in joints:
        up = parent.get(joint)
        while up is not None and up not in joints:
            up = parent.get(up)
        if up is None:
            roots.add(joint)
    return roots


def _flatten_travel(model: Glb, anim: dict[str, Any], roots: set[int]) -> int:
    """Hold the skeleton root's horizontal position at its first key (y keeps
    its bob). Writes new output data; returns how many channels changed."""
    changed = 0
    for channel in anim.get("channels") or []:
        target = channel.get("target") or {}
        if target.get("path") != "translation" or target.get("node") not in roots:
            continue
        sampler = anim["samplers"][int(channel["sampler"])]
        values = _accessor_array(model, int(sampler["output"])).astype(np.float32)
        if sampler.get("interpolation") == "CUBICSPLINE":
            keys = values.reshape(-1, 3, 3)
            keys[:, 1, 0] = keys[0, 1, 0]
            keys[:, 1, 2] = keys[0, 1, 2]
            keys[:, (0, 2), 0] = 0.0
            keys[:, (0, 2), 2] = 0.0
            values = keys.reshape(-1, 3)
        else:
            values[:, 0] = values[0, 0]
            values[:, 2] = values[0, 2]
        raw = np.ascontiguousarray(values, dtype=np.float32).tobytes()
        _pad(model.bin, 0)
        views = model.doc.setdefault("bufferViews", [])
        views.append({"buffer": 0, "byteOffset": len(model.bin), "byteLength": len(raw)})
        model.bin += raw
        model.doc["accessors"].append({
            "bufferView": len(views) - 1,
            "componentType": 5126,
            "count": len(values),
            "type": "VEC3",
            "min": values.min(axis=0).tolist(),
            "max": values.max(axis=0).tolist(),
        })
        sampler["output"] = len(model.doc["accessors"]) - 1
        changed += 1
    return changed


def edit_clips(in_path: str, out_path: str, plan: list[ClipPlan]) -> list[str]:
    """Keep only the planned clips, in plan order, renamed, optionally in place.

    Dropped clips' data stays in the buffer unreferenced (animation data is
    small next to textures). Returns the new clip names.

    Raises:
        GlbError: Bad plan (empty, unknown or repeated index) or unreadable file.
    """
    model = read_glb(in_path)
    animations = model.doc.get("animations") or []
    if not plan:
        raise GlbError("INVALID_PARAMS", "至少保留一段动作")
    indexes = [p.index for p in plan]
    if len(set(indexes)) != len(indexes) or any(i < 0 or i >= len(animations) for i in indexes):
        raise GlbError("INVALID_PARAMS", "动作序号无效或重复")
    roots = _skeleton_roots(model.doc)
    used: set[str] = set()
    kept = []
    for step in plan:
        anim = animations[step.index]
        if step.in_place:
            _flatten_travel(model, anim, roots)
        anim["name"] = _unique(step.name.strip() or str(anim.get("name") or f"Clip {step.index + 1}"), used)
        kept.append(anim)
    model.doc["animations"] = kept
    write_glb(model, out_path)
    return [str(a["name"]) for a in kept]


def _label(labels: list[list[str]] | None, file_index: int, anim_index: int, default: str) -> str:
    if labels and file_index < len(labels) and anim_index < len(labels[file_index]):
        return str(labels[file_index][anim_index] or default)
    return default


def _unique(name: str, used: set[str]) -> str:
    candidate = name
    n = 2
    while candidate in used:
        candidate = f"{name} ({n})"
        n += 1
    used.add(candidate)
    return candidate


def _local_matrix(node: dict[str, Any]) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], dtype=np.float64).reshape(4, 4).T
    t = node.get("translation") or [0.0, 0.0, 0.0]
    x, y, z, w = node.get("rotation") or [0.0, 0.0, 0.0, 1.0]
    s = node.get("scale") or [1.0, 1.0, 1.0]
    rot = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])
    m = np.eye(4)
    m[:3, :3] = rot * np.array(s, dtype=np.float64)
    m[:3, 3] = t
    return m


def _world_matrices(doc: dict[str, Any]) -> dict[int, np.ndarray]:
    nodes = doc.get("nodes") or []
    scene = (doc.get("scenes") or [{}])[int(doc.get("scene", 0) or 0)]
    world: dict[int, np.ndarray] = {}
    stack = [(int(i), np.eye(4)) for i in scene.get("nodes") or []]
    while stack:
        index, parent = stack.pop()
        if index in world:
            continue
        world[index] = parent @ _local_matrix(nodes[index])
        stack.extend((int(c), world[index]) for c in nodes[index].get("children") or [])
    return world


def _world_points(glb: Glb) -> np.ndarray:
    """Every vertex of the scene in world space, skinned meshes in bind pose."""
    doc = glb.doc
    world = _world_matrices(doc)
    chunks: list[np.ndarray] = []
    for index, matrix in world.items():
        node = doc["nodes"][index]
        if "mesh" not in node:
            continue
        skin = doc["skins"][node["skin"]] if "skin" in node and doc.get("skins") else None
        joint_mats = None
        if skin is not None:
            joints = [int(j) for j in skin.get("joints") or []]
            if "inverseBindMatrices" in skin:
                ibm = _accessor_array(glb, int(skin["inverseBindMatrices"])).reshape(-1, 4, 4).transpose(0, 2, 1)
            else:
                ibm = np.repeat(np.eye(4)[None], len(joints), axis=0)
            joint_mats = np.stack([world.get(j, np.eye(4)) for j in joints]) @ ibm
        for prim in doc["meshes"][node["mesh"]].get("primitives") or []:
            attrs = prim.get("attributes") or {}
            if "POSITION" not in attrs:
                continue
            pos = _accessor_array(glb, int(attrs["POSITION"]))
            homo = np.hstack([pos, np.ones((len(pos), 1))])
            if joint_mats is not None and "JOINTS_0" in attrs and "WEIGHTS_0" in attrs:
                joints_idx = _accessor_array(glb, int(attrs["JOINTS_0"])).astype(np.int64)
                weights = _accessor_array(glb, int(attrs["WEIGHTS_0"]))
                total = weights.sum(axis=1, keepdims=True)
                weights = np.divide(weights, total, out=np.zeros_like(weights), where=total > 0)
                skinned = np.zeros((len(pos), 4))
                for k in range(joints_idx.shape[1]):
                    mats = joint_mats[np.clip(joints_idx[:, k], 0, len(joint_mats) - 1)]
                    skinned += weights[:, k:k + 1] * np.einsum("nij,nj->ni", mats, homo)
                chunks.append(skinned[:, :3])
            else:
                chunks.append((homo @ matrix.T)[:, :3])
    if not chunks:
        raise GlbError("INVALID_MODEL", "模型里没有网格")
    return np.vstack(chunks)


@dataclass
class NormalizeResult:
    height: float
    scale: float


def normalize_transform(
    in_path: str,
    out_path: str,
    *,
    height: float = 0.0,
    rotate_deg: int = 0,
    ground: bool = True,
    center: bool = True,
) -> NormalizeResult:
    """Turn (about the up axis), scale to ``height`` metres (0 keeps the size),
    put the feet on y=0 and centre it, through one new root node."""
    glb = read_glb(in_path)
    points = _world_points(glb)
    angle = math.radians(rotate_deg % 360)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    rot = np.array([[cos_a, 0.0, sin_a], [0.0, 1.0, 0.0], [-sin_a, 0.0, cos_a]])
    turned = points @ rot.T
    size = float(turned[:, 1].max() - turned[:, 1].min())
    scale = height / size if height > 0 and size > 1e-9 else 1.0
    q = turned * scale
    offset = np.zeros(3)
    if center:
        offset[0] = -(q[:, 0].max() + q[:, 0].min()) / 2
        offset[2] = -(q[:, 2].max() + q[:, 2].min()) / 2
    if ground:
        offset[1] = -q[:, 1].min()
    doc = glb.doc
    scene = (doc.get("scenes") or [{}])[int(doc.get("scene", 0) or 0)]
    half = angle / 2
    root = {
        "name": ROOT_NODE_NAME,
        "children": list(scene.get("nodes") or []),
        "translation": [float(v) for v in offset],
        "rotation": [0.0, math.sin(half), 0.0, math.cos(half)],
        "scale": [scale, scale, scale],
    }
    doc.setdefault("nodes", []).append(root)
    scene["nodes"] = [len(doc["nodes"]) - 1]
    write_glb(glb, out_path)
    return NormalizeResult(height=round(size * scale, 4), scale=round(scale, 6))


def glb_stats(path: str) -> dict[str, Any]:
    """Triangles, vertices, joints, clips and file size of a GLB."""
    glb = read_glb(path)
    doc = glb.doc
    triangles = 0
    vertices = 0
    for mesh in doc.get("meshes") or []:
        for prim in mesh.get("primitives") or []:
            if prim.get("mode", 4) != 4:
                continue
            pos = (prim.get("attributes") or {}).get("POSITION")
            if pos is not None:
                vertices += int(doc["accessors"][pos]["count"])
            if "indices" in prim:
                triangles += int(doc["accessors"][prim["indices"]]["count"]) // 3
            elif pos is not None:
                triangles += int(doc["accessors"][pos]["count"]) // 3
    joints = sum(len(s.get("joints") or []) for s in doc.get("skins") or [])
    clips = [str(a.get("name") or "") for a in doc.get("animations") or []]
    try:
        points = _world_points(glb)
        height = round(float(points[:, 1].max() - points[:, 1].min()), 4)
    except (GlbError, KeyError, IndexError, ValueError):
        height = None
    return {
        "triangles": triangles,
        "vertices": vertices,
        "joints": joints,
        "clips": clips,
        "height": height,
        "file_size": Path(path).stat().st_size,
    }
