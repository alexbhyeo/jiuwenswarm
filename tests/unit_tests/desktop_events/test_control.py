# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from jiuwenswarm.desktop_events import control, events, macos, windows


@pytest.fixture
def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """A stand-in launchd: records launchctl calls and plays the listener's state."""
    monkeypatch.setattr(control.sys, "platform", "darwin")
    monkeypatch.setattr(events, "get_logs_dir", lambda: tmp_path / "logs")
    agents = tmp_path / "LaunchAgents"
    agents.mkdir()
    monkeypatch.setattr(macos, "plist_path", lambda label: agents / f"{label}.plist")
    monkeypatch.setattr(control, "START_WAIT_SECONDS", 0.5)
    world = {"running": False, "calls": [], "registered": 0}

    def launchctl(*args: str) -> subprocess.CompletedProcess[str]:
        world["calls"].append(args)
        if args[0] == "kickstart":
            world["running"] = True
        return subprocess.CompletedProcess(args, 0, "", "")

    def register_tasks(*_args) -> dict:
        world["registered"] += 1
        macos.plist_path(macos.task_names()["listener"]).write_bytes(b"plist")
        return macos.task_names()

    def stop_listener(timeout: float = 5.0) -> bool:
        was = world["running"]
        world["running"] = False
        return was

    monkeypatch.setattr(macos, "_launchctl", launchctl)
    monkeypatch.setattr(macos, "register_tasks", register_tasks)
    monkeypatch.setattr(macos, "stop_listener", stop_listener)
    monkeypatch.setattr(macos, "read_state", lambda: {"pid": 42} if world["running"] else None)
    return world


def test_turning_on_registers_enables_and_starts_the_listener(mac: dict) -> None:
    label = macos.task_names()["listener"]
    assert control.set_listener_enabled(True) is True
    assert mac["registered"] == 1  # it was never installed
    verbs = [call[0] for call in mac["calls"]]
    assert verbs == ["enable", "bootstrap", "kickstart"]
    assert mac["calls"][0][1].endswith(f"/{label}")
    assert control.listener_running_text() == "true"
    # Already on: no second registration, no second start.
    mac["calls"].clear()
    assert control.set_listener_enabled(True) is True
    assert mac["registered"] == 1
    assert [call[0] for call in mac["calls"]] == ["enable", "bootstrap"]


def test_turning_off_disables_before_stopping(mac: dict) -> None:
    mac["running"] = True
    assert control.set_listener_enabled(False) is False
    assert [call[0] for call in mac["calls"]] == ["disable", "bootout"]
    assert control.listener_running_text() == "false"
    log = (events.log_dir() / "events.log").read_text(encoding="utf-8")
    assert "listener: turned off from the settings switch" in log


def test_a_listener_that_does_not_start_is_reported(mac: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    macos.plist_path(macos.task_names()["listener"]).write_bytes(b"plist")
    monkeypatch.setattr(macos, "_launchctl", lambda *args: subprocess.CompletedProcess(args, 1, "", "no"))
    with pytest.raises(control.ListenerControlError, match="did not start"):
        control.set_listener_enabled(True)


def test_windows_enables_the_task_and_starts_the_listener(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control.sys, "platform", "win32")
    monkeypatch.setattr(events, "get_logs_dir", lambda: tmp_path / "logs")
    state = {"running": False}
    schtasks, spawned = [], []
    monkeypatch.setattr(windows, "task_exists", lambda name: True)
    monkeypatch.setattr(windows, "_schtasks", lambda *args: schtasks.append(args))
    monkeypatch.setattr(windows, "read_state", lambda: {"pid": 7} if state["running"] else None)
    monkeypatch.setattr(windows, "stop_listener", lambda timeout=5.0: state.update(running=False) or True)
    monkeypatch.setattr(events, "spawn_detached", lambda args: spawned.append(args) or state.update(running=True) or 7)

    assert control.set_listener_enabled(True) is True
    assert schtasks[0][-1] == "/ENABLE" and spawned and spawned[0][-1] == "listen"
    assert control.set_listener_enabled(False) is False
    assert schtasks[-1][-1] == "/DISABLE"


def test_other_systems_have_no_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control.sys, "platform", "linux")
    assert control.available_text() == "false"
    assert control.listener_running_text() == "false"
    with pytest.raises(control.ListenerControlError, match="macOS or Windows"):
        control.set_listener_enabled(True)
