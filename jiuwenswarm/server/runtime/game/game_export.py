# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Export card: check a model against a game's budget, then copy it into the
game's folder under the file name the game loads (e.g. ``SP03.glb``).

Checks (each passes, fails, or is skipped when its limit is unset):

- ``triangles``: at most ``max_triangles``;
- ``file_size``: at most ``max_mb`` megabytes;
- ``skeleton``: ``rigged`` needs any skin; ``mixamo`` needs Mixamo's core
  bones (``MIXAMO_CORE``, named ``mixamorig…``; three.js drops the colon when
  loading). Extra helper joints such as Meshy's ``headfront`` are allowed;
- ``clips``: every required clip name is present (case-insensitive).

Copying writes outside the app's data folder, so it is only offered on the
personal edition, only into an existing folder under the user's home folder,
with a plain ``*.glb`` file name, and never overwrites unless asked.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from jiuwenswarm.common.edition import is_enterprise
from jiuwenswarm.server.runtime.game.game_glb import GlbError, clip_info, glb_stats, read_glb

SKELETON_RULES = ("none", "rigged", "mixamo")
MIXAMO_CORE = ("Hips", "Spine", "Head", "LeftArm", "RightArm", "LeftUpLeg", "RightUpLeg")
MAX_REQUIRED_CLIPS = 20
_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.glb$")
_CLIP_SPLIT = re.compile(r"[,，、;；\n]+")


class GameExportError(Exception):
    """Export card failure with a code, the same shape as the other lab cards."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def parse_spec(params: dict[str, Any]) -> dict[str, Any]:
    """Read the card's budget fields.

    Raises:
        GameExportError: A limit is not a non-negative number or the skeleton
            rule is unknown.
    """
    try:
        max_triangles = int(params.get("max_triangles") or 0)
        max_mb = float(params.get("max_mb") or 0)
    except (TypeError, ValueError) as exc:
        raise GameExportError("INVALID_PARAMS", "面数和文件大小上限必须是数字") from exc
    if max_triangles < 0 or max_mb < 0:
        raise GameExportError("INVALID_PARAMS", "上限不能是负数")
    skeleton = str(params.get("skeleton") or "none")
    if skeleton not in SKELETON_RULES:
        raise GameExportError("INVALID_PARAMS", f"不支持的骨架要求 {skeleton}")
    raw = params.get("required_clips") or ""
    names = raw if isinstance(raw, list) else _CLIP_SPLIT.split(str(raw))
    clips = list(dict.fromkeys(str(n).strip() for n in names if str(n).strip()))
    if len(clips) > MAX_REQUIRED_CLIPS:
        raise GameExportError("INVALID_PARAMS", f"必需动作最多 {MAX_REQUIRED_CLIPS} 个")
    return {"max_triangles": max_triangles, "max_mb": max_mb, "skeleton": skeleton, "required_clips": clips}


def check_model(path: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Measure the model and compare it with ``spec`` (see module docstring).

    Raises:
        GameExportError: The file is not a readable GLB.
    """
    try:
        stats = glb_stats(path)
        clips = clip_info(path)
        doc = read_glb(path).doc
    except (GlbError, OSError) as exc:
        raise GameExportError("INVALID_MODEL", f"无法读取模型: {exc}") from exc
    joint_names = [
        str((doc.get("nodes") or [])[int(j)].get("name") or "")
        for skin in doc.get("skins") or []
        for j in skin.get("joints") or []
    ]
    size_mb = round(stats["file_size"] / 1_000_000, 2)
    checks: list[dict[str, Any]] = []
    if spec["max_triangles"]:
        checks.append({"key": "triangles", "ok": stats["triangles"] <= spec["max_triangles"],
                       "value": stats["triangles"], "limit": spec["max_triangles"]})
    if spec["max_mb"]:
        checks.append({"key": "file_size", "ok": size_mb <= spec["max_mb"], "value": size_mb, "limit": spec["max_mb"]})
    if spec["skeleton"] != "none":
        rigged = bool(joint_names)
        bare = {n.replace(":", "").removeprefix("mixamorig") for n in joint_names if n.startswith("mixamorig")}
        missing_bones = [b for b in MIXAMO_CORE if b not in bare]
        mixamo = rigged and not missing_bones
        ok = mixamo if spec["skeleton"] == "mixamo" else rigged
        checks.append({"key": "skeleton", "ok": ok, "value": len(joint_names), "limit": spec["skeleton"],
                       "detail": "mixamo" if mixamo else ("other" if rigged else "none"),
                       "missing": missing_bones if rigged else []})
    if spec["required_clips"]:
        have = {c["name"].strip().lower() for c in clips}
        missing = [n for n in spec["required_clips"] if n.lower() not in have]
        checks.append({"key": "clips", "ok": not missing, "value": [c["name"] for c in clips],
                       "limit": spec["required_clips"], "missing": missing})
    return {
        "checks": checks,
        "passed": all(c["ok"] for c in checks),
        "stats": {"triangles": stats["triangles"], "joints": stats["joints"], "file_mb": size_mb,
                  "clips": clips, "height": stats["height"]},
    }


def resolve_target(target_dir: str, file_name: str) -> Path:
    """The file to write, after the safety rules in the module docstring.

    Raises:
        GameExportError: Enterprise edition, a folder that is missing, not a
            folder or outside the home folder, or an unsafe file name.
    """
    if is_enterprise():
        raise GameExportError("NOT_AVAILABLE", "企业版不支持导出到本机文件夹，请下载模型后自行放入游戏工程")
    if not _FILE_NAME.match(file_name or ""):
        raise GameExportError("INVALID_PARAMS", "文件名只能包含字母、数字、点、下划线、短横线，并以 .glb 结尾")
    raw = (target_dir or "").strip()
    if not raw:
        raise GameExportError("INVALID_PARAMS", "请填写目标文件夹")
    folder = Path(raw).expanduser()
    if not folder.is_absolute():
        raise GameExportError("INVALID_PARAMS", "目标文件夹需要是完整路径")
    folder = folder.resolve()
    home = Path.home().resolve()
    if folder != home and home not in folder.parents:
        raise GameExportError("INVALID_PARAMS", "只能导出到你的用户目录下的文件夹")
    if not folder.is_dir():
        raise GameExportError("INVALID_PARAMS", f"目标文件夹不存在: {folder}")
    return folder / file_name


def export_model(source_path: str, target: Path, *, overwrite: bool) -> dict[str, Any]:
    """Copy the model to ``target`` (atomic replace).

    Raises:
        GameExportError: The file exists and ``overwrite`` is false, or the copy failed.
    """
    if target.exists() and not overwrite:
        raise GameExportError("EXISTS", f"目标文件已存在: {target.name}；勾选「覆盖已有文件」后再导出")
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        shutil.copyfile(source_path, tmp)
        os.replace(tmp, target)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise GameExportError("EXPORT_FAILED", f"写入文件失败: {exc}") from exc
    return {"path": str(target), "bytes": target.stat().st_size, "at": time.time()}
