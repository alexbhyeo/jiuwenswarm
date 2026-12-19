# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the Lab's 升级到 2K (``video_upscale``) mode.

The provider works from its own task record, so these tests pin how the task id
is found and that clips which cannot be upgraded are refused before a paid call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.server.runtime.director import director_manager as dm
from jiuwenswarm.server.runtime.director import director_store as ds
from jiuwenswarm.server.runtime.director.director_manager import DirectorManager, DirectorRpcError


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> DirectorManager:
    monkeypatch.setattr(ds, "get_agent_root_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "video_gen_enabled", lambda: True)
    monkeypatch.setattr(dm, "video_gen_configured", lambda: True)
    monkeypatch.setattr(dm, "video_upscale_supported", lambda: True)
    return DirectorManager()


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Task ids sent to the provider; the stub answers with a finished clip."""
    seen: list[str] = []

    async def fake(task_id: str, save_dir: str | None = None) -> str:
        seen.append(task_id)
        return f"Video generated successfully!\nSaved to: {save_dir}/video_900.mp4\n(job 900)"

    monkeypatch.setattr(dm, "upscale_video", fake)
    return seen


async def _project_with_clip(manager: DirectorManager, stem: str = "video_475", **params: Any) -> tuple[str, str]:
    created = await manager.handle_director_projects_create({"name": "p"})
    project_id = created["project"]["project_id"]
    path = str(ds.get_project_assets_dir(project_id) / f"{stem}.mp4")
    manager._store.append_asset(project_id, ds.DirectorAsset(
        asset_id="clip", type="video", status="ready", prompt="a dance", file_path=path, name="S01",
        params={"aspect_ratio": "9:16", "duration_seconds": 4, "resolution": "768P", **params},
    ))
    return project_id, path


async def _upscale(manager: DirectorManager, project_id: str, asset_id: str = "clip") -> dict[str, Any]:
    result = await manager.handle_director_generate(
        {"project_id": project_id, "mode": "video_upscale", "prompt": "", "input_video_asset_id": asset_id}
    )
    return next(a for a in result["project"]["assets"] if a["asset_id"] == result["asset_id"])


@pytest.mark.asyncio
async def test_clip_is_regenerated_from_its_provider_task(manager: DirectorManager, calls: list[str]):
    project_id, path = await _project_with_clip(manager, first_frame_path="/frame.png")
    asset = await _upscale(manager, project_id)
    assert calls == ["475"]
    assert (asset["type"], asset["status"], asset["name"], asset["prompt"]) == ("video", "ready", "S01_2K", "a dance")
    # The source's own inputs must not leak in: they would redraw wrong edges.
    assert asset["params"] == {
        "aspect_ratio": "9:16", "duration_seconds": 4, "resolution": "2K", "input_video_path": path, "upscaled": True,
    }


@pytest.mark.asyncio
async def test_result_cannot_be_upgraded_again(manager: DirectorManager, calls: list[str]):
    project_id, _ = await _project_with_clip(manager)
    asset = await _upscale(manager, project_id)
    with pytest.raises(DirectorRpcError) as error:
        await _upscale(manager, project_id, asset["asset_id"])
    assert error.value.code == "UPSCALE_ALREADY_2K"
    assert calls == ["475"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stem", "asset_id", "code"),
    [
        ("upload_948b96", "clip", "UPSCALE_NOT_GENERATED"),
        ("video_475", "missing", "UPSCALE_NO_INPUT"),
    ],
)
async def test_unusable_source_is_refused_before_paying(
    manager: DirectorManager, calls: list[str], stem: str, asset_id: str, code: str
):
    project_id, _ = await _project_with_clip(manager, stem)
    with pytest.raises(DirectorRpcError) as error:
        await _upscale(manager, project_id, asset_id)
    assert error.value.code == code
    assert calls == []


@pytest.mark.asyncio
async def test_other_providers_are_refused(
    monkeypatch: pytest.MonkeyPatch, manager: DirectorManager, calls: list[str]
):
    monkeypatch.setattr(dm, "video_upscale_supported", lambda: False)
    project_id, _ = await _project_with_clip(manager)
    with pytest.raises(DirectorRpcError) as error:
        await _upscale(manager, project_id)
    assert error.value.code == "UPSCALE_NOT_SUPPORTED"
    assert calls == []


@pytest.mark.asyncio
async def test_provider_error_is_reported(monkeypatch: pytest.MonkeyPatch, manager: DirectorManager):
    async def failing(task_id: str, save_dir: str | None = None) -> str:
        return "[ERROR]: MiniMax video generation submit failed: source task expired"

    monkeypatch.setattr(dm, "upscale_video", failing)
    project_id, _ = await _project_with_clip(manager)
    with pytest.raises(DirectorRpcError, match="source task expired"):
        await _upscale(manager, project_id)
