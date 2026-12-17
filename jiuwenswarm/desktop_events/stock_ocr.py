# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Reading the text of an app's window on macOS, for the stock watch (``stocks.py``).

``assets/stock_ocr.swift`` captures the window and runs macOS's own text recognition (the
Vision framework), so the screenshot never leaves this Mac and no image-capable model is
needed. It is compiled once with ``swiftc`` into ``<root>/run/bin/`` (keyed by a hash of its
source, so an edit rebuilds it); without ``swiftc`` it runs through the ``swift``
interpreter instead, which is slower.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.desktop_events import events

SOURCE = Path(__file__).parent / "assets" / "stock_ocr.swift"
BUILD_SECONDS = 180
RUN_SECONDS = 60


@dataclass
class WindowText:
    """What the helper read: the lines top-down, and why there are none when empty."""

    lines: list[str] = field(default_factory=list)
    permission: bool = False
    error: str | None = None


def helper_path() -> Path:
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:12]
    return get_user_workspace_dir() / "run" / "bin" / f"desktop-events-ocr-{digest}"


def _command() -> list[str] | None:
    """The helper to run: the compiled one (built now if missing), else the interpreter."""
    binary = helper_path()
    if binary.is_file():
        return [str(binary)]
    swiftc = shutil.which("swiftc")
    if swiftc:
        binary.parent.mkdir(parents=True, exist_ok=True)
        building = binary.with_suffix(".building")
        try:
            result = subprocess.run(
                [swiftc, "-O", str(SOURCE), "-o", str(building)],
                capture_output=True, text=True, timeout=BUILD_SECONDS, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            events.log_line(f"stocks: could not build the OCR helper: {error}")
        else:
            if result.returncode == 0:
                building.replace(binary)
                for old in binary.parent.glob("desktop-events-ocr-*"):
                    if old != binary:
                        old.unlink(missing_ok=True)
                return [str(binary)]
            events.log_line(f"stocks: could not build the OCR helper: {result.stderr.strip()[:300]}")
    swift = shutil.which("swift")
    return [swift, str(SOURCE)] if swift else None


def _run(*arguments: str) -> WindowText:
    command = _command()
    if command is None:
        return WindowText(error="no Swift toolchain (install the Xcode command line tools)")
    try:
        result = subprocess.run(
            [*command, *arguments], capture_output=True, text=True, timeout=RUN_SECONDS, check=False,
        )
        data = json.loads(result.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError) as error:
        return WindowText(error=f"OCR helper failed: {error}")
    return WindowText(
        lines=[str(line.get("text", "")) for line in data.get("lines", []) if line.get("text")],
        permission=bool(data.get("permission")),
        error=data.get("error"),
    )


def read_window(pid: int) -> WindowText:
    """The text in process ``pid``'s largest on-screen window."""
    return _run("window", str(pid))


def read_image(path: Path) -> WindowText:
    """The text in an image file (tests, and ``stocks scan --image``)."""
    return _run("image", str(path))
