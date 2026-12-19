# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Correct a recognized transcript with the song's known lyrics.

The lyrics supply the words and the line breaks; the recognition supplies the
times. Both are split into units (one CJK character or one word), aligned
globally, and every lyric unit takes the time of the unit it lines up with.

Where the two differ:

* a misheard passage gives its time span to the lyrics in the same place;
* lyrics with nothing recognized nearby get an estimated time, and their line is
  marked ``estimated``;
* a longer sung passage that the lyrics leave out between two lines (typically a
  repeated chorus) is kept as recognized.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

Word = dict[str, Any]

# Units per side. The alignment is quadratic; no song comes close to this.
MAX_UNITS = 3000

_CJK = r"\u3005\u3040-\u30ff\u3400-\u9fff"
_RE_UNIT = re.compile(rf"[{_CJK}]|[^\W_{_CJK}]+(?:['’][^\W_{_CJK}]+)*")
_RE_SRT_TIME = re.compile(r"^\s*[\d:,.]+\s*-->\s*[\d:,.]+")
_RE_BRACKET_TAGS = re.compile(r"^(?:\s*\[[^\]]*\])+")
_RE_SECTION_LABEL = re.compile(r"^\s*[【（(][^】）)]*[】）)]\s*$")

# Alignment scores. A gap costs more to open than to continue, so a missing
# chorus is one clean gap instead of being scattered over the lines around it.
_MATCH = 3.0
_MISMATCH = -2.0
_GAP_OPEN = -3.0
_GAP_EXTEND = -0.5

# Below this share of matching units, the lyrics are from another song.
_MIN_MATCH_SHARE = 0.3
# A sung passage missing from the lyrics is kept from this many units on;
# shorter ones are ad-libs or recognition noise.
_MIN_EXTRA_UNITS = 5
# A misheard passage has roughly as many units as the real one.
_MAX_LENGTH_RATIO = 2.5
_DEFAULT_PACE_S = 0.3


class LyricsError(ValueError):
    """The lyrics cannot be used; the frontend localizes ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class _Unit:
    key: str
    text: str
    line: int = -1
    start: float = 0.0
    end: float = 0.0
    timed: bool = False
    estimated: bool = False


def _key(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().replace("'", "").replace("’", "")


def _split_units(text: str) -> list[tuple[str, str]]:
    """``(key, text)`` per unit; the texts concatenate back to the input."""
    matches = list(_RE_UNIT.finditer(text))
    return [
        (
            _key(match.group()),
            text[match.start() if index else 0:matches[index + 1].start() if index + 1 < len(matches) else len(text)],
        )
        for index, match in enumerate(matches)
    ]


def parse_lyrics(raw: str) -> list[str]:
    """Lyric lines from plain text, LRC or SRT, without tags and times."""
    source = raw.splitlines()
    lines: list[str] = []
    for index, line in enumerate(source):
        following = source[index + 1] if index + 1 < len(source) else ""
        is_cue_number = line.strip().isdigit() and _RE_SRT_TIME.match(following)
        if is_cue_number or _RE_SRT_TIME.match(line) or _RE_SECTION_LABEL.match(line):
            continue
        text = _RE_BRACKET_TAGS.sub("", line).strip()
        if _RE_UNIT.search(text):
            lines.append(text)
    return lines


def _align(heard: list[str], lyrics: list[str]) -> list[tuple[int, int]]:
    """Index pairs of a global alignment with affine gaps (Gotoh)."""
    width = len(lyrics) + 1
    low = float("-inf")
    # Best score ending in: a pair, a skipped heard unit, a skipped lyric unit.
    pair = [0.0] + [low] * (width - 1)
    skip_heard = [low] * width
    skip_lyric = [low] + [_GAP_OPEN + _GAP_EXTEND * j for j in range(width - 1)]
    # Per cell: where each of the three states came from, two bits each.
    trace = [bytearray([2 << 4] * width)]
    for i, unit in enumerate(heard, 1):
        row = bytearray(width)
        next_pair, next_heard, next_lyric = [low] * width, [low] * width, [low] * width
        next_heard[0] = _GAP_OPEN + _GAP_EXTEND * (i - 1)
        row[0] = 1 << 2
        for j in range(1, width):
            a, b, c = pair[j - 1], skip_heard[j - 1], skip_lyric[j - 1]
            origin = 0 if a >= b and a >= c else 1 if b >= c else 2
            next_pair[j] = (a, b, c)[origin] + (_MATCH if unit == lyrics[j - 1] else _MISMATCH)

            opened, extended = max(pair[j], skip_lyric[j]) + _GAP_OPEN, skip_heard[j] + _GAP_EXTEND
            if extended >= opened:
                next_heard[j], from_heard = extended, 1
            else:
                next_heard[j], from_heard = opened, 0 if pair[j] >= skip_lyric[j] else 2

            best = max(next_pair[j - 1], next_heard[j - 1])
            opened, extended = best + _GAP_OPEN, next_lyric[j - 1] + _GAP_EXTEND
            if extended >= opened:
                next_lyric[j], from_lyric = extended, 2
            else:
                next_lyric[j], from_lyric = opened, 0 if next_pair[j - 1] >= next_heard[j - 1] else 1
            row[j] = origin | from_heard << 2 | from_lyric << 4
        pair, skip_heard, skip_lyric = next_pair, next_heard, next_lyric
        trace.append(row)

    pairs: list[tuple[int, int]] = []
    i, j = len(heard), len(lyrics)
    last = (pair[j], skip_heard[j], skip_lyric[j])
    state = last.index(max(last))
    while i or j:
        came_from = trace[i][j] >> (state * 2) & 3
        if state == 0:
            i, j = i - 1, j - 1
            pairs.append((i, j))
        elif state == 1:
            i -= 1
        else:
            j -= 1
        state = came_from
    return pairs[::-1]


def _spread(units: list[_Unit], start: float, end: float, *, estimated: bool) -> None:
    step = max(0.0, end - start) / len(units)
    for index, unit in enumerate(units):
        unit.start, unit.end = start + step * index, start + step * (index + 1)
        unit.timed, unit.estimated = True, estimated


def _as_word(unit: _Unit) -> Word:
    return {"start": round(unit.start, 3), "end": round(unit.end, 3), "word": unit.text}


def correct_with_lyrics(
    words: list[Word],
    lyric_lines: list[str],
    duration: float,
    build_lines: Callable[[list[Word]], list[Word]],
) -> tuple[list[Word], list[Word]]:
    """Apply the known lyrics to the recognized words.

    Args:
        words: Recognized words covering the whole recognized text.
        lyric_lines: The result of :func:`parse_lyrics`.
        duration: Length of the audio in seconds.
        build_lines: Groups words into lines; used where the lyrics give no
            line breaks.

    Returns:
        The corrected ``lines`` and ``words``.

    Raises:
        LyricsError: When the lyrics are too long or from another song.
    """
    heard: list[_Unit] = []
    for word in words:
        parts = [_Unit(key, text) for key, text in _split_units(word["word"])]
        if parts:
            _spread(parts, word["start"], word["end"], estimated=False)
            heard.extend(parts)
    lyrics = [_Unit(key, text, line=n) for n, line in enumerate(lyric_lines) for key, text in _split_units(line)]
    if len(lyrics) > MAX_UNITS or len(heard) > MAX_UNITS:
        raise LyricsError("TRANSCRIBE_LYRICS_TOO_LONG", "the lyrics are too long")

    pairs = _align([unit.key for unit in heard], [unit.key for unit in lyrics])
    matches = sum(heard[i].key == lyrics[j].key for i, j in pairs)
    if matches < _MIN_MATCH_SHARE * min(len(heard), len(lyrics)) or not matches:
        raise LyricsError("TRANSCRIBE_LYRICS_MISMATCH", "the lyrics do not match the audio")
    for i, j in pairs:
        lyrics[j].start, lyrics[j].end, lyrics[j].timed = heard[i].start, heard[i].end, True
    durations = sorted(unit.end - unit.start for unit in heard)
    pace = durations[len(durations) // 2] or _DEFAULT_PACE_S

    extras: list[list[_Unit]] = []
    previous = (-1, -1)
    for i, j in [*pairs, (len(heard), len(lyrics))]:
        sung, missing = heard[previous[0] + 1:i], lyrics[previous[1] + 1:j]
        gap_start = heard[previous[0]].end if previous[0] >= 0 else 0.0
        gap_end = heard[i].start if i < len(heard) else max(duration, gap_start)
        if missing and sung and len(missing) <= _MAX_LENGTH_RATIO * len(sung):
            used = sung if len(sung) <= _MAX_LENGTH_RATIO * len(missing) else sung[:len(missing)]
            _spread(missing, used[0].start, used[-1].end, estimated=False)
            sung = sung[len(used):]
        elif missing:
            _spread(missing, gap_start, min(gap_end, gap_start + pace * len(missing)), estimated=True)
            sung = []
        between_lines = previous[1] < 0 or j >= len(lyrics) or lyrics[previous[1]].line != lyrics[j].line
        if between_lines and len(sung) >= _MIN_EXTRA_UNITS:
            extras.append(sung)
        previous = (i, j)

    if len(lyric_lines) == 1:
        # One block of text has no line breaks to follow.
        lines = build_lines([_as_word(unit) for unit in lyrics])
    else:
        lines = []
        for number, text in enumerate(lyric_lines):
            units = [unit for unit in lyrics if unit.line == number]
            line: Word = {"start": round(units[0].start, 3), "end": round(units[-1].end, 3), "text": text}
            if sum(unit.estimated for unit in units) * 2 > len(units):
                line["estimated"] = True
            lines.append(line)
    for sung in extras:
        lines.extend(build_lines([_as_word(unit) for unit in sung]))
    all_units = [*lyrics, *(unit for sung in extras for unit in sung)]
    return (
        sorted(lines, key=lambda line: line["start"]),
        [_as_word(unit) for unit in sorted(all_units, key=lambda unit: unit.start)],
    )
