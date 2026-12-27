# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The staff-walk-rigging skill documents the same script the lab card runs."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.game import game_item_blender as gib

CATALOG = Path(gib.__file__).parents[3] / "resources/agent/workspace/skills/workswarm-builtin"
SKILL = CATALOG / "references/capabilities/staff-walk-rigging"


def test_skill_header_and_files() -> None:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    header = text.split("---")[1]
    assert "name: staff-walk-rigging" in header
    assert "description:" in header and "description_cn:" in header
    for script in re.findall(r"scripts/(\w+\.py)", text):
        assert (SKILL / "scripts" / script).is_file()
    assert (SKILL / "scripts/render_sheet.py").is_file()


def test_catalog_lists_the_skill() -> None:
    assert "(capabilities/staff-walk-rigging/SKILL.md)" in (CATALOG / "references/catalog.md").read_text(encoding="utf-8")
    entry = (CATALOG / "SKILL.md").read_text(encoding="utf-8")
    count = sum(1 for d in (CATALOG / "references/capabilities").iterdir() if (d / "SKILL.md").is_file())
    assert "staff-walk-rigging（" in entry and f"收录 {count} 项内置能力" in entry


def test_documented_limits_match_the_script() -> None:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    source = gib.STAFF_WALK_SCRIPT.read_text(encoding="utf-8")
    limits = {"staff_slip": "MAX_STAFF_SLIP", "foot_slip": "MAX_FOOT_SLIP", "sink": "MAX_SINK",
              "edge_stretch": "MAX_EDGE_STRETCH", "arm_stretch": "MAX_LIMB_STRETCH"}
    for value, constant in limits.items():
        actual = re.search(rf"^{constant} = ([\d.]+)", source, re.M)
        documented = re.search(rf"^\| `{value}`[^|]*\| ([\d.]+) \|", text, re.M)
        assert actual and documented and float(actual[1]) == float(documented[1]), value


def test_helper_never_overwrites_the_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    spec = importlib.util.spec_from_file_location("staff_walk_job", SKILL / "scripts/staff_walk_job.py")
    assert spec and spec.loader
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    model = tmp_path / "hero.glb"
    model.write_bytes(b"source")
    monkeypatch.setattr(helper, "find_blender", lambda: "/bin/blender")
    monkeypatch.setattr(sys, "argv", ["staff_walk_job.py", "build", str(model), str(tmp_path), "--name", "hero"])
    assert helper.main() == 2
    assert model.read_bytes() == b"source"
    assert "overwrite" in capsys.readouterr().err
