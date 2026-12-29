# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Make a rigged character perform a written movement, and look at the result.

    python motion_job.py inspect <model.glb> <work folder>
    python motion_job.py build <model.glb> <work folder> --motion zapin.json --name round1 [--setup setup.json]
    python motion_job.py look <work folder>/round1.glb <work folder> --beats 10,11.5 --focus feet --view front
    python motion_job.py film <work folder>/round1.glb <work folder>
    python motion_job.py pair <work folder>/one.glb <work folder> --partner <work folder>/two.glb --apart 0.8 --name duet

``build`` writes ``round1.glb``, ``round1.json`` (the measured report) and the
contact sheet ``round1.png``. ``pair`` puts two built motions into one file, the
partner at the first one's left side. Both end with code 1 when the report has faults;
the files are kept so the fault can be looked at.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from jiuwenswarm.server.runtime.game.game_item_blender import (
    STAFF_WALK_SCRIPT,
    GameItemBlenderError,
    find_blender,
    run_blender_job,
)

BUILD_SCRIPT = Path(__file__).with_name("build_motion.py")
PAIR_SCRIPT = Path(__file__).with_name("pair_motions.py")
RENDER_SCRIPT = Path(__file__).with_name("render_motion.py")
RENDER_TIMEOUT_SECONDS = 600
FPS = 24
MOMENTS = 16
FILM_FPS = 8
VIEWS = ["front", "three-quarter", "left", "right", "back"]
FOCUS = ["body", "feet", "hands", "left_hand", "right_hand", "face", "waist"]


def shoot(blender: str, model: Path, shots: list[dict[str, Any]], size: int, folder: Path) -> list[Image.Image]:
    """Render the shots, two Blender processes at a time, and return them in order."""
    for k, shot in enumerate(shots):
        shot["file"] = str(folder / f"shot_{k:04d}.png")

    def part(which: int) -> None:
        job = folder / f"job_{which}.json"
        job.write_text(json.dumps({"model": str(model), "size": size, "shots": shots[which::2]}), encoding="utf-8")
        done = subprocess.run(
            [blender, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3", "--python", str(RENDER_SCRIPT), "--", str(job)],
            capture_output=True, text=True, timeout=RENDER_TIMEOUT_SECONDS, check=False,
        )
        if done.returncode:
            raise SystemExit(f"rendering failed: {done.stdout[-600:]}{done.stderr[-300:]}")

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(part, range(min(2, len(shots)))))
    pictures = []
    for shot in shots:
        with Image.open(shot["file"]) as picture:
            pictures.append(picture.convert("RGB"))
    return pictures


def sheet(pictures: list[Image.Image], titles: list[str], columns: int, target: Path) -> None:
    """Join labelled pictures into one page."""
    size = pictures[0].width
    page = Image.new("RGB", (size * columns, size * (-(-len(pictures) // columns))), "white")
    for k, (picture, title) in enumerate(zip(pictures, titles)):
        ImageDraw.Draw(picture).text((6, 5), title, fill=(190, 0, 0))
        page.paste(picture, (k % columns * size, k // columns * size))
    page.save(target)


def moments(report: dict[str, Any], motion: dict[str, Any]) -> list[float]:
    """Beats worth looking at: the written keys, thinned out or filled up to a full sheet."""
    beats = sorted({float(k["at"]) for k in motion.get("keys") or []})
    last = report["seconds"] * FPS / report["beat_frames"]
    if len(beats) < MOMENTS // 2:
        beats = [round(last * k / MOMENTS, 2) for k in range(MOMENTS)]
    if len(beats) > MOMENTS:
        beats = [beats[round(k * (len(beats) - 1) / (MOMENTS - 1))] for k in range(MOMENTS)]
    return beats


def read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def build(blender: str, args: argparse.Namespace, model: Path) -> int:
    inspect = args.action == "inspect"
    out = (args.work / f"{args.name}.glb").resolve()
    if out == model:
        print("The result must not overwrite the source model; choose another --name.", file=sys.stderr)
        return 2
    if not inspect and not args.motion:
        print("build needs --motion <file.json>.", file=sys.stderr)
        return 2
    try:
        motion, setup = read(args.motion) if args.motion else {}, read(args.setup) if args.setup else {}
    except (OSError, ValueError) as exc:
        print(f"refused: cannot read the motion or setup file: {exc}", file=sys.stderr)
        return 2
    job = {"input": str(model), "outputs": [str(out)], "inspect": inspect, "lib": str(STAFF_WALK_SCRIPT), "motion": motion, "setup": setup}
    try:
        report = asyncio.run(run_blender_job(blender, job, script=BUILD_SCRIPT))
    except GameItemBlenderError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    report.pop("ok", None)
    print(json.dumps(report, ensure_ascii=False))
    if inspect:
        return 0
    out.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    beats = moments(report, motion)
    shots = [{"frame": round(b * report["beat_frames"]), "view": v, "focus": "body"} for v in ("front", "left") for b in beats]
    with tempfile.TemporaryDirectory(prefix="motion_") as tmp:
        pictures = shoot(blender, out, shots, 260, Path(tmp))
    columns, count = 8, len(beats)
    tiles, titles = [], []
    for start in range(0, count, columns):                                 # front row, and the same beats from the left below it
        for row in (0, 1):
            for k in range(start, start + columns):
                tiles.append(pictures[row * count + k] if k < count else Image.new("RGB", (260, 260), "white"))
                titles.append(f"beat {beats[k]:g}" if k < count else "")
    target = out.with_suffix(".png")
    sheet(tiles, titles, columns, target)
    print(f"sheet: {target}")
    if report["faults"]:
        print("faults: " + "; ".join(report["faults"]), file=sys.stderr)
        return 1
    return 0


def pair(blender: str, args: argparse.Namespace, model: Path) -> int:
    out = (args.work / f"{args.name}.glb").resolve()
    if not args.partner or out in (model, args.partner.resolve()):
        print("pair needs --partner <other.glb>, and a new --name for the result.", file=sys.stderr)
        return 2
    try:
        reports = [read(p.with_suffix(".json")) for p in (model, args.partner.resolve())]
    except (OSError, ValueError):
        print("pair needs two models made by build, with their .json reports next to them.", file=sys.stderr)
        return 2
    job = {"input": str(model), "partner": str(args.partner.resolve()), "outputs": [str(out)], "apart": args.apart,
           "clip": args.name, "beat_frames": reports[0]["beat_frames"]}
    try:
        report = asyncio.run(run_blender_job(blender, job, script=PAIR_SCRIPT))
    except GameItemBlenderError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    report.pop("ok", None)
    report["faults"] += [f"performer {k + 1}: {fault}" for k, r in enumerate(reports) for fault in r["faults"]]
    out.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    last = round(report["seconds"] * FPS)
    frames = [round(last * k / 24) for k in range(24)]
    with tempfile.TemporaryDirectory(prefix="motion_") as tmp:
        pictures = shoot(blender, out, [{"frame": f, "view": "front", "focus": "body"} for f in frames], 320, Path(tmp))
    target = out.with_suffix(".png")
    sheet(pictures, [f"beat {f / report['beat_frames']:.1f}" for f in frames], 6, target)
    print(f"sheet: {target}")
    if report["faults"]:
        print("faults: " + "; ".join(report["faults"]), file=sys.stderr)
        return 1
    return 0


def picture(blender: str, args: argparse.Namespace, model: Path) -> int:
    try:
        report = read(model.with_suffix(".json"))
    except (OSError, ValueError):
        print("look and film need the .json report that build writes next to the model.", file=sys.stderr)
        return 2
    step, last = report["beat_frames"], round(report["seconds"] * FPS)
    with tempfile.TemporaryDirectory(prefix="motion_") as tmp:
        if args.action == "look":
            beats = [float(b) for b in args.beats.split(",") if b.strip()]
            shots = [{"frame": min(round(b * step), last), "view": v, "focus": args.focus} for b in beats for v in args.view.split(",")]
            pictures = shoot(blender, model, shots, 480, Path(tmp))
            target = args.work / f"{model.stem}_{args.focus}.png"
            sheet(pictures, [f"beat {b:g} {v}" for b in beats for v in args.view.split(",")], min(4, len(shots)), target)
        else:
            frames = range(0, last, FPS // FILM_FPS)
            wide = 1.25
            pictures = shoot(blender, model, [{"frame": f, "view": args.view.split(",")[0], "focus": "body", "fixed": True, "zoom": wide} for f in frames],
                             400, Path(tmp))
            target = args.work / f"{model.stem}.gif"
            pictures[0].save(target, save_all=True, append_images=pictures[1:], duration=1000 // FILM_FPS, loop=0)
    print(f"{args.action}: {target.resolve()}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Make a rigged character perform a written movement.")
    parser.add_argument("action", choices=["inspect", "build", "look", "film", "pair"])
    parser.add_argument("model", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--motion", type=Path)
    parser.add_argument("--setup", type=Path)
    parser.add_argument("--name", default="motion")
    parser.add_argument("--partner", type=Path)
    parser.add_argument("--apart", type=float, default=0.8, help="distance between the two, in heights of the first")
    parser.add_argument("--beats", default="0")
    parser.add_argument("--focus", default="body", choices=FOCUS)
    parser.add_argument("--view", default="front", help="one or more of " + ",".join(VIEWS))
    args = parser.parse_args()
    if any(v not in VIEWS for v in args.view.split(",")):
        parser.error("--view takes " + ", ".join(VIEWS))
    blender = find_blender()
    if not blender:
        print("Blender was not found. Install it or set BLENDER_PATH.", file=sys.stderr)
        return 2
    model = args.model.resolve()
    args.work.mkdir(parents=True, exist_ok=True)
    if args.action == "pair":
        return pair(blender, args, model)
    return build(blender, args, model) if args.action in ("inspect", "build") else picture(blender, args, model)


if __name__ == "__main__":
    sys.exit(main())
