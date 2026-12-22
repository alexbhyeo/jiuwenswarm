# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Turning the desktop-events listener on and off, for the web settings switch 系统监控 (System monitoring).

On is the listener running now and starting again at sign-in; off is the listener stopped
and kept from starting at sign-in, so the switch stays true across a restart:

- macOS: the listener's LaunchAgent is enabled or disabled with ``launchctl enable/disable``
  (persistent), then started (``bootstrap`` + ``kickstart``) or stopped.
- Windows: the listener's Task Scheduler task is enabled or disabled
  (``schtasks /Change``), then the listener is started detached or stopped.

Other systems have no listener; ``set_listener_enabled`` raises there.
"""

from __future__ import annotations

import sys
import time

from jiuwenswarm.desktop_events import events

START_WAIT_SECONDS = 8.0


class ListenerControlError(RuntimeError):
    """The listener could not be turned on or off; the message says why."""


def supported() -> bool:
    return sys.platform in ("darwin", "win32")


def _backend():
    if sys.platform == "darwin":
        from jiuwenswarm.desktop_events import macos

        return macos
    if sys.platform == "win32":
        from jiuwenswarm.desktop_events import windows

        return windows
    return None


def listener_running() -> bool:
    """Whether the listener runs now (False where there is none)."""
    platform = _backend()
    if platform is None:
        return False
    try:
        return platform.read_state() is not None
    except OSError:
        return False


def listener_running_text() -> str:
    """``"true"``/``"false"`` for the settings panel, which carries switches as text;
    ``"false"`` when the check itself fails, so the panel still loads."""
    try:
        return "true" if listener_running() else "false"
    except Exception:  # noqa: BLE001
        return "false"


def available_text() -> str:
    """``"true"`` where the listener exists (macOS, Windows): the panel greys the switch out
    elsewhere."""
    return "true" if supported() else "false"


def system_monitor_values() -> dict[str, str]:
    """The 系统监控 page's other values, as text: the user's event and notification choices
    (``system_monitor_preferences``) and what the page lists with each default
    (``system_monitor_catalog``). Empty JSON when they cannot be read, so the panel still
    loads. Notifications follow the app language (Settings > General > Language)."""
    values = {"system_monitor_preferences": "{}", "system_monitor_catalog": "{}"}
    try:
        from jiuwenswarm.desktop_events import preferences

        values.update(
            system_monitor_preferences=preferences.current_text(),
            system_monitor_catalog=preferences.catalog_text(),
        )
    except Exception as error:  # noqa: BLE001
        events.log_line(f"settings: could not read the system monitoring settings: {error}")
    values.update(custom_event_values())
    return values


def custom_event_values() -> dict[str, str]:
    """The custom events section's values, as text: the definitions, each one's latest runs,
    and how apps call them (the launcher, repaired on the way). Empty JSON on failure."""
    try:
        from jiuwenswarm.desktop_events import custom_events

        return {
            "system_monitor_custom_events": custom_events.current_text(),
            "system_monitor_custom_runs": custom_events.runs_text(),
            "system_monitor_custom_call": custom_events.call_info_text(),
        }
    except Exception as error:  # noqa: BLE001
        events.log_line(f"settings: could not read the custom events: {error}")
        return {"system_monitor_custom_events": "[]", "system_monitor_custom_runs": "{}", "system_monitor_custom_call": "{}"}


def _wait_running(platform, timeout: float = START_WAIT_SECONDS) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if platform.read_state() is not None:
            return True
        time.sleep(0.25)
    return platform.read_state() is not None


def _macos_set(enabled: bool) -> None:
    from jiuwenswarm.desktop_events import macos

    label = macos.task_names()["listener"]
    target = f"{macos._domain()}/{label}"
    if enabled:
        path = macos.plist_path(label)
        if not path.is_file():
            # Never installed (or uninstalled): register the tasks as ``install`` does.
            macos.register_tasks()
        macos._launchctl("enable", target)
        macos._launchctl("bootstrap", macos._domain(), str(path))  # fails harmlessly when loaded
        if macos.read_state() is None:
            macos._launchctl("kickstart", target)
        if not _wait_running(macos):
            raise ListenerControlError("the desktop events listener did not start; see its log")
        return
    # Disable first: launchd then does not start it again at the next sign-in.
    macos._launchctl("disable", target)
    macos.stop_listener()
    macos._launchctl("bootout", target)
    if macos.read_state() is not None:
        raise ListenerControlError("the desktop events listener did not stop")


def _windows_set(enabled: bool) -> None:
    from jiuwenswarm.desktop_events import windows

    name = windows.task_names()["listener"]
    if enabled:
        if windows.task_exists(name):
            windows._schtasks("/Change", "/TN", name, "/ENABLE")
        if windows.read_state() is None:
            events.spawn_detached(events.module_command("listen"))
        if not _wait_running(windows):
            raise ListenerControlError("the desktop events listener did not start; see its log")
        return
    if windows.task_exists(name):
        windows._schtasks("/Change", "/TN", name, "/DISABLE")
    windows.stop_listener()
    if windows.read_state() is not None:
        raise ListenerControlError("the desktop events listener did not stop")


def set_listener_enabled(enabled: bool) -> bool:
    """Turn the listener on (running, and at sign-in) or off (stopped, not at sign-in).

    Returns whether it runs afterwards.

    Raises:
        ListenerControlError: not macOS or Windows, or it did not start/stop.
    """
    if sys.platform == "darwin":
        _macos_set(bool(enabled))
    elif sys.platform == "win32":
        _windows_set(bool(enabled))
    else:
        raise ListenerControlError("system monitoring needs macOS or Windows")
    state = "on" if enabled else "off"
    events.log_line(f"listener: turned {state} from the settings switch")
    return listener_running()
