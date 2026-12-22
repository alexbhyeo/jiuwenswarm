# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Watching the code the user writes in Visual Studio Code, and pointing out errors. macOS.

When the listener sees VS Code start it fires ``code-app-opened`` and starts a
``CodeWatcher`` thread. Every ``interval_seconds`` (default 30, ``code interval``) it:

1. reads the text of VS Code's front window on this Mac (``stock_ocr``), only to find the
   editor: the line-number gutter, the breadcrumb bar above, the panel tabs below and any
   side panel (a chat) to the right (``editor_lines``, ``editor_area``). No editor on screen:
   nothing else happens;
2. with a vision model (the default chat model in ``config.yaml``, ``vision_model``): crops
   the editor, line numbers included, from a fresh screenshot and asks the model for the
   errors in it (``review_image``). Every check sends the code as it is now; while one answer
   is pending the next check is skipped. The bee shows what was found (``report``): the
   errors, led by "still to fix" after an earlier alert for the same file; once they are all
   gone, "all fixed" once; then nothing until errors appear again. The picture is deleted as
   soon as it is sent. The screenshot of the editor goes to the model;
3. without one: waits until the recognised text has changed and then stayed the same for a
   check (the user paused typing; a saved change counts too, ``saved_digest``), masks what
   looks like a secret and fires ``code-review``; the agent reviews that text and runs
   ``code-alert``. While errors are left they are shown again at every check.

It stops when the listener sees VS Code quit (``code-app-closed``).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import sys
import threading
import time
import unicodedata
from pathlib import Path
from typing import Callable, Sequence

from jiuwenswarm.desktop_events import events

DEFAULT_APP = "/Applications/Visual Studio Code.app"
DEFAULT_INTERVAL_SECONDS = 30
CODE_LANGUAGES = "en-US"
MIN_INTERVAL_SECONDS = 10
STARTUP_POLL_SECONDS = 3
# With the vision review, the editor's text is read this often on this Mac: a change hides the
# popup at once (it may show what is already fixed) and, once the code has stayed the same for
# one such check, a fresh screenshot is reviewed; unchanged code is reviewed every interval.
QUICK_CHECK_SECONDS = 5
OPENED_EVENT = "code-app-opened"
CLOSED_EVENT = "code-app-closed"
REVIEW_EVENT = "code-review"
# Fewer editor rows than this are not worth a review.
MIN_LINES = 5
# Readings of the editor alone, in English, are identical while it does not change (measured:
# 0 of 188 characters over five readings), so any change counts: fixing = to == is reviewed.
JITTER_CHARS = 0
# Layout, in fractions of the window. A line number, or a diff view's "85+" mark.
_LINE_NUMBER = re.compile(r"^(\d{1,5})\+?$")
_COLUMN = 0.01  # line numbers this close in x form one gutter column
_GUTTER_WIDTH = 0.015  # code starts this far right of the gutter column's left edge
_ROW = 0.006  # pieces this close in y are one row
_PANEL_OFFSET = 0.2  # a side panel starts at least this far right of the gutter
_PANEL_ROWS = 4  # ... with at least this many rows, over the whole window, starting at one x
_MAX_BLANK_LINES = 2  # more empty lines than this between rows (PEP 8 allows two): not the same code
_PANEL_MARGIN = 0.015  # the panel's own tab title starts a little left of its text
_PANEL_GAP = 0.03  # a blank this wide inside a row: what follows is another panel's text
_INDENT_JITTER = 0.004  # rows starting this close in x are at the same indentation
# The tabs of VS Code's bottom panel: the editor ends above them.
_PANEL_TABS = frozenset({"PROBLEMS", "OUTPUT", "DEBUG CONSOLE", "TERMINAL", "PORTS", "GITLENS", "COMMENTS"})
# The most text sent for one review; the window rarely shows more.
MAX_CHARS = 8000
# Secrets that may sit in an open file, masked before the text leaves this Mac: keys and
# tokens by their shape, and the value of anything assigned to a key, secret or password.
_SECRET_VALUES = (
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{12,}"),
    re.compile(r"\b(?:ghp|gho|ghs|github_pat|xox[abp]|AKIA)[A-Za-z0-9_]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
# A quoted value, or a bare one that ends the assignment (a .env line), never a call such as
# ``token = get_token(user)``.
_SECRET_ASSIGNMENT = re.compile(
    r"(?im)((?:api[_-]?key|secret|token|password|passwd)\w*['\"]?\s*[:=]\s*)"
    r"(?:(['\"])[^'\"\n]{6,}\2|[^\s'\",;()]{6,}(?=$|[\s,;]))",
)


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
    """How often VS Code's window is read (``interval_seconds``); at least ``MIN_INTERVAL_SECONDS``."""
    if seconds < MIN_INTERVAL_SECONDS:
        raise ValueError(f"the window can be read every {MIN_INTERVAL_SECONDS} seconds at most")
    settings = events._read_settings()
    current = settings.get("code_watch") if isinstance(settings.get("code_watch"), dict) else {}
    settings["code_watch"] = {**current, "interval_seconds": seconds}
    events.write_settings(settings)
    return seconds


def mask_secrets(text: str) -> str:
    """``text`` with keys, tokens and passwords replaced by ``***``."""
    for pattern in _SECRET_VALUES:
        text = pattern.sub("***", text)
    return _SECRET_ASSIGNMENT.sub(lambda match: f"{match.group(1)}{match.group(2) or ''}***{match.group(2) or ''}", text)


Box = tuple  # (text, x, y) or (text, x, y, width): fractions of the window, y the middle


def _boxes(boxes: Sequence[Box]) -> list[tuple[str, float, float, float]]:
    """Every box as ``(text, x, y, width)``; a box without its width has 0."""
    return [(str(b[0]), float(b[1]), float(b[2]), float(b[3]) if len(b) > 3 else 0.0) for b in boxes]


def _editor(boxes: Sequence[Box]) -> tuple[dict[int, list[tuple[str, float, float, float]]], tuple] | None:
    """The editor's rows by line number, and its area ``(left, top, right, bottom)``; None
    when no line-number gutter is found.

    Text recognition drops many line numbers (short ones especially), so the ones it does read
    set a grid: their spacing is the line height, and every row is numbered by its height. The
    editor runs from the breadcrumb bar (or line 1) to the panel tabs (Problems, Terminal),
    from the gutter to any side panel; a row ends at a wide blank gap, past which is another
    panel's text on the same height.
    """
    boxes = _boxes(boxes)
    numbers = [(int(match.group(1)), x, y) for text, x, y, _w in boxes
               for match in [_LINE_NUMBER.match(text.strip())] if match]
    columns: list[list[tuple[int, float, float]]] = []
    for number in sorted(numbers, key=lambda item: item[1]):
        if columns and number[1] - columns[-1][0][1] <= _COLUMN:
            columns[-1].append(number)
        else:
            columns.append([number])
    gutters = [sorted(column, key=lambda item: item[2]) for column in columns if len(column) >= 2]
    gutter = next((column for column in reversed(gutters) if _line_height(column)), None)
    if gutter is None:  # a diff view has two gutters: the right one numbers the code shown
        return None
    height = _line_height(gutter)
    gutter_x = max(x for _number, x, _y in gutter)
    first_number, _x, first_y = gutter[0]

    def line_of(y: float) -> int:
        return first_number + round((y - first_y) / height)

    crumbs = [y for text, x, y, _w in boxes if y < first_y and x <= gutter_x + _GUTTER_WIDTH and "›" in text]
    top = max(crumbs) + height / 2 if crumbs else first_y - (first_number - 0.5) * height
    tabs = [y for text, _x, y, _w in boxes if y > first_y and text.strip().upper() in _PANEL_TABS]
    bottom = min(tabs) - height / 2 if tabs else gutter[-1][2] + 3.5 * height
    pieces = [box for box in boxes if box[1] > gutter_x + _GUTTER_WIDTH and top <= box[2] <= bottom and line_of(box[2]) >= 1]
    # A side panel (a chat, the outline): rows starting at one x, well right of the gutter,
    # counted over the whole window, as a short file leaves few of them beside the code.
    starts = sorted(x for _text, x, _y, _w in boxes if x >= gutter_x + _PANEL_OFFSET)
    panel = next((x for x in starts if sum(abs(other - x) <= _ROW for other in starts) >= _PANEL_ROWS), None)
    if panel is not None:
        pieces = [piece for piece in pieces if piece[1] < panel - _PANEL_MARGIN]
    rows: dict[int, list[tuple[str, float, float, float]]] = {}
    for piece in pieces:
        rows.setdefault(line_of(piece[2]), []).append(piece)
    for number, row in rows.items():
        row.sort(key=lambda item: item[1])
        kept = row[:1]
        for piece in row[1:]:
            previous = kept[-1]
            if previous[3] and piece[1] - (previous[1] + previous[3]) > _PANEL_GAP:
                break  # another panel's text on the same height
            kept.append(piece)
        rows[number] = kept
    if not rows:
        return None
    # Keep the rows that hang together with the numbered ones: a gap of more than
    # _MAX_BLANK_LINES empty lines ends the code (a tab bar above it, when there is no
    # breadcrumb bar to mark the top).
    numbered = sorted(rows)
    anchor = min(numbered, key=lambda number: abs(number - first_number))
    keep = {anchor}
    for direction in (-1, 1):
        index = numbered.index(anchor)
        while 0 <= index + direction < len(numbered):
            following = numbered[index + direction]
            if abs(following - numbered[index]) > _MAX_BLANK_LINES + 1:
                break
            keep.add(following)
            index += direction
    rows = {number: row for number, row in rows.items() if number in keep}
    ends = [x + w for row in rows.values() for _t, x, _y, w in row]
    right = max(ends) + _GUTTER_WIDTH if any(w for row in rows.values() for *_rest, w in row) else (
        panel - _PANEL_MARGIN if panel is not None else 1.0)
    left = min(x for _number, x, _y in gutter) - _GUTTER_WIDTH / 2
    first_row, last_row = min(rows), max(rows)
    area = (max(0.0, left), max(0.0, first_y + (first_row - first_number - 1) * height),
            min(1.0, right), min(1.0, first_y + (last_row - first_number + 1) * height))
    return rows, area


def editor_lines(boxes: Sequence[Box]) -> list[str]:
    """The code in the editor, ``"<line number>: <code>"`` per row with its indentation (from
    how far right a row starts); empty when no line-number gutter is found. See ``_editor``."""
    found = _editor(boxes)
    if found is None:
        return []
    rows, _area = found
    starts_x = sorted({round(row[0][1], 3) for row in rows.values()})
    left = starts_x[0]
    steps = [b - a for a, b in zip(starts_x, starts_x[1:]) if b - a > _INDENT_JITTER]
    unit = min(steps) if steps else 0.0
    lines = []
    for number in sorted(rows):
        row = rows[number]
        level = round((row[0][1] - left) / unit) if unit else 0
        text = " ".join(text for text, *_rest in row).strip()
        lines.append(f"{number}: {'    ' * level}{text}")
    return lines


def editor_area(boxes: Sequence[Box]) -> tuple[float, float, float, float] | None:
    """Where the editor's code and its line numbers are, ``(x, y, width, height)`` as
    fractions of the window, with a line's margin; None when there is no editor."""
    found = _editor(boxes)
    if found is None:
        return None
    left, top, right, bottom = found[1]
    return left, top, max(0.0, right - left), max(0.0, bottom - top)


def vscode_folders() -> list[Path]:
    """The folders open in VS Code's windows, from its own list of them (``storage.json``)."""
    from urllib.parse import unquote, urlparse

    storage = Path.home() / "Library" / "Application Support" / "Code" / "User" / "globalStorage" / "storage.json"
    try:
        data = json.loads(storage.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    windows = data.get("windowsState") or {}
    uris = [window.get("folder") for window in [windows.get("lastActiveWindow") or {}, *(windows.get("openedWindows") or [])]]
    uris += [item.get("folderUri") for item in (data.get("backupWorkspaces") or {}).get("folders") or []]
    folders: list[Path] = []
    for uri in uris:
        if isinstance(uri, str) and uri.startswith("file://"):
            folder = Path(unquote(urlparse(uri).path))
            if folder not in folders:
                folders.append(folder)
    return folders


_FILE_NAME = re.compile(r"\S+\.[A-Za-z0-9]{1,8}")


def locate(crumb: str, folders: Sequence[Path]) -> Path | None:
    """The file the breadcrumb bar names (``jiuwenswarm › desktop_events › test_script.py``),
    found in one of the open ``folders``; None when it is not there."""
    parts = []
    for part in crumb.split("›"):
        words = part.split()
        if len(words) > 1 and len(words[0]) == 1:  # the file-type icon, read as a letter
            words = words[1:]
        parts.append(" ".join(words))
    named = [index for index, part in enumerate(parts) if _FILE_NAME.fullmatch(part)]
    if not named:
        return None
    file_index = named[-1]  # after it come symbols (a class, a function), not folders
    folders_in_crumb = [part for part in parts[:file_index] if part and part != "..."]
    # The fullest match first, in any folder: jiuwenswarm/desktop_events/test_script.py beats
    # another folder's test_script.py. The crumb may start with the folder's own name.
    for skip in range(len(folders_in_crumb) + 1):
        for folder in folders:
            candidate = folder.joinpath(*folders_in_crumb[skip:], parts[file_index])
            if candidate.is_file():
                return candidate
    return None


def saved_digest(boxes: Sequence[Box], folders: Sequence[Path] | None = None) -> str:
    """A fingerprint of the saved file on screen, so saving a change the screen reading misses
    (text recognition reads == as =) still counts as a change; empty when not found."""
    crumb = editor_file(boxes)
    path = locate(crumb, vscode_folders() if folders is None else folders) if crumb else None
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path else ""
    except OSError:
        return ""


# ── the vision review ───────────────────────────────────────────────────────────────────

VISION_PROMPT = (
    "This is a screenshot of the code editor in Visual Studio Code, with the line numbers on the "
    "left. Find definite errors in the code: a syntax error, an undefined or misspelt name, a call "
    "with the wrong arguments, a type mismatch, wrong indentation, or an obvious logic bug (an "
    "off-by-one, a condition that is always true, a missing return). Only part of the file may be "
    "visible: a name or a function defined outside the screenshot is fine. Do not report style, "
    "naming or possible improvements.\n\n"
    "Reply with JSON only, no other text: {{\"errors\": [{{\"line\": <line number>, \"message\": "
    "\"<the error and the fix>\"}}]}}, at most three errors, most serious first; {{\"errors\": []}} "
    "when there are none. Write each message in {language_name}, in at most {length}."
)
_LANGUAGE_NAMES = {"zh": ("Simplified Chinese", "40 Chinese characters"), "en": ("English", "25 words")}
VISION_SECONDS = 90


def _resolve(value: object, env: dict) -> str:
    """A config value with ``${NAME}`` / ``${NAME:-default}`` filled in from ``env``."""
    text = "" if value is None else str(value)
    return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", lambda m: env.get(m.group(1)) or (m.group(2) or ""), text)


def vision_model() -> tuple[str, str, str] | None:
    """``(api_base, api_key, model_name)`` of the model that reviews the screenshot: the default
    chat model in ``config.yaml`` (it reads images), with ``${...}`` values from ``.env`` and the
    environment; None when it is not set up."""
    import yaml
    from dotenv import dotenv_values

    config_file = events.get_config_file()
    try:
        config = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    env = {**dotenv_values(config_file.parent / ".env"), **os.environ}
    models = ((config.get("models") or {}).get("defaults")) or []
    chosen = next((item for item in models if isinstance(item, dict) and item.get("is_default")), None)
    chosen = chosen or next((item for item in models if isinstance(item, dict)), None)
    client = (chosen or {}).get("model_client_config") or {}
    base, key, name = (_resolve(client.get(field), env) for field in ("api_base", "api_key", "model_name"))
    return (base, key, name) if base and key and name else None


def review_image(image: Path, language: str, model: tuple[str, str, str]) -> list[str]:
    """Ask the vision ``model`` for the errors in the editor screenshot ``image``; one line per
    error (``第 4 行：...`` / ``Line 4: ...``). Raises on a failed call or an unreadable reply."""
    import base64

    from openai import OpenAI

    api_base, api_key, model_name = model
    language_name, length = _LANGUAGE_NAMES.get(language, _LANGUAGE_NAMES["en"])
    picture = base64.b64encode(image.read_bytes()).decode("ascii")
    reply = OpenAI(api_key=api_key, base_url=api_base, timeout=VISION_SECONDS).chat.completions.create(
        model=model_name,
        response_format={"type": "json_object"},
        messages=[{"role": "user", "content": [
            {"type": "text", "text": VISION_PROMPT.format(language_name=language_name, length=length)},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{picture}"}},
        ]}],
    )
    content = reply.choices[0].message.content or ""
    match = re.search(r"\{.*\}", content, re.S)
    if match is None:
        raise ValueError(f"no JSON in the reply: {content[:200]!r}")
    found = json.loads(match.group(0)).get("errors") or []
    lines = []
    for error in found[:3]:
        if not isinstance(error, dict) or not str(error.get("message", "")).strip():
            continue
        number, message = error.get("line"), " ".join(str(error["message"]).split())
        prefix = (f"第 {number} 行：" if language == "zh" else f"Line {number}: ") if number else ""
        lines.append(prefix + message)
    return lines


def report(lines: list[str], language: str) -> str:
    """Show what a review found, as ``code-alert`` does; returns the outcome (``first``,
    ``remaining``, ``fixed`` or ``quiet``)."""
    outcome = record_alert(lines)
    events.log_line(f"code: alert {outcome}, {len(lines)} error(s)" + "".join(f" | {line}" for line in lines))
    if outcome != "quiet" and sys.platform == "darwin" and events.notification_allowed("code_error"):
        from jiuwenswarm.desktop_events import macos

        macos.show_code_errors(lines, language, outcome)
    return outcome


def _line_height(column: Sequence[tuple[int, float, float]]) -> float:
    """The height of one line, across the line numbers read (top to bottom, by height); 0 when
    they do not count up, so they are not a gutter."""
    (first, _x1, top), (last, _x2, bottom) = column[0], column[-1]
    if last <= first or any(n2 <= n1 for (n1, _a, _b), (n2, _c, _d) in zip(column, column[1:])):
        return 0.0
    return (bottom - top) / (last - first)


# Cyrillic letters OCR returns for Latin ones that look the same (y read as У).
_LOOKALIKES = str.maketrans("АВЕКМНОРСТУХаеорсухі", "ABEKMHOPCTYXaeopcyxi")


def editor_file(boxes: Sequence[Box]) -> str:
    """The open file as the breadcrumb bar shows it (``desktop_events › test_script.py``);
    empty when there is none. It tells one file's errors from another's."""
    boxes = _boxes(boxes)
    crumbs = sorted((y, x) for text, x, y, _w in boxes if "›" in text)
    if not crumbs:
        return ""
    row_y = crumbs[0][0]  # the bar may be read in pieces: join everything on its row
    row = sorted((x, text) for text, x, y, _w in boxes if abs(y - row_y) <= _ROW and x >= crumbs[0][1] - _ROW)
    joined = " ".join(text for _x, text in row).replace(">", "›")
    return " ".join(joined.split())


def file_key(boxes: Sequence[Box], folders: Sequence[Path] | None = None) -> str:
    """Which file is on screen, to keep its errors apart from other files': its path when it
    is found in VS Code's folders, else the breadcrumb as read."""
    crumb = editor_file(boxes)
    path = locate(crumb, vscode_folders() if folders is None else folders) if crumb else None
    return str(path) if path else crumb


def alert_state_path() -> Path:
    return events.get_user_workspace_dir() / "run" / "desktop-events-code-alert.json"


def alert_state() -> dict:
    """``{"file": the file under review, "errors_in": the file last shown with errors}``."""
    try:
        state = json.loads(alert_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def save_alert_state(**changes: object) -> None:
    state = {**alert_state(), **changes}
    path = alert_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False) + "\n", encoding="utf-8")


def record_alert(lines: Sequence[str]) -> str:
    """Remember what a review found and say what its popup is: ``first`` (errors, none shown
    for this file before), ``remaining`` (errors still left after an earlier alert),
    ``fixed`` (no errors left in a file shown with errors) or ``quiet`` (no errors, nothing to
    say). The errors stay remembered for the reminders (``open_errors``)."""
    state = alert_state()
    current = state.get("file") or ""
    shown_before = state.get("errors_in") is not None and state.get("errors_in") == current
    found_errors = bool(lines)
    save_alert_state(errors_in=current if found_errors else None, errors=list(lines))
    if found_errors:
        return "remaining" if shown_before else "first"
    return "fixed" if shown_before else "quiet"


def open_errors(file: str) -> list[str]:
    """The errors last found in ``file`` and not fixed since: what the reminders show."""
    state = alert_state()
    errors = state.get("errors") if state.get("errors_in") == file else None
    return [str(line) for line in errors] if isinstance(errors, list) else []


def _dismiss_popup() -> None:
    """Close the bee's notification on screen (not an open form)."""
    if sys.platform == "darwin":
        from jiuwenswarm.desktop_events import macos

        macos.dismiss_mascot_popups(include_forms=False)


def remind(lines: list[str], language: str) -> None:
    """Show the errors still left again (``remaining``), as long as the popup is on."""
    if lines and sys.platform == "darwin" and events.notification_allowed("code_error"):
        from jiuwenswarm.desktop_events import macos

        macos.show_code_errors(lines, language, "remaining")


def _fold(line: str) -> str:
    """Full-width and look-alike characters OCR mixes into code, as ASCII (``（`` -> ``(``,
    Cyrillic ``У`` -> ``Y``)."""
    return unicodedata.normalize("NFKC", line).replace("〉", ">").replace("〈", "<").translate(_LOOKALIKES)


def _normal(lines: Sequence[str]) -> str:
    """The text as compared: folded, spaces collapsed."""
    return " ".join(_fold("\n".join(lines)).split())


def changed_chars(first: str, second: str) -> int:
    """How many characters differ between two readings (the longer side of each change)."""
    matcher = difflib.SequenceMatcher(None, first, second, autojunk=False)
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal")


def review_argument(language: str, lines: list[str]) -> str:
    """``<language> <text>``: what the ``code-review`` prompt gets as ``{{argument}}``."""
    return f"{language} {mask_secrets(chr(10).join(_fold(line) for line in lines))[:MAX_CHARS]}"


REVIEW_PROMPT = (
    "The user is writing code in Visual Studio Code. This is the code in the editor, recognised just "
    "now from a screenshot of the VS Code window: {{argument}}\n\n"
    "The first word is the popup language code (zh or en); the rest is the visible code, one row per "
    "line as <line number>: <code>; missing numbers are blank lines. Indentation is rebuilt from where each row starts on screen (four spaces a level); "
    "trust it only for a clear block error, such as nothing indented after a line ending in a "
    "colon. It is OCR, so characters are sometimes misread: = as a, 0 as 8 "
    "or a symbol, 10 as 18, l as 1 or I, underscores dropped or merged (__name__ as _name_, cart_total "
    "as cart total), quotes and brackets, and the case of letters that look alike in both cases (x and "
    "X, s and S, o and O, c and C, v and V, w and W, z and Z). Treat those as the valid code. Otherwise "
    "letters inside names are read reliably: a name spelled differently from the one defined or used "
    "nearby (itemz where the parameter is items) is a real error, not a misreading. Never "
    "report a number or string value as wrong. Only part of the file is visible: a name may be "
    "defined above or below what is shown, and a function or class whose definition is not visible "
    "may take any arguments, so judge a call only against a definition you can see.\n\n"
    "Find definite errors in that code only: a syntax error, an undefined or misspelt name, a call "
    "with the wrong arguments, a type mismatch, or an obvious logic bug (an off-by-one, a condition "
    "that is always true, a missing return). Do not report style, naming or possible improvements, "
    "and do not guess about code you cannot see. Do not open files, search the web or run any other "
    "command.\n\n"
    "Then run exactly one command. If you find no definite error:\n"
    "{python} -m jiuwenswarm.desktop_events code-alert --language <code> --none\n"
    "(it tells the user only when this clears errors reported before). If you find errors, report at "
    "most three, most serious first:\n"
    "{python} -m jiuwenswarm.desktop_events code-alert --language <code> --line \"<line>\" "
    "--line \"<line>\" ...\n\n"
    "One --line per error: the line number (like 第 12 行 or Line 12) then a colon, the "
    "error and the fix, in at most 50 Chinese characters or 30 English words. If the language code is "
    "zh, write in Simplified Chinese; otherwise in English. Keep every argument free of double quotes, "
    "backticks and $( ."
)


def ensure_prompt() -> None:
    """Write the review prompt on first use; an edited or ``.md.disabled`` one is kept."""
    path = events.prompt_path(REVIEW_EVENT)
    if path.exists() or path.with_name(f"{REVIEW_EVENT}.md.disabled").exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(REVIEW_PROMPT.replace("{python}", sys.executable) + "\n", encoding="utf-8")


# What the log says when a check's outcome differs from the last one's.
_OUTCOME_NOTES = {
    "changed": "the code is changing; waiting until it stays the same for one check",
    "same": "no change since the last review",
    "busy": "the last review is still running; the next check takes a new screenshot",
    "no-editor": "no code editor with line numbers on screen",
    "little": "too little code on screen to review",
    "off": "turned off in settings",
    "no-permission": "screen recording not allowed",
}


class CodeWatcher:
    """One watch, from VS Code opening to it closing; see the module docstring."""

    def __init__(
        self,
        pid: int,
        language: str,
        *,
        read_window: Callable[[int], object] | None = None,
        fire: Callable[[str, str], object] | None = None,
        enabled: Callable[[], bool] | None = None,
        no_permission: Callable[[str], object] | None = None,
        review_at_start: bool = True,
        digest: Callable[[Sequence[Box]], str] | None = None,
        model: Callable[[], tuple[str, str, str] | None] | None = None,
        capture: Callable[[int, Path, tuple], str | None] | None = None,
        review: Callable[[Path, str, tuple[str, str, str]], list[str]] | None = None,
        show: Callable[[list[str], str], object] | None = None,
        reminder: Callable[[list[str], str], object] | None = None,
        dismiss: Callable[[], object] | None = None,
    ) -> None:
        from jiuwenswarm.desktop_events import stock_ocr

        self.pid = pid
        self.language = language
        # English recognition reads code's symbols far better (+= not +a, 100 not 188).
        self.read_window = read_window or (lambda window_pid: stock_ocr.read_window(window_pid, CODE_LANGUAGES))
        # The saved file's fingerprint: a saved change the screen reading misses still counts.
        self.digest = digest or saved_digest
        # The review: a screenshot of the editor to the vision model, else the agent on its text.
        self.model = model or vision_model
        self.capture = capture or stock_ocr.capture_window
        self.review = review or review_image
        self.show = show or report
        # While errors are left, they are shown again at every check, without a new review.
        self.reminder = reminder or remind
        self._file = ""  # the file on screen at the last check (its breadcrumb)
        self._reminded: list[str] = []
        self.reviewing = threading.Event()
        self.thread_review: threading.Thread | None = None  # the last screenshot review
        self.dismiss = dismiss or _dismiss_popup
        self._reviewed_code: str | None = None  # the editor text when the last screenshot was taken
        self._reviewed_at = 0.0  # time.monotonic() of that screenshot
        self._popup_up = False  # an error popup from the last review may still be on screen
        self.fire = fire or events.fire_in_background
        self.enabled = enabled or (lambda: True)
        self.no_permission = no_permission
        # VS Code just started: review the first code seen at once, without waiting for it
        # to stay the same for a check (what changes while it loads are its panels, which
        # are not read). Later edits wait until the user pauses.
        self._review_now = review_at_start
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None
        self._seen: str | None = None  # the code at the last check
        self._last: str | None = None  # the code last reviewed or shown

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

    def check_once(self) -> str:
        """Read the window once; what happened: ``reviewed``, ``changed`` (wait for it to
        settle), ``same``, ``no-editor`` (no line numbers on screen), ``little`` (too few rows),
        ``off``, ``no-permission``, or the reading's error."""
        if not self.enabled():
            return "off"
        text = self.read_window(self.pid)
        error = getattr(text, "error", None)
        if error == "screen recording not allowed":
            return "no-permission"
        boxes = getattr(text, "boxes", None) or []
        if error and not boxes:
            return error
        lines = editor_lines(boxes)
        if not lines:
            return "no-editor"
        self._file = file_key(boxes)
        model = self.model()
        area = editor_area(boxes)
        if model is not None and area is not None and len(lines) >= MIN_LINES:
            return self._check_vision(lines, area, model)
        if len(lines) < MIN_LINES:
            return "little"
        code = _normal(lines) + "\n" + self.digest(boxes)
        settled = self._seen is not None and changed_chars(code, self._seen) <= JITTER_CHARS
        self._seen = code
        if self._review_now:
            self._review_now = False
            settled = True
        if not settled:
            return "changed"
        if self._last is not None and changed_chars(code, self._last) <= JITTER_CHARS:
            return "same"
        self._last = code
        save_alert_state(file=self._file)
        self._review_text(lines)
        return "reviewed"

    def remind_once(self) -> bool:
        """Show the errors still left in the file on screen again; True when there were some.
        Not while a review is out: its answer replaces them."""
        if self.reviewing.is_set():
            return False
        errors = open_errors(self._file)
        if not errors:
            self._reminded = []
            return False
        if errors != self._reminded:
            events.log_line(f"code: reminding of {len(errors)} error(s) at every check until fixed")
            self._reminded = errors
        self.reminder(errors, self.language)
        return True

    def _check_vision(self, lines: list[str], area: tuple, model: tuple[str, str, str]) -> str:
        """One quick check with the vision review (see ``QUICK_CHECK_SECONDS``)."""
        code = _normal(lines)
        steady = self._seen is not None and changed_chars(code, self._seen) <= JITTER_CHARS
        self._seen = code
        edited = self._reviewed_code is not None and changed_chars(code, self._reviewed_code) > JITTER_CHARS
        if edited and self._popup_up:
            self._popup_up = False
            events.log_line("code: the code changed; hiding the popup until the new review")
            self.dismiss()
        due = time.monotonic() - self._reviewed_at >= watch_settings()["interval_seconds"]
        first = self._review_now
        self._review_now = False
        if not (first or due or (edited and steady)):
            return "changed" if edited else "same"
        if self.reviewing.is_set():
            return "busy"
        save_alert_state(file=self._file)
        events.log_line(f"code: reviewing a fresh screenshot of {len(lines)} line(s) with {model[2]}")
        self._reviewed_code, self._reviewed_at = code, time.monotonic()
        self.reviewing.set()
        self.thread_review = threading.Thread(
            target=self._review_screenshot, args=(area, model, lines, code), daemon=True,
        )
        self.thread_review.start()
        return "reviewed"

    def _review_text(self, lines: list[str]) -> None:
        """The agent reviews the recognised text and runs ``code-alert``."""
        ensure_prompt()
        events.log_line(f"code: reviewing {len(lines)} line(s) of recognised text with the agent")
        self.fire(REVIEW_EVENT, review_argument(self.language, lines))

    def _review_screenshot(self, area: tuple, model: tuple[str, str, str], lines: list[str], code: str = "") -> None:
        """Crop the editor from a fresh capture, have the vision model read it, show what it
        found now; the picture is deleted at once. A failed round is retried once and then
        skipped: the next check takes a new screenshot (the recognised text is no substitute,
        as it reads == as =)."""
        import tempfile

        try:
            with tempfile.TemporaryDirectory(prefix="desktop-events-code-") as folder:
                image = Path(folder) / "editor.png"
                error = self.capture(self.pid, image, area)
                if error:
                    raise RuntimeError(f"capture failed: {error}")
                started = time.monotonic()
                try:
                    found = self.review(image, self.language, model)
                except (ValueError, KeyError) as unreadable:
                    events.log_line(f"code: unreadable answer ({unreadable}); asking once more")
                    found = self.review(image, self.language, model)
            events.log_line(f"code: {model[2]} answered in {time.monotonic() - started:.1f}s")
            if code and self._seen is not None and changed_chars(self._seen, code) > JITTER_CHARS:
                # Edited while the model was reading: this answer is about older code.
                events.log_line("code: the code changed during the review; reviewing the new code instead")
                self._reviewed_code = None
                self._reviewed_at = 0.0
                return
            self.show(found, self.language)
            self._popup_up = bool(found) or self._popup_up
        except Exception as error:  # noqa: BLE001 - a failed round: the next check tries again
            events.log_line(f"code: screenshot review failed ({error}); trying again at the next check")
        finally:
            self.reviewing.clear()

    def run(self) -> None:
        events.log_line("code: watch started")
        save_alert_state(file="", errors_in=None)  # a new session: nothing reported yet
        asked = False
        previous = None
        while not self.stopped.is_set():
            outcome = self.check_once()
            if outcome != previous and outcome != "reviewed":  # a review logs itself
                events.log_line(f"code: {_OUTCOME_NOTES.get(outcome, outcome)}")
            previous = outcome
            # Only the text review reminds: the screenshot review shows the current errors itself,
            # and a reminder would bring back errors already fixed.
            if outcome in ("same", "changed") and self.model() is None:
                self.remind_once()
            if outcome == "no-permission" and not asked:
                asked = True
                events.log_line("code: screen recording not allowed; asked for it")
                if self.no_permission is not None:
                    self.no_permission(self.language)
            # Until the first review, look again every few seconds for VS Code's window to load.
            if self._review_now:
                wait = STARTUP_POLL_SECONDS
            elif self.model() is not None:
                wait = QUICK_CHECK_SECONDS
            else:
                wait = watch_settings()["interval_seconds"]
            if self.stopped.wait(wait):
                break
        events.log_line("code: watch stopped")
