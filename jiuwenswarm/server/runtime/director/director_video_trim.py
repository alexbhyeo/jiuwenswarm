# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Trim (and optionally crop) a video locally with ffmpeg: the 视频剪裁 Lab card.

Used to cut a motion reference out of a long video, for example the seconds of a
choreography video that match one shot, and to crop away labels or a second
dancer before the clip is handed to a video model.
"""

from __future__ import annotations

import asyncio
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from jiuwenswarm.server.runtime.director.director_clip_compose import resolve_ffmpeg

# A cropped box in source pixels, ffmpeg style: width:height:x:y.
_RE_CROP = re.compile(r"^\s*(\d+)\s*:\s*(\d+)\s*:\s*(\d+)\s*:\s*(\d+)\s*$")
MAX_TRIM_SECONDS = 60.0


class TrimError(ValueError):
    """The trim request is invalid or ffmpeg failed."""


@dataclass(frozen=True)
class TrimSpec:
    """What to keep: [start, end) in seconds, an optional crop box and the soundtrack."""

    start: float
    end: float
    crop: tuple[int, int, int, int] | None = None
    keep_audio: bool = False


def parse_trim_spec(start: object, end: object, crop: object = "", keep_audio: object = False) -> TrimSpec:
    """Validate raw RPC values into a TrimSpec.

    Raises:
        TrimError: when the times or the crop box are not usable.
    """
    try:
        begin, finish = float(start), float(end)
    except (TypeError, ValueError) as exc:
        raise TrimError("trim_start and trim_end must be numbers of seconds") from exc
    if begin < 0 or finish <= begin:
        raise TrimError("trim_end must be later than trim_start, and trim_start at least 0")
    if finish - begin > MAX_TRIM_SECONDS:
        raise TrimError(f"a trimmed clip can be at most {MAX_TRIM_SECONDS:.0f} seconds")
    box = None
    text = str(crop or "").strip()
    if text:
        match = _RE_CROP.match(text)
        if not match:
            raise TrimError("crop must be width:height:x:y in pixels, for example 640:590:0:90")
        box = tuple(int(v) for v in match.groups())
        if box[0] < 16 or box[1] < 16:
            raise TrimError("the crop box must be at least 16 pixels wide and high")
    return TrimSpec(begin, finish, box, bool(keep_audio))


def trim_args(source: str, target: str, spec: TrimSpec) -> list[str]:
    """ffmpeg arguments (without the executable) that cut ``spec`` out of ``source``."""
    filters = []
    if spec.crop:
        width, height, x, y = spec.crop
        filters.append(f"crop={width}:{height}:{x}:{y}")
    # Even sizes keep libx264 and yuv420p happy after an odd crop.
    filters.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
    args = [
        "-y", "-v", "error", "-ss", f"{spec.start:.3f}", "-i", source, "-t", f"{spec.end - spec.start:.3f}",
        "-vf", ",".join(filters), "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p",
    ]
    args += ["-c:a", "aac", "-b:a", "192k"] if spec.keep_audio else ["-an"]
    return [*args, "-movflags", "+faststart", target]


async def trim_video(source: str, save_dir: str, spec: TrimSpec) -> str:
    """Write the trimmed clip into ``save_dir``/trimmed_videos and return its path.

    Raises:
        TrimError: when the source is missing or ffmpeg fails.
    """
    if not Path(source).is_file():
        raise TrimError("the input video file is missing")
    folder = Path(save_dir) / "trimmed_videos"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"trim_{secrets.token_hex(4)}.mp4"
    process = await asyncio.create_subprocess_exec(
        resolve_ffmpeg(), *trim_args(source, str(target), spec),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate()
    if process.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        target.unlink(missing_ok=True)
        detail = stderr.decode("utf-8", "replace").strip()[-300:]
        raise TrimError(f"ffmpeg could not trim the video: {detail or process.returncode}")
    return str(target)
