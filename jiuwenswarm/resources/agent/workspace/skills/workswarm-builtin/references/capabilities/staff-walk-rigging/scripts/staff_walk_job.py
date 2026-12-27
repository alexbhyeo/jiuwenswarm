# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Inspect or build a staff walk and render it for review.

    python staff_walk_job.py inspect <model.glb> <work folder>
    python staff_walk_job.py build <model.glb> <work folder> --name round1 [--fixes fixes.json]

The rig and walk come from the lab card's own Blender script; this helper only
passes it a job, prints the result and renders a contact sheet.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from jiuwenswarm.server.runtime.game.game_item_blender import (
    STAFF_WALK_SCRIPT,
    GameItemBlenderError,
    find_blender,
    run_blender_job,
)

RENDER_SCRIPT = Path(__file__).with_name("render_sheet.py")
RENDER_TIMEOUT_SECONDS = 300
TILE = (340, 400)


def render(blender: str, model: Path, sheet: Path, *, inspect: bool) -> None:
    """Render the model's tiles in Blender and join them into one labelled picture."""
    with tempfile.TemporaryDirectory(prefix="staff_walk_") as tmp:
        done = subprocess.run(
            [blender, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3", "--python", str(RENDER_SCRIPT),
             "--", str(model), tmp, "inspect" if inspect else "walk", str(STAFF_WALK_SCRIPT)],
            capture_output=True, text=True, timeout=RENDER_TIMEOUT_SECONDS, check=False,
        )
        info_path = Path(tmp) / "info.json"
        if done.returncode or not info_path.is_file():
            raise SystemExit(f"rendering failed: {done.stdout[-600:]}{done.stderr[-300:]}")
        info = json.loads(info_path.read_text(encoding="utf-8"))
        rows, width, height = info["rows"], info["width"], info["height"]
        page = Image.new("RGB", (width * max(len(r) for r in rows), height * len(rows)), "white")
        for y, row in enumerate(rows):
            for x, tile in enumerate(row):
                picture = Image.open(Path(tmp) / tile["file"]).convert("RGB")
                draw = ImageDraw.Draw(picture)
                for line in tile.get("grid", []):
                    draw.line([tuple(line["from"]), tuple(line["to"])], fill=line["colour"])
                    draw.text((line["at"][0], line["at"][1]), line["label"], fill=line["colour"])
                draw.text((8, height - 18), tile["title"], fill="black")
                page.paste(picture, (x * width, y * height))
        page.save(sheet)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or build a staff walk.")
    parser.add_argument("action", choices=["inspect", "build"])
    parser.add_argument("model", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--name", default="walk")
    parser.add_argument("--fixes", type=Path)
    parser.add_argument("--hand", default="auto", choices=["auto", "left", "right"])
    parser.add_argument("--seconds", type=float, default=1.25)
    parser.add_argument("--stride", type=float, default=0.36)
    args = parser.parse_args()
    blender = find_blender()
    if not blender:
        print("Blender was not found. Install it or set BLENDER_PATH.", file=sys.stderr)
        return 2
    model = args.model.resolve()
    args.work.mkdir(parents=True, exist_ok=True)
    out = (args.work / f"{args.name}.glb").resolve()
    if out == model:
        print("The result must not overwrite the source model; choose another --name.", file=sys.stderr)
        return 2
    inspect = args.action == "inspect"
    job = {
        "input": str(model),
        "outputs": [str(out)],
        "inspect": inspect,
        "staff_walk": {"hand": args.hand, "seconds": args.seconds, "stride": args.stride},
        "fixes": json.loads(args.fixes.read_text(encoding="utf-8")) if args.fixes else {},
    }
    try:
        result = asyncio.run(run_blender_job(blender, job, script=STAFF_WALK_SCRIPT))
    except GameItemBlenderError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    result.pop("ok", None)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    sheet = args.work / ("inspect.png" if inspect else f"{args.name}.png")
    render(blender, model if inspect else out, sheet, inspect=inspect)
    print(f"sheet: {sheet.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
