# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The macOS side of desktop events: a run-loop listener and two LaunchAgents.

The listener is one process on a CoreFoundation run loop, fed by the system's own
notifications rather than a poll, for everything that has one:

- the power source and battery level: IOKit ``IOPSNotificationCreateRunLoopSource``;
- sleep and wake: IOKit ``IORegisterForSystemPower``;
- lock and unlock, light and dark: distributed notifications;
- the network: SystemConfiguration reachability;
- USB devices: IOKit matching notifications on ``IOUSBHostDevice``;
- drives: a kqueue on ``/Volumes``.

CPU load has no such notification, so ``cpu-high`` is a genuine poll, on its own background
thread (see ``Listener._poll_cpu``), using ``psutil`` rather than ctypes.

Everything else is reached through ctypes, so no extra package is needed and none of it asks
for a privacy permission. Sign-in and macOS updates are left to launchd: one LaunchAgent
starts the listener at login (which fires ``post-boot``), another watches
``/Library/Receipts/InstallHistory.plist`` and fires ``post-update`` for each new macOS update.
"""

from __future__ import annotations

import base64
import ctypes
import datetime as dt
import html
import json
import os
import plistlib
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from jiuwenswarm.common.i18n import t
from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.desktop_events import events
from jiuwenswarm.desktop_events.registry import EventSource, sources_for
from jiuwenswarm.desktop_events.tracker import DEFAULT_BATTERY_THRESHOLD, DEFAULT_CPU_THRESHOLD, EventTracker

LABEL_PREFIX = "com.jiuwenswarm.desktop-events"
INSTALL_HISTORY = Path("/Library/Receipts/InstallHistory.plist")
VOLUMES = Path("/Volumes")

# IOKit power messages (IOMessage.h).
IO_MESSAGE_CAN_SYSTEM_SLEEP = 0xE0000270
IO_MESSAGE_SYSTEM_WILL_SLEEP = 0xE0000280
IO_MESSAGE_SYSTEM_HAS_POWERED_ON = 0xE0000300

# SCNetworkReachabilityFlags.
REACHABLE = 1 << 1
CONNECTION_REQUIRED = 1 << 2

NETWORK_SETTLE_SECONDS = 3.0
_UTF8 = 0x08000100
_CF_NUMBER_INT = 9
_DELIVER_IMMEDIATELY = 4


# --- decisions without the OS, so they can be tested anywhere ----------------------------

def network_level(flags: int) -> str:
    """Reachability says whether a route exists, not whether the internet answers."""
    if flags & REACHABLE and not flags & CONNECTION_REQUIRED:
        return "internet"
    return "none"


def battery_percent(current: int, maximum: int) -> int | None:
    if maximum <= 0:
        return None
    return round(current * 100 / maximum)


def volume_changes(before: set[str], after: set[str]) -> tuple[list[str], list[str]]:
    """Added and removed volume names; hidden entries are not volumes."""
    added = sorted(name for name in after - before if not name.startswith("."))
    removed = sorted(name for name in before - after if not name.startswith("."))
    return added, removed


def new_system_updates(history: list[dict], since: dt.datetime | None) -> tuple[list[str], dt.datetime | None]:
    """Titles of macOS updates installed after ``since``, and the newest install date seen.

    InstallHistory.plist lists every install: App Store apps (``appstoreagent``), packages
    (``installer``) and system updates (``softwareupdated``). Only the last are updates in
    the sense of Omarchy's post-update.
    """
    newest = since
    titles: list[str] = []
    for entry in history:
        date = entry.get("date")
        if not isinstance(date, dt.datetime):
            continue
        if newest is None or date > newest:
            newest = date
        if since is not None and date <= since:
            continue
        if entry.get("processName") != "softwareupdated":
            continue
        title = f"{entry.get('displayName', '')} {entry.get('displayVersion', '')}".strip()
        if title:
            titles.append(title)
    if since is None:
        # The first look only records where the history stands.
        return [], newest
    return titles, newest


# --- LaunchAgents ------------------------------------------------------------------------

def task_names() -> dict[str, str]:
    suffix = events.instance_suffix()
    return {
        "listener": f"{LABEL_PREFIX}.listener{suffix}",
        "post-update": f"{LABEL_PREFIX}.post-update{suffix}",
    }


def plist_path(label: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"


def _agent(label: str, arguments: list[str], extra: dict) -> bytes:
    log = events.log_dir() / f"launchd-{label.rsplit('.', 1)[-1]}.log"
    body = {
        "Label": label,
        "ProgramArguments": events.module_command(*arguments),
        "WorkingDirectory": str(get_user_workspace_dir()),
        # launchd starts jobs with a bare PATH; hooks expect the user's tools.
        "EnvironmentVariables": {"PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "ProcessType": "Interactive",
        **extra,
    }
    return plistlib.dumps(body)


def listener_plist(battery_threshold: int, cpu_threshold: int = DEFAULT_CPU_THRESHOLD) -> bytes:
    return _agent(
        task_names()["listener"],
        [
            "listen", "--boot",
            "--battery-threshold", str(battery_threshold),
            "--cpu-threshold", str(cpu_threshold),
        ],
        {
            "RunAtLoad": True,
            # "Crashed" only matches crash-type signals (SIGILL/SIGSEGV/...), never SIGTERM --
            # unlike "SuccessfulExit", whose behavior on a signal-terminated process (how
            # ``stop_listener()`` ends this one, see ``listen()`` below) launchd's own docs
            # leave unspecified. ThrottleInterval avoids a tight restart loop on a repeat crash.
            "KeepAlive": {"Crashed": True},
            "ThrottleInterval": 60,
        },
    )


def update_plist() -> bytes:
    return _agent(
        task_names()["post-update"],
        ["check-updates"],
        {"WatchPaths": [str(INSTALL_HISTORY)]},
    )


def _launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, check=False)


def _domain() -> str:
    return f"gui/{os.getuid()}"


def register_tasks(
    battery_threshold: int = DEFAULT_BATTERY_THRESHOLD, cpu_threshold: int = DEFAULT_CPU_THRESHOLD,
) -> dict[str, str]:
    names = task_names()
    listener_body = listener_plist(battery_threshold, cpu_threshold)
    for key, body in (("listener", listener_body), ("post-update", update_plist())):
        path = plist_path(names[key])
        path.parent.mkdir(parents=True, exist_ok=True)
        events.log_dir().mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    # The update watcher is loaded now; the listener agent is loaded by launchd at the next
    # login, since loading it now would run it with --boot.
    update = plist_path(names["post-update"])
    _launchctl("bootout", _domain(), str(update))
    result = _launchctl("bootstrap", _domain(), str(update))
    if result.returncode != 0:
        raise RuntimeError(f"launchctl could not load {update}: {(result.stderr or result.stdout).strip()}")
    check_updates()  # records where the install history stands, firing nothing
    return names


def task_exists(name: str) -> bool:
    return plist_path(name).is_file()


def delete_tasks() -> list[str]:
    deleted = []
    for name in task_names().values():
        path = plist_path(name)
        _launchctl("bootout", f"{_domain()}/{name}")
        if path.exists():
            path.unlink()
            deleted.append(name)
    return deleted


def _update_state_path() -> Path:
    return get_user_workspace_dir() / "run" / "desktop-events-updates.json"


def check_updates() -> int:
    """What the update LaunchAgent runs: fire post-update for each new macOS update."""
    try:
        with open(INSTALL_HISTORY, "rb") as handle:
            history = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException):
        return 0
    state_path = _update_state_path()
    since = None
    try:
        since = dt.datetime.fromisoformat(json.loads(state_path.read_text(encoding="utf-8"))["since"])
    except (OSError, ValueError, KeyError):
        pass
    titles, newest = new_system_updates(history if isinstance(history, list) else [], since)
    if newest is not None:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({"since": newest.isoformat()}), encoding="utf-8")
    for title in titles:
        events.fire("post-update", title)
    return 0


# --- the listener --------------------------------------------------------------------------

def _framework(name: str) -> ctypes.CDLL:
    return ctypes.CDLL(f"/System/Library/Frameworks/{name}.framework/{name}")


class Listener:
    """The run-loop listener. ``spawn(event, argument)`` is called for each event."""

    def __init__(
        self,
        spawn: Callable[[str, str], object] = events.fire_in_background,
        battery_threshold: int = DEFAULT_BATTERY_THRESHOLD,
        cpu_threshold: int = DEFAULT_CPU_THRESHOLD,
    ) -> None:
        self.spawn = spawn
        self.tracker = EventTracker(battery_threshold, cpu_threshold)
        self.sources: list[str] = []
        self._lock = threading.Lock()
        self._keep: list[object] = []  # callbacks and buffers C holds pointers to
        self._network_timer: threading.Timer | None = None
        self._network_flags: int | None = None
        self._custom_sources: list[EventSource] = []
        self._last_cpu_processes: list[tuple[int, str, float]] = []
        self._load()

    def _load(self) -> None:
        c = ctypes
        cf = self.cf = _framework("CoreFoundation")
        io = self.io = _framework("IOKit")
        sc = self.sc = _framework("SystemConfiguration")
        vp, u32 = c.c_void_p, c.c_uint32

        cf.CFStringCreateWithCString.argtypes = [vp, c.c_char_p, u32]
        cf.CFStringCreateWithCString.restype = vp
        cf.CFStringGetCString.argtypes = [vp, c.c_char_p, c.c_long, u32]
        cf.CFStringGetCString.restype = c.c_bool
        cf.CFRelease.argtypes = [vp]
        cf.CFRunLoopGetCurrent.restype = vp
        cf.CFRunLoopAddSource.argtypes = [vp, vp, vp]
        cf.CFRunLoopStop.argtypes = [vp]
        cf.CFArrayGetCount.argtypes = [vp]
        cf.CFArrayGetCount.restype = c.c_long
        cf.CFArrayGetValueAtIndex.argtypes = [vp, c.c_long]
        cf.CFArrayGetValueAtIndex.restype = vp
        cf.CFDictionaryGetValue.argtypes = [vp, vp]
        cf.CFDictionaryGetValue.restype = vp
        cf.CFNumberGetValue.argtypes = [vp, c.c_long, vp]
        cf.CFNumberGetValue.restype = c.c_bool
        cf.CFNotificationCenterGetDistributedCenter.restype = vp
        self.NotificationCallback = c.CFUNCTYPE(None, vp, vp, vp, vp, vp)
        cf.CFNotificationCenterAddObserver.argtypes = [vp, vp, self.NotificationCallback, vp, vp, c.c_long]
        self.default_mode = vp.in_dll(cf, "kCFRunLoopDefaultMode").value

        self.PowerSourceCallback = c.CFUNCTYPE(None, vp)
        io.IOPSNotificationCreateRunLoopSource.argtypes = [self.PowerSourceCallback, vp]
        io.IOPSNotificationCreateRunLoopSource.restype = vp
        io.IOPSCopyPowerSourcesInfo.restype = vp
        io.IOPSGetProvidingPowerSourceType.argtypes = [vp]
        io.IOPSGetProvidingPowerSourceType.restype = vp
        io.IOPSCopyPowerSourcesList.argtypes = [vp]
        io.IOPSCopyPowerSourcesList.restype = vp
        io.IOPSGetPowerSourceDescription.argtypes = [vp, vp]
        io.IOPSGetPowerSourceDescription.restype = vp
        self.PowerCallback = c.CFUNCTYPE(None, vp, u32, u32, vp)
        io.IORegisterForSystemPower.argtypes = [vp, c.POINTER(vp), self.PowerCallback, c.POINTER(u32)]
        io.IORegisterForSystemPower.restype = u32
        io.IOAllowPowerChange.argtypes = [u32, c.c_long]
        io.IONotificationPortCreate.argtypes = [u32]
        io.IONotificationPortCreate.restype = vp
        io.IONotificationPortGetRunLoopSource.argtypes = [vp]
        io.IONotificationPortGetRunLoopSource.restype = vp
        io.IOServiceMatching.argtypes = [c.c_char_p]
        io.IOServiceMatching.restype = vp
        self.MatchingCallback = c.CFUNCTYPE(None, vp, u32)
        io.IOServiceAddMatchingNotification.argtypes = [vp, c.c_char_p, vp, self.MatchingCallback, vp, c.POINTER(u32)]
        io.IOServiceAddMatchingNotification.restype = c.c_int
        io.IOIteratorNext.argtypes = [u32]
        io.IOIteratorNext.restype = u32
        io.IORegistryEntryGetName.argtypes = [u32, c.c_char_p]
        io.IORegistryEntryGetName.restype = c.c_int
        io.IOObjectRelease.argtypes = [u32]

        self.ReachabilityCallback = c.CFUNCTYPE(None, vp, u32, vp)
        sc.SCNetworkReachabilityCreateWithAddress.argtypes = [vp, vp]
        sc.SCNetworkReachabilityCreateWithAddress.restype = vp
        sc.SCNetworkReachabilitySetCallback.argtypes = [vp, self.ReachabilityCallback, vp]
        sc.SCNetworkReachabilitySetCallback.restype = c.c_bool
        sc.SCNetworkReachabilityScheduleWithRunLoop.argtypes = [vp, vp, vp]
        sc.SCNetworkReachabilityScheduleWithRunLoop.restype = c.c_bool
        sc.SCNetworkReachabilityGetFlags.argtypes = [vp, c.POINTER(u32)]
        sc.SCNetworkReachabilityGetFlags.restype = c.c_bool

    # helpers

    def _cfstr(self, text: str) -> int:
        return self.cf.CFStringCreateWithCString(None, text.encode("utf-8"), _UTF8)

    def _pystr(self, ref: int | None) -> str:
        if not ref:
            return ""
        buffer = ctypes.create_string_buffer(256)
        if not self.cf.CFStringGetCString(ref, buffer, len(buffer), _UTF8):
            return ""
        return buffer.value.decode("utf-8", "replace")

    def _int(self, dictionary: int, key: str) -> int | None:
        name = self._cfstr(key)
        try:
            number = self.cf.CFDictionaryGetValue(dictionary, name)
        finally:
            self.cf.CFRelease(name)
        if not number:
            return None
        value = ctypes.c_int()
        if not self.cf.CFNumberGetValue(number, _CF_NUMBER_INT, ctypes.byref(value)):
            return None
        return value.value

    def _emit(self, fired: list[tuple[str, str]]) -> None:
        for event, argument in fired:
            events.log_line(f"listener: {event}" + (f" {argument}" if argument else ""))
            if event == "power-changed":
                # show_power_changed() shells out and can take a moment; this runs on the
                # run loop's own thread, so it must not block here.
                threading.Thread(target=show_power_changed, args=(argument,), daemon=True).start()
            elif event == "cpu-high":
                threading.Thread(
                    target=show_cpu_high, args=(argument, self._last_cpu_processes), daemon=True,
                ).start()
            try:
                self.spawn(event, argument)
            except Exception as error:  # a failed spawn must not end the listener
                events.log_line(f"listener: could not fire {event}: {error}")

    def _emit_one(self, event: str, argument: str) -> None:
        self._emit([(event, argument)])

    def _track(self, decide: Callable[[], list[tuple[str, str]]]) -> None:
        with self._lock:
            fired = decide()
        self._emit(fired)

    def _guard(self, name: str, callback: Callable) -> Callable:
        """C calls these; an exception escaping one would end the process."""

        def guarded(*args):
            try:
                callback(*args)
            except Exception as error:
                events.log_line(f"listener: error in {name}: {error}")

        return guarded

    def _add_source(self, source: int) -> None:
        self.cf.CFRunLoopAddSource(self.run_loop, source, self.default_mode)

    # sources

    def _power_now(self) -> tuple[bool, int | None]:
        info = self.io.IOPSCopyPowerSourcesInfo()
        if not info:
            return False, None
        try:
            on_battery = self._pystr(self.io.IOPSGetProvidingPowerSourceType(info)) == "Battery Power"
            percent = None
            sources = self.io.IOPSCopyPowerSourcesList(info)
            if sources:
                try:
                    for index in range(self.cf.CFArrayGetCount(sources)):
                        description = self.io.IOPSGetPowerSourceDescription(
                            info, self.cf.CFArrayGetValueAtIndex(sources, index),
                        )
                        if not description:
                            continue
                        current = self._int(description, "Current Capacity")
                        maximum = self._int(description, "Max Capacity")
                        if current is not None and maximum is not None:
                            percent = battery_percent(current, maximum)
                            break
                finally:
                    self.cf.CFRelease(sources)
            return on_battery, percent
        finally:
            self.cf.CFRelease(info)

    def _on_power(self, _context=None) -> None:
        on_battery, percent = self._power_now()

        def decide():
            fired = []
            if percent is not None:
                fired += self.tracker.battery(percent)
            return fired + self.tracker.power_source(on_battery)

        self._track(decide)

    def _register_power(self) -> None:
        callback = self.PowerSourceCallback(self._guard("power", self._on_power))
        self._keep.append(callback)
        source = self.io.IOPSNotificationCreateRunLoopSource(callback, None)
        if source:
            self._add_source(source)
            self._on_power()  # the baseline; it fires only battery-low if already low
            self.sources.append("power")

    def _register_sleep(self) -> None:
        port = ctypes.c_void_p()
        notifier = ctypes.c_uint32()
        root = ctypes.c_uint32()

        def on_message(_refcon, _service, message, argument) -> None:
            if message == IO_MESSAGE_CAN_SYSTEM_SLEEP:
                self.io.IOAllowPowerChange(root.value, argument or 0)
            elif message == IO_MESSAGE_SYSTEM_WILL_SLEEP:
                self._emit([("suspend", "")])
                self.io.IOAllowPowerChange(root.value, argument or 0)
            elif message == IO_MESSAGE_SYSTEM_HAS_POWERED_ON:
                self._emit([("resume", "")])

        callback = self.PowerCallback(self._guard("sleep", on_message))
        self._keep += [callback, port, notifier, root]
        root.value = self.io.IORegisterForSystemPower(None, ctypes.byref(port), callback, ctypes.byref(notifier))
        if root.value:
            self._add_source(self.io.IONotificationPortGetRunLoopSource(port))
            self.sources.append("sleep")

    def _observe(self, notification: str, handler: Callable[[], None]) -> None:
        callback = self.NotificationCallback(self._guard(notification, lambda *_: handler()))
        name = self._cfstr(notification)
        self._keep += [callback, name]
        self.cf.CFNotificationCenterAddObserver(
            self.cf.CFNotificationCenterGetDistributedCenter(), None, callback, name, None, _DELIVER_IMMEDIATELY,
        )

    def _register_session(self) -> None:
        self._observe("com.apple.screenIsLocked", lambda: self._emit([("lock", "")]))
        self._observe("com.apple.screenIsUnlocked", lambda: self._emit([("unlock", "")]))
        self.sources.append("lock")
        self.tracker.theme(read_light_theme())
        self._observe(
            "AppleInterfaceThemeChangedNotification",
            lambda: self._track(lambda: self.tracker.theme(read_light_theme())),
        )
        self.sources.append("theme")

    def _register_network(self) -> None:
        # struct sockaddr_in for 0.0.0.0: sin_len, sin_family=AF_INET, port, addr, zero.
        address = (ctypes.c_uint8 * 16)(16, 2)
        target = self.sc.SCNetworkReachabilityCreateWithAddress(None, address)
        if not target:
            return

        def changed(_target, flags, _info) -> None:
            # Interfaces flap while a connection comes up; report the level once it settles.
            with self._lock:
                self._network_flags = flags
                if self._network_timer is not None:
                    self._network_timer.cancel()
                self._network_timer = threading.Timer(NETWORK_SETTLE_SECONDS, self._network_settled)
                self._network_timer.daemon = True
                self._network_timer.start()

        callback = self.ReachabilityCallback(self._guard("network", changed))
        self._keep += [callback, address]
        flags = ctypes.c_uint32()
        if self.sc.SCNetworkReachabilityGetFlags(target, ctypes.byref(flags)):
            self.tracker.network(network_level(flags.value))
        if self.sc.SCNetworkReachabilitySetCallback(target, callback, None) and \
                self.sc.SCNetworkReachabilityScheduleWithRunLoop(target, self.run_loop, self.default_mode):
            self.sources.append("network")

    def _network_settled(self) -> None:
        with self._lock:
            flags = self._network_flags
            fired = self.tracker.network(network_level(flags)) if flags is not None else []
        self._emit(fired)

    def _register_usb(self) -> None:
        port = self.io.IONotificationPortCreate(0)
        if not port:
            return
        self._add_source(self.io.IONotificationPortGetRunLoopSource(port))
        for kind, added in ((b"IOServiceFirstMatch", True), (b"IOServiceTerminate", False)):
            iterator = ctypes.c_uint32()

            def drained(_refcon, it, added=added, report=True) -> None:
                name = ctypes.create_string_buffer(128)
                while service := self.io.IOIteratorNext(it):
                    self.io.IORegistryEntryGetName(service, name)
                    self.io.IOObjectRelease(service)
                    if report:
                        label = name.value.decode("utf-8", "replace")
                        self._track(lambda label=label: self.tracker.device(added, f"USB {label}", time.monotonic()))

            callback = self.MatchingCallback(self._guard("usb", drained))
            self._keep += [callback, iterator]
            matching = self.io.IOServiceMatching(b"IOUSBHostDevice")
            if self.io.IOServiceAddMatchingNotification(port, kind, matching, callback, None, ctypes.byref(iterator)) == 0:
                # Arms the notification; the devices already present are not news.
                drained(None, iterator.value, report=False)
        self.sources.append("usb")

    def _watch_volumes(self) -> None:
        fd = os.open(VOLUMES, getattr(os, "O_EVTONLY", 0x8000))
        queue = select.kqueue()
        queue.control([select.kevent(
            fd, filter=select.KQ_FILTER_VNODE,
            flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR, fflags=select.KQ_NOTE_WRITE,
        )], 0)
        known = set(os.listdir(VOLUMES))
        while True:
            queue.control(None, 1, None)
            now = set(os.listdir(VOLUMES))
            added, removed = volume_changes(known, now)
            known = now
            for name in added:
                self._track(lambda name=name: self.tracker.device(True, str(VOLUMES / name), time.monotonic()))
            for name in removed:
                self._track(lambda name=name: self.tracker.device(False, str(VOLUMES / name), time.monotonic()))

    def _register_volumes(self) -> None:
        if VOLUMES.is_dir():
            threading.Thread(target=self._guard("volumes", self._watch_volumes), daemon=True).start()
            self.sources.append("volumes")

    def _register_custom_sources(self) -> None:
        for source in sources_for("darwin"):
            try:
                source.start(self._emit_one)
            except Exception as error:  # one source's failure must not cost the rest
                events.log_line(f"listener: custom source {source.name} failed to start: {error}")
                continue
            self._custom_sources.append(source)
            self.sources.append(source.name)

    def _register_cpu_poll(self) -> None:
        threading.Thread(target=self._guard("cpu", self._poll_cpu), daemon=True).start()
        self.sources.append("cpu")

    def _poll_cpu(self) -> None:
        events.top_cpu_processes()  # discard: primes each process's cpu_percent() baseline
        while True:
            percent, processes = events.sample_cpu()
            self._last_cpu_processes = processes
            self._emit(self.tracker.cpu(percent))

    def create(self) -> None:
        self.run_loop = self.cf.CFRunLoopGetCurrent()
        for register in (
            self._register_power, self._register_sleep, self._register_session,
            self._register_network, self._register_usb, self._register_volumes,
            self._register_custom_sources, self._register_cpu_poll,
        ):
            try:
                register()
            except Exception as error:  # one missing source must not cost the rest
                events.log_line(f"listener: {register.__name__.removeprefix('_register_')} unavailable: {error}")

    def run(self) -> None:
        self.cf.CFRunLoopRun()

    def close(self) -> None:
        for source in reversed(self._custom_sources):
            try:
                source.stop()
            except Exception as error:
                events.log_line(f"listener: custom source {source.name} failed to stop: {error}")
        self._custom_sources.clear()
        self.cf.CFRunLoopStop(self.run_loop)


def read_light_theme() -> bool:
    """``AppleInterfaceStyle`` is ``Dark`` in dark mode and absent in light mode."""
    result = subprocess.run(
        ["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, text=True, check=False,
    )
    return not (result.returncode == 0 and result.stdout.strip() == "Dark")


# --- notifications -----------------------------------------------------------------------

def applescript_string(text: str) -> str:
    """``text`` as one double-quoted AppleScript string literal, backslash/quote escaped."""
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


NOTIFICATION_ICON_PATH = Path(__file__).parent / "assets" / "bee-flying.png"
NOTIFICATION_DIALOG_SECONDS = 30


def notification_script(title: str, body: str, icon: Path | None = NOTIFICATION_ICON_PATH) -> str:
    """The AppleScript for one notification dialog: ``title``/``body``, the bee icon when it
    exists, a single OK button, and closing itself after ``NOTIFICATION_DIALOG_SECONDS``."""
    icon_clause = f"with icon (POSIX file {applescript_string(str(icon))}) " if icon and icon.is_file() else ""
    return (
        f"display dialog {applescript_string(body)} with title {applescript_string(title)} "
        f'{icon_clause}buttons {{"OK"}} default button "OK" giving up after {NOTIFICATION_DIALOG_SECONDS}'
    )


def show_notification(title: str, body: str) -> bool:
    """A dialog via ``osascript``, not a Notification Center banner; True once launched, best-effort.

    ``display notification`` posts as Script Editor, which macOS silently drops (still exiting
    0) unless the user has granted Script Editor notification permission, and it never even
    appears in System Settings until it asks. ``display dialog`` needs no permission. The
    dialog runs detached so the caller is not held up while it is on screen.
    """
    try:
        subprocess.Popen(
            ["osascript", "-e", notification_script(title, body)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as error:
        events.log_line(f"notify: dialog failed: {error}")
        return False
    return True


MASCOT_SCRIPT_PATH = Path(__file__).parent / "assets" / "mascot_popup.js"
MASCOT_PAGE_TEMPLATE_PATH = Path(__file__).parent / "assets" / "mascot_popup.html"
MASCOT_IMAGE_PATH = Path(__file__).parent / "assets" / "bee-flying.webp"
MASCOT_POPUP_SIZE = (470, 280)
MASCOT_POPUP_SECONDS = 20
MASCOT_STARTUP_SECONDS = 3.0
ACTIVITY_MONITOR_PATH = "/System/Applications/Utilities/Activity Monitor.app"
BATTERY_SETTINGS_URL = "x-apple.systempreferences:com.apple.Battery-Settings.extension"
POWER_SAVING_EVENT = "power-saving"


def agent_action(event: str, argument: str = "") -> str:
    """A popup button target that fires desktop ``event`` (its hooks and its JiuwenSwarm
    prompt) with ``argument`` when clicked, instead of opening an app or a URL."""
    return f"event:{event}:{argument}" if argument else f"event:{event}"


def _buttons(action_label: str, action_target: str, actions: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    first = [(action_label, action_target)] if action_label else []
    return first + [(label, target) for label, target in actions if label]


def mascot_page(
    title: str, body: str, action_label: str = "", seconds: int = MASCOT_POPUP_SECONDS,
    *, actions: Sequence[tuple[str, str]] = (),
) -> str:
    """The mascot popup page: ``assets/mascot_popup.html`` with the escaped ``title``, one
    line of ``body`` per row (the first one emphasized), the buttons (``action_label`` first,
    then each ``(label, target)`` in ``actions``; one that fires an event via
    ``agent_action`` is highlighted), and the bee inlined as a data URI so the page needs no
    other file."""
    lines = body.splitlines() or [""]
    rows = [f'<div class="lead">{html.escape(lines[0])}</div>']
    rows += [f'<div class="row">{html.escape(line)}</div>' for line in lines[1:]]
    bee = base64.b64encode(MASCOT_IMAGE_PATH.read_bytes()).decode("ascii")
    template = MASCOT_PAGE_TEMPLATE_PATH.read_text(encoding="utf-8")
    return (
        template.replace("{{BEE_SRC}}", f"data:image/webp;base64,{bee}")
        .replace("{{TITLE}}", html.escape(title))
        .replace("{{BODY}}", "".join(rows))
        .replace("{{ACTIONS}}", "".join(
            f'<button class="action{" agent" if target.startswith("event:") else ""}" data-index="{index}">'
            f"{html.escape(label)}</button>"
            for index, (label, target) in enumerate(_buttons(action_label, "", actions))
        ))
        .replace("{{SECONDS}}", str(int(seconds)))
    )


def dismiss_mascot_popups() -> None:
    """Close any mascot popup still on screen, so a newer one takes its place instead of
    stacking on top of it in the same corner."""
    subprocess.run(["pkill", "-f", str(MASCOT_SCRIPT_PATH)], capture_output=True, check=False)


def show_mascot_notification(
    title: str, body: str, action_label: str = "", action_target: str = "",
    *, actions: Sequence[tuple[str, str]] = (),
) -> bool:
    """The bee mascot flies in from the bottom-right corner and pops up a card with ``title``
    and ``body``; True once it is on screen, best-effort.

    Runs ``mascot_popup.js`` under ``osascript -l JavaScript`` (a transparent WebKit panel,
    no extra dependency) and waits only ``MASCOT_STARTUP_SECONDS`` to catch a failure to
    start; the popup then closes itself after ``MASCOT_POPUP_SECONDS``. A popup still on
    screen is replaced. ``action_label`` adds a button that opens ``action_target``: an app
    bundle path, a URL such as ``x-apple.systempreferences:...``, or ``agent_action(...)``
    to fire a desktop event; ``actions`` adds more ``(label, target)`` buttons after it. The
    temporary page file is deleted by the script once loaded, or here when the script never
    ran.
    """
    dismiss_mascot_popups()
    try:
        buttons = _buttons(action_label, action_target, actions)
        page = mascot_page(title, body, actions=buttons)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", prefix="jiuwenswarm-mascot-", suffix=".html", delete=False,
        ) as handle:
            handle.write(page)
        width, height = MASCOT_POPUP_SIZE
        process = subprocess.Popen(
            [
                "osascript", "-l", "JavaScript", str(MASCOT_SCRIPT_PATH), handle.name,
                str(width), str(height), str(MASCOT_POPUP_SECONDS + 10), sys.executable,
                *(target for _label, target in buttons),
            ],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as error:
        events.log_line(f"notify: mascot popup failed: {error}")
        return False
    try:
        returncode = process.wait(MASCOT_STARTUP_SECONDS)
    except subprocess.TimeoutExpired:
        return True  # still on screen: it started
    if returncode == 0:
        return True
    detail = process.stderr.read().decode("utf-8", "replace").strip() if process.stderr else ""
    Path(handle.name).unlink(missing_ok=True)
    events.log_line(f"notify: mascot popup failed ({returncode}): {detail}")
    return False


def cpu_high_message(percent: str, processes: list[tuple[int, str, float]], language: str) -> tuple[str, str]:
    """The mascot's ``(title, body)`` for ``cpu-high`` in ``language``: the bee speaking in
    the first person ("I'm running out of CPU..."), then one line per process."""
    lines = [t("desktop_events.cpu_high.lead", language=language, percent=percent)]
    if processes:
        lines.append(t("desktop_events.cpu_high.apps_intro", language=language))
        lines += [f"{name} (PID {pid}): {usage:.0f}%" for pid, name, usage in processes]
    return t("desktop_events.cpu_high.title", language=language), "\n".join(lines)


def show_cpu_high(percent: str, processes: list[tuple[int, str, float]]) -> None:
    """The macOS ``cpu-high`` alert: the mascot popup, in ``events.notification_language()``,
    with the overall percentage and the processes measured by the same poll, and a button
    that opens Activity Monitor; a plain dialog when the popup cannot be shown."""
    language = events.notification_language()
    title, body = cpu_high_message(percent, processes, language)
    if not show_mascot_notification(
        title, body,
        action_label=t("desktop_events.cpu_high.open_activity_monitor", language=language),
        action_target=ACTIVITY_MONITOR_PATH,
    ):
        show_notification(title, body)



def show_power_changed(argument: str) -> None:
    """The macOS ``power-changed`` alert.

    On unplugging (``argument == "battery"``): the mascot popup, in
    ``events.notification_language()``, with a button that opens Battery settings and a
    "Power saving" one that fires ``power-saving`` (argument: the language) for the agent;
    a plain dialog when the popup cannot be shown. On plugging back in (``"ac"``): no popup,
    but a brightness that ``dim_screen`` lowered is put back (``restore_brightness``).
    """
    if argument == "ac":
        try:
            restored = restore_brightness()
        except OSError as error:
            events.log_line(f"power-changed: could not restore the brightness: {error}")
        else:
            if restored is not None:
                events.log_line(f"power-changed: brightness restored to {round(restored * 100)}%")
        return
    if argument != "battery":
        return
    language = events.notification_language()
    title, body = events.unplug_notification(language)
    if not show_mascot_notification(
        title, body,
        action_label=t("desktop_events.unplugged.battery_settings", language=language),
        action_target=BATTERY_SETTINGS_URL,
        actions=[
            (t("desktop_events.unplugged.power_saving", language=language), agent_action(POWER_SAVING_EVENT, language)),
        ],
    ):
        show_notification(title, body)


# --- screen brightness -------------------------------------------------------------------

DISPLAY_SERVICES_PATH = "/System/Library/PrivateFrameworks/DisplayServices.framework/DisplayServices"
MIN_DIM_BRIGHTNESS = 0.10


def _display_services():
    """DisplayServices (no permission needed) and the main display's id."""
    services = ctypes.cdll.LoadLibrary(DISPLAY_SERVICES_PATH)
    services.DisplayServicesGetBrightness.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)]
    services.DisplayServicesGetBrightness.restype = ctypes.c_int
    services.DisplayServicesSetBrightness.argtypes = [ctypes.c_uint32, ctypes.c_float]
    services.DisplayServicesSetBrightness.restype = ctypes.c_int
    graphics = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    graphics.CGMainDisplayID.restype = ctypes.c_uint32
    return services, graphics.CGMainDisplayID()


def get_brightness() -> float:
    """The main display's brightness, 0.0 to 1.0.

    Raises:
        OSError: the display does not report a brightness (an external monitor, say).
    """
    services, display = _display_services()
    level = ctypes.c_float()
    status = services.DisplayServicesGetBrightness(display, ctypes.byref(level))
    if status != 0:
        raise OSError(f"cannot read the display brightness (status {status})")
    return float(level.value)


def set_brightness(level: float) -> float:
    """Set the main display's brightness, clamped to 0.0..1.0; returns the level set.

    Raises:
        OSError: the display's brightness cannot be set.
    """
    level = min(max(level, 0.0), 1.0)
    services, display = _display_services()
    status = services.DisplayServicesSetBrightness(display, ctypes.c_float(level))
    if status != 0:
        raise OSError(f"cannot set the display brightness (status {status})")
    return level


def _saved_brightness_path() -> Path:
    # Machine state, not user data: which brightness this Mac had before power saving.
    return get_user_workspace_dir() / "run" / "desktop-events-brightness.json"


def dim_screen(points: float) -> tuple[float, float]:
    """Lower the brightness by ``points`` (0.0 to 1.0), not below ``MIN_DIM_BRIGHTNESS``,
    and remember the level from before, unless one is already remembered (dimming twice
    still restores the original). Returns ``(before, after)``.

    Raises:
        OSError: the brightness cannot be read or set.
    """
    before = get_brightness()
    after = set_brightness(min(before, max(before - points, MIN_DIM_BRIGHTNESS)))
    path = _saved_brightness_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"brightness": before}), encoding="utf-8")
    return before, after


def restore_brightness() -> float | None:
    """Put back the brightness ``dim_screen`` remembered, then forget it; the level restored,
    or None when nothing was dimmed.

    Raises:
        OSError: the brightness cannot be set (the remembered level is kept for next time).
    """
    path = _saved_brightness_path()
    try:
        saved = float(json.loads(path.read_text(encoding="utf-8"))["brightness"])
    except (OSError, ValueError, KeyError, TypeError):
        path.unlink(missing_ok=True)
        return None
    level = set_brightness(saved)
    path.unlink(missing_ok=True)
    return level

# --- one listener per data root --------------------------------------------------------

def _lock_path() -> Path:
    return get_user_workspace_dir() / "run" / "desktop-events-listener.lock"


def acquire_single_instance():
    import fcntl

    path = _lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def read_state() -> dict | None:
    """The running listener's pid, or None when no listener is running."""
    try:
        state = json.loads(events.listener_state_path().read_text(encoding="utf-8"))
        pid = int(state["pid"])
        os.kill(pid, 0)
    except (OSError, ValueError, KeyError):
        return None
    command = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=False)
    if "desktop_events" not in command.stdout:
        return None  # the pid was reused by something else
    return state


def stop_listener(timeout: float = 5.0) -> bool:
    state = read_state()
    if state is None:
        return False
    os.kill(state["pid"], signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if read_state() is None:
            events.listener_state_path().unlink(missing_ok=True)
            return True
        time.sleep(0.1)
    return False


def listen(boot: bool, battery_threshold: int, cpu_threshold: int = DEFAULT_CPU_THRESHOLD) -> int:
    if sys.platform != "darwin":
        raise OSError("the macOS listener runs on macOS only")
    lock = acquire_single_instance()
    if lock is None:
        events.log_line("listener: already running")
        return 0
    # CFRunLoopRun never returns to Python on its own, so a Python handler would never run;
    # the default actions end the process, which is what stop and Ctrl+C mean.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    listener = Listener(battery_threshold=battery_threshold, cpu_threshold=cpu_threshold)
    listener.create()
    path = events.listener_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": os.getpid(), "sources": listener.sources}), encoding="utf-8")
    events.log_line(f"listener: started (pid {os.getpid()}), sources: {', '.join(listener.sources)}")
    if boot:
        listener._emit([("post-boot", "")])
    try:
        listener.run()
    finally:
        path.unlink(missing_ok=True)
        events.log_line("listener: stopped")
    return 0
