# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Desktop events on a real Windows session: the hidden window, the listener process, Task Scheduler.

Every event travels the whole way: a window message reaches the listener's window, the
listener fires the event in a child process, and that child runs a hook which records it.
The data root is a temporary one, so the tasks get their own suffixed names and nothing of
the user's own setup is touched.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.system,
    pytest.mark.skipif(sys.platform != "win32", reason="the listener is Windows only"),
]

if sys.platform == "win32":
    from ctypes import wintypes

    import jiuwenswarm.common.paths as paths
    from jiuwenswarm.desktop_events import events, windows


RECORDER = (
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


def _wait_for(expected: list[str], timeout: float = 30.0) -> list[str]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        seen = _fired()
        if all(item in seen for item in expected):
            return seen
        time.sleep(0.2)
    return _fired()


def _send(hwnd: int, message: int, wparam: int, lparam: int = 0) -> None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.SendMessageW(hwnd, message, wparam, lparam)


def _power_setting(guid: str, value: int) -> ctypes.Array:
    # POWERBROADCAST_SETTING: GUID, DWORD DataLength, DWORD data.
    buffer = ctypes.create_string_buffer(24)
    ctypes.memmove(buffer, ctypes.byref(windows._guid(guid)), 16)
    ctypes.c_uint32.from_buffer(buffer, 16).value = 4
    ctypes.c_uint32.from_buffer(buffer, 20).value = value
    return buffer


def _volume(letter: str) -> ctypes.Array:
    # DEV_BROADCAST_VOLUME: size, devicetype, reserved, unitmask, flags.
    buffer = ctypes.create_string_buffer(18)
    for offset, value in ((0, 18), (4, windows.DBT_DEVTYP_VOLUME), (12, 1 << (ord(letter) - ord("A")))):
        ctypes.c_uint32.from_buffer(buffer, offset).value = value
    return buffer


def _usb(name: str) -> ctypes.Array:
    # DEV_BROADCAST_DEVICEINTERFACE_W: size, devicetype, reserved, class GUID, name.
    encoded = (name + "\0").encode("utf-16-le")
    buffer = ctypes.create_string_buffer(28 + len(encoded))
    ctypes.c_uint32.from_buffer(buffer, 0).value = len(buffer)
    ctypes.c_uint32.from_buffer(buffer, 4).value = windows.DBT_DEVTYP_DEVICEINTERFACE
    ctypes.memmove(ctypes.addressof(buffer) + 12, ctypes.byref(windows._guid(windows.GUID_DEVINTERFACE_USB_DEVICE)), 16)
    ctypes.memmove(ctypes.addressof(buffer) + 28, encoded, len(encoded))
    return buffer


def test_window_messages_become_events_that_run_hooks(data_root: Path) -> None:
    listener = windows.Listener(battery_threshold=10)
    ready = threading.Event()

    def pump() -> None:
        listener.create()
        ready.set()
        listener.run()

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    assert ready.wait(10)
    hwnd = listener.hwnd
    try:
        _send(hwnd, windows.WM_WTSSESSION_CHANGE, windows.WTS_SESSION_LOCK)
        _send(hwnd, windows.WM_WTSSESSION_CHANGE, windows.WTS_SESSION_UNLOCK)
        _send(hwnd, windows.WM_POWERBROADCAST, windows.PBT_APMSUSPEND)
        _send(hwnd, windows.WM_POWERBROADCAST, windows.PBT_APMRESUMEAUTOMATIC)
        # Plugged in first: the real source Windows reports on registration races these.
        for guid, value in (
            (windows.GUID_ACDC_POWER_SOURCE, 0),
            (windows.GUID_BATTERY_PERCENTAGE_REMAINING, 25),
            (windows.GUID_ACDC_POWER_SOURCE, 1),
            (windows.GUID_BATTERY_PERCENTAGE_REMAINING, 9),
            (windows.GUID_BATTERY_PERCENTAGE_REMAINING, 8),
            (windows.GUID_ACDC_POWER_SOURCE, 0),
        ):
            setting = _power_setting(guid, value)
            _send(hwnd, windows.WM_POWERBROADCAST, windows.PBT_POWERSETTINGCHANGE, ctypes.addressof(setting))
        volume = _volume("Q")
        _send(hwnd, windows.WM_DEVICECHANGE, windows.DBT_DEVICEARRIVAL, ctypes.addressof(volume))
        _send(hwnd, windows.WM_DEVICECHANGE, windows.DBT_DEVICEARRIVAL, ctypes.addressof(volume))
        usb = _usb("\\\\?\\USB#VID_046D&PID_C52B#5&2a1b#{a5dcbf10-6530-11d2-901f-00c04fb951ed}")
        _send(hwnd, windows.WM_DEVICECHANGE, windows.DBT_DEVICEREMOVECOMPLETE, ctypes.addressof(usb))

        expected = [
            "lock|", "unlock|", "suspend|", "resume|", "power-changed|battery", "battery-low|9", "power-changed|ac",
            "device-added|Q:", "device-removed|USB\\VID_046D&PID_C52B\\5&2a1b",
        ]
        seen = _wait_for(expected)
        assert sorted(seen) == sorted(expected)
    finally:
        listener.close()
        thread.join(10)
    assert not thread.is_alive()


_UNPLUG_NOTIFY_SCRIPT = (
    "import json, sys\n"
    "from pathlib import Path\n"
    "from jiuwenswarm.desktop_events import windows\n"
    "marker = Path(sys.argv[1])\n"
    "real = windows.show_notification\n"
    "def recording(title, body, display_seconds=5.0):\n"
    "    marker.write_text(json.dumps([title, body]), encoding='utf-8')\n"
    "    return real(title, body, display_seconds=0.1)\n"
    "windows.show_notification = recording\n"
    "sys.exit(windows.listen(False, 10))\n"
)


def test_unplugging_raises_a_real_notification_end_to_end(data_root: Path) -> None:
    """The full chain for real, in its own process (see the custom-source test above for why):
    a native power-setting message -> tracker -> Listener._emit -> events.notify_power_changed
    -> events.notify -> windows.show_notification, with the balloon itself genuinely shown
    (display time shortened so the test stays fast)."""
    marker = data_root.parent / "notify_marker.json"
    process = subprocess.Popen(
        [sys.executable, "-c", _UNPLUG_NOTIFY_SCRIPT, str(marker)],
        env={**os.environ, "JIUWENSWARM_DATA_DIR": str(data_root)},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        state = _wait_for_state(present=True)
        assert state is not None
        hwnd = state["hwnd"]
        # Plugged in first (the baseline), then unplugged -- only the second is a real change.
        for value in (0, 1):
            setting = _power_setting(windows.GUID_ACDC_POWER_SOURCE, value)
            _send(hwnd, windows.WM_POWERBROADCAST, windows.PBT_POWERSETTINGCHANGE, ctypes.addressof(setting))

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not marker.exists():
            time.sleep(0.1)
        assert marker.exists()
        assert json.loads(marker.read_text(encoding="utf-8")) == [
            events.UNPLUG_NOTIFICATION_TITLE, events.UNPLUG_NOTIFICATION_BODY,
        ]
        assert windows.stop_listener()
        assert process.wait(10) == 0
    finally:
        if process.poll() is None:
            process.kill()


def test_show_notification_raises_a_real_balloon() -> None:
    assert windows.show_notification("JiuwenSwarm test", "from the system test suite", display_seconds=0.1)


_CPU_HIGH_NOTIFY_SCRIPT = (
    "import json, sys, time\n"
    "from pathlib import Path\n"
    "from jiuwenswarm.desktop_events import events, windows\n"
    "marker = Path(sys.argv[1])\n"
    "fake_processes = [[4321, 'hog.exe', 55.0], [8765, 'other.exe', 20.0]]\n"
    "def fake_sample_cpu():\n"
    "    time.sleep(0.05)\n"
    "    return 75.0, [tuple(item) for item in fake_processes]\n"
    "events.sample_cpu = fake_sample_cpu\n"
    "real = windows.show_notification\n"
    "def recording(title, body, display_seconds=5.0):\n"
    "    marker.write_text(json.dumps([title, body]), encoding='utf-8')\n"
    "    return real(title, body, display_seconds=0.1)\n"
    "windows.show_notification = recording\n"
    "sys.exit(windows.listen(False, 10, cpu_threshold=60))\n"
)


def test_cpu_high_raises_a_real_notification_end_to_end(data_root: Path) -> None:
    """The poll loop for real, with a faked ``events.sample_cpu`` so the test does not depend
    on genuinely loading the CPU: Listener._poll_cpu -> tracker.cpu -> Listener._emit ->
    events.notify_cpu_high -> events.notify -> windows.show_notification, with the balloon
    itself genuinely shown (display time shortened so the test stays fast)."""
    marker = data_root.parent / "cpu_notify_marker.json"
    process = subprocess.Popen(
        [sys.executable, "-c", _CPU_HIGH_NOTIFY_SCRIPT, str(marker)],
        env={**os.environ, "JIUWENSWARM_DATA_DIR": str(data_root)},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        assert _wait_for_state(present=True) is not None
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not marker.exists():
            time.sleep(0.1)
        assert marker.exists()
        title, body = json.loads(marker.read_text(encoding="utf-8"))
        assert title == events.CPU_HIGH_NOTIFICATION_TITLE
        assert body == "CPU at 75%\nhog.exe (PID 4321): 55%\nother.exe (PID 8765): 20%"
        assert "cpu-high|75" in _wait_for(["cpu-high|75"])
        assert windows.stop_listener()
        assert process.wait(10) == 0
    finally:
        if process.poll() is None:
            process.kill()


_CUSTOM_SOURCE_SCRIPT = (
    "import sys\n"
    "from jiuwenswarm.desktop_events import registry, windows\n"
    "class Source:\n"
    "    name = 'test-source'\n"
    "    platforms = frozenset({'win32'})\n"
    "    def start(self, emit):\n"
    "        emit('test-source-event', 'hello')\n"
    "    def stop(self):\n"
    "        pass\n"
    "registry.register_source(Source())\n"
    "sys.exit(windows.listen(False, 10))\n"
)


def test_a_registered_custom_source_is_started_by_the_listener(data_root: Path) -> None:
    """Runs its own listener in a fresh process: two real hidden windows in one process
    share a window class whose native callback outlives the first listener, so a second
    in-thread ``Listener`` in this test's own process is not a safe thing to create."""
    directory = events.hooks_dir("test-source-event")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "record.py").write_text(RECORDER, encoding="utf-8")

    process = subprocess.Popen(
        [sys.executable, "-c", _CUSTOM_SOURCE_SCRIPT],
        env={**os.environ, "JIUWENSWARM_DATA_DIR": str(data_root)},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        assert _wait_for(["test-source-event|hello"]) == ["test-source-event|hello"]
        assert windows.stop_listener()
        assert process.wait(10) == 0
    finally:
        if process.poll() is None:
            process.kill()


def _listen(data_root: Path, *args: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "jiuwenswarm.desktop_events", "--data-dir", str(data_root), "listen", *args],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )


def _wait_for_state(present: bool, timeout: float = 30.0) -> dict | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = windows.read_state()
        if (state is not None) == present:
            return state
        time.sleep(0.2)
    return windows.read_state()


def test_the_listener_process_fires_post_boot_runs_once_and_stops(data_root: Path) -> None:
    first = _listen(data_root, "--boot")
    try:
        # A venv's python.exe is a launcher, so the recorded pid is its interpreter's.
        state = _wait_for_state(present=True)
        assert state is not None
        assert "post-boot|" in _wait_for(["post-boot|"])

        second = _listen(data_root)
        assert second.wait(30) == 0
        assert windows.read_state() == state

        _send(state["hwnd"], windows.WM_WTSSESSION_CHANGE, windows.WTS_SESSION_LOCK)
        assert "lock|" in _wait_for(["lock|"])

        assert windows.stop_listener()
        assert first.wait(10) == 0
    finally:
        if first.poll() is None:
            first.kill()
    assert not events.listener_state_path().exists()


def test_install_registers_tasks_that_task_scheduler_runs(data_root: Path) -> None:
    from jiuwenswarm.desktop_events import cli

    names = windows.task_names()
    suffix = events.instance_suffix()
    assert suffix and all(name.endswith(suffix) for name in names.values())
    try:
        assert cli.main(["--data-dir", str(data_root), "install", "--no-start"]) == 0
        assert all(windows.task_exists(name) for name in names.values())
        assert events.prompt_path("post-boot").with_name("post-boot.md.sample").is_file()

        # Task Scheduler itself reports the restart-on-crash policy back for the listener
        # task (not the post-update task, which does not opt in): proof the real task it
        # registered, not just the XML this process generated, carries the policy.
        listener_xml = windows._schtasks("/Query", "/TN", names["listener"], "/XML").stdout
        assert "<RestartOnFailure>" in listener_xml
        assert "<Interval>PT1M</Interval>" in listener_xml
        assert "<Count>3</Count>" in listener_xml
        update_xml = windows._schtasks("/Query", "/TN", names["post-update"], "/XML").stdout
        assert "<RestartOnFailure>" not in update_xml
        # install's default cpu-threshold reached the actual registered task's command line.
        assert "--cpu-threshold" in listener_xml

        # At sign-in Task Scheduler starts the listener task; run it on demand instead.
        assert windows._schtasks("/Run", "/TN", names["listener"]).returncode == 0
        assert _wait_for_state(present=True) is not None
        assert "post-boot|" in _wait_for(["post-boot|"])

        # The post-update task's own action, with the title its event trigger would pass.
        assert windows._schtasks("/Run", "/TN", names["post-update"]).returncode == 0
        assert _wait_until_prefix("post-update|")
    finally:
        assert cli.main(["--data-dir", str(data_root), "uninstall"]) == 0
    assert not any(windows.task_exists(name) for name in names.values())
    assert _wait_for_state(present=False) is None


def _wait_until_prefix(prefix: str, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(line.startswith(prefix) for line in _fired()):
            return True
        time.sleep(0.2)
    return False
