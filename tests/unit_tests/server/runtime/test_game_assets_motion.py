# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Meshy cards: motion (text/video), image, image to 3D, rig, animation library.

Meshy returns motion only, so a card rigs the connected character, makes the
motion, then applies it. These tests pin that:

1. submitting starts the rig and the motion together, or reuses a character's
   live rig;
2. ``meshy_check_status`` waits for both, remembers the rig on the character,
   applies the motion, then downloads the animated GLB as a model asset;
3. any failed stage removes the placeholder and reports the error;
4. bad inputs are refused before anything is sent to Meshy;
5. the client maps Meshy's task states and response shapes correctly.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from jiuwenswarm.server.runtime.game import game_item_meshy as gim
from jiuwenswarm.server.runtime.game import game_manager as gm
from jiuwenswarm.server.runtime.game import game_store as gs
from jiuwenswarm.server.runtime.game.game_item_meshy import MeshyTask
from jiuwenswarm.server.runtime.game.game_store import GameAsset


@pytest.fixture
def isolated_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(gs, "get_agent_root_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def manager(isolated_root: Path) -> gm.GameManager:
    return gm.GameManager()


@pytest.fixture
def project(manager: gm.GameManager, tmp_path: Path) -> Any:
    created = manager._store.create_project("测试工程")
    model = tmp_path / "hero.glb"
    model.write_bytes(b"glTF-model")
    video = tmp_path / "dance.mp4"
    video.write_bytes(b"mp4-video")
    for asset in (
        GameAsset(asset_id="gasset_model", type="model", name="主角模型", file_path=str(model), status="ready", params={}),
        GameAsset(asset_id="gasset_video", type="video", name="跳舞视频", file_path=str(video), status="ready", params={}),
        GameAsset(asset_id="gasset_img", type="character", name="主角图", file_path=str(model), status="ready", params={}),
    ):
        manager._store.append_asset(created.project_id, asset)
    return created


class FakeMeshy:
    """Stands in for GameItemMeshy: records calls, returns scripted task reads."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.tasks: dict[str, list[MeshyTask]] = {}
        self.rig_types: list[str] = []

    def script(self, task_id: str, *reads: MeshyTask) -> None:
        self.tasks[task_id] = list(reads)

    async def submit_rig(self, model_path: str, *, rig_type: str = "biped") -> str:
        self.calls.append(("rig", model_path))
        self.rig_types.append(rig_type)
        return "rig-1"

    async def submit_rig_from_task(self, input_task_id: str, *, rig_type: str = "biped") -> str:
        self.calls.append(("rig_from_task", input_task_id))
        self.rig_types.append(rig_type)
        return "rig-1"

    async def submit_image(self, prompt: str, reference_paths: list[str], **kwargs: Any) -> str:
        self.calls.append(("image", (prompt, list(reference_paths), kwargs)))
        return "img-1"

    async def submit_image_to_3d(self, image_path: str, **kwargs: Any) -> str:
        self.calls.append(("to_3d", (image_path, kwargs)))
        return "m3d-1"

    async def animation_library(self) -> list[dict]:
        return [{"action_id": 0, "name": "Idle", "category": "DailyActions", "rig_type": "biped"}]

    async def submit_text_to_motion(self, prompt: str, duration: Any, mode: str) -> str:
        self.calls.append(("text", (prompt, duration, mode)))
        return "motion-1"

    async def submit_video_to_motion(self, video_path: str) -> str:
        self.calls.append(("video", video_path))
        return "motion-1"

    async def submit_animation(self, rig_task_id: str, motion_task_id: str = "", *, action_ids: Any = None) -> str:
        self.calls.append(("animate", (rig_task_id, motion_task_id) if not action_ids else (rig_task_id, tuple(action_ids))))
        return "anim-1"

    async def get_task(self, task_id: str) -> MeshyTask:
        reads = self.tasks.get(task_id) or [MeshyTask(status="pending")]
        return reads.pop(0) if len(reads) > 1 else reads[0]

    async def download_model(self, url: str, save_dir: str, *, prefix: str, suffix: str = ".glb") -> str:
        self.calls.append(("download", url))
        return f"{save_dir}/{prefix}{suffix}"


@pytest.fixture
def meshy(manager: gm.GameManager) -> FakeMeshy:
    fake = FakeMeshy()
    manager._meshy = fake  # type: ignore[assignment]
    return fake


def _placeholder(manager: gm.GameManager, project_id: str, asset_id: str) -> GameAsset:
    return next(a for a in manager._store.get_project(project_id).assets if a.asset_id == asset_id)


async def _check(manager: gm.GameManager, project: Any, submitted: dict) -> dict:
    return await manager.handle_game_assets_meshy_check_status(
        {
            "project_id": project.project_id,
            "placeholder_asset_id": submitted["placeholder_asset_id"],
            "job_id": submitted["job_id"],
        }
    )


@pytest.mark.asyncio
async def test_text_to_motion_runs_rig_motion_then_apply(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    expires = int(time.time() * 1000) + 3 * 24 * 3600 * 1000
    meshy.script("rig-1", MeshyTask(status="pending"), MeshyTask(status="success", expires_at=expires))
    meshy.script("motion-1", MeshyTask(status="success"))
    meshy.script("anim-1", MeshyTask(status="pending"), MeshyTask(status="success", output={"animation_glb_url": "https://x/a.glb"}))

    submitted = await manager.handle_game_assets_text_to_motion(
        {"project_id": project.project_id, "source_asset_id": "gasset_model", "prompt": "挥手", "duration": 3.5, "mode": "swift"}
    )
    assert [c[0] for c in meshy.calls] == ["text", "rig"], "motion and rig are both submitted up front"
    assert meshy.calls[0][1] == ("挥手", 3.5, "swift")
    placeholder = _placeholder(manager, project.project_id, submitted["placeholder_asset_id"])
    assert placeholder.status == "pending"
    assert placeholder.params["stage"] == "prepare"
    assert placeholder.params["meshy_rig_task_id"] == "rig-1"
    assert submitted["job_id"] == "motion-1"

    assert (await _check(manager, project, submitted))["status"] == "pending"  # rig still running
    assert (await _check(manager, project, submitted))["status"] == "pending"  # both done -> apply submitted
    assert ("animate", ("rig-1", "motion-1")) in meshy.calls
    placeholder = _placeholder(manager, project.project_id, submitted["placeholder_asset_id"])
    assert placeholder.params["stage"] == "animate"
    character = _placeholder(manager, project.project_id, "gasset_model")
    assert character.params["meshy_rig"] == {"task_id": "rig-1", "expires_at": expires}

    assert (await _check(manager, project, submitted))["status"] == "pending"  # applying
    final = await _check(manager, project, submitted)
    assert final["status"] == "success"
    asset = final["asset"]
    assert asset["name"] == "主角模型 · 文字转动作"
    assert asset["source_asset_id"] == "gasset_model"
    assert asset["file_path"].endswith("model_motion.glb")
    assert asset["params"] == {
        "source": "text_to_motion",
        "prompt": "挥手",
        "duration": 3.5,
        "mode": "swift",
        "skeleton": "mixamo",
        "meshy_rig_task_id": "rig-1",
        "motion_task_id": "motion-1",
        "animation_task_id": "anim-1",
        # No name was typed, so the prompt's first phrase names the clip.
        "clip_name": "挥手",
    }
    remaining = [a["asset_id"] for a in final["project"]["assets"]]
    assert submitted["placeholder_asset_id"] not in remaining


@pytest.mark.asyncio
async def test_live_rig_on_the_character_is_reused(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    expires = int(time.time() * 1000) + 24 * 3600 * 1000
    manager._store.update_asset(project.project_id, "gasset_model", params={"meshy_rig": {"task_id": "rig-old", "expires_at": expires}})
    meshy.script("motion-1", MeshyTask(status="success"))

    submitted = await manager.handle_game_assets_text_to_motion(
        {"project_id": project.project_id, "source_asset_id": "gasset_model", "prompt": "跳"}
    )
    assert [c[0] for c in meshy.calls] == ["text"], "no new rig while the old one is live"
    assert meshy.calls[0][1] == ("跳", 4.0, "prime"), "defaults: 4 s, prime"
    await _check(manager, project, submitted)
    assert ("animate", ("rig-old", "motion-1")) in meshy.calls


@pytest.mark.asyncio
async def test_rig_close_to_expiry_is_not_reused(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    soon = int(time.time() * 1000) + 10 * 60 * 1000
    manager._store.update_asset(project.project_id, "gasset_model", params={"meshy_rig": {"task_id": "rig-old", "expires_at": soon}})

    await manager.handle_game_assets_text_to_motion(
        {"project_id": project.project_id, "source_asset_id": "gasset_model", "prompt": "跳"}
    )

    assert [c[0] for c in meshy.calls] == ["text", "rig"]


@pytest.mark.asyncio
async def test_video_to_motion_uses_the_video_asset(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    meshy.script("rig-1", MeshyTask(status="success", expires_at=int(time.time() * 1000) + 10**9))
    meshy.script("motion-1", MeshyTask(status="success"))
    meshy.script("anim-1", MeshyTask(status="success", output={"animation_glb_url": "https://x/a.glb"}))

    submitted = await manager.handle_game_assets_video_to_motion(
        {"project_id": project.project_id, "source_asset_id": "gasset_model", "video_asset_id": "gasset_video"}
    )
    assert meshy.calls[0][0] == "video"
    assert meshy.calls[0][1].endswith("dance.mp4")
    await _check(manager, project, submitted)
    final = await _check(manager, project, submitted)
    assert final["status"] == "success"
    assert final["asset"]["name"] == "主角模型 · 视频转动作"
    assert final["asset"]["params"]["video_asset_id"] == "gasset_video"
    assert final["asset"]["params"]["video_name"] == "跳舞视频"
    assert final["asset"]["params"]["clip_name"] == "跳舞视频"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rig", "motion", "message"),
    [
        (MeshyTask(status="failed", error="model_not_riggable"), MeshyTask(status="success"), "绑定角色失败"),
        (MeshyTask(status="success", expires_at=1), MeshyTask(status="failed", error="moderation"), "文字转动作失败"),
    ],
)
async def test_failed_stage_removes_placeholder(
    manager: gm.GameManager, project: Any, meshy: FakeMeshy, rig: MeshyTask, motion: MeshyTask, message: str
) -> None:
    meshy.script("rig-1", rig)
    meshy.script("motion-1", motion)
    submitted = await manager.handle_game_assets_text_to_motion(
        {"project_id": project.project_id, "source_asset_id": "gasset_model", "prompt": "挥手"}
    )

    final = await _check(manager, project, submitted)

    assert final["status"] == "failed"
    assert message in final["error"]
    assert submitted["placeholder_asset_id"] not in [a["asset_id"] for a in final["project"]["assets"]]
    assert not any(c[0] == "animate" for c in meshy.calls)


@pytest.mark.asyncio
async def test_failed_apply_removes_placeholder(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    meshy.script("rig-1", MeshyTask(status="success", expires_at=int(time.time() * 1000) + 10**9))
    meshy.script("motion-1", MeshyTask(status="success"))
    meshy.script("anim-1", MeshyTask(status="failed", error="rig expired"))
    submitted = await manager.handle_game_assets_text_to_motion(
        {"project_id": project.project_id, "source_asset_id": "gasset_model", "prompt": "挥手"}
    )
    await _check(manager, project, submitted)

    final = await _check(manager, project, submitted)

    assert final["status"] == "failed"
    assert "套用动作失败" in final["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"source_asset_id": "gasset_img", "prompt": "挥手"},  # not a 3D model
        {"source_asset_id": "gasset_model", "prompt": "  "},
        {"source_asset_id": "gasset_model", "prompt": "挥" * 401},
        {"source_asset_id": "gasset_model", "prompt": "挥手", "duration": 1.5},
        {"source_asset_id": "gasset_model", "prompt": "挥手", "duration": 10.5},
        {"source_asset_id": "gasset_model", "prompt": "挥手", "duration": 3.2},
        {"source_asset_id": "gasset_model", "prompt": "挥手", "duration": "long"},
        {"source_asset_id": "gasset_model", "prompt": "挥手", "mode": "turbo"},
    ],
)
async def test_text_to_motion_refuses_bad_input(manager: gm.GameManager, project: Any, params: dict) -> None:
    with pytest.raises(gm.GameRpcError) as excinfo:
        await manager.handle_game_assets_text_to_motion({"project_id": project.project_id, **params})
    assert excinfo.value.code == "INVALID_PARAMS"
    assert len(manager._store.get_project(project.project_id).assets) == 3, "nothing is added on refusal"


@pytest.mark.asyncio
@pytest.mark.parametrize("video_asset_id", ["", "gasset_missing", "gasset_img"])
async def test_video_to_motion_needs_a_video_asset(
    manager: gm.GameManager, project: Any, meshy: FakeMeshy, video_asset_id: str
) -> None:
    with pytest.raises(gm.GameRpcError) as excinfo:
        await manager.handle_game_assets_video_to_motion(
            {"project_id": project.project_id, "source_asset_id": "gasset_model", "video_asset_id": video_asset_id}
        )
    assert excinfo.value.code == "INVALID_PARAMS"
    assert meshy.calls == []


@pytest.mark.asyncio
async def test_video_with_unsupported_format_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MESHY_ENABLED", "true")
    monkeypatch.setenv("MESHY_API_KEY", "msy_test")
    clip = tmp_path / "clip.webm"
    clip.write_bytes(b"x")
    with pytest.raises(gim.GameItemMeshyError) as excinfo:
        await gim.GameItemMeshy().submit_video_to_motion(str(clip))
    assert excinfo.value.code == "INVALID_PARAMS"


@pytest.mark.asyncio
async def test_not_configured_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MESHY_ENABLED", "false")
    with pytest.raises(gim.GameItemMeshyError) as excinfo:
        await gim.GameItemMeshy().submit_text_to_motion("挥手", 4, "prime")
    assert excinfo.value.code == "NOT_CONFIGURED"


def _mock_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    real = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs.pop("verify", None)
        return real(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(gim.httpx, "AsyncClient", factory)
    monkeypatch.setenv("MESHY_ENABLED", "true")
    monkeypatch.setenv("MESHY_API_KEY", "msy_test")
    monkeypatch.delenv("MESHY_API_BASE", raising=False)


@pytest.mark.asyncio
async def test_client_sends_documented_bodies(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sent: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.path, json.loads(request.content)))
        assert request.headers["Authorization"] == "Bearer msy_test"
        return httpx.Response(202, json={"id": f"task-{len(sent)}", "status": "PENDING"})

    _mock_client(monkeypatch, handler)
    model = tmp_path / "hero.glb"
    model.write_bytes(b"glb")
    video = tmp_path / "dance.mov"
    video.write_bytes(b"mov")
    client = gim.GameItemMeshy()

    assert await client.submit_rig(str(model)) == "task-1"
    assert await client.submit_text_to_motion(" 挥手 ", 2.5, "prime") == "task-2"
    assert await client.submit_video_to_motion(str(video)) == "task-3"
    assert await client.submit_animation("rig-1", "motion-1") == "task-4"

    paths = [path for path, _ in sent]
    assert paths == [
        "/openapi/v2/rigging",
        "/openapi/v2/text-to-motion",
        "/openapi/v2/video-to-motion",
        "/openapi/v2/animations",
    ]
    assert sent[0][1]["model_url"].startswith("data:model/gltf-binary;base64,")
    assert sent[1][1] == {"prompt": "挥手", "duration": 2.5, "mode": "prime"}
    assert sent[2][1]["video_url"].startswith("data:video/quicktime;base64,")
    assert sent[3][1] == {"rig_task_id": "rig-1", "motion_task_id": "motion-1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "body", "status", "error"),
    [
        (200, {"status": "IN_PROGRESS"}, "pending", None),
        (200, {"status": "PENDING"}, "pending", None),
        (200, {"status": "SUCCEEDED", "output": {"animation_glb_url": "u"}, "expires_at": 123}, "success", None),
        (200, {"status": "FAILED", "task_error": {"message": "model_not_riggable"}}, "failed", "model_not_riggable"),
        (200, {"status": "CANCELED"}, "failed", "CANCELED"),
        (429, {"message": "rate_limit_exceeded"}, "pending", "rate_limit_exceeded"),
        (404, {"message": "not found"}, "failed", "not found"),
    ],
)
async def test_client_maps_task_reads(
    monkeypatch: pytest.MonkeyPatch, code: int, body: dict, status: str, error: str | None
) -> None:
    _mock_client(monkeypatch, lambda request: httpx.Response(code, json=body))

    task = await gim.GameItemMeshy().get_task("t-1")

    assert task.status == status
    if error:
        assert error in (task.error or "")
    if status == "success":
        assert task.output == {"animation_glb_url": "u"}
        assert task.expires_at == 123


@pytest.mark.asyncio
async def test_client_reports_submit_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_client(monkeypatch, lambda request: httpx.Response(402, json={"message": "Insufficient credits"}))

    with pytest.raises(gim.GameItemMeshyError) as excinfo:
        await gim.GameItemMeshy().submit_text_to_motion("挥手", 4, "prime")

    assert excinfo.value.code == "SUBMIT_FAILED"
    assert "Insufficient credits" in str(excinfo.value)


# ----------------------------------------------------------------------
# Meshy 生图 / 图转 3D / 绑定 / 动作库
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_meshy_image_with_reference_makes_a_character_image(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    meshy.script("img-1", MeshyTask(status="pending"), MeshyTask(status="success", output={"image_urls": ["https://x/i.png"]}))

    submitted = await manager.handle_game_assets_meshy_image(
        {"project_id": project.project_id, "prompt": "只画主角", "reference_asset_ids": ["gasset_img"], "name": "主角 Meshy"}
    )
    prompt, refs, kwargs = meshy.calls[0][1]
    assert prompt == "只画主角" and refs[0].endswith("hero.glb")
    assert kwargs == {"ai_model": "nano-banana-2", "aspect_ratio": "1:1", "pose_mode": ""}
    placeholder = _placeholder(manager, project.project_id, submitted["placeholder_asset_id"])
    assert placeholder.type == "character" and placeholder.status == "pending"

    assert (await _check(manager, project, submitted))["status"] == "pending"
    final = await _check(manager, project, submitted)
    assert final["status"] == "success"
    asset = final["asset"]
    assert (asset["type"], asset["name"], asset["source_asset_id"]) == ("character", "主角 Meshy", "gasset_img")
    assert asset["file_path"].endswith("image_meshy.png")
    assert asset["params"]["source"] == "meshy_image"
    assert asset["params"]["reference_asset_ids"] == ["gasset_img"]
    assert asset["params"]["meshy_task_id"] == "img-1"


@pytest.mark.asyncio
async def test_meshy_image_refuses_missing_reference(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    with pytest.raises(gm.GameRpcError) as excinfo:
        await manager.handle_game_assets_meshy_image(
            {"project_id": project.project_id, "prompt": "x", "reference_asset_ids": ["gasset_model"]}
        )
    assert excinfo.value.code == "INVALID_PARAMS"
    assert meshy.calls == []


@pytest.mark.asyncio
async def test_meshy_to_3d_then_rig_uses_the_task_id(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    expires = int(time.time() * 1000) + 3 * 24 * 3600 * 1000
    meshy.script("m3d-1", MeshyTask(status="success", output={"model_urls": {"glb": "https://x/m.glb"}, "face_count": 29876}, expires_at=expires))
    meshy.script("rig-1", MeshyTask(status="success", output={"rigged_character_glb_url": "https://x/r.glb"}, expires_at=expires))

    submitted = await manager.handle_game_assets_meshy_to_3d({"project_id": project.project_id, "source_asset_id": "gasset_img"})
    assert meshy.calls[0][1][1] == {"pose_mode": "a-pose", "target_polycount": 30000, "texture": True}
    model = (await _check(manager, project, submitted))["asset"]
    assert model["name"] == "主角图 · Meshy 图转3D"
    assert model["params"]["meshy_task_id"] == "m3d-1"
    assert model["params"]["face_count"] == 29876

    rig_submit = await manager.handle_game_assets_meshy_rig({"project_id": project.project_id, "source_asset_id": model["asset_id"]})
    assert meshy.calls[-1] == ("rig_from_task", "m3d-1"), "no upload while the 3D task is live"
    rigged = (await _check(manager, project, rig_submit))["asset"]
    assert rigged["name"] == "主角图 · Meshy 图转3D · Meshy 绑定"
    assert rigged["params"]["meshy_rig"] == {"task_id": "rig-1", "expires_at": expires}
    character = _placeholder(manager, project.project_id, model["asset_id"])
    assert character.params["meshy_rig"]["task_id"] == "rig-1"


@pytest.mark.asyncio
async def test_meshy_rig_uploads_when_there_is_no_meshy_task(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    await manager.handle_game_assets_meshy_rig({"project_id": project.project_id, "source_asset_id": "gasset_model", "rig_type": "quadruped"})
    assert meshy.calls[0][0] == "rig"
    assert meshy.rig_types == ["quadruped"]


@pytest.mark.asyncio
async def test_meshy_animation_reuses_the_rig_and_applies_actions(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    expires = int(time.time() * 1000) + 24 * 3600 * 1000
    manager._store.update_asset(project.project_id, "gasset_model", params={"meshy_rig": {"task_id": "rig-old", "expires_at": expires}})
    meshy.script("anim-1", MeshyTask(status="success", output={"animation_glb_url": "https://x/a.glb"}))

    submitted = await manager.handle_game_assets_meshy_animation(
        {"project_id": project.project_id, "source_asset_id": "gasset_model", "action_ids": [0, 97], "action_names": ["Idle", "Left Slash"]}
    )
    assert meshy.calls == [], "the live rig is reused and there is no motion task"
    assert (await _check(manager, project, submitted))["status"] == "pending"
    assert meshy.calls == [("animate", ("rig-old", (0, 97)))]
    final = await _check(manager, project, submitted)
    assert final["asset"]["name"] == "主角模型 · Meshy 动作库"
    assert final["asset"]["params"]["action_ids"] == [0, 97]
    assert final["asset"]["params"]["action_names"] == ["Idle", "Left Slash"]
    assert "motion_task_id" not in final["asset"]["params"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action_ids", [[], [1, 1], list(range(11)), ["0"], [-1], None])
async def test_meshy_animation_refuses_bad_actions(manager: gm.GameManager, project: Any, meshy: FakeMeshy, action_ids: Any) -> None:
    with pytest.raises(gm.GameRpcError) as excinfo:
        await manager.handle_game_assets_meshy_animation(
            {"project_id": project.project_id, "source_asset_id": "gasset_model", "action_ids": action_ids}
        )
    assert excinfo.value.code == "INVALID_PARAMS"
    assert meshy.calls == []


@pytest.mark.asyncio
async def test_animation_library_rpc(manager: gm.GameManager, meshy: FakeMeshy) -> None:
    result = await manager.handle_game_meshy_animation_library({})
    assert result["actions"][0]["name"] == "Idle"


@pytest.mark.asyncio
async def test_client_bodies_for_image_3d_rig_and_actions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sent: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.path, json.loads(request.content)))
        return httpx.Response(202, json={"id": f"t{len(sent)}"})

    _mock_client(monkeypatch, handler)
    picture = tmp_path / "hero.png"
    picture.write_bytes(b"png")
    client = gim.GameItemMeshy()

    await client.submit_image("画主角", [str(picture)])
    await client.submit_image("画主角", [], pose_mode="a-pose", aspect_ratio="3:4")
    await client.submit_image_to_3d(str(picture), target_polycount=20000)
    await client.submit_rig_from_task("m3d-1", rig_type="quadruped")
    await client.submit_animation("rig-1", action_ids=[0, 30])

    assert [path for path, _ in sent] == [
        "/openapi/v2/image-to-image",
        "/openapi/v2/text-to-image",
        "/openapi/v2/image-to-3d",
        "/openapi/v2/rigging",
        "/openapi/v2/animations",
    ]
    assert sent[0][1]["reference_image_urls"][0].startswith("data:image/png;base64,")
    assert "pose_mode" not in sent[0][1], "image-to-image takes no pose"
    assert sent[1][1] == {"prompt": "画主角", "ai_model": "nano-banana-2", "aspect_ratio": "3:4", "pose_mode": "a-pose"}
    body = sent[2][1]
    assert body["image_url"].startswith("data:image/png;base64,")
    assert {k: body[k] for k in ("ai_model", "should_remesh", "target_polycount", "texture_model", "pose_mode")} == {
        "ai_model": "latest", "should_remesh": True, "target_polycount": 20000, "texture_model": "meshy-7", "pose_mode": "a-pose",
    }
    assert sent[3][1] == {"input_task_id": "m3d-1", "animation_type": "quadruped"}
    assert sent[4][1] == {"rig_task_id": "rig-1", "action_ids": [0, 30]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "kwargs"),
    [
        ("submit_image", {"prompt": " ", "reference_paths": []}),
        ("submit_image", {"prompt": "x", "reference_paths": [], "ai_model": "dalle"}),
        ("submit_image", {"prompt": "x", "reference_paths": ["a"] * 6}),
        ("submit_image_to_3d", {"image_path": "/nope.png"}),
        ("submit_image_to_3d", {"image_path": "/nope.png", "target_polycount": 50}),
        ("submit_rig_from_task", {"input_task_id": "t", "rig_type": "octopod"}),
    ],
)
async def test_client_refuses_bad_meshy_inputs(monkeypatch: pytest.MonkeyPatch, call: str, kwargs: dict) -> None:
    _mock_client(monkeypatch, lambda request: httpx.Response(500))
    with pytest.raises(gim.GameItemMeshyError) as excinfo:
        await getattr(gim.GameItemMeshy(), call)(**kwargs)
    assert excinfo.value.code == "INVALID_PARAMS"


# ---------------------------------------------------------------------------
# Readable clip names (Meshy names motion clips after its task ids)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_typed_clip_name_renames_the_clip_in_the_glb(
    manager: gm.GameManager, project: Any, meshy: FakeMeshy, tmp_path: Path
) -> None:
    from tests.unit_tests.server.runtime.test_game_refine import make_glb

    async def download(url: str, save_dir: str, *, prefix: str, suffix: str = ".glb") -> str:
        return str(make_glb(tmp_path / "motion.glb", clips=("_01a2b0a0_aa61_770d",)))

    meshy.download_model = download  # type: ignore[method-assign]
    meshy.script("rig-1", MeshyTask(status="success", expires_at=int(time.time() * 1000) + 10**9))
    meshy.script("motion-1", MeshyTask(status="success"))
    meshy.script("anim-1", MeshyTask(status="success", output={"animation_glb_url": "https://x/a.glb"}))
    submitted = await manager.handle_game_assets_text_to_motion(
        {"project_id": project.project_id, "source_asset_id": "gasset_model", "prompt": "a low stance then a palm strike",
         "clip_name": "  Silat  "}
    )
    await _check(manager, project, submitted)
    final = await _check(manager, project, submitted)
    assert final["status"] == "success"
    assert final["asset"]["params"]["clip_name"] == "Silat"
    from jiuwenswarm.server.runtime.game.game_glb import glb_stats

    assert glb_stats(final["asset"]["file_path"])["clips"] == ["Silat"]


@pytest.mark.asyncio
async def test_too_long_clip_name_is_refused(manager: gm.GameManager, project: Any, meshy: FakeMeshy) -> None:
    with pytest.raises(gm.GameRpcError):
        await manager.handle_game_assets_text_to_motion(
            {"project_id": project.project_id, "source_asset_id": "gasset_model", "prompt": "wave", "clip_name": "x" * 41}
        )
    assert meshy.calls == [], "nothing is sent to Meshy"


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("A Malay silat martial artist starts low", "A Malay Silat Martial"),
        ("开心地挥手打招呼，然后竖起大拇指", "开心地挥手打招呼"),
        ("dance", "Dance"),
        ("!!", "Motion"),
    ],
)
def test_default_clip_name(text: str, name: str) -> None:
    assert gm._default_clip_name(text) == name


def test_rename_clips_keeps_extra_clips_and_makes_names_unique(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.game.game_glb import rename_clips
    from tests.unit_tests.server.runtime.test_game_refine import make_glb

    path = make_glb(tmp_path / "m.glb", clips=("a", "b", "c"))
    assert rename_clips(str(path), ["Silat", "Silat"]) == ["Silat", "Silat (2)", "c"]
