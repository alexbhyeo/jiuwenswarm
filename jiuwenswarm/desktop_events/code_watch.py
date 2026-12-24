# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Watching what the user runs in Visual Studio Code's terminal, and telling them when a run
fails. macOS.

When the listener sees VS Code start it fires ``code-app-opened`` and starts a
``CodeWatcher`` thread. Every ``QUICK_CHECK_SECONDS`` it captures each of VS Code's windows on
this desktop (``stock_ocr.list_windows``, ``capture_window_number``; also those behind other
windows; no text recognition), and for each:

1. until it knows where the terminal panel is, sends the whole window to the vision model
   (``config.yaml``: the ``vision`` model when set up, else the default chat model), which
   answers where the terminal is. That place, widened (``widen``: the model puts its top too
   low), is sent again on its own, seen larger, which narrows its sides and says how the
   latest finished command ended (``ask_model``). No terminal on screen: it looks again every
   ``interval_seconds`` (default 30, ``code interval``) while the window keeps changing, and
   every three intervals when it does not. A failure the terminal already shows when it is
   found pops up too (the bee asks first);
2. then compares only the terminal's part of each capture, as a small grey thumbnail
   (``thumbnail``, ``difference``). Once that part has changed and then stayed the same for one
   check (the output stopped), it is sent to the model;
3. the model says whether the latest finished command failed (a traceback, an uncaught
   exception, an error message, VS Code's failure mark at its prompt): the command, the error
   line as shown, and where. A failure not shown yet pops up the bee (``report``), which asks
   whether the user wants help analysing it: 要 runs ``code-analyse`` (``analyse_failure``: the
   model reads the kept terminal picture and the code around the error, and the bee shows the
   cause and fixes), 不用 runs ``code-ignore`` (nothing more; the kept picture is deleted). The same
   failure again pops up only for a new run: since the popup, at least ``NEW_RUN_ROWS`` of the
   terminal's rows changed (new output or scrolling; typing at the prompt changes one line,
   ``rows_changed``). A run that ends well clears it.
   The model's answer never analyses the code or suggests a fix: it copies the error.

A window that changes size (resized, or moved to a screen of another resolution) has its terminal
found again at once; the failure already shown stays shown, a different one pops up.

All of this is kept per VS Code window (``TerminalView``, by the window's number), so a run in
a window the user has since left (to another VS Code window on another display) is still seen.

Each picture is deleted once sent; the terminal's picture goes to the model. It stops when the
listener sees VS Code quit (``code-app-closed``).
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from jiuwenswarm.desktop_events import events

DEFAULT_APP = "/Applications/Visual Studio Code.app"
DEFAULT_INTERVAL_SECONDS = 30
MIN_INTERVAL_SECONDS = 10
# The window is captured this often; only a changed terminal goes to the model.
QUICK_CHECK_SECONDS = 8
OPENED_EVENT = "code-app-opened"
CLOSED_EVENT = "code-app-closed"
WHOLE_WINDOW = (0.0, 0.0, 1.0, 1.0)
# Thumbnails for spotting a change: this many pixels wide, grey; a mean difference above
# CHANGE_LEVEL (0..1) counts as changed, below it is rendering noise.
THUMB_WIDTH = 160
CHANGE_LEVEL = 0.002
# A row of the terminal's thumbnail differing by more than ROW_LEVEL counts as changed; the same
# failure is a new run when at least NEW_RUN_ROWS of the rows changed since its popup (measured
# on a real terminal: typing a command 0.06, a new run's output 0.42 and more).
ROW_LEVEL = 0.01
NEW_RUN_ROWS = 0.15
# The terminal's place is raised this much (fractions of the window) above where the model put it
# (measured on 1440x814 windows: its top 0.03 to 0.07 low, cutting off the command line or, with
# only a prompt on screen, all of the text). A panel reaching below BOTTOM_PANEL is taken down to
# STATUS_BAR above the window's bottom.
TOP_MARGIN = 0.08
BOTTOM_PANEL = 0.85
STATUS_BAR = 0.035
# A window that has not changed is searched for the terminal again after this many intervals.
UNCHANGED_SEARCH_INTERVALS = 3
# The panel's edge above the model's top: looked for this far up (fractions of the window), a row
# whose pixels across the panel vary less than EDGE_SPREAD and whose mean differs from the row above
# by more than EDGE_STEP (grey levels, 0..255), ignoring EDGE_INSET pixels at each side.
EDGE_SEARCH = 0.25
EDGE_SPREAD = 4.0
EDGE_STEP = 3.0
EDGE_INSET = 10
# A terminal box smaller than this (fractions of the window) is not taken.
MIN_BOX = 0.05
VISION_SECONDS = 90


def watch_settings() -> dict:
    """``code_watch`` from settings.json, with the defaults filled in."""
    raw = events._read_settings().get("code_watch")
    raw = raw if isinstance(raw, dict) else {}
    try:
        interval = int(raw.get("interval_seconds", DEFAULT_INTERVAL_SECONDS))
    except (TypeError, ValueError):
        interval = DEFAULT_INTERVAL_SECONDS
    return {
        "app": str(raw.get("app") or DEFAULT_APP),
        "interval_seconds": max(MIN_INTERVAL_SECONDS, interval),
    }


def set_interval(seconds: int) -> int:
    """How often to look for the terminal panel while none is on screen
    (``interval_seconds``); at least ``MIN_INTERVAL_SECONDS``."""
    if seconds < MIN_INTERVAL_SECONDS:
        raise ValueError(f"the window can be searched every {MIN_INTERVAL_SECONDS} seconds at most")
    settings = events._read_settings()
    current = settings.get("code_watch") if isinstance(settings.get("code_watch"), dict) else {}
    settings["code_watch"] = {**current, "interval_seconds": seconds}
    events.write_settings(settings)
    return seconds


# ── the model ───────────────────────────────────────────────────────────────────────────

def _resolve(value: object, env: dict) -> str:
    """A config value with ``${NAME}`` / ``${NAME:-default}`` filled in from ``env``."""
    text = "" if value is None else str(value)
    return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", lambda m: env.get(m.group(1)) or (m.group(2) or ""), text)


def vision_model() -> tuple[str, str, str] | None:
    """``(api_base, api_key, model_name)`` of the model that reads the screenshots: the
    ``vision`` model in ``config.yaml`` when it is set up, else the default chat model (it
    must read images), with ``${...}`` values from ``.env`` and the environment; None when
    neither is set up."""
    import yaml
    from dotenv import dotenv_values

    config_file = events.get_config_file()
    try:
        config = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    env = {**dotenv_values(config_file.parent / ".env"), **os.environ}
    models = config.get("models") or {}
    vision = models.get("vision") if isinstance(models.get("vision"), dict) else {}
    defaults = models.get("defaults") or []
    chosen = next((item for item in defaults if isinstance(item, dict) and item.get("is_default")), None)
    chosen = chosen or next((item for item in defaults if isinstance(item, dict)), None)
    for entry in (vision, chosen or {}):
        client = entry.get("model_client_config") or {}
        base, key, name = (_resolve(client.get(field), env) for field in ("api_base", "api_key", "model_name"))
        if base and key and name:
            return base, key, name
    return None


TERMINAL_PROMPT = (
    "{picture}\n\n"
    "Find Visual Studio Code's integrated terminal: the TERMINAL tab of its bottom (or side) panel, "
    "showing shell prompts, the commands typed after them and their output. Ignore the code editor, "
    "the Output, Problems and Debug Console tabs, and any chat panel.\n\n"
    "Then take the latest command in the terminal that has finished: a new shell prompt follows its "
    "output. A command still running does not count. Decide whether it failed: a traceback, an "
    "uncaught exception, a compiler or interpreter error, \"command not found\", a non-zero exit, or "
    "VS Code's failure mark before its prompt (a red circle or cross). An error the program printed "
    "and then carried on from, ending normally, is not a failure.\n\n"
    "Reply with JSON only, no other text: {{\"terminal\": [x, y, width, height] or null, "
    "\"last_run\": null or {{\"command\": \"<the command typed after the prompt>\", \"failed\": true or "
    "false, \"error\": \"<the final error line, copied exactly, such as ZeroDivisionError: division by "
    "zero>\", \"where\": \"<the file and line of the error, with the file's full path when the terminal shows it, such as /Users/me/app.py:12, or empty>\"}}}}. "
    "\"terminal\": the whole terminal area below its tab row, empty space included, as fractions "
    "(0 to 1) of this picture from its top-left corner; null when no terminal is visible. \"last_run\": null "
    "when the terminal shows no finished command. Copy text exactly as shown. Do not explain the error "
    "or suggest a fix."
)
_WINDOW = "This is a screenshot of a Visual Studio Code window."
_PART = "This is a part of a Visual Studio Code window, cut where its terminal panel was."


@dataclass(frozen=True)
class Run:
    """The latest finished command in the terminal, as the model read it."""

    command: str
    failed: bool
    error: str = ""
    where: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (" ".join(self.command.split()), " ".join(self.error.split()))


@dataclass(frozen=True)
class Answer:
    """The terminal's place (fractions of the picture sent) and its latest finished run."""

    terminal: tuple[float, float, float, float] | None
    run: Run | None


def parse_answer(content: str) -> Answer:
    """The model's JSON reply as an ``Answer``. Raises ValueError when it has no JSON."""
    match = re.search(r"\{.*\}", content or "", re.S)
    if match is None:
        raise ValueError(f"no JSON in the reply: {(content or '')[:200]!r}")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("the reply is not a JSON object")
    box = data.get("terminal")
    terminal = None
    if isinstance(box, list) and len(box) == 4 and all(isinstance(value, (int, float)) for value in box):
        x, y, width, height = (min(1.0, max(0.0, float(value))) for value in box)
        width, height = min(width, 1.0 - x), min(height, 1.0 - y)
        if width >= MIN_BOX and height >= MIN_BOX:
            terminal = (x, y, width, height)
    last = data.get("last_run")
    run = None
    if isinstance(last, dict) and str(last.get("command") or "").strip():
        run = Run(
            command=" ".join(str(last["command"]).split()),
            failed=last.get("failed") is True,
            error=" ".join(str(last.get("error") or "").split()),
            where=" ".join(str(last.get("where") or "").split()),
        )
    return Answer(terminal, run)


def ask_model(picture: bytes, model: tuple[str, str, str], *, whole: bool) -> Answer:
    """Ask the vision ``model`` about a PNG ``picture``: the whole window (``whole``) or the
    terminal's part. Raises on a failed call or an unreadable reply."""
    import base64

    from openai import OpenAI

    content = [
        {"type": "text", "text": TERMINAL_PROMPT.format(picture=_WINDOW if whole else _PART)},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(picture).decode("ascii")}},
    ]
    api_base, api_key, model_name = model
    reply = OpenAI(api_key=api_key, base_url=api_base, timeout=VISION_SECONDS).chat.completions.create(
        model=model_name,
        response_format={"type": "json_object"},
        messages=[{"role": "user", "content": content}],
    )
    return parse_answer(reply.choices[0].message.content or "")


# ── pictures ────────────────────────────────────────────────────────────────────────────

def crop(image, box: tuple[float, float, float, float]):
    """The ``box`` part (fractions from the top-left) of a PIL ``image``."""
    width, height = image.size
    x, y, w, h = box
    left, top = int(round(x * width)), int(round(y * height))
    right, bottom = max(left + 1, int(round((x + w) * width))), max(top + 1, int(round((y + h) * height)))
    return image.crop((left, top, min(width, right), min(height, bottom)))


def within(outer: tuple[float, float, float, float], inner: tuple[float, float, float, float] | None,
           ) -> tuple[float, float, float, float] | None:
    """``inner`` (fractions of the ``outer`` part) as fractions of the whole window; None
    when there is no ``inner``."""
    if inner is None:
        return None
    x, y, width, height = outer
    ix, iy, iwidth, iheight = inner
    return (x + ix * width, y + iy * height, iwidth * width, iheight * height)


def widen(box: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """``box`` raised by ``TOP_MARGIN`` (not above the window), and, for a panel at the bottom
    (its bottom below ``BOTTOM_PANEL``), taken down to just above the status bar: the model
    puts the terminal's top up to several lines low, which cuts off a short run's command and
    can leave only empty space; new output appears at the bottom."""
    x, y, width, height = box
    top = max(0.0, y - TOP_MARGIN)
    bottom = y + height
    if bottom >= BOTTOM_PANEL:
        bottom = max(bottom, 1.0 - STATUS_BAR)
    return (x, top, width, min(1.0, bottom) - top)


def panel_edge(window, box: tuple[float, float, float, float], rough_top: float) -> float | None:
    """The nearest horizontal edge above ``rough_top`` (fractions of the window), within
    ``EDGE_SEARCH`` and across ``box``'s width: a row of one colour below another row of one
    colour that differs from it, such as the panel's top border or the bottom of its tab row
    (the background under a line of text does not count: the text row varies). The model puts the
    terminal's top up to a fifth of the window too low; the panel's own edge is exact. None
    when there is no such row."""
    import numpy as np

    grey = np.asarray(window.convert("L"), dtype=float)
    height, width = grey.shape
    left = int(box[0] * width) + EDGE_INSET
    right = int((box[0] + box[2]) * width) - EDGE_INSET
    if right - left < 20:
        return None
    band = grey[:, left:right]
    means, spreads = band.mean(axis=1), band.std(axis=1)
    start = min(height - 1, int(rough_top * height))
    stop = max(1, int((rough_top - EDGE_SEARCH) * height))
    for row in range(start, stop - 1, -1):
        # Both rows of one colour: a band meets another (a line of text above would not be).
        if spreads[row] < EDGE_SPREAD and spreads[row - 1] < EDGE_SPREAD and abs(means[row] - means[row - 1]) > EDGE_STEP:
            return row / height
    return None


def png(image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def thumbnail(image) -> tuple[tuple[int, int], bytes]:
    """A small grey copy of a PIL ``image`` for spotting changes: ``(size, pixels)``."""
    width, height = image.size
    size = (THUMB_WIDTH, max(1, round(height * THUMB_WIDTH / max(1, width))))
    small = image.convert("L").resize(size)
    return size, small.tobytes()


def difference(first: tuple[tuple[int, int], bytes] | None, second: tuple[tuple[int, int], bytes] | None) -> float:
    """How different two thumbnails are, 0..1 (mean pixel difference); 1 when either is
    missing or their sizes differ (the window was resized)."""
    if first is None or second is None or first[0] != second[0]:
        return 1.0
    a, b = first[1], second[1]
    return sum(abs(x - y) for x, y in zip(a, b)) / (255 * max(1, len(a)))


def rows_changed(first: tuple[tuple[int, int], bytes] | None, second: tuple[tuple[int, int], bytes] | None) -> float:
    """The share of thumbnail rows that differ (mean difference above ``ROW_LEVEL``), 0..1;
    1 when either is missing or their sizes differ."""
    if first is None or second is None or first[0] != second[0]:
        return 1.0
    (width, height), a = first
    b = second[1]
    changed = 0
    for row in range(height):
        start = row * width
        level = sum(abs(x - y) for x, y in zip(a[start:start + width], b[start:start + width])) / (255 * width)
        changed += level > ROW_LEVEL
    return changed / max(1, height)


# ── the popup ───────────────────────────────────────────────────────────────────────────

def short_where(where: str) -> str:
    """``where`` as the popup shows it: the file's name and line, without its folders."""
    return Path(where).name if "/" in where or "\\" in where else where


def report(run: Run, language: str, picture: bytes = b"") -> bool:
    """Show the bee for a failed run, asking whether the user wants help analysing it; the run
    and the terminal's ``picture`` are kept for ``analyse_failure``. True when it was shown."""
    events.log_line(f"code: run failed: {run.command} | {run.error}" + (f" | {run.where}" if run.where else ""))
    if sys.platform != "darwin" or not events.notification_allowed("code_error"):
        return False
    from jiuwenswarm.desktop_events import macos

    keep_failure(run, picture)
    shown = macos.show_run_failed(run.command, run.error, short_where(run.where), language)
    events.log_line("code: the bee showed the failure" if shown else "code: the bee could not be shown")
    return shown


# ── the analysis, when the user asks for it ──────────────────────────────────────────────

def failure_paths() -> tuple[Path, Path]:
    """Where the last failure waits for 要 / 不用: its details and the terminal's picture."""
    folder = events.get_user_workspace_dir() / "run"
    return folder / "desktop-events-code-failure.json", folder / "desktop-events-code-failure.png"


def keep_failure(run: Run, picture: bytes) -> None:
    """Keep the failed run and its terminal picture (private to the user) until 要 / 不用;
    a newer failure replaces it."""
    details, image = failure_paths()
    details.parent.mkdir(parents=True, exist_ok=True)
    details.write_text(json.dumps(
        {"command": run.command, "error": run.error, "where": run.where}, ensure_ascii=False) + "\n", encoding="utf-8")
    if picture:
        image.write_bytes(picture)
        os.chmod(image, 0o600)
    else:
        image.unlink(missing_ok=True)


def forget_failure() -> None:
    """Delete the kept failure (after 要 has used it, or on 不用)."""
    for path in failure_paths():
        path.unlink(missing_ok=True)


_WHERE = re.compile(r"^(?P<file>.+?):(?P<line>\d+)(?::\d+)?$")
SOURCE_LINES = 15  # lines of code on each side of the error's line sent with the analysis


def source_around(where: str) -> str:
    """The code around ``where`` (``/path/app.py:12``), numbered, when that file is on this
    Mac; empty otherwise."""
    match = _WHERE.match(where.strip())
    if match is None:
        return ""
    path, line = Path(match.group("file")).expanduser(), int(match.group("line"))
    if not path.is_absolute() or not path.is_file():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    start, end = max(1, line - SOURCE_LINES), min(len(lines), line + SOURCE_LINES)
    return "\n".join(f"{number}: {lines[number - 1]}" for number in range(start, end + 1))


ANALYSIS_PROMPT = (
    "The user ran a command in Visual Studio Code's terminal and it failed. The picture is the "
    "terminal. Command: {command}\nError: {error}\nWhere: {where}\n{source}\n"
    "Explain why it failed and give fixes the user can copy and paste into the file. Reply with JSON "
    "only, no other text: {{\"cause\": \"<why it failed>\", \"fixes\": [{{\"change\": \"<what to change: the "
    "file, the line, and which lines this code replaces>\", \"code\": \"<the corrected code to paste in "
    "their place, exactly as it should read in the file, with its indentation>\"}}]}}, at most three "
    "fixes, most likely first. Each code: whole lines only, at most 15 lines, no Markdown fences, no "
    "explanation inside it. Write the cause and each change in {language_name}: the cause in at most "
    "{cause_length}, each change in at most {change_length}."
)
_ANALYSIS_LANGUAGES = {
    "zh": ("Simplified Chinese", "60 Chinese characters", "40 Chinese characters"),
    "en": ("English", "35 words", "25 words"),
}
CODE_LINES = 15


def analysis_path() -> Path:
    """The last analysis, for 复制 (each fix's code)."""
    return events.get_user_workspace_dir() / "run" / "desktop-events-code-analysis.json"


def _clean_code(text: str) -> str:
    """A fix's code as the model wrote it, without Markdown fences or trailing blank lines."""
    lines = str(text or "").replace("\r\n", "\n").split("\n")
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    return "\n".join(line.rstrip() for line in lines[:CODE_LINES])


def analyse_failure(language: str, model: tuple[str, str, str] | None = None) -> dict | None:
    """要 on the run error alert: the vision model reads the kept terminal picture and the code
    around the error, and says why it failed and how to fix it, each fix with code to paste.
    ``{"cause", "fixes": [{"change", "code"}], "where"}``, also saved for 复制
    (``analysis_path``); None when there is nothing to analyse or the call failed. The kept
    failure is deleted afterwards."""
    import base64

    details_path, image_path = failure_paths()
    try:
        details = json.loads(details_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        events.log_line("code: nothing to analyse (no failure kept)")
        return None
    model = model or vision_model()
    if model is None:
        events.log_line("code: no model set up to analyse the failure")
        return None
    from openai import OpenAI

    language_name, cause_length, change_length = _ANALYSIS_LANGUAGES.get(language, _ANALYSIS_LANGUAGES["en"])
    where = str(details.get("where") or "")
    source = source_around(where)
    text = ANALYSIS_PROMPT.format(
        command=details.get("command") or "", error=details.get("error") or "", where=where or "unknown",
        source=f"The code around that line:\n{source}\n" if source else "",
        language_name=language_name, cause_length=cause_length, change_length=change_length,
    )
    content = [{"type": "text", "text": text}]
    if image_path.is_file():
        picture = base64.b64encode(image_path.read_bytes()).decode("ascii")
        content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{picture}"}})
    started = time.monotonic()
    try:
        api_base, api_key, model_name = model
        reply = OpenAI(api_key=api_key, base_url=api_base, timeout=VISION_SECONDS).chat.completions.create(
            model=model_name, response_format={"type": "json_object"},
            messages=[{"role": "user", "content": content}],
        )
        match = re.search(r"\{.*\}", reply.choices[0].message.content or "", re.S)
        if match is None:
            raise ValueError("no JSON in the reply")
        found = json.loads(match.group(0))
    except Exception as error:  # noqa: BLE001 - a failed analysis is said in the popup
        events.log_line(f"code: the analysis failed ({error})")
        return None
    finally:
        forget_failure()
    fixes = []
    for fix in found.get("fixes") or []:
        if not isinstance(fix, dict):
            continue
        change, code = " ".join(str(fix.get("change") or "").split()), _clean_code(fix.get("code"))
        if change or code:
            fixes.append({"change": change, "code": code})
    analysis = {"cause": " ".join(str(found.get("cause") or "").split()), "fixes": fixes[:3], "where": where}
    if not analysis["cause"] and not analysis["fixes"]:
        events.log_line("code: the analysis came back empty")
        return None
    path = analysis_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(analysis, ensure_ascii=False) + "\n", encoding="utf-8")
    events.log_line(f"code: analysed in {time.monotonic() - started:.1f}s"
                    + (" with the code around the error" if source else "") + f": {len(analysis['fixes'])} fix(es)")
    return analysis


def saved_analysis() -> dict | None:
    """The last analysis (what 复制 copies from), or None."""
    try:
        analysis = json.loads(analysis_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return analysis if isinstance(analysis, dict) else None


# What the log says when a check's outcome differs from the last one's.
_OUTCOME_NOTES = {
    "changed": "the terminal is changing; waiting until it stays the same for one check",
    "same": "the terminal has not changed",
    "no-terminal": "no terminal panel on screen",
    "no-model": "no model set up to read the screenshots",
    "off": "turned off in settings",
    "no-permission": "screen recording not allowed",
    "ok": "the latest run did not fail",
    "same-failure": "the latest run is the failure already shown",
    "start": "found the terminal; no failure on it to show",
    "waiting": "the last model call failed; trying again later",
}


@dataclass
class TerminalView:
    """What the watch knows about one VS Code window's terminal; kept per window, so switching
    windows resumes where each left off."""

    box: tuple[float, float, float, float] | None = None  # the terminal, fractions of the window
    window_thumb: tuple | None = None  # the window when last searched for the terminal
    searched_at: float | None = None
    last: tuple | None = None  # the terminal's thumbnail at the last check
    sent: tuple | None = None  # ... when last sent to the model
    shown: tuple[str, str] | None = None  # the failure last shown (or found at the start)
    shown_thumb: tuple | None = None  # the terminal's thumbnail then
    size: tuple[int, int] | None = None  # the window's size (pixels) when the terminal was found


# Which outcome a check reports when its windows differ: the most notable first.
_PRIORITY = {outcome: rank for rank, outcome in enumerate(
    ("failed", "ok", "same-failure", "start", "waiting", "changed", "no-terminal", "same"))}


class CodeWatcher:
    """One watch, from VS Code opening to it closing; see the module docstring."""

    def __init__(
        self,
        pid: int,
        language: str,
        *,
        enabled: Callable[[], bool] | None = None,
        no_permission: Callable[[str], object] | None = None,
        model: Callable[[], tuple[str, str, str] | None] | None = None,
        windows: Callable[[int], tuple[list[int], str | None]] | None = None,
        capture: Callable[[int, Path], str | None] | None = None,
        ask: Callable[..., Answer] | None = None,
        show: Callable[[Run, str, bytes], object] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        from jiuwenswarm.desktop_events import stock_ocr

        self.pid = pid
        self.language = language
        self.enabled = enabled or (lambda: True)
        self.no_permission = no_permission
        self.model = model or vision_model
        self.windows = windows or stock_ocr.list_windows
        self.capture = capture or stock_ocr.capture_window_number
        self.ask = ask or ask_model
        self.show = show or report
        self.clock = clock
        self._views: dict[int, TerminalView] = {}  # by window number
        self.view = TerminalView()  # the window being checked
        self._outcomes: dict[int, str] = {}  # each window's last outcome, for the log
        self._retry_at = 0.0  # after a failed model call
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> "CodeWatcher":
        self.thread = threading.Thread(target=self._run_logged, name="code-watch", daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        self.stopped.set()

    def _run_logged(self) -> None:
        try:
            self.run()
        except Exception as error:  # noqa: BLE001 - a watch failure must not end the listener
            events.log_line(f"code: the watch stopped after an error: {error}")

    @property
    def box(self) -> tuple[float, float, float, float] | None:
        """The terminal of the window checked last, fractions of the window."""
        return self.view.box

    def _capture(self, window: int):
        """Window ``window`` as a PIL image, or why not (a string)."""
        from PIL import Image

        with tempfile.TemporaryDirectory(prefix="desktop-events-code-") as folder:
            path = Path(folder) / "window.png"
            error = self.capture(window, path)
            if error or not path.is_file():
                return error or "capture failed"
            with Image.open(path) as image:
                return image.convert("RGB")

    def check_once(self) -> str:
        """Capture every VS Code window on this desktop once and check its terminal; the most
        notable outcome: ``failed`` (the bee was shown), ``ok``, ``same-failure``, ``start``,
        ``waiting``, ``changed``, ``no-terminal``, ``same``; or for the whole check ``no-model``,
        ``off``, ``no-permission``, ``no window on screen``, or the helper's error. Each window's
        own outcome is logged when it changes."""
        if not self.enabled():
            return "off"
        model = self.model()
        if model is None:
            return "no-model"
        if self.clock() < self._retry_at:
            return "waiting"
        windows, error = self.windows(self.pid)
        if error:
            return "no-permission" if error == "screen recording not allowed" else error
        if not windows:
            return "no window on screen"
        outcomes = []
        for window in windows:
            image = self._capture(window)
            if isinstance(image, str):
                outcome = image
            else:
                self.view = self._views.setdefault(window, TerminalView())
                outcome = self._check_window(image, model)
            if outcome != self._outcomes.get(window) and outcome != "failed":  # a failure logs itself
                events.log_line(f"code: window {window}: {_OUTCOME_NOTES.get(outcome, outcome)}")
            self._outcomes[window] = outcome
            outcomes.append(outcome)
            if outcome == "waiting":  # the model failed: the rest wait too
                break
        return min(outcomes, key=lambda outcome: _PRIORITY.get(outcome, len(_PRIORITY)))

    def _check_window(self, window, model: tuple[str, str, str]) -> str:
        """One window's check (``self.view`` is its state)."""
        view = self.view
        if view.box is not None and view.size != window.size:
            # Resized (or moved to a screen of another resolution): the panel keeps its height in
            # pixels, so its place as fractions of the window changed. Find it again now.
            events.log_line(f"code: the window changed size ({view.size} to {window.size}); finding the terminal again")
            view.box, view.searched_at, view.window_thumb = None, None, None
        if view.box is None:
            return self._search(window, model)
        part = crop(window, view.box)
        thumb = thumbnail(part)
        previous, view.last = view.last, thumb
        if difference(thumb, previous) > CHANGE_LEVEL:
            return "changed"
        if difference(thumb, view.sent) <= CHANGE_LEVEL:
            return "same"
        picture = png(part)
        started = self.clock()
        try:
            answer = self.ask(picture, model, whole=False)
        except Exception as error:  # noqa: BLE001 - a failed call: try again later
            return self._failed_call(error)
        events.log_line(f"code: {model[2]} read the terminal in {self.clock() - started:.1f}s")
        view.sent = thumb
        if answer.terminal is None:
            events.log_line("code: the terminal is no longer where it was; looking for it again")
            view.box, view.window_thumb, view.searched_at = None, None, None
            return "no-terminal"
        return self._judge(answer.run, thumb, picture)

    def _search(self, window, model: tuple[str, str, str]) -> str:
        """Look for the terminal in the whole window: at once, then every interval while the
        window changes."""
        view = self.view
        thumb = thumbnail(window)
        if view.searched_at is not None:
            # Again once an interval has passed and the window changed; an unchanged window too,
            # less often, as the model may have missed a terminal that was there.
            waited = self.clock() - view.searched_at
            interval = watch_settings()["interval_seconds"]
            changed = difference(thumb, view.window_thumb) > CHANGE_LEVEL
            if waited < interval or (not changed and waited < UNCHANGED_SEARCH_INTERVALS * interval):
                return "no-terminal"
        try:
            answer = self.ask(png(window), model, whole=True)
            box = widen(answer.terminal) if answer.terminal is not None else None
            if box is not None:
                # The panel's own edge above the model's top, when one is found, is the top.
                edge = panel_edge(window, box, answer.terminal[1])
                if edge is not None:
                    box = (box[0], edge, box[2], box[1] + box[3] - edge)
            if box is not None:
                # The place read from the whole window is rough: ask again about that part
                # alone, seen larger. Its answer narrows the sides (a side bar or chat panel
                # taken in); the top and bottom stay, as it may see only empty space there.
                closer = self.ask(png(crop(window, box)), model, whole=False)
                inner = within(box, closer.terminal)
                if inner is not None:
                    box = (inner[0], box[1], inner[2], box[3])
                answer = Answer(box, closer.run if closer.terminal is not None else answer.run)
        except Exception as error:  # noqa: BLE001 - a failed call: try again later
            return self._failed_call(error)
        view.searched_at, view.window_thumb = self.clock(), thumb
        if answer.terminal is None:
            events.log_line("code: looked for the terminal in the window; none found")
            return "no-terminal"
        view.box, view.size = answer.terminal, window.size
        part = crop(window, view.box)
        view.last = view.sent = thumbnail(part)
        events.log_line("code: found the terminal at " + ", ".join(f"{value:.2f}" for value in view.box))
        run = answer.run
        # A failure on screen pops up, also the first time this terminal is seen (the user may have
        # run the code just before switching the check on): the bee asks first, so one left over
        # from before is a click away. One already shown (found again after a resize) stays shown.
        if run is not None and run.failed and run.key != view.shown:
            view.shown, view.shown_thumb = run.key, view.sent
            self.show(run, self.language, png(part))
            return "failed"
        if view.shown is not None:
            view.shown_thumb = view.sent
        return "start"

    def _failed_call(self, error: Exception) -> str:
        events.log_line(f"code: the model call failed ({error}); trying again in "
                        f"{watch_settings()['interval_seconds']}s")
        self._retry_at = self.clock() + watch_settings()["interval_seconds"]
        return "waiting"

    def _judge(self, run: Run | None, thumb: tuple, picture: bytes = b"") -> str:
        """Show a failure not shown yet, or a new run of the one shown; forget it once a run
        ends well."""
        view = self.view
        if run is None or not run.failed:
            if run is not None:
                events.log_line(f"code: the latest run did not fail: {run.command}")
            if view.shown is not None:
                events.log_line("code: a run ended well; the failure shown before is cleared")
            view.shown, view.shown_thumb = None, None
            return "ok"
        if run.key == view.shown and rows_changed(view.shown_thumb, thumb) < NEW_RUN_ROWS:
            return "same-failure"
        view.shown, view.shown_thumb = run.key, thumb
        self.show(run, self.language, picture)
        return "failed"

    def run(self) -> None:
        events.log_line("code: watch started")
        asked = False
        previous = None
        while not self.stopped.is_set():
            outcome = self.check_once()
            # Windows log their own outcomes; the whole check's are logged here.
            if outcome != previous and outcome not in _PRIORITY:
                events.log_line(f"code: {_OUTCOME_NOTES.get(outcome, outcome)}")
            previous = outcome
            if outcome == "no-permission" and not asked:
                asked = True
                events.log_line("code: screen recording not allowed; asked for it")
                if self.no_permission is not None:
                    self.no_permission(self.language)
            if self.stopped.wait(QUICK_CHECK_SECONDS):
                break
        events.log_line("code: watch stopped")
