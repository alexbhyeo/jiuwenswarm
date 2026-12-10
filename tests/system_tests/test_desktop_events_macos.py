# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Desktop events on a real macOS session: the listener process and its LaunchAgents.

Run on a Mac: ``uv run pytest tests/system_tests/test_desktop_events_macos.py --no-cov``.
The data root is a temporary one, so the LaunchAgents get their own suffixed labels and
nothing of the user's own setup is touched. Attaching a disk image needs no admin rights.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.system,
    pytest.mark.skipif(sys.platform != "darwin", reason="the macOS listener runs on macOS only"),
]

if sys.platform == "darwin":
    import jiuwenswarm.common.paths as paths
    from jiuwenswarm.desktop_events import events, macos


RECORDER = (
    "#!/usr/bin/env python3\n"
    "import os, sys\n"
    "out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'fired.txt')\n"
    "open(out, 'a', encoding='utf-8').write(os.environ['JIUWENSWARM_EVENT'] + '|' + sys.argv[1] + '\\n')\n"
)


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    for event in events.EVENTS:
        directory = events.hooks_dir(event)
        directory.mkdir(parents=True)
        (directory / "record.py").write_text(RECORDER, encoding="utf-8")
    return root


def _fired() -> list[str]:
    path = events.events_root() / "hooks" / "fired.txt"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _wait(check, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.2)
    return check()


def _listen(data_root: Path, *args: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "jiuwenswarm.desktop_events", "--data-dir", str(data_root), "listen", *args],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )


def test_the_listener_registers_every_source_fires_post_boot_and_stops(data_root: Path) -> None:
    first = _listen(data_root, "--boot")
    try:
        state = _wait(macos.read_state)
        assert state is not None and state["pid"] == first.pid
        assert set(state["sources"]) == {"power", "sleep", "lock", "theme", "network", "usb", "volumes"}
        assert _wait(lambda: "post-boot|" in _fired())

        second = _listen(data_root)
        assert second.wait(30) == 0
        assert macos.read_state()["pid"] == first.pid

        assert macos.stop_listener()
        first.wait(10)
    finally:
        if first.poll() is None:
            first.kill()
    assert macos.read_state() is None


def test_attaching_a_disk_image_fires_device_added_and_removed(data_root: Path, tmp_path: Path) -> None:
    listener = _listen(data_root)
    image = tmp_path / "jwtest.dmg"
    try:
        assert _wait(macos.read_state) is not None
        subprocess.run(
            ["hdiutil", "create", "-size", "8m", "-fs", "HFS+", "-volname", "JWTEST", str(image)],
            check=True, capture_output=True,
        )
        subprocess.run(["hdiutil", "attach", "-nobrowse", str(image)], check=True, capture_output=True)
        assert _wait(lambda: "device-added|/Volumes/JWTEST" in _fired())
        subprocess.run(["hdiutil", "detach", "/Volumes/JWTEST"], check=True, capture_output=True)
        assert _wait(lambda: "device-removed|/Volumes/JWTEST" in _fired())
    finally:
        if Path("/Volumes/JWTEST").exists():
            subprocess.run(["hdiutil", "detach", "-force", "/Volumes/JWTEST"], check=False, capture_output=True)
        macos.stop_listener()
        if listener.poll() is None:
            listener.kill()


def test_install_writes_launch_agents_and_uninstall_removes_them(data_root: Path) -> None:
    from jiuwenswarm.desktop_events import cli

    names = macos.task_names()
    suffix = events.instance_suffix()
    assert suffix and all(name.endswith(suffix) for name in names.values())
    try:
        assert cli.main(["--data-dir", str(data_root), "install"]) == 0
        assert all(macos.task_exists(name) for name in names.values())
        loaded = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{names['post-update']}"], capture_output=True, check=False,
        )
        assert loaded.returncode == 0
        assert _wait(macos.read_state) is not None
        # The update watcher's action, as launchd runs it when InstallHistory.plist changes.
        assert cli.main(["--data-dir", str(data_root), "check-updates"]) == 0
    finally:
        assert cli.main(["--data-dir", str(data_root), "uninstall"]) == 0
    assert not any(macos.task_exists(name) for name in names.values())
    assert macos.read_state() is None
