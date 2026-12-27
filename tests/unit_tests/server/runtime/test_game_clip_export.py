# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Clip editor, export card and the Retopology face target.

1. ``edit_clips`` renames, drops and reorders clips, and "in place" holds the
   skeleton root's horizontal position while keeping its vertical bob;
2. the clip editor card turns a plan into a new model asset;
3. the export check measures triangles, size, skeleton and required clips;
4. export only writes into an existing folder under the home folder, with a
   safe ``*.glb`` name, never overwrites unless asked, and is refused on the
   enterprise edition;
5. Retopology sends Tripo ``face_limit`` only when a preset is chosen, and the
   lab assistant can pass it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from jiuwenswarm.server.runtime.game import game_export as ge
from jiuwenswarm.server.runtime.game import game_glb as glb
from jiuwenswarm.server.runtime.game import game_item_mesh_ops as gmo
from jiuwenswarm.server.runtime.game import game_manager as gm
from jiuwenswarm.server.runtime.game import game_store as gs
from jiuwenswarm.server.runtime.game.game_lab_chat import GameLabChat
from jiuwenswarm.server.runtime.game.game_store import GameAsset
from tests.unit_tests.server.runtime.test_game_lab_chat import _deps, _TurnScript
from tests.unit_tests.server.runtime.test_game_refine import make_glb


def _add_root_travel(path: Path) -> None:
    """Give the first clip a hips translation channel that walks forward in z."""
    model = glb.read_glb(path)
    doc = model.doc
    anim = doc["animations"][0]
    times = np.array([[0.0], [0.5], [1.0]], dtype=np.float32)
    moves = np.array([[0, 0, 0], [0.1, 0.05, 1.0], [0.2, 0.0, 2.0]], dtype=np.float32)
    for arr, kind in ((times, "SCALAR"), (moves, "VEC3")):
        glb._pad(model.bin, 0)
        doc["bufferViews"].append({"buffer": 0, "byteOffset": len(model.bin), "byteLength": arr.nbytes})
        model.bin += arr.tobytes()
        acc = {"bufferView": len(doc["bufferViews"]) - 1, "componentType": 5126, "count": len(arr), "type": kind}
        if kind == "SCALAR":
            acc.update({"min": [0.0], "max": [1.0]})
        doc["accessors"].append(acc)
    anim["samplers"].append({"input": len(doc["accessors"]) - 2, "output": len(doc["accessors"]) - 1})
    anim["channels"].append({"sampler": len(anim["samplers"]) - 1, "target": {"node": 0, "path": "translation"}})
    glb.write_glb(model, path)


def _hips_travel(path: Path, clip: int = 0) -> np.ndarray:
    model = glb.read_glb(path)
    anim = model.doc["animations"][clip]
    for channel in anim["channels"]:
        if channel["target"]["path"] == "translation" and channel["target"]["node"] == 0:
            values = glb._accessor_array(model, anim["samplers"][channel["sampler"]]["output"])
            return values.max(axis=0) - values.min(axis=0)
    raise AssertionError("no hips translation channel")


# ---------------------------------------------------------------------------
# 1. edit_clips
# ---------------------------------------------------------------------------
def test_clip_info_reports_names_and_lengths(tmp_path: Path) -> None:
    path = make_glb(tmp_path / "m.glb", clips=("Idle", "Walk"))
    assert glb.clip_info(str(path)) == [{"name": "Idle", "duration": 1.0}, {"name": "Walk", "duration": 2.0}]


def test_edit_clips_renames_drops_and_reorders(tmp_path: Path) -> None:
    src = make_glb(tmp_path / "m.glb", clips=("a", "b", "c"))
    out = tmp_path / "o.glb"
    names = glb.edit_clips(str(src), str(out), [glb.ClipPlan(2, "Wave"), glb.ClipPlan(0, "Idle")])
    assert names == ["Wave", "Idle"]
    assert [c["name"] for c in glb.clip_info(str(out))] == ["Wave", "Idle"]
    assert [c["name"] for c in glb.clip_info(str(src))] == ["a", "b", "c"], "the source file is untouched"


def test_edit_clips_in_place_keeps_vertical_bob(tmp_path: Path) -> None:
    src = make_glb(tmp_path / "m.glb", clips=("Walk",))
    _add_root_travel(src)
    assert _hips_travel(src)[2] == pytest.approx(2.0)
    out = tmp_path / "o.glb"
    glb.edit_clips(str(src), str(out), [glb.ClipPlan(0, "Walk", in_place=True)])
    travel = _hips_travel(out)
    assert travel[0] == pytest.approx(0.0) and travel[2] == pytest.approx(0.0)
    assert travel[1] == pytest.approx(0.05), "up-and-down motion stays"


@pytest.mark.parametrize("plan", [[], [glb.ClipPlan(0, "x"), glb.ClipPlan(0, "y")], [glb.ClipPlan(5, "x")]])
def test_edit_clips_refuses_bad_plans(tmp_path: Path, plan: list) -> None:
    src = make_glb(tmp_path / "m.glb", clips=("a",))
    with pytest.raises(glb.GlbError):
        glb.edit_clips(str(src), str(tmp_path / "o.glb"), plan)


# ---------------------------------------------------------------------------
# 2-3. cards through GameManager
# ---------------------------------------------------------------------------
@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> gm.GameManager:
    monkeypatch.setattr(gs, "get_agent_root_dir", lambda: tmp_path / "root")
    return gm.GameManager()


@pytest.fixture
def project(manager: gm.GameManager, tmp_path: Path) -> Any:
    created = manager._store.create_project("导出工程")
    anim = make_glb(tmp_path / "anim.glb", clips=("Idle", "Thrust_Slash", "Wave"))
    rig = {"task_id": "rig-1", "expires_at": 10**15}
    manager._store.append_asset(created.project_id, GameAsset(
        asset_id="g_anim", type="model", name="Huat Spirit · Meshy 动作库", file_path=str(anim),
        params={"source": "meshy_animation", "meshy_rig": rig, "skeleton": "mixamo"},
    ))
    return created


async def _finish(manager: gm.GameManager, project_id: str, submitted: dict) -> dict:
    for _ in range(200):
        result = await manager.handle_game_assets_refine_check_status(
            {"project_id": project_id, "placeholder_asset_id": submitted["placeholder_asset_id"], "job_id": submitted["job_id"]}
        )
        if result["status"] != "pending":
            return result
        await asyncio.sleep(0.01)
    raise AssertionError("job never finished")


def test_clips_rpc_and_clip_edit_card(manager: gm.GameManager, project: Any) -> None:
    async def run() -> tuple[dict, dict]:
        listed = await manager.handle_game_assets_clips({"project_id": project.project_id, "source_asset_id": "g_anim"})
        submitted = await manager.handle_game_assets_clip_edit({
            "project_id": project.project_id,
            "source_asset_id": "g_anim",
            "clips": [{"index": 2, "name": "wave"}, {"index": 0, "name": "idle", "in_place": True}],
        })
        return listed, await _finish(manager, project.project_id, submitted)

    listed, result = asyncio.run(run())
    assert [c["name"] for c in listed["clips"]] == ["Idle", "Thrust_Slash", "Wave"]
    assert result["status"] == "success"
    asset = result["asset"]
    assert asset["name"] == "Huat Spirit · Meshy 动作库 · 动作编辑 2 段"
    assert asset["params"]["clips"] == ["wave", "idle"]
    assert asset["params"]["meshy_rig"]["task_id"] == "rig-1", "the rig record carries over"
    assert asset["params"]["clip_plan"][1] == {"index": 0, "name": "idle", "in_place": True}


@pytest.mark.parametrize("clips", [[], [{"index": "0", "name": "x"}], [{"index": 0, "name": "x" * 41}]])
def test_clip_edit_refuses_bad_input(manager: gm.GameManager, project: Any, clips: list) -> None:
    with pytest.raises(gm.GameRpcError):
        asyncio.run(manager.handle_game_assets_clip_edit(
            {"project_id": project.project_id, "source_asset_id": "g_anim", "clips": clips}
        ))


def test_export_check_reports_each_rule(manager: gm.GameManager, project: Any) -> None:
    report = asyncio.run(manager.handle_game_assets_export_check({
        "project_id": project.project_id, "source_asset_id": "g_anim",
        "max_triangles": 15000, "max_mb": 5, "skeleton": "mixamo", "required_clips": "idle, cast，Wave",
    }))
    by_key = {c["key"]: c for c in report["checks"]}
    assert by_key["triangles"]["ok"] and by_key["file_size"]["ok"]
    assert by_key["skeleton"]["ok"] is False, "the test rig's bones are not named mixamorig"
    assert by_key["skeleton"]["detail"] == "other"
    assert "Hips" in by_key["skeleton"]["missing"]
    assert by_key["clips"]["missing"] == ["cast"]
    assert report["passed"] is False
    loose = asyncio.run(manager.handle_game_assets_export_check({
        "project_id": project.project_id, "source_asset_id": "g_anim", "skeleton": "rigged",
    }))
    assert loose["passed"] is True and [c["key"] for c in loose["checks"]] == ["skeleton"]


def test_parse_spec_refuses_bad_values() -> None:
    for bad in ({"max_triangles": -1}, {"max_mb": "lots"}, {"skeleton": "unity"}, {"required_clips": ",".join(str(i) for i in range(21))}):
        with pytest.raises(ge.GameExportError):
            ge.parse_spec(bad)


# ---------------------------------------------------------------------------
# 4. export safety rules
# ---------------------------------------------------------------------------
@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    fake_home = tmp_path / "home"
    (fake_home / "game" / "assets").mkdir(parents=True)
    monkeypatch.setattr(ge.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(ge, "is_enterprise", lambda: False)
    return fake_home


def test_export_writes_and_records(manager: gm.GameManager, project: Any, home: Path) -> None:
    target_dir = str(home / "game" / "assets")
    params = {"project_id": project.project_id, "source_asset_id": "g_anim", "target_dir": target_dir,
              "file_name": "SP03.glb", "max_triangles": 15000}
    result = asyncio.run(manager.handle_game_assets_export(params))
    written = home / "game" / "assets" / "SP03.glb"
    assert result["export"]["path"] == str(written.resolve())
    source = manager._store.get_project(project.project_id).assets[0]
    assert written.read_bytes() == Path(source.file_path).read_bytes()
    exports = next(a for a in result["project"]["assets"] if a["asset_id"] == "g_anim")["params"]["exports"]
    assert exports[-1]["path"] == str(written.resolve()) and exports[-1]["passed"] is True
    with pytest.raises(gm.GameRpcError) as exc:
        asyncio.run(manager.handle_game_assets_export(params))
    assert exc.value.code == "EXISTS"
    asyncio.run(manager.handle_game_assets_export({**params, "overwrite": True}))


@pytest.mark.parametrize(
    ("folder", "name"),
    [
        ("game/assets", "SP03.glb"),          # relative path
        ("/etc", "SP03.glb"),                 # outside home
        ("{home}/missing", "SP03.glb"),       # folder does not exist
        ("{home}/game/assets", "../x.glb"),   # path in the name
        ("{home}/game/assets", "SP03.exe"),   # not .glb
        ("{home}/game/assets", ""),           # empty
    ],
)
def test_export_target_rules(home: Path, folder: str, name: str) -> None:
    with pytest.raises(ge.GameExportError):
        ge.resolve_target(folder.format(home=home), name)


def test_export_refused_on_enterprise(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ge, "is_enterprise", lambda: True)
    with pytest.raises(ge.GameExportError) as exc:
        ge.resolve_target(str(home / "game" / "assets"), "SP03.glb")
    assert exc.value.code == "NOT_AVAILABLE"


# ---------------------------------------------------------------------------
# 5. Retopology face target
# ---------------------------------------------------------------------------
def test_retopology_sends_face_limit_only_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[dict] = []

    async def fake_submit(self: Any, client: Any, path: str, body: dict, label: str) -> str:
        bodies.append(body)
        return "task-1"

    monkeypatch.setattr(gmo.GameItemMeshOps, "_submit", fake_submit)
    ops = gmo.GameItemMeshOps()
    asyncio.run(ops._submit_decimate(None, "tok", 10000))  # type: ignore[arg-type]
    asyncio.run(ops._submit_decimate(None, "tok", None))  # type: ignore[arg-type]
    assert bodies == [{"input": "tok", "face_limit": 10000}, {"input": "tok"}]


class _FakeOps:
    def __init__(self) -> None:
        self.face_limits: list[Any] = []

    async def submit_mesh_decimate(self, model_path: str, *, face_limit: int | None = None) -> str:
        self.face_limits.append(face_limit)
        return "dec-1"


def test_retopology_handler_validates_and_records_face_limit(manager: gm.GameManager, project: Any) -> None:
    fake = _FakeOps()
    manager._mesh_ops = fake  # type: ignore[assignment]
    base = {"project_id": project.project_id, "source_asset_id": "g_anim"}
    submitted = asyncio.run(manager.handle_game_assets_mesh_decimate({**base, "face_limit": 15000}))
    asyncio.run(manager.handle_game_assets_mesh_decimate(base))
    assert fake.face_limits == [15000, None]
    placeholder = next(a for a in manager._store.get_project(project.project_id).assets
                       if a.asset_id == submitted["placeholder_asset_id"])
    assert placeholder.params["face_limit"] == 15000
    with pytest.raises(gm.GameRpcError):
        asyncio.run(manager.handle_game_assets_mesh_decimate({**base, "face_limit": 12345}))


def test_assistant_passes_face_limit(manager: gm.GameManager, project: Any) -> None:
    seen: list[dict] = []

    class Cards:
        async def handle_game_assets_mesh_decimate(self, params: dict) -> dict:
            seen.append(params)
            return {"placeholder_asset_id": "ph", "job_id": "job"}

        async def handle_game_assets_mesh_decimate_check_status(self, params: dict) -> dict:
            return {"status": "success", "asset": {"name": "x · 拓扑重构"}}

    chat = GameLabChat(_deps(_TurnScript([])))
    source = manager._store.get_project(project.project_id).assets[0]
    asyncio.run(chat._run_mesh(Cards(), project, source, "mesh_decimate", 10000))
    assert seen[0]["face_limit"] == 10000


def test_mixamo_rule_allows_helper_joints(tmp_path: Path) -> None:
    """Meshy rigs carry a ``headfront`` helper joint next to the Mixamo bones."""
    path = make_glb(tmp_path / "m.glb", bones=("mixamorig:Hips", "mixamorig:Spine"))
    model = glb.read_glb(path)
    extra = ["mixamorig:Head", "mixamorig:LeftArm", "mixamorig:RightArm", "mixamorig:LeftUpLeg", "mixamorig:RightUpLeg", "headfront"]
    for name in extra:
        model.doc["nodes"].append({"name": name})
        model.doc["skins"][0]["joints"].append(len(model.doc["nodes"]) - 1)
    glb.write_glb(model, path)
    report = ge.check_model(str(path), ge.parse_spec({"skeleton": "mixamo"}))
    assert report["checks"][0]["ok"] is True and report["checks"][0]["missing"] == []


def test_merge_converts_root_keys_when_parent_frames_differ(tmp_path: Path) -> None:
    """Meshy library GLBs rotate the armature; motion GLBs do not. Keys of a
    bone whose parent sits differently are converted into the base file's frame."""
    base = make_glb(tmp_path / "base.glb", clips=())
    src = make_glb(tmp_path / "src.glb", clips=("Walk",))
    _add_root_travel(src)
    model = glb.read_glb(src)
    # Put the hips under an "Armature" node moved 5 units along z.
    model.doc["nodes"].append({"name": "Armature", "translation": [0.0, 0.0, 5.0], "children": [0]})
    scene = model.doc["scenes"][0]
    scene["nodes"] = [len(model.doc["nodes"]) - 1 if n == 0 else n for n in scene["nodes"]]
    glb.write_glb(model, src)
    out = tmp_path / "merged.glb"
    glb.merge_actions([str(base), str(src)], str(out))
    merged = glb.read_glb(out)
    anim = merged.doc["animations"][0]
    channel = next(c for c in anim["channels"] if c["target"]["path"] == "translation")
    values = glb._accessor_array(merged, anim["samplers"][channel["sampler"]]["output"])
    assert values[:, 2].tolist() == pytest.approx([5.0, 6.0, 7.0])
    rotation = next(c for c in anim["channels"] if c["target"]["path"] == "rotation")
    assert rotation["target"]["node"] == 1, "child bones keep their keys and target"
