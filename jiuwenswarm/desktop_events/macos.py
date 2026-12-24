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
from dataclasses import dataclass
from pathlib import Path

import psutil

from jiuwenswarm.common.i18n import t
from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.desktop_events import code_watch, events, preferences, stocks
from jiuwenswarm.desktop_events.registry import EventSource, sources_for
from jiuwenswarm.desktop_events.tracker import DEFAULT_BATTERY_THRESHOLD, DEFAULT_CPU_THRESHOLD, EventTracker

LABEL_PREFIX = "com.jiuwenswarm.desktop-events"
# The socket the retired desktop agent listened on (``<root>/run/``).
RETIRED_AGENT_SOCKET = "desktop-events-agent.sock"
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


def retired_agent_label() -> str:
    """The LaunchAgent of the always-on desktop agent, which event prompts no longer use:
    they go through the Gateway, or a new jiuwenswarm-process when it is not running."""
    return f"{LABEL_PREFIX}.agent{events.instance_suffix()}"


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
    retire_desktop_agent()
    return names


def retire_desktop_agent() -> bool:
    """Unload and delete the retired desktop agent's LaunchAgent, and its socket, where an
    earlier install left them; True when there was something to remove."""
    label = retired_agent_label()
    path = plist_path(label)
    socket_path = get_user_workspace_dir() / "run" / RETIRED_AGENT_SOCKET
    loaded = _launchctl("bootout", f"{_domain()}/{label}").returncode == 0
    found = path.exists() or socket_path.exists()
    for leftover in (path, socket_path):
        try:
            leftover.unlink()
        except FileNotFoundError:
            pass
    return loaded or found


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
    if retire_desktop_agent():
        deleted.append(retired_agent_label())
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
        self._watched_pid: int | None = None
        self._app_executables: dict[str, str] = {}
        self._stock_watcher: stocks.StockWatcher | None = None
        self._stock_opened = False
        self._code_pid: int | None = None
        self._code_watcher: code_watch.CodeWatcher | None = None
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
            if not preferences.event_enabled(event):
                # Switched off on the settings page: no popup, hooks or prompt. A watch that
                # was already running still ends when the app closes.
                events.log_line(f"listener: {event} is turned off in settings")
                if event == stocks.CLOSED_EVENT:
                    self._stop_stock_watch()
                    self._stock_opened = False
                if event == code_watch.CLOSED_EVENT:
                    self._stop_code_watch()
                continue
            if event == stocks.OPENED_EVENT:
                # Fired once the user has logged in (_stock_logged_in), not when it starts.
                events.log_line("listener: the watched app started; waiting for the login")
                self._start_stock_watch()
                continue
            if event == stocks.CLOSED_EVENT and not self._stock_opened:
                events.log_line("listener: the watched app quit before the login")
                self._stop_stock_watch()
                continue
            events.log_line(f"listener: {event}" + (f" {argument}" if argument else ""))
            if event == "power-changed":
                # show_power_changed() shells out and can take a moment; this runs on the
                # run loop's own thread, so it must not block here.
                threading.Thread(target=show_power_changed, args=(argument,), daemon=True).start()
            elif event == "cpu-high":
                threading.Thread(
                    target=show_cpu_high, args=(argument, self._last_cpu_processes), daemon=True,
                ).start()
            elif event == stocks.CLOSED_EVENT:
                self._stop_stock_watch()
                self._stock_opened = False
                threading.Thread(target=show_stock_closed, args=(argument,), daemon=True).start()
            elif event == code_watch.OPENED_EVENT:
                self._start_code_watch()
            elif event == code_watch.CLOSED_EVENT:
                self._stop_code_watch()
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
            self._check_watched_app()
            self._check_code_app()

    def _check_code_app(self) -> None:
        """VS Code (code_watch.DEFAULT_APP unless set): opened or closed."""
        try:
            app = code_watch.watch_settings()["app"]
            if app not in self._app_executables:
                self._app_executables[app] = stocks.app_executable(app)
            self._code_pid = stocks.app_pid(app, self._app_executables[app])
        except Exception as error:  # noqa: BLE001 - the CPU poll must keep going
            events.log_line(f"listener: could not check the code editor: {error}")
            return
        language = events.notification_language()
        self._track(lambda: self.tracker.code_app(self._code_pid is not None, language))
        # Switched on in settings while VS Code was already open: its opening went by with the
        # check off, so start the watch now.
        if (self._code_pid is not None and self._code_watcher is None
                and preferences.event_enabled(code_watch.OPENED_EVENT)):
            events.log_line("listener: the code check was switched on while VS Code is open; starting it")
            self._start_code_watch()

    def _start_code_watch(self) -> None:
        self._stop_code_watch()
        if self._code_pid is None:
            return
        self._code_watcher = code_watch.CodeWatcher(
            self._code_pid, events.notification_language(),
            enabled=lambda: preferences.event_enabled(code_watch.OPENED_EVENT),
            no_permission=show_code_permission,
        ).start()

    def _stop_code_watch(self) -> None:
        if self._code_watcher is not None:
            self._code_watcher.stop()
            self._code_watcher = None

    def _check_watched_app(self) -> None:
        """The stock watch's trading app (stocks.DEFAULT_APP unless set): opened or closed."""
        try:
            app = stocks.watch_settings()["app"]
            if app not in self._app_executables:
                self._app_executables[app] = stocks.app_executable(app)
            self._watched_pid = stocks.app_pid(app, self._app_executables[app])
        except Exception as error:  # noqa: BLE001 - the CPU poll must keep going
            events.log_line(f"listener: could not check the watched app: {error}")
            return
        language = events.notification_language()
        self._track(lambda: self.tracker.watched_app(self._watched_pid is not None, language))
        # Switched on in settings while the app was already open: start the watch now (it
        # still waits for the login before stock-app-opened).
        if (self._watched_pid is not None and self._stock_watcher is None
                and preferences.event_enabled(stocks.OPENED_EVENT)):
            events.log_line("listener: the stock watch was switched on while the app is open; starting it")
            self._start_stock_watch()

    def _start_stock_watch(self) -> None:
        self._stop_stock_watch()
        if self._watched_pid is None:
            return
        self._stock_watcher = stocks.StockWatcher(
            self._watched_pid, events.notification_language(),
            ask=ask_watchlist, show_alerts=show_stock_alerts, tell=show_unmatched_stocks,
            changed=show_watchlist_changed, logged_in=self._stock_logged_in,
            no_permission=show_screen_permission,
        ).start()

    def _stock_logged_in(self) -> None:
        """The watcher saw the user log in: now the app counts as opened."""
        self._stock_opened = True
        language = events.notification_language()
        events.log_line(f"listener: {stocks.OPENED_EVENT} {language}")
        try:
            self.spawn(stocks.OPENED_EVENT, language)
        except Exception as error:  # a failed spawn must not end the watch
            events.log_line(f"listener: could not fire {stocks.OPENED_EVENT}: {error}")

    def _stop_stock_watch(self) -> None:
        if self._stock_watcher is not None:
            self._stock_watcher.stop()
            self._stock_watcher = None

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
FORM_ROW_HEIGHT = 28
FORM_NOTE_HEIGHT = 24
BODY_ROW_HEIGHT = 22
BODY_ROWS_FITTING = 4
ITEM_GAP_HEIGHT = 17  # the gap and divider between two items (mascot_popup.html .item + .item)
CODE_LINE_HEIGHT = 18  # a line of a code block (12 px at 1.5)
CODE_BLOCK_PADDING = 16  # a code block's padding and margin
INLINE_BUTTON_HEIGHT = 40  # a button under a code block, with its margin
# Characters of a 14 px row in the card (CJK counts double): how long rows wrap.
BODY_ROW_WIDTH = 44
# The title: characters per line at 19 px beside the icon and the close button (CJK counts
# double), the height a wrapped line adds, and the most lines shown.
TITLE_ROW_WIDTH = 24
TITLE_ROW_HEIGHT = 26
TITLE_MAX_ROWS = 3
MASCOT_MAX_HEIGHT = 720  # taller bodies scroll inside the card
# The page closes itself after its seconds, but not while the pointer is on it (someone reading
# a long analysis); the script still stops this long after, should the page never say so.
MASCOT_READING_SECONDS = 300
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


def _is_agent_target(target: str) -> bool:
    return target.startswith(("event:", "run:"))


def mascot_page(
    title: str, body: str, action_label: str = "", seconds: int = MASCOT_POPUP_SECONDS,
    *, actions: Sequence[tuple[str, str]] = (), choices: Sequence[tuple[str, str, str]] = (),
    note: str = "", submit: tuple[str, str] | None = None, wrap: bool = False, items: bool = False,
    spaced: bool = False, code: Sequence[tuple[str, str, int | None]] = (),
) -> str:
    """The mascot popup page: ``assets/mascot_popup.html`` with the escaped ``title``, one
    line of ``body`` per row (the first one emphasized), the buttons (``action_label`` first,
    then each ``(label, target)`` in ``actions``; one that fires an event or runs a command is
    highlighted), and the bee inlined as a data URI so the page needs no other file.

    A form adds ``choices``, one checkbox row per ``(value, name, detail)``, an optional
    small ``note`` under them, and a ``submit`` ``(label, target)`` button, last and enabled
    only while a box is ticked, that sends the ticked values with its target. ``wrap`` lets
    long rows wrap instead of ending in "…". ``items`` makes every line an equal entry (no
    emphasized first line), each set apart by a gap and a thin divider: one stock per line.
    ``spaced`` keeps the emphasized first line and puts an empty line's gap before each of the
    others: one suggestion per line (the code alert).
    """
    lines = body.splitlines() or [""]
    row_class = "row wrap" if wrap else "row"
    if items:
        rows = [f'<div class="{row_class} item">{html.escape(line)}</div>' for line in lines]
    else:
        rows = [f'<div class="lead">{html.escape(lines[0])}</div>']
        row_class += " spaced" if spaced else ""
        rows += [f'<div class="{row_class}">{html.escape(line)}</div>' for line in lines[1:]]
    buttons = _buttons(action_label, "", actions)
    inline = {index for _caption, _text, index in code if index is not None}
    for caption, text, index in code:
        # A captioned block of code, kept as written (the run error analysis's fixes), with the
        # button that acts on it (``index`` into the buttons) right under it, inside the card.
        rows.append(f'<div class="row wrap item">{html.escape(caption)}</div>')
        rows.append(f'<pre class="code">{html.escape(text)}</pre>')
        if index is not None and 0 <= index < len(buttons):
            label, target = buttons[index]
            rows.append(f'<div class="inline-actions"><button class="action{" agent" if _is_agent_target(target) else ""}"'
                        f' data-index="{index}">{html.escape(label)}</button></div>')
    if choices:
        rows.append('<div class="choices">' + "".join(
            f'<label class="choice"><input type="checkbox" value="{html.escape(value)}">'
            f'<span class="name">{html.escape(name)}</span><span class="usage">{html.escape(detail)}</span></label>'
            for value, name, detail in choices
        ) + "</div>")
    if note:
        rows.append(f'<div class="note">{html.escape(note)}</div>')
    button_html = [
        f'<button class="action{" agent" if _is_agent_target(target) else ""}" data-index="{index}">'
        f"{html.escape(label)}</button>"
        for index, (label, target) in enumerate(buttons) if index not in inline
    ]
    if submit is not None:
        button_html.append(
            f'<button class="action agent" data-index="{len(buttons)}" data-submit="1">{html.escape(submit[0])}</button>'
        )
    bee = base64.b64encode(MASCOT_IMAGE_PATH.read_bytes()).decode("ascii")
    template = MASCOT_PAGE_TEMPLATE_PATH.read_text(encoding="utf-8")
    return (
        template.replace("{{BEE_SRC}}", f"data:image/webp;base64,{bee}")
        .replace("{{TITLE}}", html.escape(title))
        .replace("{{BODY}}", "".join(rows))
        .replace("{{ACTIONS}}", "".join(button_html))
        .replace("{{SECONDS}}", str(int(seconds)))
    )


MASCOT_NOTE_PREFIX = "jiuwenswarm-mascot-note-"
MASCOT_FORM_PREFIX = "jiuwenswarm-mascot-form-"


def dismiss_mascot_popups(include_forms: bool = True) -> None:
    """Close mascot popups still on screen, so a newer one takes their place instead of
    stacking on top of them in the same corner. ``include_forms=False`` spares open forms:
    a notification must not throw away a choice the user is still making."""
    pattern = str(MASCOT_SCRIPT_PATH) if include_forms else f"{MASCOT_SCRIPT_PATH} .*{MASCOT_NOTE_PREFIX}"
    subprocess.run(["pkill", "-f", pattern], capture_output=True, check=False)


def _text_width(text: str) -> int:
    return sum(2 if ord(char) > 0x2E7F else 1 for char in text)


def _title_rows(title: str) -> int:
    """How many lines the title wraps to, at most ``TITLE_MAX_ROWS``."""
    return min(TITLE_MAX_ROWS, max(1, -(-_text_width(title) // TITLE_ROW_WIDTH)))


def _body_rows(body: str, wrap: bool) -> int:
    """How many rows the body takes: one per line, or as many as each wrapped line needs."""
    lines = body.splitlines() or [""]
    if not wrap:
        return len(lines)
    # One spare row: the first line is larger and bold, so it wraps a little sooner.
    return 1 + sum(max(1, -(-_text_width(line) // BODY_ROW_WIDTH)) for line in lines)


def show_mascot_notification(
    title: str, body: str, action_label: str = "", action_target: str = "",
    *, actions: Sequence[tuple[str, str]] = (), choices: Sequence[tuple[str, str, str]] = (),
    note: str = "", submit: tuple[str, str] | None = None, seconds: int = MASCOT_POPUP_SECONDS,
    wrap: bool = False, items: bool = False, spaced: bool = False, code: Sequence[tuple[str, str, int | None]] = (),
) -> bool:
    """The bee mascot flies in from the bottom-right corner and pops up a card with ``title``
    and ``body``; True once it is on screen, best-effort.

    Runs ``mascot_popup.js`` under ``osascript -l JavaScript`` (a transparent WebKit panel,
    no extra dependency) and waits only ``MASCOT_STARTUP_SECONDS`` to catch a failure to
    start; the popup then closes itself after ``MASCOT_POPUP_SECONDS``. A popup still on
    screen is replaced, except that only a new form replaces an open form. ``action_label``
    adds a button that opens ``action_target``: an app bundle path, a URL such as
    ``x-apple.systempreferences:...``, ``agent_action(...)`` to fire a desktop event, or
    ``run:optimise:<language>`` to open the optimise form; ``actions`` adds more
    ``(label, target)`` buttons after it.
    ``choices``/``note``/``submit`` make it a form (see ``mascot_page``), which grows to fit
    its rows; ``seconds`` is how long it stays up. The temporary page file is deleted by the
    script once loaded, or here when the script never ran.
    """
    is_form = bool(choices)
    dismiss_mascot_popups(include_forms=is_form)
    try:
        buttons = _buttons(action_label, action_target, actions)
        page = mascot_page(
            title, body, seconds=seconds, actions=buttons, choices=choices, note=note, submit=submit, wrap=wrap,
            items=items, spaced=spaced, code=code,
        )
        targets = [target for _label, target in buttons] + ([submit[1]] if submit else [])
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", prefix=MASCOT_FORM_PREFIX if is_form else MASCOT_NOTE_PREFIX,
            suffix=".html", delete=False,
        ) as handle:
            handle.write(page)
        width, height = MASCOT_POPUP_SIZE
        height += FORM_ROW_HEIGHT * len(choices) + (FORM_NOTE_HEIGHT if note else 0)
        # A long body (a stock summary) grows the card instead of being cut off.
        extra = BODY_ROW_HEIGHT * max(0, _body_rows(body, wrap) - BODY_ROWS_FITTING)
        extra += TITLE_ROW_HEIGHT * (_title_rows(title) - 1)
        if items or spaced:
            extra += ITEM_GAP_HEIGHT * max(0, len(body.splitlines()) - 1)
        for caption, text, index in code:
            extra += ITEM_GAP_HEIGHT + BODY_ROW_HEIGHT * _body_rows(caption, True)
            extra += CODE_BLOCK_PADDING + CODE_LINE_HEIGHT * len(text.splitlines() or [""])
            extra += INLINE_BUTTON_HEIGHT if index is not None else 0
        height = min(MASCOT_MAX_HEIGHT, height + extra)
        process = subprocess.Popen(
            [
                "osascript", "-l", "JavaScript", str(MASCOT_SCRIPT_PATH), handle.name,
                str(width), str(height), str(seconds + MASCOT_READING_SECONDS), sys.executable, *targets,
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
    lines = [preferences.message("cpu_high", "body", language, percent=percent)]
    if processes:
        lines.append(t("desktop_events.cpu_high.apps_intro", language=language))
        lines += [f"{name} (PID {pid}): {usage:.0f}%" for pid, name, usage in processes]
    return preferences.message("cpu_high", "title", language), "\n".join(lines)


def show_cpu_high(percent: str, processes: list[tuple[int, str, float]]) -> None:
    """The macOS ``cpu-high`` alert: the mascot popup, in ``events.notification_language()``,
    with the overall percentage and the processes measured by the same poll, a button that
    opens Activity Monitor and an "Optimise" one that opens ``show_optimise_form``; a plain
    dialog when the popup cannot be shown."""
    if not events.notification_allowed("cpu_high"):
        return
    language = events.notification_language()
    title, body = cpu_high_message(percent, processes, language)
    if not show_mascot_notification(
        title, body,
        action_label=t("desktop_events.cpu_high.open_activity_monitor", language=language),
        action_target=ACTIVITY_MONITOR_PATH,
        actions=[(t("desktop_events.cpu_high.optimise", language=language), f"run:optimise:{language}")],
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
    if argument != "battery" or not events.notification_allowed("unplugged"):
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



# --- optimise: stop busy apps the user picks -------------------------------------------

# --- stock watch (stocks.py) ----------------------------------------------------------------

STOCK_ASK_SECONDS = 300
STOCK_REPORT_SECONDS = 60


def ask_watchlist(language: str) -> str | None:
    """Ask the user to type their watchlist: a native dialog with a text field and the bee
    icon (the bee panel never takes keyboard focus). The text, or None when cancelled or
    left unanswered for ``STOCK_ASK_SECONDS``."""
    icon = NOTIFICATION_ICON_PATH
    icon_clause = f"with icon (POSIX file {applescript_string(str(icon))}) " if icon.is_file() else ""
    save = t("desktop_events.stocks.ask_save", language=language)
    cancel = t("desktop_events.stocks.ask_cancel", language=language)
    script = (
        f"set answer to display dialog {applescript_string(t('desktop_events.stocks.ask_prompt', language=language))} "
        f"with title {applescript_string(t('desktop_events.stocks.ask_title', language=language))} "
        f'default answer "" {icon_clause}buttons {{{applescript_string(cancel)}, {applescript_string(save)}}} '
        f"default button {applescript_string(save)} cancel button {applescript_string(cancel)} "
        f"giving up after {STOCK_ASK_SECONDS}\n"
        'if gave up of answer then return ""\n'
        "return text returned of answer"
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script], capture_output=True, text=True,
            timeout=STOCK_ASK_SECONDS + 30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        events.log_line(f"stocks: could not ask for the watchlist: {error}")
        return None
    text = result.stdout.strip()
    return text if result.returncode == 0 and text else None


def stock_alert_lines(alerts: Sequence[stocks.Alert], language: str) -> list[str]:
    lines = []
    for alert in alerts:
        if alert.previous is not None:  # the ``every`` mode: what changed since the last check
            lines.append(t("desktop_events.stocks.moved", language=language, name=alert.quote.name,
                           before=f"{alert.previous:+.2f}", after=f"{alert.quote.change_percent:+.2f}",
                           price=f"{alert.quote.price:g}"))
            continue
        key = "desktop_events.stocks.alert_up" if alert.direction == "up" else "desktop_events.stocks.alert_down"
        quote = alert.quote
        lines.append(t(key, language=language, name=quote.name,
                       percent=f"{abs(quote.change_percent):.2f}", price=f"{quote.price:g}"))
    return lines


ANALYSE_COMMAND = "stock-analyse"
TRADE_COMMAND = "stock-trade"
PRICE_NOTIFICATIONS = {"up": "stock_price_up", "down": "stock_price_down"}


def show_stock_alerts(alerts: Sequence[stocks.Alert], language: str, threshold: float) -> bool:
    """The bee alert for stocks that rose (or fell: one direction per popup) past a new
    multiple of the threshold. 分析 runs ``stock-analyse`` (a deeper analysis by the agent),
    买卖 runs ``stock-trade`` (the trading app in front, the code on the clipboard)."""
    if not alerts:
        return False
    notification = PRICE_NOTIFICATIONS[alerts[0].direction]
    if not events.notification_allowed(notification):
        return False
    argument = stocks.button_argument(language, [alert.quote.symbol for alert in alerts])
    if alerts[0].previous is not None:  # the ``every`` mode: no threshold to speak of
        lead = t(f"desktop_events.stocks.{alerts[0].direction}_since_lead", language=language)
    else:
        lead = preferences.message(notification, "body", language, threshold=f"{threshold:g}")
    return show_mascot_notification(
        preferences.message(notification, "title", language),
        "\n".join([lead, *stock_alert_lines(alerts, language)]),
        actions=[
            (t("desktop_events.stocks.analyse", language=language), f"run:{ANALYSE_COMMAND}:{argument}"),
            (t("desktop_events.stocks.trade", language=language), f"run:{TRADE_COMMAND}:{argument}"),
        ],
    )


def show_stock_analysis_wait(language: str, names: Sequence[str]) -> bool:
    """Shown at once when 分析 is clicked, while the agent searches and writes."""
    return show_mascot_notification(
        t("desktop_events.stocks.analysis_wait_title", language=language),
        t("desktop_events.stocks.analysis_wait_body", language=language, names=("、" if language == "zh" else ", ").join(names)),
    )


def open_for_trade(symbol: str, name: str, language: str) -> bool:
    """What 买卖 does: bring the trading app to the front (opening it if needed) and put the
    stock's code on the clipboard, to paste into its trade screen. It never types into the
    app or places an order: the user trades themselves."""
    code = stocks.trade_code(symbol)
    try:
        subprocess.run(["pbcopy"], input=code.encode("utf-8"), check=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        events.log_line(f"stocks: could not copy {code} to the clipboard: {error}")
        code = ""
    app = stocks.watch_settings()["app"]
    opened = subprocess.run(["open", "-a", app], capture_output=True, check=False).returncode == 0
    events.log_line(f"stocks: trade {name} {symbol}: " + ("opened " + app if opened else f"could not open {app}"))
    key = "desktop_events.stocks.trade_body" if code else "desktop_events.stocks.trade_body_no_code"
    show_mascot_notification(
        t("desktop_events.stocks.trade_title", language=language, app=Path(app).stem),
        t(key, language=language, name=name, code=code, app=Path(app).stem),
    )
    return opened


def show_unmatched_stocks(language: str, entries: str) -> bool:
    return show_mascot_notification(
        t("desktop_events.stocks.unmatched_title", language=language),
        t("desktop_events.stocks.unmatched_body", language=language, entries=entries),
    )


DETAILS_COMMAND = "stock-details"


def show_stock_report(title: str, lines: Sequence[str], language: str, kind: str = "summary") -> bool:
    """The bee stock popup, one line per stock; nothing is saved to a file.

    ``summary`` (when the app opens): 详情 runs ``stock-details``, which fetches the latest
    quotes and headlines and asks the agent for a short summary per stock. ``details`` (that
    answer): no button. Either way each stock is its own entry, in full (rows wrap), set
    apart from the next.
    """
    if kind == "details":
        return show_mascot_notification(
            title, "\n".join(lines), seconds=STOCK_REPORT_SECONDS, wrap=True, items=True,
        )
    return show_mascot_notification(
        title, "\n".join(lines),
        actions=[(t("desktop_events.stocks.details", language=language), f"run:{DETAILS_COMMAND}:{language}")],
        seconds=STOCK_REPORT_SECONDS, wrap=True, items=True,
    )


def stock_quote_lines(quotes: Sequence[stocks.Quote]) -> list[str]:
    return [f"{quote.name} {quote.price:g} {quote.change_percent:+.2f}%" for quote in quotes]


def show_watchlist_changed(language: str, added: Sequence[stocks.Stock], removed: Sequence[stocks.Stock]) -> bool:
    """The bee when the watchlist read from the window changed during the watch."""
    lines = [t("desktop_events.stocks.added", language=language, name=stock.name) for stock in added]
    lines += [t("desktop_events.stocks.removed", language=language, name=stock.name) for stock in removed]
    if not lines or not events.notification_allowed("stock_changed"):
        return False
    return show_mascot_notification(
        preferences.message("stock_changed", "title", language), "\n".join(lines), wrap=True, items=True,
    )


SCREEN_RECORDING_SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
RECHECK_COMMAND = "stock-recheck"
PERMISSION_POPUP_SECONDS = 60


def show_screen_permission(language: str) -> bool:
    """Ask for screen recording, without which the stock watch does nothing: 打开设置 opens
    the Screen Recording settings, 重新检查 restarts the listener, which macOS needs before a
    new grant applies to it."""
    return show_mascot_notification(
        t("desktop_events.stocks.permission_title", language=language),
        t("desktop_events.stocks.permission_body", language=language),
        actions=[
            (t("desktop_events.stocks.open_settings", language=language), SCREEN_RECORDING_SETTINGS_URL),
            (t("desktop_events.stocks.recheck", language=language), f"run:{RECHECK_COMMAND}:{language}"),
        ],
        seconds=PERMISSION_POPUP_SECONDS, wrap=True, items=True,
    )


def show_code_permission(language: str) -> bool:
    """Ask for screen recording, without which the code watch cannot read VS Code."""
    return show_mascot_notification(
        t("desktop_events.stocks.permission_title", language=language),
        t("desktop_events.code.permission_body", language=language),
        actions=[
            (t("desktop_events.stocks.open_settings", language=language), SCREEN_RECORDING_SETTINGS_URL),
            (t("desktop_events.stocks.recheck", language=language), f"run:{RECHECK_COMMAND}:{language}"),
        ],
    )


def show_run_failed(command: str, error: str, where: str, language: str) -> bool:
    """The bee alert for a command that failed in VS Code's terminal (``code_watch``): the
    user's lead text, the command, the error as shown and where, then whether they want help
    analysing it; 要 runs ``code-analyse``, 不用 runs ``code-ignore``."""
    if not events.notification_allowed("code_error"):
        return False
    lines = [t("desktop_events.code.command", language=language, command=command)]
    if error:
        lines.append(t("desktop_events.code.error", language=language, error=error))
    if where:
        lines.append(t("desktop_events.code.where", language=language, where=where))
    return show_mascot_notification(
        preferences.message("code_error", "title", language),
        "\n".join([preferences.message("code_error", "body", language), *lines,
                   t("desktop_events.code.ask", language=language)]),
        actions=[
            (t("desktop_events.code.analyse_yes", language=language), f"run:{ANALYSE_CODE_COMMAND}:{language}"),
            (t("desktop_events.code.analyse_no", language=language), f"run:{IGNORE_CODE_COMMAND}:{language}"),
        ],
        seconds=CODE_ALERT_SECONDS, wrap=True, spaced=True,
    )


def show_code_analysing(language: str) -> bool:
    """Shown at once when 要 is clicked, while the model reads the error."""
    return show_mascot_notification(
        t("desktop_events.code.analysing_title", language=language),
        t("desktop_events.code.analysing_body", language=language),
    )


def show_code_analysis(analysis: dict | None, language: str) -> bool:
    """The bee with what the analysis found: the cause, then each fix (what to change, and its
    code shown as written, selectable), with a 复制 button per fix that has code (``code-copy``
    puts it on the clipboard; the bee closes); or that it found nothing."""
    title = t("desktop_events.code.analysis_title", language=language)
    if not analysis:
        return show_mascot_notification(title, t("desktop_events.code.analysis_failed", language=language))
    body = []
    if analysis.get("cause"):
        body.append(t("desktop_events.code.cause", language=language, text=analysis["cause"]))
    fixes = [fix for fix in analysis.get("fixes") or [] if isinstance(fix, dict)]
    # Each fix with code gets its copy button right under the code, inside the card.
    actions: list[tuple[str, str]] = []
    code: list[tuple[str, str, int | None]] = []
    for number, fix in enumerate(fixes, 1):
        text = str(fix.get("code") or "")
        index = None
        if text.strip():
            index = len(actions)
            actions.append((t("desktop_events.code.copy", language=language, number=number),
                            f"run:{COPY_CODE_COMMAND}:{number}:{language}"))
        code.append((t("desktop_events.code.fix_caption", language=language, number=number,
                       text=fix.get("change") or ""), text, index))
    return show_mascot_notification(
        title, "\n".join(body), actions=actions, code=code,
        seconds=CODE_ANALYSIS_SECONDS, wrap=True, items=True,
    )


def copy_text(text: str) -> bool:
    """Put ``text`` on the clipboard; True when it worked."""
    try:
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        events.log_line(f"code: could not copy to the clipboard: {error}")
        return False
    return True


# Long enough to read the error and answer; the analysis stays up a little longer.
CODE_ALERT_SECONDS = 60
CODE_ANALYSIS_SECONDS = 120
ANALYSE_CODE_COMMAND = "code-analyse"
IGNORE_CODE_COMMAND = "code-ignore"
COPY_CODE_COMMAND = "code-copy"


def restart_listener() -> bool:
    """Restart the listener's LaunchAgent (``launchctl kickstart -k``); True when launchd took it."""
    label = task_names()["listener"]
    return _launchctl("kickstart", "-k", f"{_domain()}/{label}").returncode == 0


def show_stock_closed(language: str) -> bool:
    """The bee when the trading app closes: the watch stopped, with each watched stock's
    latest price and change today (quotes only, no model). Without a list, or when the quote
    service fails, just the note that it stopped."""
    if not events.notification_allowed("stock_closed"):
        return False
    watched = stocks.watch_settings()["stocks"]
    lines: list[str] = []
    if watched:
        try:
            quotes = stocks.fetch_quotes(stock.symbol for stock in watched)
            lines = stock_quote_lines([quotes[stock.symbol] for stock in watched if stock.symbol in quotes])
        except OSError as error:
            events.log_line(f"stocks: closing quotes failed: {error}")
    if not lines:
        lines = [preferences.message("stock_closed", "body", language)]
    return show_mascot_notification(
        preferences.message("stock_closed", "title", language), "\n".join(lines),
        wrap=True, items=True,
    )


def show_stock_details_wait(language: str) -> bool:
    """Shown at once when 详情 is clicked, while the agent writes the latest summary."""
    return show_mascot_notification(
        t("desktop_events.stocks.details_wait_title", language=language),
        t("desktop_events.stocks.details_wait_body", language=language),
    )


OPTIMISE_EVENT = "cpu-optimise"
OPTIMISE_FORM_SECONDS = 60
OPTIMISE_MAX_APPS = 8
OPTIMISE_OPEN_APPS = 4
OPTIMISE_MIN_CPU = 1.0
OPTIMISE_SAMPLE_SECONDS = 1.0
STOP_GRACE_SECONDS = 3.0
# Executables under these belong to macOS (or are shared tools), never offered or stopped.
SYSTEM_PATH_PREFIXES = (
    "/System/", "/usr/", "/bin/", "/sbin/", "/private/", "/Library/Apple/", "/Library/Developer/",
)
# Parts of the desktop session that live outside the system folders, or might in future.
PROTECTED_NAMES = frozenset({
    "Finder", "Dock", "SystemUIServer", "ControlCenter", "NotificationCenter", "WindowServer",
    "loginwindow", "launchd", "osascript", "Spotlight",
})
# Apple's own apps (Notes, Terminal, Activity Monitor...): quitting one is as safe as
# choosing Quit, unlike the system services elsewhere under /System.
APPLE_APPS_PREFIX = "/System/Applications/"
_INTERPRETER_PREFIXES = ("python", "node", "uv", "bun", "deno")


@dataclass(frozen=True)
class StoppableApp:
    """One app the optimise form may offer: ``pid`` is the process to stop (an app bundle's
    main process, or a standalone program), ``members`` every process counted for it."""

    pid: int
    name: str
    cpu: float
    members: tuple[int, ...]
    memory: int = 0  # bytes, all members together


def _app_bundle(exe: str) -> str | None:
    """The outermost ``.app`` bundle ``exe`` lives in, or None for a standalone program."""
    parts = Path(exe).parts
    for index, part in enumerate(parts):
        if part.endswith(".app"):
            return str(Path(*parts[: index + 1]))
    return None


def _is_protected(proc_info: dict, own_pids: set[int]) -> bool:
    exe = proc_info.get("exe") or ""
    name = proc_info.get("name") or ""
    if not exe or proc_info["pid"] in own_pids or name in PROTECTED_NAMES:
        return True
    if exe.startswith(SYSTEM_PATH_PREFIXES) and not exe.startswith(APPLE_APPS_PREFIX):
        return True
    # JiuwenSwarm itself (its services, the listener, the agent) runs as an interpreter
    # with jiuwenswarm on its command line: stopping it would stop the helper.
    command = " ".join(proc_info.get("cmdline") or [])
    return Path(exe).name.lower().startswith(_INTERPRETER_PREFIXES) and "jiuwenswarm" in command


def _own_pids() -> set[int]:
    """This process and its ancestors: never offered."""
    pids: set[int] = set()
    try:
        proc = psutil.Process()
        while proc is not None:
            pids.add(proc.pid)
            proc = proc.parent()
    except psutil.Error:
        pass
    return pids


def _stoppable_groups(cpu: dict[int, float] | None = None) -> list[StoppableApp]:
    """The current user's apps that are safe to stop, by app: a bundle's processes are one
    entry, stopped through its main process (the one in ``<bundle>/Contents/MacOS/``)."""
    uid = os.getuid()
    own = _own_pids()
    groups: dict[str, dict] = {}
    for proc in psutil.process_iter(["pid", "name", "exe", "cmdline", "uids", "memory_info"]):
        info = proc.info
        if not info.get("uids") or info["uids"].real != uid or _is_protected(info, own):
            continue
        exe = info["exe"]
        bundle = _app_bundle(exe)
        key = bundle or f"pid:{info['pid']}"
        group = groups.setdefault(key, {"main": None, "name": info["name"], "members": [], "memory": 0})
        group["members"].append(info["pid"])
        group["memory"] += info["memory_info"].rss if info.get("memory_info") else 0
        if bundle is None:
            group["main"] = info["pid"]
        elif Path(exe).parent == Path(bundle) / "Contents" / "MacOS":
            group["main"] = info["pid"]
            group["name"] = Path(bundle).stem
    apps = [
        StoppableApp(
            pid=group["main"], name=group["name"],
            cpu=sum((cpu or {}).get(pid, 0.0) for pid in group["members"]),
            members=tuple(group["members"]), memory=group["memory"],
        )
        for group in groups.values()
        if group["main"] is not None
    ]
    return sorted(apps, key=lambda app: app.cpu, reverse=True)


def open_app_pids() -> set[int]:
    """PIDs of the apps open on the desktop (a Dock icon: NSApplicationActivationPolicyRegular),
    read through NSWorkspace with no permission needed; empty if that fails."""
    script = (
        'ObjC.import("AppKit"); const apps = $.NSWorkspace.sharedWorkspace.runningApplications; '
        "const pids = []; for (let i = 0; i < apps.count; i++) { const app = apps.objectAtIndex(i); "
        "if (Number(app.activationPolicy) === 0) pids.push(app.processIdentifier); } JSON.stringify(pids)"
    )
    try:
        result = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", script], capture_output=True, text=True, timeout=10, check=False,
        )
        return {int(pid) for pid in json.loads(result.stdout)}
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return set()


def stoppable_apps(
    limit: int = OPTIMISE_MAX_APPS, sample_seconds: float = OPTIMISE_SAMPLE_SECONDS,
    open_apps: int = OPTIMISE_OPEN_APPS,
) -> list[StoppableApp]:
    """The apps the optimise form offers, at most ``limit``: first the busiest that are safe
    to stop, measured over ``sample_seconds`` and each using at least ``OPTIMISE_MIN_CPU``
    percent; then up to ``open_apps`` more of the apps open on the desktop that are safe to
    quit, biggest memory first, so there is something to choose besides the busy ones."""
    procs = list(psutil.process_iter(["pid"]))
    for proc in procs:
        try:
            proc.cpu_percent()
        except psutil.Error:
            pass
    time.sleep(sample_seconds)
    cpu: dict[int, float] = {}
    for proc in procs:
        try:
            cpu[proc.pid] = proc.cpu_percent()
        except psutil.Error:
            pass
    groups = _stoppable_groups(cpu)
    busy = [app for app in groups if app.cpu >= OPTIMISE_MIN_CPU][:limit]
    shown = {app.pid for app in busy}
    desktop = open_app_pids()
    idle = sorted(
        (app for app in groups if app.pid in desktop and app.pid not in shown),
        key=lambda app: app.memory, reverse=True,
    )
    return busy + idle[: max(0, min(open_apps, limit - len(busy)))]


def _format_memory(size: int) -> str:
    gigabytes = size / 1024**3
    return f"{gigabytes:.1f} GB" if gigabytes >= 1 else f"{size / 1024**2:.0f} MB"


def show_optimise_form(language: str | None = None) -> bool:
    """The optimise form: the bee lists the busiest apps that are safe to stop, each with a
    checkbox; "Stop" fires ``cpu-optimise`` with ``"<language> <pid> <pid>..."`` so the
    JiuwenSwarm agent stops the ticked ones (``stop_apps``). When nothing is safe to stop it
    says so instead. True once shown."""
    language = language or events.notification_language()
    apps = stoppable_apps()
    title = t("desktop_events.optimise.title", language=language)
    if not apps:
        return show_mascot_notification(title, t("desktop_events.optimise.none", language=language))
    return show_mascot_notification(
        title, t("desktop_events.optimise.lead", language=language),
        choices=[(str(app.pid), app.name, f"{app.cpu:.0f}% · {_format_memory(app.memory)}") for app in apps],
        note=t("desktop_events.optimise.note", language=language),
        submit=(t("desktop_events.optimise.stop", language=language), agent_action(OPTIMISE_EVENT, language)),
        seconds=OPTIMISE_FORM_SECONDS,
    )


def stop_apps(pids: Sequence[int], grace_seconds: float = STOP_GRACE_SECONDS) -> list[tuple[int, str, str]]:
    """Stop the apps whose main process is in ``pids``, after checking again that each is
    still one ``stoppable_apps`` would offer (a PID may have been reused since the form, and
    the agent may pass anything). Asks politely (SIGTERM), then forces (SIGKILL) whatever is
    left after ``grace_seconds``. Returns ``(pid, name, outcome)`` per PID, outcome one of
    ``stopped``, ``refused`` (not a safe app to stop) or ``gone`` (already ended)."""
    groups = {app.pid: app for app in _stoppable_groups()}
    results: list[tuple[int, str, str]] = []
    targets: list[psutil.Process] = []
    for pid in dict.fromkeys(pids):
        app = groups.get(pid)
        if app is None:
            name = ""
            try:
                name = psutil.Process(pid).name()
            except psutil.Error:
                results.append((pid, name, "gone"))
                continue
            results.append((pid, name, "refused"))
            continue
        for member in app.members:
            try:
                proc = psutil.Process(member)
                proc.terminate()
                targets.append(proc)
            except psutil.Error:
                pass
        results.append((pid, app.name, "stopped"))
    _gone, alive = psutil.wait_procs(targets, timeout=grace_seconds)
    for proc in alive:
        try:
            proc.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=grace_seconds)
    return results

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
