# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Model refining cards: cleanup and action merge.

Blender is optional, so these tests pin both paths:

1. the built-in GLB tools merge clips by bone name, stand a model on the
   ground at a height (rigged models in bind pose too) and read stats;
2. Blender is found from the settings path or the usual install places,
   and can be switched off;
3. cleanup runs in Blender when found and built in otherwise; merge is
   always built in;
4. ``refine_check_status`` turns a finished job into a model asset, keeps
   the rig record on merged models, and fails cards whose job was lost to a
   restart;
5. with a real Blender installed, the script really cleans a model.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from jiuwenswarm.server.runtime.game import game_glb as glb
from jiuwenswarm.server.runtime.game import game_item_blender as gib
from jiuwenswarm.server.runtime.game import game_manager as gm
from jiuwenswarm.server.runtime.game import game_store as gs
from jiuwenswarm.server.runtime.game.game_store import GameAsset

posix_only = pytest.mark.skipif(sys.platform.startswith("win"), reason="fake Blender is a shell-less POSIX script")


def _add_accessor(doc: dict, binary: bytearray, array: np.ndarray, comp: int, kind: str, *, minmax: bool = False) -> int:
    while len(binary) % 4:
        binary.append(0)
    raw = array.tobytes()
    doc["bufferViews"].append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(raw)})
    binary += raw
    acc: dict[str, Any] = {"bufferView": len(doc["bufferViews"]) - 1, "componentType": comp, "count": len(array), "type": kind}
    if minmax:
        acc["min"] = array.min(axis=0).tolist()
        acc["max"] = array.max(axis=0).tolist()
    doc["accessors"].append(acc)
    return len(doc["accessors"]) - 1


def make_glb(
    path: Path,
    *,
    skinned: bool = True,
    clips: tuple[str, ...] = ("Idle",),
    height: float = 2.0,
    bones: tuple[str, str] = ("Hips", "Spine"),
    lift: float = 0.5,
) -> Path:
    """A small model: 4 triangles ``height`` tall starting at y=``lift``."""
    doc: dict[str, Any] = {"asset": {"version": "2.0"}, "bufferViews": [], "accessors": [], "scene": 0}
    binary = bytearray()
    pos = np.array([
        [-0.5, lift, 0.0], [0.5, lift, 0.0], [0.0, lift + height, 0.0],
        [0.0, lift, -0.3], [0.0, lift, 0.3], [0.0, lift + height, 0.0],
    ], dtype=np.float32)
    pos = np.vstack([pos, pos + np.array([0.0, 0.0, 0.01], dtype=np.float32)])
    attrs = {"POSITION": _add_accessor(doc, binary, pos, 5126, "VEC3", minmax=True)}
    nodes: list[dict[str, Any]] = []
    if skinned:
        joints = np.zeros((len(pos), 4), dtype=np.uint8)
        joints[:, 0] = [0, 0, 1, 0, 0, 1] * 2
        weights = np.zeros((len(pos), 4), dtype=np.float32)
        weights[:, 0] = 1.0
        attrs["JOINTS_0"] = _add_accessor(doc, binary, joints, 5121, "VEC4")
        attrs["WEIGHTS_0"] = _add_accessor(doc, binary, weights, 5126, "VEC4")
        ibm = np.stack([np.eye(4, dtype=np.float32)] * 2)
        ibm[1, 3, 1] = -1.0  # column-major: translation y of the inverse bind of Spine (at y=1)
        ibm_acc = _add_accessor(doc, binary, ibm.reshape(2, 16), 5126, "MAT4")
        nodes = [
            {"name": bones[0], "children": [1]},
            {"name": bones[1], "translation": [0.0, 1.0, 0.0]},
            {"name": "Body", "mesh": 0, "skin": 0},
        ]
        doc["skins"] = [{"joints": [0, 1], "inverseBindMatrices": ibm_acc}]
        animations = []
        for i, name in enumerate(clips):
            times = np.array([[0.0], [1.0 + i]], dtype=np.float32)
            rots = np.array([[0, 0, 0, 1], [0, 0.383, 0, 0.924]], dtype=np.float32)
            t_acc = _add_accessor(doc, binary, times, 5126, "SCALAR", minmax=True)
            r_acc = _add_accessor(doc, binary, rots, 5126, "VEC4")
            animations.append({
                "name": name,
                "samplers": [{"input": t_acc, "output": r_acc, "interpolation": "LINEAR"}],
                "channels": [{"sampler": 0, "target": {"node": 1, "path": "rotation"}}],
            })
        if animations:
            doc["animations"] = animations
        doc["scenes"] = [{"nodes": [0, 2]}]
    else:
        nodes = [{"name": "Body", "mesh": 0}]
        doc["scenes"] = [{"nodes": [0]}]
    doc["nodes"] = nodes
    doc["meshes"] = [{"primitives": [{"attributes": attrs, "mode": 4}]}]
    glb.write_glb(glb.Glb(doc=doc, bin=binary), path)
    return path


# ---------------------------------------------------------------------------
# 1. built-in GLB tools
# ---------------------------------------------------------------------------
def test_stats_reads_triangles_joints_clips_and_height(tmp_path: Path) -> None:
    stats = glb.glb_stats(str(make_glb(tmp_path / "a.glb", clips=("Idle", "Walk"))))
    assert stats["triangles"] == 4
    assert stats["joints"] == 2
    assert stats["clips"] == ["Idle", "Walk"]
    assert stats["height"] == pytest.approx(2.0)


def test_merge_copies_clips_by_bone_name_and_keeps_base_mesh(tmp_path: Path) -> None:
    base = make_glb(tmp_path / "base.glb", clips=())
    a = make_glb(tmp_path / "a.glb", clips=("Idle", "Walk"))
    b = make_glb(tmp_path / "b.glb", clips=("Idle",))
    out = tmp_path / "merged.glb"
    result = glb.merge_actions([str(base), str(a), str(b)], str(out))
    assert result.clips == ["Idle", "Walk", "Idle (2)"]
    merged = glb.read_glb(out)
    for anim in merged.doc["animations"]:
        assert anim["channels"][0]["target"]["node"] == 1
        times = glb._accessor_array(merged, anim["samplers"][0]["input"])
        assert times[-1][0] > 0
    assert glb.glb_stats(str(out))["triangles"] == 4


def test_merge_names_unnamed_clips_from_labels(tmp_path: Path) -> None:
    base = make_glb(tmp_path / "base.glb", clips=())
    a = make_glb(tmp_path / "a.glb", clips=("",))
    result = glb.merge_actions([str(base), str(a)], str(tmp_path / "m.glb"), clip_labels=[[], ["Sword Parry"]])
    assert result.clips == ["Sword Parry"]


def test_merge_refuses_other_skeleton_and_unrigged_base(tmp_path: Path) -> None:
    base = make_glb(tmp_path / "base.glb", clips=())
    other = make_glb(tmp_path / "other.glb", bones=("Root", "Chest"))
    with pytest.raises(glb.GlbError) as exc:
        glb.merge_actions([str(base), str(other)], str(tmp_path / "m.glb"))
    assert exc.value.code == "SKELETON_MISMATCH"
    static = make_glb(tmp_path / "static.glb", skinned=False)
    with pytest.raises(glb.GlbError):
        glb.merge_actions([str(static), str(base)], str(tmp_path / "m.glb"))
    with pytest.raises(glb.GlbError):
        glb.merge_actions([str(base)], str(tmp_path / "m.glb"))


def test_read_refuses_non_glb(tmp_path: Path) -> None:
    bad = tmp_path / "bad.glb"
    bad.write_bytes(b"not a model at all")
    with pytest.raises(glb.GlbError):
        glb.read_glb(bad)


@pytest.mark.parametrize("skinned", [False, True])
def test_normalize_grounds_centres_and_scales(tmp_path: Path, skinned: bool) -> None:
    src = make_glb(tmp_path / "src.glb", skinned=skinned, lift=0.5)
    out = tmp_path / "out.glb"
    result = glb.normalize_transform(str(src), str(out), height=1.7, rotate_deg=90)
    assert result.height == pytest.approx(1.7)
    model = glb.read_glb(out)
    points = glb._world_points(model)
    assert points[:, 1].min() == pytest.approx(0.0, abs=1e-6)
    assert points[:, 1].max() == pytest.approx(1.7, abs=1e-6)
    assert (points[:, 0].max() + points[:, 0].min()) / 2 == pytest.approx(0.0, abs=1e-6)
    assert model.doc["nodes"][model.doc["scenes"][0]["nodes"][0]]["name"] == glb.ROOT_NODE_NAME


def test_normalize_keeps_size_when_height_is_zero(tmp_path: Path) -> None:
    src = make_glb(tmp_path / "src.glb", skinned=False)
    result = glb.normalize_transform(str(src), str(tmp_path / "o.glb"), height=0)
    assert result.scale == 1.0
    assert result.height == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# 2. finding Blender
# ---------------------------------------------------------------------------
def _fake_blender(tmp_path: Path, *, fail: bool = False) -> Path:
    """A stand-in executable that answers --version and writes a result file."""
    script = tmp_path / "blender"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "if '--version' in sys.argv:\n"
        "    print('Blender 9.9.9')\n"
        "    sys.exit(0)\n"
        "job = json.load(open(sys.argv[sys.argv.index('--') + 1]))\n"
        f"ok = {not fail!r}\n"
        "outs = [{'path': p, 'triangles': 2, 'triangles_before': 4} for p in job['outputs']]\n"
        "for p in job['outputs']:\n"
        "    open(p, 'wb').write(open(job['input'], 'rb').read())\n"
        "json.dump({'ok': ok, 'outputs': outs, 'error': 'boom'}, open(job['result'], 'w'))\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


@pytest.fixture
def no_blender(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BLENDER_PATH", raising=False)
    monkeypatch.delenv("BLENDER_ENABLED", raising=False)
    monkeypatch.setattr(gib.shutil, "which", lambda name: None)
    monkeypatch.setattr(gib, "_candidates", lambda: [])


@posix_only
def test_find_blender_uses_settings_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_blender: None) -> None:
    fake = _fake_blender(tmp_path)
    assert gib.find_blender() is None
    monkeypatch.setenv("BLENDER_PATH", str(fake))
    assert gib.find_blender() == str(fake)
    monkeypatch.setenv("BLENDER_ENABLED", "false")
    assert gib.find_blender() is None


def test_find_blender_rejects_missing_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_blender: None) -> None:
    monkeypatch.setenv("BLENDER_PATH", str(tmp_path / "nope"))
    assert gib.find_blender() is None


@posix_only
def test_find_blender_searches_install_places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_blender: None) -> None:
    fake = _fake_blender(tmp_path)
    monkeypatch.setattr(gib, "_candidates", lambda: [str(tmp_path / "missing"), str(fake)])
    assert gib.find_blender() == str(fake)


@posix_only
def test_status_reports_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_blender: None) -> None:
    monkeypatch.setenv("BLENDER_PATH", str(_fake_blender(tmp_path)))
    gib._version_cache.clear()
    status = asyncio.run(gib.blender_status())
    assert status.available and status.version == "Blender 9.9.9"


def test_status_without_blender(no_blender: None) -> None:
    status = asyncio.run(gib.blender_status())
    assert status.available is False and status.path is None


@posix_only
def test_run_job_reports_script_failure(tmp_path: Path) -> None:
    src = make_glb(tmp_path / "src.glb", skinned=False)
    fake = _fake_blender(tmp_path, fail=True)
    job = {"op": "cleanup", "input": str(src), "outputs": [str(tmp_path / "o.glb")]}
    with pytest.raises(gib.GameItemBlenderError) as exc:
        asyncio.run(gib.run_blender_job(str(fake), job))
    assert exc.value.code == "BLENDER_FAILED"


def test_option_checks() -> None:
    assert gib.check_cleanup_options({"height": 1.7, "rotate_deg": 90})["height"] == 1.7
    with pytest.raises(gib.GameItemBlenderError):
        gib.check_cleanup_options({"height": 1.65})
    with pytest.raises(gib.GameItemBlenderError):
        gib.check_cleanup_options({"rotate_deg": 45})


# ---------------------------------------------------------------------------
# 3-4. cards through GameManager
# ---------------------------------------------------------------------------
@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> gm.GameManager:
    monkeypatch.setattr(gs, "get_agent_root_dir", lambda: tmp_path / "root")
    return gm.GameManager()


@pytest.fixture
def project(manager: gm.GameManager, tmp_path: Path) -> Any:
    created = manager._store.create_project("精修工程")
    static = make_glb(tmp_path / "static.glb", skinned=False)
    rigged = make_glb(tmp_path / "rigged.glb", clips=())
    anim_a = make_glb(tmp_path / "anim_a.glb", clips=("Thrust_Slash", "Sword_Parry"))
    anim_b = make_glb(tmp_path / "anim_b.glb", clips=("Punch_Combo",))
    rig_record = {"task_id": "rig-1", "expires_at": int(time.time() * 1000) + 10 ** 9}
    for asset in (
        GameAsset(asset_id="g_static", type="model", name="Hang Tuah · Meshy 图转3D", file_path=str(static),
                  params={"source": "meshy_to_3d", "meshy_task_id": "m3d-1", "meshy_expires_at": rig_record["expires_at"]}),
        GameAsset(asset_id="g_rigged", type="model", name="Hang Tuah · Meshy 绑定", file_path=str(rigged),
                  params={"source": "meshy_rig", "meshy_rig": rig_record, "skeleton": "mixamo"}),
        GameAsset(asset_id="g_anim_a", type="model", name="Hang Tuah · Meshy 动作库", file_path=str(anim_a),
                  params={"source": "meshy_animation", "meshy_rig": rig_record, "skeleton": "mixamo"}),
        GameAsset(asset_id="g_anim_b", type="model", name="Hang Tuah · Meshy 动作库 2", file_path=str(anim_b),
                  params={"source": "meshy_animation"}),
    ):
        manager._store.append_asset(created.project_id, asset)
    return created


async def _finish(manager: gm.GameManager, project_id: str, placeholder_id: str, job_id: str) -> dict:
    for _ in range(200):
        result = await manager.handle_game_assets_refine_check_status(
            {"project_id": project_id, "placeholder_asset_id": placeholder_id, "job_id": job_id}
        )
        if result["status"] != "pending":
            return result
        await asyncio.sleep(0.01)
    raise AssertionError("refine job never finished")


def test_cleanup_without_blender_runs_built_in(manager: gm.GameManager, project: Any, no_blender: None) -> None:
    async def run() -> dict:
        submit = await manager.handle_game_assets_blender_cleanup(
            {"project_id": project.project_id, "source_asset_id": "g_static", "height": 1.7, "repair": True}
        )
        assert submit["engine"] == "builtin"
        return await _finish(manager, project.project_id, submit["placeholder_asset_id"], submit["job_id"])

    result = asyncio.run(run())
    assert result["status"] == "success"
    asset = result["asset"]
    assert asset["name"] == "Hang Tuah · Meshy 图转3D · 模型清理"
    assert asset["params"]["engine"] == "builtin"
    assert asset["params"]["repair"] is False
    assert asset["params"]["height"] == 1.7
    assert asset["params"]["source"] == "blender_cleanup"
    # The edited model is not the Meshy task any more, so rigging must upload it.
    assert "meshy_task_id" not in asset["params"]
    assert glb.glb_stats(asset["file_path"])["height"] == pytest.approx(1.7)
    assert "refine_batch_id" not in asset["params"]
    assert all(a["status"] != "pending" for a in result["project"]["assets"])


@posix_only
def test_cleanup_with_blender_uses_blender(manager: gm.GameManager, project: Any, tmp_path: Path,
                                           monkeypatch: pytest.MonkeyPatch, no_blender: None) -> None:
    monkeypatch.setenv("BLENDER_PATH", str(_fake_blender(tmp_path)))

    async def run() -> dict:
        submit = await manager.handle_game_assets_blender_cleanup({"project_id": project.project_id, "source_asset_id": "g_static"})
        assert submit["engine"] == "blender"
        return await _finish(manager, project.project_id, submit["placeholder_asset_id"], submit["job_id"])

    result = asyncio.run(run())
    assert result["status"] == "success"
    assert result["asset"]["params"]["engine"] == "blender"
    assert result["asset"]["params"]["repair"] is True
    assert result["asset"]["params"]["triangles_before"] == 4


def test_merge_combines_clips_and_keeps_rig_record(manager: gm.GameManager, project: Any, no_blender: None) -> None:
    async def run() -> dict:
        submit = await manager.handle_game_assets_action_merge(
            {"project_id": project.project_id, "source_asset_ids": ["g_anim_a", "g_anim_b", "g_anim_a"]}
        )
        assert submit["engine"] == "builtin"
        return await _finish(manager, project.project_id, submit["placeholder_asset_id"], submit["job_id"])

    result = asyncio.run(run())
    assert result["status"] == "success"
    params = result["asset"]["params"]
    assert params["clips"] == ["Thrust_Slash", "Sword_Parry", "Punch_Combo"]
    assert params["reference_asset_ids"] == ["g_anim_a", "g_anim_b"]
    assert params["meshy_rig"]["task_id"] == "rig-1"
    assert result["asset"]["name"] == "Hang Tuah · 动作合并 3 段"
    assert result["asset"]["source_asset_id"] == "g_anim_a"


def test_merge_needs_two_models(manager: gm.GameManager, project: Any) -> None:
    with pytest.raises(gm.GameRpcError):
        asyncio.run(manager.handle_game_assets_action_merge({"project_id": project.project_id, "source_asset_ids": ["g_anim_a"]}))


def test_merge_failure_removes_placeholder(manager: gm.GameManager, project: Any) -> None:
    async def run() -> dict:
        submit = await manager.handle_game_assets_action_merge(
            {"project_id": project.project_id, "source_asset_ids": ["g_static", "g_anim_a"]}
        )
        return await _finish(manager, project.project_id, submit["placeholder_asset_id"], submit["job_id"])

    result = asyncio.run(run())
    assert result["status"] == "failed"
    assert "动作合并失败" in result["error"]
    assert all(a["status"] != "pending" for a in result["project"]["assets"])


def test_job_lost_to_restart_fails_the_card(manager: gm.GameManager, project: Any, no_blender: None) -> None:
    async def run() -> dict:
        submit = await manager.handle_game_assets_blender_cleanup({"project_id": project.project_id, "source_asset_id": "g_static"})
        manager._refine_jobs[submit["placeholder_asset_id"]].cancel()
        manager._refine_jobs.clear()
        return await manager.handle_game_assets_refine_check_status(
            {"project_id": project.project_id, "placeholder_asset_id": submit["placeholder_asset_id"], "job_id": submit["job_id"]}
        )

    result = asyncio.run(run())
    assert result["status"] == "failed"
    assert "服务重启" in result["error"]


def test_wheel_spin_option_checks() -> None:
    assert gib.check_wheel_spin_options({}) == {"capsules": 0, "period": 20, "level": True}
    assert gib.check_wheel_spin_options({"capsules": 28, "period": 30, "level": False}) == {
        "capsules": 28, "period": 30, "level": False}
    for bad in ({"capsules": 27}, {"period": 7}, {"capsules": "many"}):
        with pytest.raises(gib.GameItemBlenderError):
            gib.check_wheel_spin_options(bad)


def test_merge_clips_joins_every_clip(tmp_path: Path) -> None:
    src = make_glb(tmp_path / "two.glb", clips=("Wheel", "Capsule"))
    out = tmp_path / "one.glb"
    assert glb.merge_clips(str(src), str(out), "spin") == 2
    doc = glb.read_glb(out).doc
    assert [a["name"] for a in doc["animations"]] == ["spin"]
    anim = doc["animations"][0]
    assert len(anim["channels"]) == 2 and len(anim["samplers"]) == 2
    assert sorted(ch["sampler"] for ch in anim["channels"]) == [0, 1]


def test_merge_clips_refuses_a_still_model(tmp_path: Path) -> None:
    src = make_glb(tmp_path / "still.glb", skinned=False)
    with pytest.raises(glb.GlbError):
        glb.merge_clips(str(src), str(tmp_path / "out.glb"), "spin")


def test_wheel_spin_needs_blender(manager: gm.GameManager, project: Any, no_blender: None) -> None:
    with pytest.raises(gm.GameRpcError) as err:
        asyncio.run(manager.handle_game_assets_wheel_spin({"project_id": project.project_id, "source_asset_id": "g_static"}))
    assert err.value.code == "BLENDER_UNAVAILABLE"
    assert all(a["status"] != "pending" for a in manager._store.get_project(project.project_id).to_dict()["assets"])


@posix_only
def test_wheel_spin_with_blender_makes_one_spin_clip(manager: gm.GameManager, project: Any, tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch, no_blender: None) -> None:
    monkeypatch.setenv("BLENDER_PATH", str(_fake_blender(tmp_path)))

    async def run() -> dict:
        submit = await manager.handle_game_assets_wheel_spin(
            {"project_id": project.project_id, "source_asset_id": "g_anim_a", "capsules": 28, "period": 30}
        )
        assert submit["engine"] == "blender"
        return await _finish(manager, project.project_id, submit["placeholder_asset_id"], submit["job_id"])

    result = asyncio.run(run())
    assert result["status"] == "success"
    asset = result["asset"]
    assert asset["name"] == "Hang Tuah · Meshy 动作库 · 摩天轮旋转"
    assert asset["params"]["source"] == "wheel_spin"
    assert asset["params"]["capsules"] == 28 and asset["params"]["period"] == 30
    assert glb.clip_info(asset["file_path"]) == [{"name": "spin", "duration": pytest.approx(2.0)}]
    assert not list(Path(asset["file_path"]).parent.glob("*_raw.glb"))


def test_staff_walk_option_checks() -> None:
    assert gib.check_staff_walk_options({}) == {"hand": "auto", "seconds": 1.25, "stride": 0.36}
    assert gib.check_staff_walk_options({"hand": "Left", "seconds": 1.5, "stride": 0.46}) == {
        "hand": "left", "seconds": 1.5, "stride": 0.46}
    for bad in ({"hand": "both"}, {"seconds": 9}, {"stride": 0.9}, {"seconds": "slow"}):
        with pytest.raises(gib.GameItemBlenderError):
            gib.check_staff_walk_options(bad)


def test_staff_walk_needs_blender(manager: gm.GameManager, project: Any, no_blender: None) -> None:
    with pytest.raises(gm.GameRpcError) as err:
        asyncio.run(manager.handle_game_assets_staff_walk({"project_id": project.project_id, "source_asset_id": "g_rigged"}))
    assert err.value.code == "BLENDER_UNAVAILABLE"
    assert all(a["status"] != "pending" for a in manager._store.get_project(project.project_id).to_dict()["assets"])


@posix_only
def test_staff_walk_keeps_the_card_settings(manager: gm.GameManager, project: Any, tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch, no_blender: None) -> None:
    monkeypatch.setenv("BLENDER_PATH", str(_fake_blender(tmp_path)))

    async def run() -> dict:
        submit = await manager.handle_game_assets_staff_walk(
            {"project_id": project.project_id, "source_asset_id": "g_anim_b", "hand": "right", "stride": 0.46}
        )
        return await _finish(manager, project.project_id, submit["placeholder_asset_id"], submit["job_id"])

    asset = asyncio.run(run())["asset"]
    assert asset["name"].endswith(" · 持杖行走")
    params = asset["params"]
    assert (params["source"], params["hand"], params["seconds"], params["stride"]) == ("staff_walk", "right", 1.25, 0.46)
    assert params["skeleton"] == "mixamo"
    assert "speed" not in params    # the stand-in Blender reports none


@posix_only
def test_staff_walk_failure_leaves_no_model(manager: gm.GameManager, project: Any, tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch, no_blender: None) -> None:
    monkeypatch.setenv("BLENDER_PATH", str(_fake_blender(tmp_path, fail=True)))
    before = len(manager._store.get_project(project.project_id).assets)

    async def run() -> dict:
        submit = await manager.handle_game_assets_staff_walk({"project_id": project.project_id, "source_asset_id": "g_rigged"})
        return await _finish(manager, project.project_id, submit["placeholder_asset_id"], submit["job_id"])

    result = asyncio.run(run())
    assert result["status"] == "failed" and "持杖行走失败" in result["error"]
    assert len(result["project"]["assets"]) == before


def test_status_rpc_reports_engine(manager: gm.GameManager, no_blender: None) -> None:
    result = asyncio.run(manager.handle_game_blender_status({}))
    assert result == {"blender": {"available": False, "path": None, "version": None, "enabled": True, "error": None}}


# ---------------------------------------------------------------------------
# 5. real Blender (skipped when it is not installed)
# ---------------------------------------------------------------------------
def _real_blender() -> str | None:
    if os.environ.get("BLENDER_ENABLED", "").strip().lower() in ("0", "false", "no", "off"):
        return None
    return gib.find_blender()


@pytest.mark.skipif(_real_blender() is None, reason="Blender is not installed")
def test_real_blender_cleanup(tmp_path: Path) -> None:
    import trimesh

    sphere = trimesh.creation.icosphere(subdivisions=4, radius=0.5)
    sphere.apply_translation([0.3, 2.0, 0.0])
    src = tmp_path / "sphere.glb"
    sphere.export(src)
    blender = _real_blender()
    assert blender
    clean_out = tmp_path / "clean.glb"
    job = {"op": "cleanup", "input": str(src), "outputs": [str(clean_out)],
           "cleanup": {"height": 1.0, "rotate_deg": 0, "ground": True, "center": True, "repair": True}}
    result = asyncio.run(gib.run_blender_job(blender, job, timeout=300))
    assert result["outputs"][0]["height"] == pytest.approx(1.0, abs=1e-3)
    points = glb._world_points(glb.read_glb(clean_out))
    assert points[:, 1].min() == pytest.approx(0.0, abs=1e-3)
    assert (points[:, 0].max() + points[:, 0].min()) / 2 == pytest.approx(0.0, abs=1e-3)


# A small figure of cylinders with a Mixamo skeleton, facing +X (as Tripo exports) and holding a staff.
_FIGURE = """
import sys, bpy
from mathutils import Matrix, Vector
out, staff = sys.argv[-2], sys.argv[-1] == "staff"
bpy.ops.wm.read_factory_settings(use_empty=True)
J = {"Hips": (0, 0, .9), "Spine": (0, 0, 1.0), "Spine1": (0, 0, 1.1), "Spine2": (0, 0, 1.2), "Neck": (0, 0, 1.4), "Head": (0, 0, 1.5)}
P = {"Hips": None, "Spine": "Hips", "Spine1": "Spine", "Spine2": "Spine1", "Neck": "Spine2", "Head": "Neck"}
for s, x in (("Left", 1), ("Right", -1)):
    for n, p, q in (("Shoulder", "Spine2", (.05, 0, 1.35)), ("Arm", "Shoulder", (.2, 0, 1.35)), ("ForeArm", "Arm", (.38, .02, 1.12)),
                    ("Hand", "ForeArm", (.5, -.08, .95)), ("UpLeg", "Hips", (.12, 0, .85)), ("Leg", "UpLeg", (.13, -.04, .48)),
                    ("Foot", "Leg", (.13, 0, .1)), ("ToeBase", "Foot", (.13, -.12, .03))):
        J[s + n] = (q[0] * x, q[1], q[2]); P[s + n] = p if p in ("Spine2", "Hips") else s + p
arm = bpy.data.objects.new("rig", bpy.data.armatures.new("rig")); bpy.context.scene.collection.objects.link(arm)
bpy.context.view_layer.objects.active = arm; bpy.ops.object.mode_set(mode="EDIT")
for n, h in J.items():
    b = arm.data.edit_bones.new("mixamorig:" + n); b.head = h; b.tail = Vector(h) + Vector((0, 0, .05))
for n, p in P.items():
    if p: arm.data.edit_bones["mixamorig:" + n].parent = arm.data.edit_bones["mixamorig:" + p]
bpy.ops.object.mode_set(mode="OBJECT")
parts = []
def rod(a, b, r, bone):
    a, b = Vector(a), Vector(b)
    bpy.ops.mesh.primitive_cylinder_add(vertices=16, radius=r, depth=(b - a).length)
    o = bpy.context.object; o.data.transform(Matrix.Translation((a + b) / 2) @ (b - a).to_track_quat("Z", "Y").to_matrix().to_4x4())
    o.vertex_groups.new(name="mixamorig:" + bone).add(list(range(len(o.data.vertices))), 1, "REPLACE"); parts.append(o)
rod((0, 0, .85), (0, 0, 1.4), .15, "Spine1"); rod((0, 0, 1.45), (0, 0, 1.8), .13, "Head")
for s, x in (("Left", 1), ("Right", -1)):
    j = lambda n: J[s + n]
    rod(j("Arm"), j("ForeArm"), .05, s + "Arm"); rod(j("ForeArm"), j("Hand"), .045, s + "ForeArm")
    rod(j("Hand"), Vector(j("Hand")) + Vector((.03 * x, -.03, -.08)), .05, s + "Hand")
    rod(j("UpLeg"), j("Leg"), .07, s + "UpLeg"); rod(j("Leg"), j("Foot"), .06, s + "Leg")
    rod((.13 * x, .06, .03), (.13 * x, -.17, .03), .03, s + "Foot")
if staff: rod((-.53, -.12, .01), (-.6, -.14, 1.75), .02, "RightHand")
bpy.ops.object.select_all(action="DESELECT")
for o in parts: o.select_set(True)
bpy.context.view_layer.objects.active = parts[0]; bpy.ops.object.join(); body = bpy.context.object
body.parent = arm; body.modifiers.new("a", "ARMATURE").object = arm; arm.matrix_world = Matrix.Rotation(1.5708, 4, "Z")
bpy.ops.export_scene.gltf(filepath=out, export_format="GLB")
"""


def _figure(tmp_path: Path, *, staff: bool) -> Path:
    import subprocess

    script, out = tmp_path / "figure.py", tmp_path / f"figure_{staff}.glb"
    script.write_text(_FIGURE, encoding="utf-8")
    subprocess.run([str(_real_blender()), "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3", "--python", str(script),
                    "--", str(out), "staff" if staff else "none"], check=True, capture_output=True, timeout=120)
    return out


@pytest.mark.skipif(_real_blender() is None, reason="Blender is not installed")
def test_real_blender_staff_walk(tmp_path: Path) -> None:
    out = tmp_path / "walk.glb"
    chain = {"name": "Tassel", "parent": "Hips", "points": [[0, 0.09, 0.6], [0, 0.09, 0.5]], "boxes": [[[-0.1, 0.05, 0.4], [0.1, 0.2, 0.7]]]}
    job = {"input": str(_figure(tmp_path, staff=True)), "outputs": [str(out)], "staff_walk": {"hand": "auto", "seconds": 1.25, "stride": 0.36}}
    result = asyncio.run(gib.run_blender_job(_real_blender() or "", job, timeout=120, script=gib.STAFF_WALK_SCRIPT))
    assert result["hand"] == "right"
    qa = result["qa"]
    assert qa["staff_slip"] < 0.002 and qa["foot_slip"] < 0.01 and qa["loop_gap"] < 0.001
    stats = glb.glb_stats(str(out))
    assert stats["clips"] == ["walk"] and stats["height"] == pytest.approx(1.8, abs=0.05)
    names = [n.get("name") for n in glb.read_glb(out).doc["nodes"]]
    assert "Staff" in names and "mixamorig:Hips" in names
    # turned from +X to the front: he is wider (X) than deep (Z) at rest
    points = glb._world_points(glb.read_glb(out))
    assert np.ptp(points[:, 0]) > np.ptp(points[:, 2])

    job["fixes"] = {"chains": [chain]}
    asyncio.run(gib.run_blender_job(_real_blender() or "", job, timeout=120, script=gib.STAFF_WALK_SCRIPT))
    assert "Tassel1" in [n.get("name") for n in glb.read_glb(out).doc["nodes"]]


@pytest.mark.skipif(_real_blender() is None, reason="Blender is not installed")
def test_real_blender_staff_walk_refuses_empty_hands(tmp_path: Path) -> None:
    out = tmp_path / "walk.glb"
    job = {"input": str(_figure(tmp_path, staff=False)), "outputs": [str(out)], "staff_walk": {}}
    with pytest.raises(gib.GameItemBlenderError, match="没有找到"):
        asyncio.run(gib.run_blender_job(_real_blender() or "", job, timeout=120, script=gib.STAFF_WALK_SCRIPT))
    assert not out.exists()
