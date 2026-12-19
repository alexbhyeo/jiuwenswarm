# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Audio to timestamped transcript for the Lab's 音频转歌词 card.

Calls an OpenRouter-style speech-to-text endpoint
(``POST {api_base}/audio/transcriptions``, e.g. ``cohere/transcribe-2``) with
``response_format=verbose_json`` and word timestamps, then saves one JSON file:

    {"version": 1, "language": "zh", "duration": 12.3, "text": "...",
     "lines": [{"start": 0.4, "end": 2.1, "text": "..."}],
     "words": [{"start": 0.4, "end": 0.7, "word": "..."}]}

With the song's lyrics as input, ``corrected`` is true and the lyrics replace the
recognized words and line breaks (see ``director_lyrics``); a line whose time had
to be guessed has ``"estimated": true``.

All times are seconds from the start of the source audio. ``words`` covers the
whole text; ``lines`` groups it into lyric lines and is what the card shows. The
file is the input of the later song-MV step.

Two behaviours of ``cohere/transcribe-2`` (checked against the live API) shape
the code. Without a ``language`` it times whitespace-separated chunks, so a
Chinese song comes back as one "word"; with ``language`` it times characters.
And the timed list omits some characters that are in ``text``, so ``text`` is the
source of the lyrics and the list only supplies times.

Credentials come from their own settings slot (``TRANSCRIBE_*``), so the model
can be changed without touching text-to-speech or audio understanding.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from jiuwenswarm.agents.harness.common.tools.ssl_config import get_requests_verify
from jiuwenswarm.server.runtime.director.director_clip_compose import ComposeError, resolve_ffmpeg
from jiuwenswarm.server.runtime.director.director_lyrics import LyricsError, correct_with_lyrics, parse_lyrics

logger = logging.getLogger(__name__)

_TRANSCRIPT_VERSION = 1
_REQUEST_TIMEOUT_S = 180
_RETRY_ATTEMPTS = 3
_RETRY_BASE_DELAY_S = 1.5
# OpenRouter rejects inline audio above 25 MB. 16 kHz mono FLAC is at most
# 32 KB/s, so this covers at least 13 minutes: longer than any song.
_MAX_AUDIO_BYTES = 25 * 1024 * 1024

# A new lyric line starts after a pause, after sentence punctuation, after a
# comma unless the line is only an interjection ("哦,"), or when the line has
# become too long to read as a subtitle.
_LINE_GAP_S = 0.7
_LINE_MAX_S = 8.0
_CLAUSE_MIN_S = 1.5
_RE_SENTENCE_END = re.compile(r"[。！？!?…；;.]$")
_RE_CLAUSE_END = re.compile(r"[，,、]$")
# How far ahead in the text a timed word may be found; a common word that is
# further away belongs to a later line.
_ALIGN_LOOKAHEAD = 40
# Several characters under one timestamp: the language has to be named.
_RE_UNSPLIT = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]{5,}")
_RE_KANA = re.compile(r"[\u3040-\u30ff]")
_RE_CJK = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uac00-\ud7af\uff00-\uffef]")


class TranscribeError(RuntimeError):
    """A transcription failure; the frontend localizes ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def transcribe_enabled() -> bool:
    """Whether the transcription switch in settings is on."""
    return os.environ.get("TRANSCRIBE_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")


def _credentials() -> tuple[str, str, str]:
    return (
        os.environ.get("TRANSCRIBE_API_KEY", "").strip(),
        os.environ.get("TRANSCRIBE_API_BASE", "").strip(),
        os.environ.get("TRANSCRIBE_MODEL_NAME", "").strip(),
    )


def transcribe_configured() -> bool:
    """Whether key, base URL and model are all set."""
    return all(_credentials())


def _seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(float(value), 3) if math.isfinite(value) and value >= 0 else None


def _timed_items(raw: Any, key: str) -> list[dict[str, Any]]:
    """Keep the entries that have text and a usable start/end."""
    items: list[dict[str, Any]] = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get(key) or "").strip()
        start, end = _seconds(entry.get("start")), _seconds(entry.get("end"))
        if text and start is not None and end is not None and end >= start:
            items.append({"start": start, "end": end, key: text})
    return items


def _join_words(words: list[str]) -> str:
    """Join with spaces, except next to CJK characters and before punctuation."""
    text = ""
    for word in words:
        needs_space = bool(
            text
            and not _RE_CJK.match(word[0])
            and not _RE_CJK.match(text[-1])
            and word[0] not in ",.!?;:)'’"
        )
        text += f" {word}" if needs_space else word
    return text


def _align(text: str, words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Spread the whole text over the timed words.

    Text the model did not time (dropped characters, punctuation, spaces) joins
    the word before it, so concatenating the result gives ``text`` back.
    """
    found: list[tuple[int, dict[str, Any]]] = []
    cursor = 0
    for word in words:
        position = text.find(word["word"], cursor, cursor + _ALIGN_LOOKAHEAD + len(word["word"]))
        if position >= 0:
            found.append((position, word))
            cursor = position + len(word["word"])
    if len(found) * 2 < len(words):
        return []
    aligned: list[dict[str, Any]] = []
    for index, (position, word) in enumerate(found):
        following = found[index + 1] if index + 1 < len(found) else None
        stop = following[0] if following else len(text)
        end = word["end"]
        untimed = text[position + len(word["word"]):stop]
        if following and any(char.isalnum() for char in untimed):
            end = max(end, following[1]["start"])
        aligned.append({"start": word["start"], "end": end, "word": text[position if index else 0:stop]})
    return aligned


def _build_lines(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group aligned words into lyric lines."""
    lines: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []

    def flush() -> None:
        if current:
            lines.append({
                "start": current[0]["start"],
                "end": max(word["end"] for word in current),
                "text": "".join(word["word"] for word in current).strip(),
            })
            current.clear()

    for word in words:
        if current and (
            word["start"] - current[-1]["end"] >= _LINE_GAP_S
            or word["end"] - current[0]["start"] > _LINE_MAX_S
        ):
            flush()
        current.append(word)
        text = word["word"].rstrip()
        if _RE_SENTENCE_END.search(text) or (
            _RE_CLAUSE_END.search(text) and word["end"] - current[0]["start"] >= _CLAUSE_MIN_S
        ):
            flush()
    flush()
    return lines


def language_to_name(payload: Any) -> str | None:
    """The language to request again with, when characters were not timed."""
    data = payload if isinstance(payload, dict) else {}
    return _unsplit_language([word["word"] for word in _timed_items(data.get("words"), "word")])


def _unsplit_language(texts: list[str]) -> str | None:
    """``zh`` or ``ja`` for text written without spaces, else None."""
    if not any(_RE_UNSPLIT.search(text) for text in texts):
        return None
    return "ja" if any(_RE_KANA.search(text) for text in texts) else "zh"


def parse_transcript(payload: Any, lyrics: str = "") -> dict[str, Any]:
    """Turn a ``verbose_json`` response into the saved transcript.

    Args:
        payload: The decoded response.
        lyrics: The song's known lyrics; empty keeps what was recognized.

    Raises:
        TranscribeError: When there is no speech, no timestamps, or the lyrics
            cannot be used.
    """
    data = payload if isinstance(payload, dict) else {}
    timed = _timed_items(data.get("words"), "word")
    text = str(data.get("text") or "").strip()
    words = _align(text, timed)
    if timed and not words:
        # The text and the timed words disagree; the words have the times.
        text = _join_words([word["word"] for word in timed])
        words = _align(text, timed)
    lines = _build_lines(words) or _timed_items(data.get("segments"), "text")
    if not lines:
        if text:
            raise TranscribeError("TRANSCRIBE_NO_TIMESTAMPS", "the model returned text without timestamps")
        raise TranscribeError("TRANSCRIBE_NO_SPEECH", "no speech or singing was recognized")
    duration = _seconds(data.get("duration")) or max(line["end"] for line in lines)
    lyric_lines = parse_lyrics(lyrics)
    if lyric_lines:
        # Without word times, the recognized lines still place the lyrics.
        timed = words or [{"start": line["start"], "end": line["end"], "word": line["text"]} for line in lines]
        try:
            lines, words = correct_with_lyrics(timed, lyric_lines, duration, _build_lines)
        except LyricsError as exc:
            raise TranscribeError(exc.code, str(exc)) from exc
        text = "\n".join(line["text"] for line in lines)
    return {
        "version": _TRANSCRIPT_VERSION,
        "language": str(data.get("language") or ""),
        "duration": duration,
        "corrected": bool(lyric_lines),
        "text": text or "\n".join(line["text"] for line in lines),
        "lines": lines,
        "words": [{**word, "word": word["word"].strip()} for word in words],
    }


async def _encode_flac(source: str) -> bytes:
    """16 kHz mono FLAC: accepted by the model, and lossless so timing is exact."""
    try:
        exe = resolve_ffmpeg()
    except ComposeError as exc:
        raise TranscribeError("TRANSCRIBE_FAILED", exc.message) from exc
    with tempfile.TemporaryDirectory(prefix="director-transcribe-") as tmp:
        target = Path(tmp) / "audio.flac"
        process = await asyncio.create_subprocess_exec(
            exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", source,
            "-vn", "-ac", "1", "-ar", "16000", "-sample_fmt", "s16", "-c:a", "flac", str(target),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await process.communicate()
        except asyncio.CancelledError:
            process.kill()
            await process.wait()
            raise
        if process.returncode or not target.is_file():
            logger.warning("[director_transcribe] ffmpeg failed: %s", stderr.decode("utf-8", errors="replace")[-500:])
            raise TranscribeError("TRANSCRIBE_BAD_AUDIO", "the audio file could not be read")
        if target.stat().st_size > _MAX_AUDIO_BYTES:
            raise TranscribeError("TRANSCRIBE_TOO_LONG", "the audio is longer than the model accepts")
        return await asyncio.to_thread(target.read_bytes)


def _error_detail(resp: httpx.Response) -> str:
    try:
        error = resp.json().get("error")
    except (ValueError, AttributeError):
        error = None
    detail = error.get("message") if isinstance(error, dict) else error
    return f"{resp.status_code} {detail or resp.text[:300]}".strip()


async def _request_transcript(audio: bytes, language: str | None = None) -> Any:
    api_key, api_base, model = _credentials()
    body = {
        "model": model,
        "input_audio": {"data": base64.b64encode(audio).decode("ascii"), "format": "flac"},
        "response_format": "verbose_json",
        "timestamp_granularities": ["word", "segment"],
    }
    if language:
        body["language"] = language
    url = f"{api_base.rstrip('/')}/audio/transcriptions"
    logger.info(
        "[director_transcribe] model: %s (api_base: %s, bytes: %d, language: %s)",
        model, api_base, len(audio), language or "auto",
    )
    for attempt in range(1, _RETRY_ATTEMPTS + 1):
        try:
            async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT_S, verify=get_requests_verify()) as client:
                resp = await client.post(url, headers={"Authorization": f"Bearer {api_key}"}, json=body)
        except httpx.RemoteProtocolError as exc:
            # Connection cut at submit time; see audio_gen_tools for the same retry.
            if attempt == _RETRY_ATTEMPTS:
                raise TranscribeError("TRANSCRIBE_FAILED", repr(exc)) from exc
            await asyncio.sleep(_RETRY_BASE_DELAY_S * attempt)
            continue
        except httpx.HTTPError as exc:
            raise TranscribeError("TRANSCRIBE_FAILED", repr(exc)) from exc
        if resp.status_code in (401, 403):
            raise TranscribeError("TRANSCRIBE_AUTH", _error_detail(resp))
        if resp.status_code != 200:
            raise TranscribeError("TRANSCRIBE_FAILED", _error_detail(resp))
        try:
            return resp.json()
        except ValueError as exc:
            raise TranscribeError("TRANSCRIBE_FAILED", "the response is not JSON") from exc
    raise AssertionError("unreachable")


async def transcribe_audio(source: str, save_dir: str, lyrics: str = "") -> tuple[str, dict[str, Any]]:
    """Transcribe ``source`` and save the transcript.

    Args:
        source: Local path of any audio file ffmpeg can read.
        save_dir: Directory the JSON file is written to.
        lyrics: The song's lyrics (plain text, LRC or SRT) to correct words and
            line breaks with.

    Returns:
        The saved file's path and its content.

    Raises:
        TranscribeError: On any failure; nothing is saved.
    """
    audio = await _encode_flac(source)
    known = _unsplit_language(parse_lyrics(lyrics))
    payload = await _request_transcript(audio, known)
    language = None if known else language_to_name(payload)
    if language:
        payload = await _request_transcript(audio, language)
    # The alignment can take a second for a long song.
    transcript = await asyncio.to_thread(parse_transcript, payload, lyrics)
    target = Path(save_dir) / f"transcript_{int(time.time())}_{secrets.token_hex(4)}.json"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        raise TranscribeError("TRANSCRIBE_FAILED", f"could not save the transcript: {exc.strerror}") from exc
    return str(target), transcript
