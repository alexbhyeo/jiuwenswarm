# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``game.assets.to_model`` face cap.

An uncapped image-to-model result is often over a million triangles, too
heavy for a game and slow to rig, so the 2D-to-3D card can ask for a
``face_limit``. These tests pin that the cap reaches Tripo3D, survives
on the produced asset (the lab flow chart restores the card from it), and that
out-of-range values are refused before any upload.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from jiuwenswarm.server.runtime.game import game_item_decompose as gid
from jiuwenswarm.server.runtime.game import game_manager as gm
from jiuwenswarm.server.runtime.game import game_store as gs
from jiuwenswarm.server.runtime.game.game_item_decompose import ToModelStatus
from jiuwenswarm.server.runtime.game.game_store import GameAsset


@pytest.fixture
def isolated_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(gs, "get_agent_root_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def manager(isolated_root: Path) -> gm.GameManager:
    return gm.GameManager()


@pytest.fixture
def project(manager: gm.GameManager) -> Any:
    created = manager._store.create_project("测试工程")
    manager._store.append_asset(
        created.project_id,
        GameAsset(
            asset_id="gasset_img",
            type="character",
            name="主角",
            file_path="/tmp/hero.png",
            status="ready",
            params={},
        ),
    )
    return created


def _fake_submit(seen: list[int | None]) -> Any:
    async def fake_submit(image_path: str, *, face_limit: int | None = None) -> str:
        assert image_path == "/tmp/hero.png"
        seen.append(face_limit)
        return "task-model-1"

    return fake_submit


@pytest.mark.asyncio
async def test_to_model_passes_face_limit_and_keeps_it_on_the_result(
    manager: gm.GameManager, project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int | None] = []
    monkeypatch.setattr(manager._decompose, "submit_to_model", _fake_submit(seen))

    async def fake_poll(task_id: str, *, save_dir: str) -> ToModelStatus:
        assert task_id == "task-model-1"
        return ToModelStatus(status="success", model_file_path="/tmp/hero.glb")

    monkeypatch.setattr(manager._decompose, "poll_to_model", fake_poll)

    submitted = await manager.handle_game_assets_to_model(
        {"project_id": project.project_id, "source_asset_id": "gasset_img", "face_limit": 50000}
    )
    assert seen == [50000]
    placeholder = next(a for a in submitted["project"]["assets"] if a["asset_id"] == submitted["placeholder_asset_id"])
    assert placeholder["params"]["face_limit"] == 50000

    final = await manager.handle_game_assets_to_model_check_status(
        {
            "project_id": project.project_id,
            "placeholder_asset_id": submitted["placeholder_asset_id"],
            "job_id": submitted["job_id"],
        }
    )
    assert final["status"] == "success"
    assert final["asset"]["params"] == {"source": "to_model", "face_limit": 50000}


@pytest.mark.asyncio
async def test_to_model_without_face_limit_stays_adaptive(
    manager: gm.GameManager, project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int | None] = []
    monkeypatch.setattr(manager._decompose, "submit_to_model", _fake_submit(seen))

    submitted = await manager.handle_game_assets_to_model(
        {"project_id": project.project_id, "source_asset_id": "gasset_img"}
    )

    assert seen == [None]
    placeholder = next(a for a in submitted["project"]["assets"] if a["asset_id"] == submitted["placeholder_asset_id"])
    assert "face_limit" not in placeholder["params"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [100, 19_999, 1_500_001, "many", 2.5, True])
async def test_to_model_rejects_face_limit_out_of_range(
    manager: gm.GameManager, project: Any, monkeypatch: pytest.MonkeyPatch, bad: Any
) -> None:
    seen: list[int | None] = []
    monkeypatch.setattr(manager._decompose, "submit_to_model", _fake_submit(seen))

    with pytest.raises(gm.GameRpcError) as excinfo:
        await manager.handle_game_assets_to_model(
            {"project_id": project.project_id, "source_asset_id": "gasset_img", "face_limit": bad}
        )

    assert excinfo.value.code == "INVALID_PARAMS"
    assert seen == [], "an invalid face_limit must not reach Tripo3D"


@pytest.mark.asyncio
@pytest.mark.parametrize("face_limit", [None, 50000])
async def test_image_to_model_request_body_carries_face_limit_only_when_set(face_limit: int | None) -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"code": 0, "data": {"task_id": "t-1"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        task_id = await gid.GameItemDecompose()._submit_image_to_model(client, "tok", face_limit)

    assert task_id == "t-1"
    if face_limit is None:
        assert "face_limit" not in sent[0]
    else:
        assert sent[0]["face_limit"] == face_limit
    assert sent[0]["input"] == "tok"
