# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Model refining cards: cleanup, action merge, Ferris wheel spin and staff walk.

Blender is optional. Each card picks an engine when it is submitted:

==============  ===========================  ==============================
Card            Blender found                Blender missing
==============  ===========================  ==============================
cleanup         Blender: repair + transform  built-in: transform only
action merge    built-in (``game_glb``)      built-in (``game_glb``)
wheel spin      Blender: rebuild and turn    not available
staff walk      Blender: reweight and walk   not available
==============  ===========================  ==============================

Blender runs headless (``blender -b --factory-startup``) with one of the fixed
scripts in ``blender_scripts/`` and a JSON job file. Cards only
pass preset options; no caller-provided Python ever reaches Blender.

Settings (``.env``): ``BLENDER_ENABLED`` (empty means on) and an optional
``BLENDER_PATH``; without a path the usual install locations are searched.
"""

from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SCRIPT_PATH = Path(__file__).parent / "blender_scripts" / "refine_model.py"
WHEEL_SPIN_SCRIPT = Path(__file__).parent / "blender_scripts" / "wheel_spin.py"
STAFF_WALK_SCRIPT = Path(__file__).parent / "blender_scripts" / "staff_walk.py"
RUN_TIMEOUT_SECONDS = 600
VERSION_TIMEOUT_SECONDS = 30
# Blender loads whole models into memory; run at most this many at once.
MAX_PARALLEL_RUNS = 2
_OUTPUT_TAIL_CHARS = 1500

# Card options.
CLEANUP_HEIGHTS = (0.0, 1.0, 1.5, 1.7, 1.8, 2.0, 3.0)
ROTATIONS = (0, 90, 180, 270)
# Ferris wheel spin: capsule count (0 = as many as the model shows) and seconds per turn.
WHEEL_CAPSULES = (0, 16, 20, 24, 28, 32, 40)
WHEEL_PERIODS = (10, 15, 20, 30, 60)
# Staff walk: which hand holds the staff, seconds per two steps, half stride / leg length.
STAFF_HANDS = ("auto", "left", "right")
STAFF_SECONDS = (1.0, 1.25, 1.5)
STAFF_STRIDES = (0.26, 0.36, 0.46)

_run_slots = asyncio.Semaphore(MAX_PARALLEL_RUNS)
_version_cache: dict[str, str] = {}


class GameItemBlenderError(Exception):
    """Refining card failure with a code, the same shape as the other lab cards."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def blender_enabled() -> bool:
    """The settings switch; an empty value counts as on (auto-detect)."""
    value = str(os.environ.get("BLENDER_ENABLED", "")).strip().lower()
    return value not in ("0", "false", "no", "off")


def _candidates() -> list[str]:
    if sys.platform == "darwin":
        return [
            "/Applications/Blender.app/Contents/MacOS/Blender",
            str(Path.home() / "Applications/Blender.app/Contents/MacOS/Blender"),
        ]
    if sys.platform.startswith("win"):
        roots = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")]
        found: list[str] = []
        for root in roots:
            if root:
                found.extend(sorted(glob.glob(os.path.join(root, "Blender Foundation", "Blender*", "blender.exe")), reverse=True))
        return found
    return ["/usr/bin/blender", "/usr/local/bin/blender", "/snap/bin/blender", "/opt/blender/blender"]


def find_blender() -> str | None:
    """The Blender executable to use, or None when off or not installed."""
    if not blender_enabled():
        return None
    configured = os.environ.get("BLENDER_PATH", "").strip()
    if configured:
        path = Path(configured).expanduser()
        if path.is_dir() and sys.platform == "darwin":
            path = path / "Contents" / "MacOS" / "Blender"
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    on_path = shutil.which("blender")
    if on_path:
        return on_path
    return next((c for c in _candidates() if Path(c).is_file() and os.access(c, os.X_OK)), None)


async def blender_version(path: str) -> str:
    """``Blender 5.3.1`` style version string (cached per executable)."""
    if path in _version_cache:
        return _version_cache[path]
    try:
        proc = await asyncio.create_subprocess_exec(
            path, "--version", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=VERSION_TIMEOUT_SECONDS)
    except (OSError, asyncio.TimeoutError) as exc:
        raise GameItemBlenderError("BLENDER_UNAVAILABLE", f"无法运行 Blender: {exc!r}") from exc
    first = next((line.strip() for line in out.decode("utf-8", "replace").splitlines() if line.startswith("Blender")), "")
    if not first:
        raise GameItemBlenderError("BLENDER_UNAVAILABLE", "这个程序不是 Blender")
    _version_cache[path] = first
    return first


@dataclass
class BlenderStatus:
    available: bool
    path: str | None = None
    version: str | None = None
    enabled: bool = True
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "path": self.path,
            "version": self.version,
            "enabled": self.enabled,
            "error": self.error,
        }


async def blender_status() -> BlenderStatus:
    enabled = blender_enabled()
    path = find_blender()
    if not path:
        return BlenderStatus(available=False, enabled=enabled)
    try:
        version = await blender_version(path)
    except GameItemBlenderError as exc:
        return BlenderStatus(available=False, path=path, enabled=enabled, error=str(exc))
    return BlenderStatus(available=True, path=path, version=version, enabled=enabled)


def check_cleanup_options(params: dict[str, Any]) -> dict[str, Any]:
    """Validate the cleanup card's options.

    Raises:
        GameItemBlenderError: An option is outside its preset list.
    """
    try:
        height = float(params.get("height") or 0)
        rotate = int(params.get("rotate_deg") or 0)
    except (TypeError, ValueError) as exc:
        raise GameItemBlenderError("INVALID_PARAMS", "高度和旋转角度必须是数字") from exc
    if height not in CLEANUP_HEIGHTS:
        raise GameItemBlenderError("INVALID_PARAMS", f"不支持的高度 {height:g} 米")
    if rotate not in ROTATIONS:
        raise GameItemBlenderError("INVALID_PARAMS", f"旋转角度只能是 {', '.join(map(str, ROTATIONS))}")
    return {
        "height": height,
        "rotate_deg": rotate,
        "ground": params.get("ground", True) is not False,
        "center": params.get("center", True) is not False,
        "repair": params.get("repair", True) is not False,
    }


def check_wheel_spin_options(params: dict[str, Any]) -> dict[str, Any]:
    """Validate the Ferris wheel spin card's options.

    Raises:
        GameItemBlenderError: An option is outside its preset list.
    """
    try:
        capsules = int(params.get("capsules") or 0)
        period = int(params.get("period") or 20)
    except (TypeError, ValueError) as exc:
        raise GameItemBlenderError("INVALID_PARAMS", "吊舱数量和旋转周期必须是数字") from exc
    if capsules not in WHEEL_CAPSULES:
        raise GameItemBlenderError("INVALID_PARAMS", f"吊舱数量只能是 {', '.join(map(str, WHEEL_CAPSULES))}（0 为按模型）")
    if period not in WHEEL_PERIODS:
        raise GameItemBlenderError("INVALID_PARAMS", f"旋转一圈只能是 {', '.join(map(str, WHEEL_PERIODS))} 秒")
    return {"capsules": capsules, "period": period, "level": params.get("level", True) is not False}


def check_staff_walk_options(params: dict[str, Any]) -> dict[str, Any]:
    """Validate the staff walk card's options.

    Raises:
        GameItemBlenderError: An option is outside its preset list.
    """
    hand = str(params.get("hand") or "auto").strip().lower()
    try:
        seconds = float(params.get("seconds") or 1.25)
        stride = float(params.get("stride") or 0.36)
    except (TypeError, ValueError) as exc:
        raise GameItemBlenderError("INVALID_PARAMS", "节奏和步幅必须是数字") from exc
    if hand not in STAFF_HANDS:
        raise GameItemBlenderError("INVALID_PARAMS", f"持杖手只能是 {', '.join(STAFF_HANDS)}")
    if seconds not in STAFF_SECONDS:
        raise GameItemBlenderError("INVALID_PARAMS", f"每两步只能是 {', '.join(map(str, STAFF_SECONDS))} 秒")
    if stride not in STAFF_STRIDES:
        raise GameItemBlenderError("INVALID_PARAMS", f"步幅只能是 {', '.join(map(str, STAFF_STRIDES))}")
    return {"hand": hand, "seconds": seconds, "stride": stride}


async def run_blender_job(
    blender: str,
    job: dict[str, Any],
    *,
    timeout: float = RUN_TIMEOUT_SECONDS,
    script: Path = SCRIPT_PATH,
) -> dict[str, Any]:
    """Run a fixed Blender script (``refine_model.py`` by default) on one job.

    Returns the script's result dict.

    Raises:
        GameItemBlenderError: Blender failed, timed out or wrote no result.
    """
    async with _run_slots:
        with tempfile.TemporaryDirectory(prefix="jiuwen_blender_") as tmp:
            job_path = Path(tmp) / "job.json"
            result_path = Path(tmp) / "result.json"
            job_path.write_text(json.dumps({**job, "result": str(result_path)}), encoding="utf-8")
            try:
                proc = await asyncio.create_subprocess_exec(
                    blender, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3",
                    "--python", str(script), "--", str(job_path),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                )
            except OSError as exc:
                raise GameItemBlenderError("BLENDER_UNAVAILABLE", f"无法启动 Blender: {exc!r}") from exc
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except asyncio.TimeoutError as exc:
                proc.kill()
                await proc.wait()
                raise GameItemBlenderError("TIMEOUT", f"Blender 处理超过 {int(timeout)} 秒，已停止") from exc
            if not result_path.is_file():
                tail = out.decode("utf-8", "replace")[-_OUTPUT_TAIL_CHARS:]
                logger.warning("Blender job wrote no result (exit %s): %s", proc.returncode, tail)
                raise GameItemBlenderError("BLENDER_FAILED", f"Blender 没有完成处理（退出码 {proc.returncode}）")
            result = json.loads(result_path.read_text(encoding="utf-8"))
    if not result.get("ok"):
        logger.warning("Blender job failed: %s", result.get("trace"))
        raise GameItemBlenderError("BLENDER_FAILED", f"Blender 处理失败: {result.get('error')}")
    return result
