# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Pure-Python GLB tools for the model refining cards.

These run without Blender, so the refining cards keep working on machines
where it is not installed:

- ``merge_actions``: copy the animation clips of several GLBs that share a
  skeleton (bones matched by node name) into the first one, so a character
  ships as one file with every clip. Mesh, textures and skin of the first
  GLB are kept byte for byte.
- ``normalize_transform``: stand a model on the ground, centred, turned
  and scaled to a height, by wrapping the scene in one new root node. The
  mesh data is not touched, so it works on rigged and animated models too.
- ``glb_stats``: triangles, vertices, joints and clips, for the card.
- ``rename_clips``: give animation clips readable names (Meshy names motion
  clips after its task ids).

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
