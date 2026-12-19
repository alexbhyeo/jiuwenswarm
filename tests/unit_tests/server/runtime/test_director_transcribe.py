# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the Lab's 音频转歌词 (``audio2transcript``) card.

The provider is an ``httpx.MockTransport`` answering in OpenRouter's documented
``verbose_json`` shape; ffmpeg is real, so the encoding step is exercised too.
"""

from __future__ import annotations

import base64
import json
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from jiuwenswarm.server.runtime.director import director_manager as dm
from jiuwenswarm.server.runtime.director import director_store as ds
from jiuwenswarm.server.runtime.director import director_transcribe as dt

_VERBOSE = {
    "language": "en",
    "duration": 6.4,
    "text": "Hello there. Walking home",
    "segments": [{"id": 0, "start": 0.0, "end": 4.0, "text": "Hello there. Walking home"}],
    "words": [
        {"word": "Hello", "start": 0.0, "end": 0.4},
        {"word": "there.", "start": 0.4, "end": 1.2},
        {"word": "Walking", "start": 1.3, "end": 1.8},
        {"word": "home", "start": 1.9, "end": 2.4},
    ],
}


def _word(text: str, start: float, end: float) -> dict[str, Any]:
    return {"word": text, "start": start, "end": end}


@pytest.fixture(autouse=True)
def _slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRANSCRIBE_ENABLED", "true")
    monkeypatch.setenv("TRANSCRIBE_API_KEY", "sk-test")
    monkeypatch.setenv("TRANSCRIBE_API_BASE", "https://stt.example/api/v1/")
    monkeypatch.setenv("TRANSCRIBE_MODEL_NAME", "cohere/transcribe-2")
    monkeypatch.setattr(dt, "_RETRY_BASE_DELAY_S", 0)


@pytest.fixture
def song(tmp_path: Path) -> Path:
    path = tmp_path / "song.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(3)
        out.setframerate(44100)
        out.writeframes(bytes(6) * 44100)
    return path


def _mock_provider(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> list[httpx.Request]:
    requests: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    class _Client(real_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["transport"] = httpx.MockTransport(record)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    return requests


async def _project_with_song(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, song: Path) -> tuple[Any, str]:
    monkeypatch.setattr(ds, "get_agent_root_dir", lambda: tmp_path / "root")
    manager = dm.DirectorManager()
    created = await manager.handle_director_projects_create({"name": "MV"})
    project_id = created["project"]["project_id"]
    manager._store.append_asset(
        project_id,
        ds.DirectorAsset(
            asset_id="song-1", type="audio", status="ready", prompt="", name="my song", file_path=str(song),
        ),
    )
    return manager, project_id


def _request(project_id: str, **params: Any) -> dict[str, Any]:
    return {"project_id": project_id, "mode": "audio2transcript", "input_audio_asset_id": "song-1", **params}


# --- lines -----------------------------------------------------------------


def _lines(text: str, words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return dt.parse_transcript({"text": text, "words": words})["lines"]


def test_lines_break_on_sentence_end_pause_and_length() -> None:
    words = [
        _word("Hi.", 0.0, 0.5),
        _word("one", 0.6, 1.0),
        _word("two", 2.0, 2.5),  # 1.0 s pause before
        *[_word("la", 2.5 + i, 3.5 + i) for i in range(10)],
    ]
    lines = _lines("Hi. one two" + " la" * 10, words)
    assert [line["text"] for line in lines[:2]] == ["Hi.", "one"]
    assert lines[2]["start"] == 2.0
    assert all(line["end"] - line["start"] <= 8.0 for line in lines)
    assert " ".join(line["text"] for line in lines) == "Hi. one two" + " la" * 10


def test_characters_the_model_did_not_time_stay_in_the_lyrics() -> None:
    """Shape of a live cohere/transcribe-2 answer: 亮, 挂 and 梦 have no time."""
    text = "月亮挂在夜空,风吹散了梦。哦,我想回到那一年,再见。"
    timed = [
        ("月", 0.08, 0.16), ("在", 0.64, 0.88), ("夜", 1.36, 1.6), ("空", 1.6, 1.92),
        ("风", 2.3, 2.5), ("吹", 2.5, 2.7), ("散", 2.8, 3.0), ("了", 3.0, 3.1),
        ("哦", 3.9, 4.1), ("我", 4.1, 4.3), ("想", 4.3, 4.5), ("回", 4.5, 4.8), ("到", 4.8, 5.0),
        ("那", 5.0, 5.2), ("一", 5.2, 5.4), ("年", 5.4, 5.7), ("再", 6.0, 6.2), ("见", 6.2, 6.4),
    ]
    result = dt.parse_transcript({"text": text, "words": [_word(*item) for item in timed]})
    # The short "哦," is not a line of its own; the longer clauses are.
    assert [(line["start"], line["text"]) for line in result["lines"]] == [
        (0.08, "月亮挂在夜空,"), (2.3, "风吹散了梦。"), (3.9, "哦,我想回到那一年,"), (6.0, "再见。"),
    ]
    assert "".join(word["word"] for word in result["words"]) == text
    assert result["words"][0] == {"start": 0.08, "end": 0.64, "word": "月亮挂"}


def test_repeated_word_far_ahead_does_not_swallow_the_lyrics() -> None:
    text = "a b " + "c " * 40 + "oops"
    timed = [_word("a", 0, 0.1), _word("oops", 0.1, 0.2), _word("b", 0.2, 0.3)]
    assert [word["word"] for word in dt.parse_transcript({"text": text, "words": timed})["words"]][0] == "a"


def test_words_win_when_the_text_does_not_match_them() -> None:
    mixed = [_word("我", 0, 0.1), _word("love", 0.1, 0.3), _word("you", 0.3, 0.5), _word("!", 0.5, 0.5)]
    assert _lines("something else entirely", mixed)[0]["text"] == "我love you!"


@pytest.mark.parametrize(
    ("word", "language"),
    [("今天天气真好,我们走吧。", "zh"), ("きょうは天気がいい", "ja"), ("一个", None), ("Hello", None), ("안녕하세요", None)],
)
def test_language_is_named_only_when_characters_share_one_time(word: str, language: str | None) -> None:
    assert dt.language_to_name({"words": [_word(word, 0, 3)]}) == language


def test_bad_word_entries_are_dropped() -> None:
    payload = {"text": "ok", "words": [
        _word("ok", 1, 2), _word("backwards", 3, 2), _word("", 2, 3), {"word": "untimed"}, _word("nan", float("nan"), 2),
        "junk",
    ]}
    assert dt.parse_transcript(payload)["words"] == [{"start": 1.0, "end": 2.0, "word": "ok"}]


def test_segments_are_used_when_there_are_no_words() -> None:
    result = dt.parse_transcript({"text": "a b", "segments": [{"start": 1, "end": 2.5, "text": " a b "}]})
    assert result["lines"] == [{"start": 1.0, "end": 2.5, "text": "a b"}]
    assert result["duration"] == 2.5


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"text": ""}, "TRANSCRIBE_NO_SPEECH"),
        (None, "TRANSCRIBE_NO_SPEECH"),
        ({"text": "words but no times"}, "TRANSCRIBE_NO_TIMESTAMPS"),
    ],
)
def test_unusable_responses_have_their_own_code(payload: Any, code: str) -> None:
    with pytest.raises(dt.TranscribeError) as error:
        dt.parse_transcript(payload)
    assert error.value.code == code


# --- the card's request ----------------------------------------------------


async def test_card_request_saves_a_transcript_asset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, song: Path
) -> None:
    requests = _mock_provider(monkeypatch, lambda _r: httpx.Response(200, json=_VERBOSE))
    manager, project_id = await _project_with_song(monkeypatch, tmp_path, song)

    result = await manager.handle_director_generate(_request(project_id))

    assert str(requests[0].url) == "https://stt.example/api/v1/audio/transcriptions"
    assert requests[0].headers["authorization"] == "Bearer sk-test"
    body = json.loads(requests[0].content)
    assert body["model"] == "cohere/transcribe-2"
    assert body["response_format"] == "verbose_json"
    assert "word" in body["timestamp_granularities"]
    assert body["input_audio"]["format"] == "flac"
    flac = base64.b64decode(body["input_audio"]["data"])
    assert flac.startswith(b"fLaC")
    # STREAMINFO: the 24-bit stereo source must become 16 kHz, mono, 16-bit.
    info = int.from_bytes(flac[18:22], "big")
    assert (info >> 12, (info >> 9 & 7) + 1, (info >> 4 & 31) + 1) == (16000, 1, 16)

    asset = next(a for a in result["project"]["assets"] if a["asset_id"] == result["asset_id"])
    assert (asset["type"], asset["status"], asset["name"]) == ("transcript", "ready", "my song_transcript")
    assert asset["params"]["input_audio_asset_id"] == "song-1"
    assert asset["params"]["input_audio_path"] == str(song)
    saved = json.loads(Path(asset["file_path"]).read_text(encoding="utf-8"))
    assert [line["text"] for line in saved["lines"]] == ["Hello there.", "Walking home"]
    assert saved["words"][0] == {"start": 0.0, "end": 0.4, "word": "Hello"}
    assert saved["duration"] == 6.4
    # Transcripts are not media, so the media counters must not move.
    assert result["asset_counts"] == {"video": 0, "image": 0, "audio": 1, "character": 0}


@pytest.mark.parametrize(
    ("status", "code"), [(401, "TRANSCRIBE_AUTH"), (400, "TRANSCRIBE_FAILED"), (500, "TRANSCRIBE_FAILED")]
)
async def test_provider_errors_are_reported_and_save_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, song: Path, status: int, code: str
) -> None:
    _mock_provider(monkeypatch, lambda _r: httpx.Response(status, json={"error": {"message": "User not found."}}))
    manager, project_id = await _project_with_song(monkeypatch, tmp_path, song)

    with pytest.raises(dm.DirectorRpcError) as error:
        await manager.handle_director_generate(_request(project_id))

    assert error.value.code == code
    assert "User not found." in error.value.message
    assert "sk-test" not in error.value.message
    assert len(manager._store.get_project(project_id).assets) == 1


async def test_dropped_connection_is_retried(monkeypatch: pytest.MonkeyPatch, song: Path, tmp_path: Path) -> None:
    attempts: list[int] = []

    def flaky(_request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) < 3:
            raise httpx.RemoteProtocolError("server disconnected")
        return httpx.Response(200, json=_VERBOSE)

    _mock_provider(monkeypatch, flaky)
    _, transcript = await dt.transcribe_audio(str(song), str(tmp_path / "out"))
    assert len(attempts) == 3
    assert transcript["language"] == "en"


async def test_chinese_song_is_requested_again_with_its_language(
    monkeypatch: pytest.MonkeyPatch, song: Path, tmp_path: Path
) -> None:
    text = "今天天气真好"

    def provider(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("language") == "zh":
            words = [_word(char, i, i + 0.5) for i, char in enumerate(text)]
            return httpx.Response(200, json={"text": text, "language": "zh", "words": words})
        return httpx.Response(200, json={"text": text, "words": [_word(text, 0, 6)]})

    requests = _mock_provider(monkeypatch, provider)
    _, transcript = await dt.transcribe_audio(str(song), str(tmp_path / "out"))
    assert ["language" in json.loads(r.content) for r in requests] == [False, True]
    assert transcript["language"] == "zh"
    assert [word["word"] for word in transcript["words"]] == list(text)


async def test_card_lyrics_correct_the_result_and_name_the_language(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, song: Path
) -> None:
    heard = "今天天气真号我们去散步"
    words = [_word(char, i, i + 0.5) for i, char in enumerate(heard)]
    requests = _mock_provider(
        monkeypatch, lambda _r: httpx.Response(200, json={"text": heard, "language": "zh", "words": words})
    )
    manager, project_id = await _project_with_song(monkeypatch, tmp_path, song)

    result = await manager.handle_director_generate(_request(project_id, prompt="今天天气真好\n我们去散步"))

    # The lyrics already show the language, so one request is enough.
    assert [json.loads(r.content).get("language") for r in requests] == ["zh"]
    asset = next(a for a in result["project"]["assets"] if a["asset_id"] == result["asset_id"])
    assert asset["prompt"] == "今天天气真好\n我们去散步"
    assert asset["params"]["corrected"] is True
    saved = json.loads(Path(asset["file_path"]).read_text(encoding="utf-8"))
    assert [(line["start"], line["text"]) for line in saved["lines"]] == [(0.0, "今天天气真好"), (6.0, "我们去散步")]


async def test_missing_slot_input_and_unreadable_audio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, song: Path
) -> None:
    requests = _mock_provider(monkeypatch, lambda _r: httpx.Response(200, json=_VERBOSE))
    manager, project_id = await _project_with_song(monkeypatch, tmp_path, song)

    async def code_of(**params: Any) -> str:
        with pytest.raises(dm.DirectorRpcError) as error:
            await manager.handle_director_generate(_request(project_id, **params))
        return error.value.code

    assert await code_of(input_audio_asset_id="nope") == "TRANSCRIBE_NO_INPUT"
    song.write_bytes(b"not audio")
    assert await code_of() == "TRANSCRIBE_BAD_AUDIO"
    monkeypatch.setenv("TRANSCRIBE_ENABLED", "false")
    assert await code_of() == "TRANSCRIBE_NOT_CONFIGURED"
    assert requests == []


async def test_too_long_audio_is_rejected_before_upload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, song: Path
) -> None:
    requests = _mock_provider(monkeypatch, lambda _r: httpx.Response(200, json=_VERBOSE))
    monkeypatch.setattr(dt, "_MAX_AUDIO_BYTES", 10)
    with pytest.raises(dt.TranscribeError) as error:
        await dt.transcribe_audio(str(song), str(tmp_path))
    assert error.value.code == "TRANSCRIBE_TOO_LONG"
    assert requests == []
