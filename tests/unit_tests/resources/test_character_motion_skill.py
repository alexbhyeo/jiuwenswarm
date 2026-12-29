# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The character-motion skill: its document, examples and helper agree with its scripts."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import types
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.game import game_item_blender as gib

CATALOG = Path(gib.__file__).parents[3] / "resources/agent/workspace/skills/workswarm-builtin"
SKILL = CATALOG / "references/capabilities/character-motion"
EXAMPLES = sorted((SKILL / "examples").glob("*.json"))


def load(name: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, SKILL / f"scripts/{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def builder(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """The Blender script, with stand-ins for the modules only Blender has."""
    for name, parts in {"bmesh": [], "bpy": [], "mathutils": ["Matrix", "Quaternion", "Vector"], "mathutils.bvhtree": ["BVHTree"]}.items():
        module = types.ModuleType(name)
        for part in parts:
            setattr(module, part, object)
        monkeypatch.setitem(sys.modules, name, module)
    return load("build_motion")


def test_skill_header_and_files() -> None:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    header = text.split("---")[1]
    assert "name: character-motion" in header
    assert "description:" in header and "description_cn:" in header
    for path in re.findall(r"(?:scripts/\w+\.py|examples/[\w-]+\.json)", text):
        assert (SKILL / path).is_file(), path
    for script in ("build_motion.py", "render_motion.py", "pair_motions.py"):
        assert (SKILL / "scripts" / script).is_file()


def test_catalog_lists_the_skill() -> None:
    assert "(capabilities/character-motion/SKILL.md)" in (CATALOG / "references/catalog.md").read_text(encoding="utf-8")
    entry = (CATALOG / "SKILL.md").read_text(encoding="utf-8")
    count = sum(1 for d in (CATALOG / "references/capabilities").iterdir() if (d / "SKILL.md").is_file())
    assert "character-motion（" in entry and f"收录 {count} 项内置能力" in entry


def test_documented_limits_match_the_script(builder: types.ModuleType) -> None:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    limits = {"foot_slip": builder.MAX_FOOT_SLIP, "sink": builder.MAX_SINK, "edge_stretch": builder.MAX_EDGE_STRETCH,
              "leg_stretch": builder.MAX_LIMB_STRETCH, "loop_gap": builder.MAX_LOOP_GAP, "leg_through_skirt": builder.MAX_LEG_SHOW}
    for value, limit in limits.items():
        documented = re.search(rf"^\| `{value}` \| ([\d.]+) \|", text, re.M)
        assert documented and float(documented[1]) == limit, value


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_examples_are_valid(builder: types.ModuleType, path: Path) -> None:
    plan = builder.read_motion(json.loads(path.read_text(encoding="utf-8")))
    assert plan["keys"][0][0] == 0 and plan["keys"][-1][0] == plan["length"]


def test_documented_movement_is_valid(builder: types.ModuleType) -> None:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    motion = json.loads(re.search(r"## The movement file\s+```json\n(.*?)```", text, re.S)[1])
    keys = dict(builder.read_motion(motion)["keys"])
    assert keys[4]["left"]["at"] == keys[2]["right"]["at"]        # the mirrored key swaps the hands
    assert keys[4]["right"]["at"] == builder.HAND_REST["at"]


def test_pair_example_shares_its_time() -> None:
    man, woman = (json.loads((SKILL / f"examples/joget-{who}.json").read_text(encoding="utf-8")) for who in ("man", "woman"))
    assert (man["tempo"], man["length"]) == (woman["tempo"], woman["length"])


@pytest.mark.parametrize(("change", "message"), [
    ({"keys": []}, "at least one key"),
    ({"keys": [3]}, "lists of objects"),
    ({"keys": [{"at": 0, "hands": 1}]}, "unknown fields"),
    ({"keys": [{"at": 0, "left": 5}]}, "named fields"),
    ({"keys": [{"at": 0, "left": {"at": [1, 2]}}]}, "three numbers"),
    ({"keys": [{"at": 0, "pose": "gone"}]}, "unknown pose"),
    ({"keys": [{"at": 2}, {"at": 1}]}, "rising order"),
    ({"steps": [{"at": 1, "foot": "X"}]}, "foot L or R"),
    ({"tempo": 5}, "20 to 300"),
    ({"length": 4000}, "90 seconds"),
])
def test_bad_movements_are_refused(builder: types.ModuleType, change: dict, message: str) -> None:
    with pytest.raises(builder.MotionError, match=message):
        builder.read_motion({"length": 4, "keys": [{"at": 0}], **change})


@pytest.mark.parametrize("extra", [["build", "--motion", "m.json"], ["pair", "--partner", "other.glb"]], ids=["build", "pair"])
def test_helper_never_overwrites_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, extra: list[str],
) -> None:
    helper = load("motion_job")
    model = tmp_path / "hero.glb"
    model.write_bytes(b"source")
    monkeypatch.setattr(helper, "find_blender", lambda: "/bin/blender")
    monkeypatch.setattr(sys, "argv", ["motion_job.py", extra[0], str(model), str(tmp_path), "--name", "hero", *extra[1:]])
    assert helper.main() == 2
    assert model.read_bytes() == b"source"
    assert "--name" in capsys.readouterr().err
