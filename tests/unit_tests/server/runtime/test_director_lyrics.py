# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for correcting a recognized transcript with known lyrics."""

from __future__ import annotations

import itertools
import random
from typing import Any

import pytest

from jiuwenswarm.server.runtime.director import director_lyrics as dl
from jiuwenswarm.server.runtime.director import director_transcribe as dt

_SONG = ["月亮挂在安静的夜空", "我一个人走过旧时的街", "风吹散了昨天的梦", "你的笑容还在我心间"]


def _heard(*lines: str, start: float = 0.0, pause: float = 1.0) -> dict[str, Any]:
    """A response in which every character takes 0.2 s."""
    words, now = [], start
    for line in lines:
        for char in line:
            words.append({"word": char, "start": round(now, 2), "end": round(now + 0.2, 2)})
            now += 0.2
        now += pause
    return {"text": "".join(lines), "duration": round(now, 2), "words": words}


def _correct(payload: dict[str, Any], lyrics: list[str]) -> list[dict[str, Any]]:
    return dt.parse_transcript(payload, "\n".join(lyrics))["lines"]


def test_wrong_words_are_replaced_and_keep_their_time() -> None:
    result = dt.parse_transcript(_heard(_SONG[0], "我一个人走过旧石的阶", *_SONG[2:]), "\n".join(_SONG))
    assert [line["text"] for line in result["lines"]] == _SONG
    assert [line["start"] for line in result["lines"]] == pytest.approx([0.0, 2.8, 5.8, 8.4])
    assert not any("estimated" in line for line in result["lines"])
    assert "".join(word["word"] for word in result["words"]) == "".join(_SONG)
    assert result["corrected"] is True
    assert result["text"] == "\n".join(_SONG)


def test_line_breaks_come_from_the_lyrics() -> None:
    # Heard as one run without pauses; the lyrics split it.
    lines = _correct(_heard("".join(_SONG)), _SONG)
    assert [line["text"] for line in lines] == _SONG
    assert [line["start"] for line in lines] == pytest.approx([0.0, 1.8, 3.8, 5.4])


def test_fully_misheard_line_takes_the_time_of_what_was_sung_there() -> None:
    lines = _correct(_heard(_SONG[0], "窝衣隔刃邹锅舅实得接", *_SONG[2:]), _SONG)
    assert lines[1] == {"start": 2.8, "end": 4.8, "text": _SONG[1]}


def test_unrecognized_line_is_kept_with_an_estimated_time() -> None:
    payload = _heard(_SONG[0], _SONG[1], _SONG[3], pause=3.0)
    lines = _correct(payload, _SONG)
    assert [line["text"] for line in lines] == _SONG
    assert [line.get("estimated", False) for line in lines] == [False, False, True, False]
    assert lines[1]["end"] <= lines[2]["start"] < lines[2]["end"] <= lines[3]["start"]


def test_unwritten_chorus_repeat_is_kept_as_recognized() -> None:
    chorus = "让时间停在这一刻"
    lines = _correct(_heard(_SONG[0], chorus, _SONG[1], chorus, _SONG[2]), [_SONG[0], chorus, _SONG[1], _SONG[2]])
    assert [line["text"] for line in lines] == [_SONG[0], chorus, _SONG[1], chorus, _SONG[2]]
    assert all(a["end"] <= b["start"] for a, b in itertools.pairwise(lines))


def test_short_ad_libs_are_dropped() -> None:
    assert [line["text"] for line in _correct(_heard(_SONG[0], "耶耶", _SONG[1]), _SONG[:2])] == _SONG[:2]


def test_english_ignores_case_punctuation_and_apostrophes() -> None:
    words = "dont cry to night I will be hear with you".split()
    payload = {"text": " ".join(words), "words": [
        {"word": word, "start": index * 0.5, "end": index * 0.5 + 0.4} for index, word in enumerate(words)
    ]}
    lines = _correct(payload, ["Don’t cry tonight,", "I will be here with you!"])
    assert [(line["start"], line["text"]) for line in lines] == [
        (0.0, "Don’t cry tonight,"), (2.0, "I will be here with you!"),
    ]


def test_one_block_of_lyrics_is_split_automatically() -> None:
    lines = _correct(_heard(_SONG[0], "我一个人走过旧石的街"), [f"{_SONG[0]}，{_SONG[1]}。"])
    assert [line["text"] for line in lines] == [f"{_SONG[0]}，", f"{_SONG[1]}。"]


def test_lrc_srt_and_section_tags_are_stripped() -> None:
    raw = (
        "[ar:Someone]\n[Chorus]\n【副歌】\n[00:12.30][00:45.10]第一句\n\n"
        "1\n00:00:01,000 --> 00:00:02,000\n第二句 (live)\n\n99\n---\n"
    )
    assert dl.parse_lyrics(raw) == ["第一句", "第二句 (live)", "99"]


def test_lyrics_of_another_song_are_rejected() -> None:
    with pytest.raises(dt.TranscribeError) as error:
        _correct(_heard(*_SONG), ["小星星亮晶晶", "满天都是小眼睛", "好像许多萤火虫"])
    assert error.value.code == "TRANSCRIBE_LYRICS_MISMATCH"


def test_lyrics_beyond_the_limit_are_rejected() -> None:
    with pytest.raises(dt.TranscribeError) as error:
        _correct(_heard(*_SONG), ["月" * (dl.MAX_UNITS + 1), "亮"])
    assert error.value.code == "TRANSCRIBE_LYRICS_TOO_LONG"


def test_blank_lyrics_change_nothing() -> None:
    payload = _heard(*_SONG)
    assert dt.parse_transcript(payload, " \n[Intro]\n") == dt.parse_transcript(payload)


def test_alignment_is_optimal_against_brute_force() -> None:
    """The traceback must reproduce the best affine-gap score."""

    def score(pairs: list[tuple[int, int]], a: str, b: str) -> float:
        total, i, j = 0.0, 0, 0
        for x, y in [*pairs, (len(a), len(b))]:
            for gap in (x - i, y - j):
                total += dl._GAP_OPEN + dl._GAP_EXTEND * (gap - 1) if gap else 0
            if x < len(a):
                total += dl._MATCH if a[x] == b[y] else dl._MISMATCH
            i, j = x + 1, y + 1
        return total

    rng = random.Random(7)
    for _ in range(150):
        a, b = ("".join(rng.choices("abc", k=rng.randint(1, 5))) for _ in range(2))
        best = max(
            score(list(zip(rows, columns)), a, b)
            for size in range(min(len(a), len(b)) + 1)
            for rows in itertools.combinations(range(len(a)), size)
            for columns in itertools.combinations(range(len(b)), size)
        )
        assert score(dl._align(list(a), list(b)), a, b) == pytest.approx(best), (a, b)
