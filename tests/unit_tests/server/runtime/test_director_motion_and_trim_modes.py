# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the Lab's 动作参考生视频 (``motion_ref2video``) and 视频剪裁 (``video_trim``) modes.

``motion_ref2video`` sends reference stills, one motion reference clip and an optional
song cut to ``generate_video`` (stubbed here). ``video_trim`` runs the bundled ffmpeg
for real on a tiny generated clip, so the cut and the crop are checked on actual files.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.server.runtime.director import director_manager as dm
from jiuwenswarm.server.runtime.director import director_store as ds
from jiuwenswarm.server.runtime.director import director_video_trim as trim
from jiuwenswarm.server.runtime.director.director_clip_compose import MediaInfo, probe_media, resolve_ffmpeg
from jiuwenswarm.server.runtime.director.director_manager import DirectorManager, DirectorRpcError

_SAVED = "Video generated successfully!\nSaved to: {path}"


class _StubVideoTool:
    def __init__(self, result: str) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    async def _func(self, *args: Any, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return self.result


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> DirectorManager:
    monkeypatch.setattr(ds, "get_agent_root_dir", lambda: tmp_path)
    return DirectorManager()


def _configure(monkeypatch: pytest.MonkeyPatch, stub_result: str, motion_seconds: float | None = 4.0) -> _StubVideoTool:
    monkeypatch.setattr(dm, "video_gen_enabled", lambda: True)
    monkeypatch.setattr(dm, "video_gen_configured", lambda: True)
    stub = _StubVideoTool(stub_result)
    monkeypatch.setattr(dm, "generate_video", stub)

    async def fake_probe(_exe: str, _path: str) -> MediaInfo:
        return MediaInfo(size=(640, 590), duration=motion_seconds, has_audio=False)

    monkeypatch.setattr(dm, "probe_media", fake_probe)
    return stub


def _add(manager: DirectorManager, project_id: str, asset_id: str, kind: str, suffix: str, data: bytes = b"x") -> str:
    path = ds.get_project_assets_dir(project_id) / f"{asset_id}{suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    manager._store.append_asset(
        project_id, ds.DirectorAsset(asset_id=asset_id, type=kind, status="ready", prompt="", file_path=str(path), name=asset_id),
    )
    return str(path)


async def _project(manager: DirectorManager) -> str:
    return (await manager.handle_director_projects_create({"name": "dance"}))["project"]["project_id"]


def _asset_of(result: dict[str, Any]) -> dict[str, Any]:
    return next(a for a in result["project"]["assets"] if a["asset_id"] == result["asset_id"])


def test_both_modes_are_supported() -> None:
    assert {"motion_ref2video", "video_trim"} <= set(dm._SUPPORTED_MODES)


async def test_motion_ref2video_sends_stills_clip_and_song(monkeypatch, manager, tmp_path):
    project = await _project(manager)
    face = _add(manager, project, "face", "character", ".png")
    outfit = _add(manager, project, "outfit", "image", ".png")
    clip = _add(manager, project, "dance", "video", ".mp4")
    song = _add(manager, project, "song", "audio", ".wav")
    out = tmp_path / "out.mp4"
    stub = _configure(monkeypatch, _SAVED.format(path=out))
    result = await manager.handle_director_generate({
        "project_id": project, "mode": "motion_ref2video", "prompt": "she dances", "aspect_ratio": "9:16",
        "resolution": "768P", "duration_seconds": 5, "reference_asset_ids": ["face", "outfit"],
        "input_video_asset_id": "dance", "input_audio_asset_id": "song",
    })
    call = stub.calls[0]
    assert call["reference_image_path"] == face and call["reference_image_paths"] == [outfit]
    assert call["reference_video_paths"] == [clip] and call["reference_audio_path"] == song
    assert call["generate_audio"] is False and call["duration_seconds"] == 5 and call["aspect_ratio"] == "9:16"
    asset = _asset_of(result)
    assert asset["type"] == "video" and asset["file_path"] == str(out)
    assert asset["params"]["input_video_asset_id"] == "dance" and asset["params"]["input_audio_asset_id"] == "song"


async def test_motion_ref2video_without_song_is_allowed(monkeypatch, manager, tmp_path):
    project = await _project(manager)
    _add(manager, project, "face", "image", ".png")
    _add(manager, project, "dance", "video", ".mp4")
    stub = _configure(monkeypatch, _SAVED.format(path=tmp_path / "o.mp4"))
    await manager.handle_director_generate({
        "project_id": project, "mode": "motion_ref2video", "prompt": "p", "reference_asset_ids": ["face"],
        "input_video_asset_id": "dance",
    })
    assert stub.calls[0]["reference_audio_path"] is None and stub.calls[0]["reference_image_paths"] is None


@pytest.mark.parametrize(
    ("params", "seconds", "message"),
    [
        ({"prompt": ""}, 4.0, "提示词"),
        ({"reference_asset_ids": []}, 4.0, "参考图片"),
        ({"input_video_asset_id": ""}, 4.0, "动作参考视频"),
        ({}, 20.0, "2 到 15 秒"),
        ({"input_audio_asset_id": "missing"}, 4.0, "参考音频"),
    ],
)
async def test_motion_ref2video_refuses_incomplete_requests(monkeypatch, manager, tmp_path, params, seconds, message):
    project = await _project(manager)
    _add(manager, project, "face", "image", ".png")
    _add(manager, project, "dance", "video", ".mp4")
    stub = _configure(monkeypatch, _SAVED.format(path=tmp_path / "o.mp4"), motion_seconds=seconds)
    request = {
        "project_id": project, "mode": "motion_ref2video", "prompt": "p", "reference_asset_ids": ["face"],
        "input_video_asset_id": "dance", **params,
    }
    with pytest.raises(DirectorRpcError) as caught:
        await manager.handle_director_generate(request)
    assert message in str(caught.value)
    assert stub.calls == []


def test_parse_trim_spec_validates_times_and_crop() -> None:
    spec = trim.parse_trim_spec("1.5", 4, "640:590:0:90", True)
    assert spec == trim.TrimSpec(1.5, 4.0, (640, 590, 0, 90), True)
    assert trim.parse_trim_spec(0, 2).crop is None
    for start, end, crop in ((3, 2, ""), (-1, 2, ""), ("a", 2, ""), (0, 61, ""), (0, 2, "640x590"), (0, 2, "8:8:0:0")):
        with pytest.raises(trim.TrimError):
            trim.parse_trim_spec(start, end, crop)


def test_trim_args_cut_crop_and_drop_audio() -> None:
    args = trim.trim_args("in.mp4", "out.mp4", trim.TrimSpec(155.35, 159.35, (640, 590, 0, 90)))
    assert args[args.index("-ss") + 1] == "155.350" and args[args.index("-t") + 1] == "4.000"
    assert args[args.index("-vf") + 1].startswith("crop=640:590:0:90,")
    assert "-an" in args and args[-1] == "out.mp4"
    assert "-an" not in trim.trim_args("in.mp4", "out.mp4", trim.TrimSpec(0, 1, keep_audio=True))


async def test_video_trim_cuts_a_real_clip(manager):
    project = await _project(manager)
    source = ds.get_project_assets_dir(project) / "long.mp4"
    source.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [resolve_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=24", "-t", "4",
         "-pix_fmt", "yuv420p", str(source)],
        check=True,
    )
    manager._store.append_asset(
        project, ds.DirectorAsset(asset_id="long", type="video", status="ready", prompt="", file_path=str(source), name="long"),
    )
    result = await manager.handle_director_generate({
        "project_id": project, "mode": "video_trim", "prompt": "", "input_video_asset_id": "long",
        "trim_start": 1, "trim_end": 3, "crop": "161:120:0:0",
    })
    asset = _asset_of(result)
    assert asset["type"] == "video" and asset["status"] == "ready"
    assert asset["params"]["trim_start"] == 1.0 and asset["params"]["crop"] == "161:120:0:0"
    info = await probe_media(resolve_ffmpeg(), asset["file_path"])
    assert info.size == (160, 120) and abs(info.duration - 2.0) < 0.15 and not info.has_audio


async def test_video_trim_refuses_bad_requests(manager):
    project = await _project(manager)
    _add(manager, project, "clip", "video", ".mp4")
    with pytest.raises(DirectorRpcError, match="视频素材"):
        await manager.handle_director_generate({"project_id": project, "mode": "video_trim", "prompt": "", "input_video_asset_id": "nope", "trim_end": 2})
    with pytest.raises(DirectorRpcError, match="视频剪裁失败"):
        await manager.handle_director_generate({"project_id": project, "mode": "video_trim", "prompt": "", "input_video_asset_id": "clip", "trim_start": 3, "trim_end": 1})
