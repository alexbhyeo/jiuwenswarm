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
    """What the helper read: the lines top-down, and why there are none when empty.

    ``boxes`` are the same lines with where each sits, ``(text, x, y, width)`` as fractions of
    the window from its top-left corner: ``x`` its left edge, ``y`` its vertical middle
    (steadier than its top, which tall characters raise), for callers that need the layout
    (``code_watch``).
    """

    lines: list[str] = field(default_factory=list)
    permission: bool = False
    error: str | None = None
    boxes: list[tuple[str, float, float, float]] = field(default_factory=list)
    window: int | None = None  # the window read (its macOS window number)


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
    found = [line for line in data.get("lines", []) if line.get("text")]
    return WindowText(
        lines=[str(line["text"]) for line in found],
        permission=bool(data.get("permission")),
        error=data.get("error"),
        boxes=[(str(line["text"]), float(line.get("x", 0)), float(line.get("y", 0)) + float(line.get("h", 0)) / 2,
                float(line.get("w", 0))) for line in found],
        window=data.get("window") if isinstance(data.get("window"), int) else None,
    )


def read_window(pid: int, languages: str | None = None) -> WindowText:
    """The text in process ``pid``'s front main-sized window, also when other windows cover
    it; when none is on this desktop, its largest main-sized window elsewhere (another
    desktop, minimised). ``languages``: recognition languages in order, comma-separated
    (default Chinese, then English)."""
    return _run("window", str(pid), *([languages] if languages else []))


def capture_window(pid: int, out: Path, crop: tuple[float, float, float, float]) -> tuple[int | None, str | None]:
    """Save the ``crop`` ``(x, y, width, height)``, fractions from the top-left, of process
    ``pid``'s front main-sized window as a PNG at ``out``. Returns ``(window, error)``: the
    window's number, and None when saved, else why not."""
    result = _run("capture", str(pid), str(out), ",".join(f"{value:.5f}" for value in crop))
    error = result.error if result.error or not out.is_file() else None
    return result.window, error


def list_windows(pid: int) -> tuple[list[int], str | None]:
    """Process ``pid``'s main-sized windows on this desktop, front to back (their macOS window
    numbers), and why there are none when that is an error."""
    command = _command()
    if command is None:
        return [], "no Swift toolchain (install the Xcode command line tools)"
    try:
        result = subprocess.run(
            [*command, "windows", str(pid)], capture_output=True, text=True, timeout=RUN_SECONDS, check=False,
        )
        data = json.loads(result.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError) as error:
        return [], f"OCR helper failed: {error}"
    windows = [number for number in data.get("windows") or [] if isinstance(number, int)]
    return windows, data.get("error")


def capture_window_number(window: int, out: Path) -> str | None:
    """Save window ``window`` (a macOS window number) as a PNG at ``out``, as it looks even
    behind other windows; None when saved, else why not."""
    try:
        result = subprocess.run(
            ["/usr/sbin/screencapture", "-x", "-o", "-l", str(window), str(out)],
            capture_output=True, text=True, timeout=RUN_SECONDS, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"screencapture failed: {error}"
    if result.returncode != 0 or not out.is_file():
        return f"screencapture failed: {(result.stderr or '').strip()[:200] or result.returncode}"
    return None


def read_image(path: Path) -> WindowText:
    """The text in an image file (tests, and ``stocks scan --image``)."""
    return _run("image", str(path))
