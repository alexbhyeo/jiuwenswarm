# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The Windows side of desktop events: a hidden-window listener and Task Scheduler entries.

Windows announces most desktop changes as window messages, so the listener is one hidden
top-level window with a message loop, not a poll. A message-only window would miss them,
since ``WM_SETTINGCHANGE``, ``WM_POWERBROADCAST`` and volume ``WM_DEVICECHANGE`` are
broadcast to top-level windows only. CPU load has no such notification, so ``cpu-high`` is
the one event polled, on its own background thread (see ``Listener._poll_cpu``).

Sign-in and Windows Update are left to Task Scheduler, which sees them even when the listener
is not running: a logon task starts the listener (which fires ``post-boot``), and an event
task fires ``post-update`` on Windows Update's event 19 with the update's title.
"""

from __future__ import annotations

import ctypes
import getpass
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from xml.sax.saxutils import escape

from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.desktop_events import events
from jiuwenswarm.desktop_events.registry import EventSource, sources_for
from jiuwenswarm.desktop_events.tracker import DEFAULT_BATTERY_THRESHOLD, DEFAULT_CPU_THRESHOLD, EventTracker

WINDOW_CLASS = "JiuwenSwarmDesktopEvents"

WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_SETTINGCHANGE = 0x001A
WM_TIMER = 0x0113
WM_POWERBROADCAST = 0x0218
WM_DEVICECHANGE = 0x0219
WM_WTSSESSION_CHANGE = 0x02B1
WM_APP_NETWORK = 0x8001

PBT_APMSUSPEND = 0x0004
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013
WTS_SESSION_LOCK = 0x7
WTS_SESSION_UNLOCK = 0x8
DBT_DEVICEARRIVAL = 0x8000
DBT_DEVICEREMOVECOMPLETE = 0x8004
DBT_DEVTYP_VOLUME = 0x00000002
DBT_DEVTYP_DEVICEINTERFACE = 0x00000005

NETWORK_TIMER_ID = 1
NETWORK_SETTLE_MS = 3000

# NL_NETWORK_CONNECTIVITY_LEVEL_HINT; Unknown (0) and Hidden (5) say nothing about the user's
# connection, so they are not reported.
NETWORK_LEVELS = {1: "none", 2: "local", 3: "internet", 4: "constrained"}

GUID_BATTERY_PERCENTAGE_REMAINING = "{A7AD8041-B45A-4CAE-87A3-EECBB468A9E1}"
GUID_ACDC_POWER_SOURCE = "{5D3E9A59-E9D5-4B00-A6BD-FF34FF516548}"
GUID_DEVINTERFACE_USB_DEVICE = "{A5DCBF10-6530-11D2-901F-00C04FB951ED}"

TASK_FOLDER = "\\JiuwenSwarm\\"
UPDATE_QUERY = (
    "<QueryList><Query Id=\"0\" Path=\"System\"><Select Path=\"System\">"
    "*[System[Provider[@Name='Microsoft-Windows-WindowsUpdateClient'] and EventID=19]]"
    "</Select></Query></QueryList>"
)


# --- Task Scheduler --------------------------------------------------------------------

def task_names() -> dict[str, str]:
    suffix = events.instance_suffix()
    return {
        "listener": f"{TASK_FOLDER}DesktopEvents-Listener{suffix}",
        "post-update": f"{TASK_FOLDER}DesktopEvents-PostUpdate{suffix}",
    }


def current_user() -> str:
    domain = os.environ.get("USERDOMAIN")
    user = os.environ.get("USERNAME") or getpass.getuser()
    return f"{domain}\\{user}" if domain else user


def _quote(argument: str) -> str:
    return subprocess.list2cmdline([argument])


def task_xml(
    description: str,
    trigger: str,
    arguments: list[str],
    user: str,
    *,
    one_instance: bool,
    time_limit: str,
    value_queries: dict[str, str] | None = None,
    restart_on_failure: bool = False,
) -> str:
    """A Task Scheduler task that runs this package windowless as ``user``, with no admin rights.

    ``arguments`` may contain ``$(name)`` for a value the event trigger extracts with
    ``value_queries``; those are left for Task Scheduler to fill in. ``restart_on_failure``
    has Task Scheduler itself relaunch the task a few times if its process crashes or exits
    with a non-zero code; a clean exit (e.g. ``jiuwenswarm-events stop``) is not a failure and
    is never restarted.
    """
    python, *rest = events.module_command(*arguments)
    # A $(name) taken from an event is quoted for Task Scheduler, which fills it in as is.
    joined = " ".join(f'"{arg}"' if arg.startswith("$(") else _quote(arg) for arg in rest)
    queries = ""
    if value_queries:
        values = "".join(
            f'<Value name="{escape(name)}">{escape(query)}</Value>'
            for name, query in value_queries.items()
        )
        queries = f"<ValueQueries>{values}</ValueQueries>"
    if queries:
        trigger = trigger.replace("</EventTrigger>", f"{queries}</EventTrigger>")
    restart_policy = (
        "<RestartOnFailure><Interval>PT1M</Interval><Count>3</Count></RestartOnFailure>"
        if restart_on_failure else ""
    )
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author>JiuwenSwarm</Author>
    <Description>{escape(description)}</Description>
  </RegistrationInfo>
  <Triggers>
    {trigger}
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>{"IgnoreNew" if one_instance else "Parallel"}</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>{time_limit}</ExecutionTimeLimit>
    <Priority>7</Priority>
    {restart_policy}
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(python)}</Command>
      <Arguments>{escape(joined)}</Arguments>
      <WorkingDirectory>{escape(str(get_user_workspace_dir()))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def listener_task_xml(user: str, battery_threshold: int, cpu_threshold: int = DEFAULT_CPU_THRESHOLD) -> str:
    trigger = f"<LogonTrigger><Enabled>true</Enabled><UserId>{escape(user)}</UserId></LogonTrigger>"
    return task_xml(
        "Starts the JiuwenSwarm desktop events listener at sign-in and fires post-boot.",
        trigger,
        [
            "listen", "--boot",
            "--battery-threshold", str(battery_threshold),
            "--cpu-threshold", str(cpu_threshold),
        ],
        user,
        one_instance=True,
        time_limit="PT0S",
        restart_on_failure=True,
    )


def update_task_xml(user: str) -> str:
    trigger = (
        "<EventTrigger><Enabled>true</Enabled>"
        f"<Subscription>{escape(UPDATE_QUERY)}</Subscription></EventTrigger>"
    )
    return task_xml(
        "Fires the JiuwenSwarm post-update event when Windows Update installs an update.",
        trigger,
        ["fire", "post-update", "$(updateTitle)"],
        user,
        one_instance=False,
        time_limit="PT10M",
        value_queries={"updateTitle": "Event/EventData/Data[@Name='updateTitle']"},
    )


def _schtasks(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["schtasks.exe", *args], capture_output=True, text=True, check=False,
        creationflags=0x08000000,
    )


def register_task(name: str, xml: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "task.xml"
        path.write_text(xml, encoding="utf-16")
        result = _schtasks("/Create", "/F", "/TN", name, "/XML", str(path))
    if result.returncode != 0:
        raise RuntimeError(f"schtasks could not create {name}: {(result.stderr or result.stdout).strip()}")


def task_exists(name: str) -> bool:
    return _schtasks("/Query", "/TN", name).returncode == 0


def delete_task(name: str) -> bool:
    return _schtasks("/Delete", "/F", "/TN", name).returncode == 0


def register_tasks(
    battery_threshold: int = DEFAULT_BATTERY_THRESHOLD, cpu_threshold: int = DEFAULT_CPU_THRESHOLD,
) -> dict[str, str]:
    names = task_names()
    user = current_user()
    register_task(names["listener"], listener_task_xml(user, battery_threshold, cpu_threshold))
    register_task(names["post-update"], update_task_xml(user))
    return names


def delete_tasks() -> list[str]:
    return [name for name in task_names().values() if delete_task(name)]


# --- notifications -----------------------------------------------------------------------

NOTIFY_WINDOW_CLASS = "JiuwenSwarmNotify"
NIM_ADD = 0x00000000
NIM_DELETE = 0x00000002
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001
NIIF_USER = 0x00000004
NIIF_LARGE_ICON = 0x00000020
_BALLOON_DISPLAY_SECONDS = 5.0
_BALLOON_ICON_PATH = Path(__file__).parent / "assets" / "bee-flying.ico"
_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x00000010
_LR_DEFAULTSIZE = 0x00000040


def _load_balloon_icon(user32) -> int:
    """The bee icon as an ``HICON``, or 0 if it cannot be loaded (falls back to the stock icon)."""
    user32.LoadImageW.restype = ctypes.c_void_p
    try:
        from ctypes import wintypes

        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        return user32.LoadImageW(
            None, str(_BALLOON_ICON_PATH), _IMAGE_ICON, 0, 0, _LR_LOADFROMFILE | _LR_DEFAULTSIZE,
        ) or 0
    except OSError:
        return 0


def _notifyicondataw():
    from ctypes import wintypes

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
            ("szTip", ctypes.c_wchar * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
            ("szInfo", ctypes.c_wchar * 256), ("uTimeout", wintypes.UINT), ("szInfoTitle", ctypes.c_wchar * 64),
            ("dwInfoFlags", wintypes.DWORD), ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HICON),
        ]

    return NOTIFYICONDATAW()


def show_notification(title: str, body: str, display_seconds: float = _BALLOON_DISPLAY_SECONDS) -> bool:
    """A notification-area balloon; True once shown, best-effort.

    Creates its own hidden window scoped to this one call, independent of any running
    listener, so a source can call this from any process. The window's class uses
    ``DefWindowProcW`` directly as its procedure: no Python callback is registered, so
    there is nothing whose lifetime this call needs to manage.
    """
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT), ("lpfnWndProc", ctypes.c_void_p),
            ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
        ]

    instance = kernel32.GetModuleHandleW(None)
    window_class = WNDCLASSW()
    window_class.lpfnWndProc = ctypes.cast(user32.DefWindowProcW, ctypes.c_void_p)
    window_class.hInstance = instance
    window_class.lpszClassName = NOTIFY_WINDOW_CLASS
    user32.RegisterClassW(ctypes.byref(window_class))  # already-registered (a second call) is fine
    hwnd = user32.CreateWindowExW(0, NOTIFY_WINDOW_CLASS, "", 0, 0, 0, 0, 0, None, None, instance, None)
    if not hwnd:
        return False
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    hicon = _load_balloon_icon(user32)
    try:
        data = _notifyicondataw()
        data.cbSize = ctypes.sizeof(data)
        data.hWnd = hwnd
        data.uID = 1
        data.uFlags = NIF_TIP | NIF_INFO
        data.szTip = "JiuwenSwarm"
        data.szInfo = body[:255]
        data.szInfoTitle = title[:63]
        if hicon:
            data.uFlags |= NIF_ICON
            data.hIcon = hicon
            data.hBalloonIcon = hicon
            data.dwInfoFlags = NIIF_USER | NIIF_LARGE_ICON
        else:
            data.dwInfoFlags = NIIF_INFO
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)):
            return False
        time.sleep(max(display_seconds, 0.0))
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
        return True
    finally:
        user32.DestroyWindow(hwnd)
        if hicon:
            user32.DestroyIcon(hicon)


# --- the listener ----------------------------------------------------------------------

def _guid(text: str):
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8),
        ]

    guid = GUID()
    ctypes.OleDLL("ole32").CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(guid))
    return guid


def read_light_theme() -> bool:
    """Whether apps use light mode; Windows treats a missing value as light."""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return bool(value)
    except OSError:
        return True


def drive_letters(unit_mask: int) -> list[str]:
    return [f"{chr(ord('A') + bit)}:" for bit in range(26) if unit_mask & (1 << bit)]


def device_interface_name(name: str) -> str:
    """``\\\\?\\USB#VID_046D&PID_C52B#serial#{guid}`` reads better as ``USB\\VID_046D&PID_C52B\\serial``."""
    text = name.removeprefix("\\\\?\\")
    parts = text.split("#")
    if len(parts) >= 3 and parts[-1].startswith("{"):
        parts = parts[:-1]
    return "\\".join(parts)


class Listener:
    """One hidden window turning Windows messages into desktop events.

    ``spawn(event, argument)`` is called for each event; the default fires it in a child
    process, so a slow hook never holds up the message loop.
    """

    def __init__(
        self,
        spawn: Callable[[str, str], object] = events.fire_in_background,
        battery_threshold: int = DEFAULT_BATTERY_THRESHOLD,
        cpu_threshold: int = DEFAULT_CPU_THRESHOLD,
    ) -> None:
        self.spawn = spawn
        self.tracker = EventTracker(battery_threshold, cpu_threshold)
        self.hwnd = None
        self._callbacks: list[object] = []
        self._registrations: list[tuple[Callable, object]] = []
        self._network_handle = None
        self._custom_sources: list[EventSource] = []
        self._cpu_running = False
        self._last_cpu_processes: list[tuple[int, str, float]] = []
        self._load()

    def _load(self) -> None:
        from ctypes import wintypes

        self.wintypes = wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
        self.iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
        lresult = ctypes.c_ssize_t
        self.WNDPROC = ctypes.WINFUNCTYPE(lresult, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        u = self.user32
        u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.DefWindowProcW.restype = lresult
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        u.CreateWindowExW.restype = wintypes.HWND
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.SendMessageW.restype = lresult
        u.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID]
        u.SetTimer.restype = ctypes.c_size_t
        u.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        u.RegisterPowerSettingNotification.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD]
        u.RegisterPowerSettingNotification.restype = wintypes.HANDLE
        u.UnregisterPowerSettingNotification.argtypes = [wintypes.HANDLE]
        u.RegisterSuspendResumeNotification.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        u.RegisterSuspendResumeNotification.restype = wintypes.HANDLE
        u.UnregisterSuspendResumeNotification.argtypes = [wintypes.HANDLE]
        u.RegisterDeviceNotificationW.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD]
        u.RegisterDeviceNotificationW.restype = wintypes.HANDLE
        u.UnregisterDeviceNotification.argtypes = [wintypes.HANDLE]
        u.GetMessageW.argtypes = [wintypes.LPVOID, wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u.DispatchMessageW.argtypes = [wintypes.LPVOID]
        u.TranslateMessage.argtypes = [wintypes.LPVOID]
        u.DestroyWindow.argtypes = [wintypes.HWND]
        self.wtsapi32.WTSRegisterSessionNotification.argtypes = [wintypes.HWND, wintypes.DWORD]
        self.wtsapi32.WTSUnRegisterSessionNotification.argtypes = [wintypes.HWND]
        self.kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    # Everything below runs on the thread that calls run().

    def create(self) -> int:
        wintypes = self.wintypes

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT), ("lpfnWndProc", self.WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
            ]

        instance = self.kernel32.GetModuleHandleW(None)
        proc = self.WNDPROC(self._window_proc)
        self._callbacks.append(proc)
        window_class = WNDCLASSW()
        window_class.lpfnWndProc = proc
        window_class.hInstance = instance
        window_class.lpszClassName = WINDOW_CLASS
        # A second listener in the same process (tests) finds the class registered already.
        self.user32.RegisterClassW(ctypes.byref(window_class))
        self.hwnd = self.user32.CreateWindowExW(
            0, WINDOW_CLASS, "JiuwenSwarm desktop events", 0, 0, 0, 0, 0, None, None, instance, None,
        )
        if not self.hwnd:
            raise OSError(ctypes.get_last_error(), "CreateWindowExW failed")
        self._register()
        return self.hwnd

    def _register(self) -> None:
        u = self.user32
        hwnd = self.hwnd
        if self.wtsapi32.WTSRegisterSessionNotification(hwnd, 0):
            self._registrations.append((self.wtsapi32.WTSUnRegisterSessionNotification, hwnd))
        handle = u.RegisterSuspendResumeNotification(hwnd, 0)
        if handle:
            self._registrations.append((u.UnregisterSuspendResumeNotification, handle))
        self._guids = [_guid(GUID_ACDC_POWER_SOURCE), _guid(GUID_BATTERY_PERCENTAGE_REMAINING)]
        for guid in self._guids:
            handle = u.RegisterPowerSettingNotification(hwnd, ctypes.byref(guid), 0)
            if handle:
                self._registrations.append((u.UnregisterPowerSettingNotification, handle))
        self._register_usb()
        self.tracker.theme(read_light_theme())
        self._register_network()
        self._register_custom_sources()
        self._register_cpu_poll()

    def _register_cpu_poll(self) -> None:
        self._cpu_running = True
        threading.Thread(target=self._poll_cpu, daemon=True).start()

    def _poll_cpu(self) -> None:
        events.top_cpu_processes()  # discard: primes each process's cpu_percent() baseline
        while self._cpu_running:
            percent, processes = events.sample_cpu()
            self._last_cpu_processes = processes
            if self._cpu_running:
                self._emit(self.tracker.cpu(percent))

    def _register_custom_sources(self) -> None:
        for source in sources_for("win32"):
            try:
                source.start(self._emit_one)
            except Exception as error:  # one source's failure must not cost the rest
                events.log_line(f"listener: custom source {source.name} failed to start: {error}")
                continue
            self._custom_sources.append(source)

    def _emit_one(self, event: str, argument: str) -> None:
        self._emit([(event, argument)])

    def _register_usb(self) -> None:
        wintypes = self.wintypes
        usb = _guid(GUID_DEVINTERFACE_USB_DEVICE)

        class DEV_BROADCAST_DEVICEINTERFACE_W(ctypes.Structure):
            _fields_ = [
                ("dbcc_size", wintypes.DWORD), ("dbcc_devicetype", wintypes.DWORD),
                ("dbcc_reserved", wintypes.DWORD), ("dbcc_classguid", type(usb)),
                ("dbcc_name", ctypes.c_wchar * 1),
            ]

        filter_ = DEV_BROADCAST_DEVICEINTERFACE_W()
        filter_.dbcc_size = ctypes.sizeof(filter_)
        filter_.dbcc_devicetype = DBT_DEVTYP_DEVICEINTERFACE
        filter_.dbcc_classguid = usb
        handle = self.user32.RegisterDeviceNotificationW(self.hwnd, ctypes.byref(filter_), 0)
        if handle:
            self._registrations.append((self.user32.UnregisterDeviceNotification, handle))

    def _register_network(self) -> None:
        wintypes = self.wintypes
        get_hint = getattr(self.iphlpapi, "GetNetworkConnectivityHint", None)
        notify = getattr(self.iphlpapi, "NotifyNetworkConnectivityHintChange", None)
        if get_hint is None or notify is None:
            # Windows 10 before 2004 has neither; the network event is then not raised.
            return
        level = self.network_level()
        if level:
            self.tracker.network(level)
        # The hint itself is passed by value (by hidden pointer on x64); the callback ignores
        # it and only wakes the window, which reads the settled level on its timer.
        callback_type = ctypes.WINFUNCTYPE(None, wintypes.LPVOID, wintypes.LPVOID)
        hwnd = self.hwnd

        def changed(_context, _hint) -> None:
            self.user32.PostMessageW(hwnd, WM_APP_NETWORK, 0, 0)

        callback = callback_type(changed)
        self._callbacks.append(callback)
        handle = wintypes.HANDLE()
        notify.argtypes = [callback_type, wintypes.LPVOID, wintypes.BOOLEAN, ctypes.POINTER(wintypes.HANDLE)]
        if notify(callback, None, False, ctypes.byref(handle)) == 0:
            self._network_handle = handle

    def network_level(self) -> str | None:
        hint = (ctypes.c_int * 3)()
        if self.iphlpapi.GetNetworkConnectivityHint(ctypes.byref(hint)) != 0:
            return None
        return NETWORK_LEVELS.get(hint[0])

    def _emit(self, fired: list[tuple[str, str]]) -> None:
        from jiuwenswarm.desktop_events import preferences

        for event, argument in fired:
            if not preferences.event_enabled(event):
                # Switched off on the settings page: no notification, hooks or prompt.
                events.log_line(f"listener: {event} is turned off in settings")
                continue
            events.log_line(f"listener: {event}" + (f" {argument}" if argument else ""))
            if event == "power-changed":
                # notify_power_changed() blocks for the balloon's display time; this runs
                # on the hidden window's message-pump thread, so it must not block here.
                threading.Thread(
                    target=events.notify_power_changed, args=(argument,), daemon=True,
                ).start()
            elif event == "cpu-high":
                # Same reasoning: don't block the message pump (here) or the poll thread
                # (which called us) on the balloon's display time.
                threading.Thread(
                    target=events.notify_cpu_high, args=(argument, self._last_cpu_processes), daemon=True,
                ).start()
            try:
                self.spawn(event, argument)
            except Exception as error:  # a failed spawn must not end the listener
                events.log_line(f"listener: could not fire {event}: {error}")

    def _window_proc(self, hwnd, message, wparam, lparam):
        try:
            handled = self._handle(message, wparam, lparam)
        except Exception as error:  # an exception escaping a WNDPROC would kill the process
            events.log_line(f"listener: error handling message {message:#x}: {error}")
            handled = None
        if handled is not None:
            return handled
        return self.user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _handle(self, message: int, wparam: int, lparam: int) -> int | None:
        if message == WM_POWERBROADCAST:
            if wparam == PBT_APMSUSPEND:
                self._emit([("suspend", "")])
            elif wparam == PBT_APMRESUMEAUTOMATIC:
                self._emit([("resume", "")])
            elif wparam == PBT_POWERSETTINGCHANGE and lparam:
                self._power_setting(lparam)
            return 1
        if message == WM_WTSSESSION_CHANGE:
            if wparam == WTS_SESSION_LOCK:
                self._emit([("lock", "")])
            elif wparam == WTS_SESSION_UNLOCK:
                self._emit([("unlock", "")])
            return 0
        if message == WM_SETTINGCHANGE:
            area = ctypes.wstring_at(lparam) if lparam else ""
            if area == "ImmersiveColorSet":
                self._emit(self.tracker.theme(read_light_theme()))
            return None
        if message == WM_DEVICECHANGE:
            if wparam in (DBT_DEVICEARRIVAL, DBT_DEVICEREMOVECOMPLETE) and lparam:
                self._device(wparam == DBT_DEVICEARRIVAL, lparam)
            return 1
        if message == WM_APP_NETWORK:
            # Interfaces flap several times while a connection comes up; wait for it to settle.
            self.user32.SetTimer(self.hwnd, NETWORK_TIMER_ID, NETWORK_SETTLE_MS, None)
            return 0
        if message == WM_TIMER and wparam == NETWORK_TIMER_ID:
            self.user32.KillTimer(self.hwnd, NETWORK_TIMER_ID)
            level = self.network_level()
            if level:
                self._emit(self.tracker.network(level))
            return 0
        if message == WM_CLOSE:
            self.user32.DestroyWindow(self.hwnd)
            return 0
        if message == WM_DESTROY:
            self._unregister()
            self.user32.PostQuitMessage(0)
            return 0
        return None

    def _power_setting(self, lparam: int) -> None:
        # POWERBROADCAST_SETTING: GUID PowerSetting; DWORD DataLength; UCHAR Data[].
        guid = bytes(ctypes.string_at(lparam, 16))
        value = ctypes.c_uint32.from_address(lparam + 20).value
        if guid == bytes(self._guids[0]):
            self._emit(self.tracker.power_source(value != 0))
        elif guid == bytes(self._guids[1]):
            self._emit(self.tracker.battery(value))

    def _device(self, added: bool, lparam: int) -> None:
        # DEV_BROADCAST_HDR: DWORD size, devicetype, reserved.
        kind = ctypes.c_uint32.from_address(lparam + 4).value
        if kind == DBT_DEVTYP_VOLUME:
            # DEV_BROADCAST_VOLUME: header, DWORD unitmask, WORD flags.
            mask = ctypes.c_uint32.from_address(lparam + 12).value
            for letter in drive_letters(mask):
                self._emit(self.tracker.device(added, letter, time.monotonic()))
        elif kind == DBT_DEVTYP_DEVICEINTERFACE:
            # DEV_BROADCAST_DEVICEINTERFACE_W: header, GUID, then the name.
            name = device_interface_name(ctypes.wstring_at(lparam + 28))
            self._emit(self.tracker.device(added, name, time.monotonic()))

    def _unregister(self) -> None:
        self._cpu_running = False
        for source in reversed(self._custom_sources):
            try:
                source.stop()
            except Exception as error:
                events.log_line(f"listener: custom source {source.name} failed to stop: {error}")
        self._custom_sources.clear()
        for unregister, handle in reversed(self._registrations):
            unregister(handle)
        self._registrations.clear()
        if self._network_handle is not None:
            self.iphlpapi.CancelMibChangeNotify2(self._network_handle)
            self._network_handle = None

    def run(self) -> None:
        """Create the window and pump messages until it is closed."""
        if self.hwnd is None:
            self.create()
        message = self.wintypes.MSG()
        while self.user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            self.user32.TranslateMessage(ctypes.byref(message))
            self.user32.DispatchMessageW(ctypes.byref(message))

    def close(self) -> None:
        """Ask the window to close; safe from any thread."""
        if self.hwnd:
            self.user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)


# --- one listener per data root --------------------------------------------------------

def _mutex_name() -> str:
    root = str(get_user_workspace_dir().resolve()).lower()
    return "Local\\JiuwenSwarmDesktopEvents-" + hashlib.sha1(root.encode("utf-8")).hexdigest()[:16]


def acquire_single_instance():
    """A named mutex held for the listener's life; None when another listener holds it."""
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, False, _mutex_name())
    if not handle or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle


def write_state(hwnd: int) -> None:
    path = events.listener_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": os.getpid(), "hwnd": hwnd}), encoding="utf-8")


def read_state() -> dict | None:
    """The running listener's pid and window, or None when no listener is running."""
    path = events.listener_state_path()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    pid = wintypes.DWORD()
    hwnd = state.get("hwnd")
    if not hwnd or not user32.IsWindow(hwnd):
        return None
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value != state.get("pid"):
        return None
    return state


def stop_listener(timeout: float = 5.0) -> bool:
    """Close the running listener's window; True once it is gone."""
    state = read_state()
    if state is None:
        return False
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW(state["hwnd"], WM_CLOSE, 0, 0)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if read_state() is None:
            return True
        time.sleep(0.1)
    return False


def listen(boot: bool, battery_threshold: int, cpu_threshold: int = DEFAULT_CPU_THRESHOLD) -> int:
    """The listener process: one per data root, ``post-boot`` first when started at sign-in."""
    if sys.platform != "win32":
        raise OSError("the desktop events listener runs on Windows only")
    mutex = acquire_single_instance()
    if mutex is None:
        events.log_line("listener: already running")
        return 0
    listener = Listener(battery_threshold=battery_threshold, cpu_threshold=cpu_threshold)
    hwnd = listener.create()
    write_state(hwnd)
    events.log_line(f"listener: started (pid {os.getpid()})")
    if boot:
        listener._emit([("post-boot", "")])
    try:
        listener.run()
    finally:
        events.listener_state_path().unlink(missing_ok=True)
        events.log_line("listener: stopped")
    return 0
