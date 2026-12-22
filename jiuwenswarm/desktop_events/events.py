# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Firing one desktop event: the user's hooks first, then JiuwenSwarm in the background."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import psutil
import yaml

from jiuwenswarm.common.i18n import t, try_normalize_preferred_language
from jiuwenswarm.common.paths import get_config_file, get_logs_dir, get_profile_data_dir, get_user_workspace_dir

# Every event the bridge knows, with what ``{{argument}}`` holds for it. The first six are
# Omarchy's hooks (``pre-update`` stands in for ``pre-refresh-pacman``); the rest are the
# desktop events Windows and macOS add. ``fire`` takes any other plain label too, so a user's own
# command can raise an event of its own.
EVENTS: dict[str, str] = {
    "post-boot": "empty: the user has signed in",
    "post-update": "the title of the installed update (Windows Update, or a macOS software update)",
    "pre-update": "empty: raised by an update command before it starts",
    "theme-set": "light or dark",
    "font-set": "the font name: raised by a font command",
    "battery-low": "the battery percentage",
    "power-changed": "battery when unplugged, ac when plugged in",
    "cpu-high": "the CPU percentage",
    "suspend": "empty: the computer is going to sleep",
    "resume": "empty: the computer woke up",
    "lock": "empty: the screen was locked",
    "unlock": "empty: the screen was unlocked",
    "network-changed": "internet, constrained, local or none; on macOS internet or none",
    "device-added": "Windows: a USB device path or a drive such as E:; macOS: USB <name> or /Volumes/<name>",
    "device-removed": "the same as device-added",
    # The stock watch (stocks.py), macOS: the listener sees the trading app (同花顺) start and stop.
    "stock-app-opened": "the popup language code: the watched trading app started",
    "stock-app-closed": "the popup language code: the watched trading app quit",
    "stock-summary": "the language code, then JSON quotes of the watchlist (name, symbol, price, change_pct, time)",
    # The code watch (code_watch.py), macOS: VS Code starts and stops; its code is reviewed.
    "code-app-opened": "the popup language code: Visual Studio Code started",
    "code-app-closed": "the popup language code: Visual Studio Code quit",
    "code-review": "the language code, then the text read from the VS Code window (secrets masked); "
                   "only without a vision model, which otherwise reviews a screenshot of the editor itself",
    "stock-price-up": "the language code, then JSON quotes and headlines of the stocks that rose past a new threshold level",
    "stock-price-down": "the language code, then JSON quotes and headlines of the stocks that fell past a new threshold level",
    "stock-analysis": "the language code, then JSON quotes and headlines fetched when 分析 was clicked on a price alert",
    "stock-details": "the language code, then JSON quotes and headlines fetched when 详情 was clicked",
}

_EVENT_NAME = re.compile(r"^[a-z0-9-]+$")

# The agent's own turn budget, and the wall clock after which the run is killed regardless,
# as Omarchy's ``--timeout 240`` inside ``RuntimeMaxSec=300``.
AGENT_TIMEOUT_SECONDS = 240
AGENT_KILL_SECONDS = 300
HOOK_TIMEOUT_SECONDS = 120

_IS_WINDOWS = sys.platform == "win32"
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def is_event_name(name: str) -> bool:
    """Whether ``name`` is a plain event label: it becomes a file name, so no paths."""
    return bool(_EVENT_NAME.match(name))


def events_root() -> Path:
    """The user's hooks and prompts: user data, so under the profile."""
    return get_profile_data_dir() / "desktop_events"


def hooks_dir(event: str) -> Path:
    return events_root() / "hooks" / f"{event}.d"


def prompt_path(event: str) -> Path:
    return events_root() / "agent-events" / f"{event}.md"


def log_dir() -> Path:
    return get_logs_dir() / "desktop_events"


def listener_state_path() -> Path:
    """Where the running listener records its pid and window: system state, not profile."""
    return get_user_workspace_dir() / "run" / "desktop-events-listener.json"


def instance_suffix() -> str:
    """Empty for the default data root; a short hash for any other, so instances never collide.

    Task and LaunchAgent names carry it, so a second data root (tests, another profile)
    registers its own instead of replacing the user's.
    """
    root = get_user_workspace_dir().resolve()
    default = (Path.home() / ".jiuwenswarm").resolve()
    if root == default:
        return ""
    return "-" + hashlib.sha1(str(root).lower().encode("utf-8")).hexdigest()[:8]


def log_line(message: str) -> None:
    """Append one line to ``events.log``: what fired, what ran, what failed."""
    directory = log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    with open(directory / "events.log", "a", encoding="utf-8") as handle:
        handle.write(f"{stamp} {message}\n")


def list_hooks(event: str) -> list[Path]:
    """The hooks that run for ``event``, in name order; ``.sample`` files are switched off."""
    directory = hooks_dir(event)
    if not directory.is_dir():
        return []
    return sorted(
        path for path in directory.iterdir()
        if path.is_file() and not path.name.endswith(".sample")
    )


def hook_command(path: Path, argument: str) -> list[str] | None:
    """How to run one hook script, or None for a file this platform cannot run.

    A batch file gets no argument on its command line: cmd.exe would read ``&`` or ``|`` in
    a device path or an update title as its own syntax. It reads ``%JIUWENSWARM_EVENT_ARGUMENT%``,
    which every hook gets as well.
    """
    suffix = path.suffix.lower()
    if suffix == ".py":
        return [sys.executable, str(path), argument]
    if _IS_WINDOWS:
        if suffix == ".ps1":
            return [
                "powershell.exe", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-File", str(path), argument,
            ]
        if suffix in (".cmd", ".bat"):
            return [str(path)]
        if suffix == ".exe":
            return [str(path), argument]
        return None
    if os.access(path, os.X_OK):
        return [str(path), argument]
    return None


@dataclass
class HookResult:
    path: Path
    returncode: int | None
    output: str = ""


def run_hooks(event: str, argument: str) -> list[HookResult]:
    """Run each hook in turn, as Omarchy does: one failing does not stop the rest."""
    results: list[HookResult] = []
    env = dict(os.environ, JIUWENSWARM_EVENT=event, JIUWENSWARM_EVENT_ARGUMENT=argument)
    for path in list_hooks(event):
        command = hook_command(path, argument)
        if command is None:
            log_line(f"{event}: skipped {path.name}: not a script this platform runs")
            results.append(HookResult(path, None, "not runnable"))
            continue
        try:
            completed = subprocess.run(
                command,
                cwd=path.parent,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=HOOK_TIMEOUT_SECONDS,
                creationflags=_CREATE_NO_WINDOW if _IS_WINDOWS else 0,
                check=False,
            )
            result = HookResult(path, completed.returncode, (completed.stdout + completed.stderr).strip())
        except subprocess.TimeoutExpired:
            result = HookResult(path, None, f"timed out after {HOOK_TIMEOUT_SECONDS}s")
        except OSError as error:
            result = HookResult(path, None, str(error))
        if result.returncode == 0:
            log_line(f"{event}: hook {path.name} ok")
        else:
            log_line(f"{event}: hook {path.name} failed ({result.returncode}): {result.output[:300]}")
        results.append(result)
    return results


def render_prompt(event: str, argument: str) -> str | None:
    """The event's prompt with ``{{argument}}`` filled in; None when there is nothing to run.
    A custom event's prompt comes from its definition (``custom_events``), not from a file."""
    if event.startswith("custom-"):
        from jiuwenswarm.desktop_events import custom_events

        return custom_events.prompt_for(event, argument)
    path = prompt_path(event)
    if not path.is_file():
        return None
    prompt = path.read_text(encoding="utf-8").replace("{{argument}}", argument)
    return prompt if prompt.strip() else None


def find_agent() -> list[str] | None:
    """``jiuwenswarm-process`` from the same install as this Python, else from PATH."""
    name = "jiuwenswarm-process.exe" if _IS_WINDOWS else "jiuwenswarm-process"
    beside = Path(sys.executable).with_name(name)
    if beside.is_file():
        return [str(beside)]
    found = shutil.which("jiuwenswarm-process")
    return [found] if found else None


def background_python() -> str:
    """The interpreter for detached runs: ``pythonw`` on Windows, so no console flashes up."""
    if _IS_WINDOWS:
        windowless = Path(sys.executable).with_name("pythonw.exe")
        if windowless.is_file():
            return str(windowless)
    return sys.executable


def spawn_detached(args: list[str]) -> int:
    """Start ``args`` so it outlives this process and whatever started it; returns its pid."""
    if _IS_WINDOWS:
        flags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
        try:
            # Leave Task Scheduler's job, which ends with the task that fired the event.
            process = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True,
                creationflags=flags | _CREATE_BREAKAWAY_FROM_JOB,
            )
        except OSError:
            # A job that forbids breaking away refuses the flag; run inside it instead.
            process = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags,
            )
    else:
        process = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
        )
    return process.pid


def module_command(*args: str) -> list[str]:
    """This package run in the background, with the data root pinned for the child."""
    return [
        background_python(), "-m", "jiuwenswarm.desktop_events",
        "--data-dir", str(get_user_workspace_dir()), *args,
    ]


def start_agent(event: str, argument: str) -> Path | None:
    """Start the event's JiuwenSwarm turn in the background; returns its log, or None."""
    if render_prompt(event, argument) is None:
        return None
    route = agent_route()
    if route == ROUTE_LOCAL and find_agent() is None:
        log_line(f"{event}: a prompt is set but jiuwenswarm-process was not found (route local)")
        return None
    directory = log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    log = directory / f"{event}-{stamp}-{os.getpid()}.log"
    pid = spawn_detached(module_command("run-agent", event, argument, "--log", str(log)))
    log_line(f"{event}: started JiuwenSwarm (pid {pid}), answer in {log.name}")
    return log


def run_agent(event: str, argument: str, log: Path) -> int:
    """One headless JiuwenSwarm turn for the event, its answer written to ``log``.

    With route ``auto`` (the default) the Gateway answers when it runs on this machine
    (``gateway_route``), otherwise a new ``jiuwenswarm-process`` runs the prompt. Route
    ``gateway`` never starts a process; route ``local`` never asks the Gateway. Once the
    prompt reached the Gateway it is not run again, whatever happens to the connection.
    """
    from jiuwenswarm.desktop_events import gateway_route

    prompt = render_prompt(event, argument)
    route = agent_route()
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "w", encoding="utf-8") as handle:
        handle.write(f"event: {event}\nargument: {argument}\nroute: {route}\n"
                     f"started: {datetime.now().astimezone().isoformat()}\n")
        if prompt is None:
            handle.write("nothing to run: no prompt\n")
            return 0
        handle.write(f"prompt:\n{prompt.strip()}\n\nanswer:\n")
        handle.flush()
        started = time.monotonic()
        if route != ROUTE_LOCAL:
            try:
                answer = gateway_route.ask_gateway(prompt, event, AGENT_TIMEOUT_SECONDS)
            except gateway_route.GatewayLost as error:
                answer = (-1, f"{error}\nthe Gateway connection ended before the answer; not run again\n")
            if answer is not None:
                code, output = answer
                handle.write(output)
                handle.write(f"\nexit: {code} after {time.monotonic() - started:.0f}s (gateway)\n")
                log_line(f"{event}: JiuwenSwarm finished with exit {code} (gateway), answer in {log.name}")
                return code
            if route == ROUTE_GATEWAY:
                handle.write("nothing run: the Gateway is not running (route gateway)\n")
                log_line(f"{event}: the Gateway is not running; route gateway, so nothing was run")
                return 0
        if event.startswith("custom-"):
            # A custom event's agent may only notify, which only the Gateway route enforces.
            handle.write("nothing run: custom events are answered only through the Gateway\n")
            log_line(f"{event}: the Gateway is not running; custom events do not start jiuwenswarm-process")
            return 0
        agent = find_agent()
        if agent is None:
            handle.write("nothing to run: no Gateway and no jiuwenswarm-process\n")
            return 0
        try:
            completed = subprocess.run(
                [*agent, "--timeout", str(AGENT_TIMEOUT_SECONDS), "--cwd", str(Path.home()), prompt],
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.STDOUT,
                timeout=AGENT_KILL_SECONDS,
                creationflags=_CREATE_NO_WINDOW if _IS_WINDOWS else 0,
                check=False,
            )
            code = completed.returncode
        except subprocess.TimeoutExpired:
            code = -1
            handle.write(f"\nkilled after {AGENT_KILL_SECONDS}s\n")
        handle.write(f"\nexit: {code} after {time.monotonic() - started:.0f}s (new process)\n")
    log_line(f"{event}: JiuwenSwarm finished with exit {code} (new process), answer in {log.name}")
    return code


def fire(event: str, argument: str = "") -> Path | None:
    """Fire ``event``: run its hooks now, then start its prompt in the background."""
    if not is_event_name(event):
        raise ValueError(f"invalid event name: {event!r}")
    log_line(f"{event}: fired" + (f" with {argument!r}" if argument else ""))
    run_hooks(event, argument)
    return start_agent(event, argument)


def fire_in_background(event: str, argument: str = "") -> int:
    """What the listener calls: fire in a child, so a slow hook never stalls the message loop."""
    return spawn_detached(module_command("fire", event, argument))


def notify(title: str, body: str) -> bool:
    """Show a native OS notification now; True once shown, best-effort.

    Independent of ``fire()``: a registered source (or a hook) can call this for something
    the user should see immediately, in addition to or instead of firing an event's hooks
    and prompt. Never raises; a failure or an unsupported platform is logged and returns
    False.
    """
    try:
        if _IS_WINDOWS:
            from jiuwenswarm.desktop_events import windows

            return windows.show_notification(title, body)
        if sys.platform == "darwin":
            from jiuwenswarm.desktop_events import macos

            return macos.show_notification(title, body)
    except Exception as error:
        log_line(f"notify: failed: {error}")
        return False
    log_line(f"notify: no notification backend for {sys.platform!r}")
    return False


# The English copy, also the default; desktop_events.unplugged.* in the i18n catalogs holds
# both languages.
UNPLUG_NOTIFICATION_TITLE = "Unplugged"
UNPLUG_NOTIFICATION_BODY = "Now running on battery power."
DEFAULT_NOTIFICATION_LANGUAGE = "en"


def settings_path() -> Path:
    """The user's desktop-events settings, next to their hooks and prompts."""
    return events_root() / "settings.json"


def _read_settings() -> dict:
    try:
        settings = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return settings if isinstance(settings, dict) else {}


def write_settings(settings: dict) -> None:
    """Replace ``settings.json``; written to a temporary file first, so a reader never sees half of it."""
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def language_config_file() -> Path:
    """``config.yaml``, whose ``preferred_language`` is the app's language (Settings > General >
    Language): the notifications follow it."""
    return get_config_file()


def notification_language() -> str:
    """``zh`` or ``en``: the app's language (Settings > General > Language), which the built-in
    notifications are shown in. Read fresh each time, so a change applies without restarting
    the listener; English when unset or unreadable."""
    try:
        data = yaml.safe_load(language_config_file().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        data = None
    language = try_normalize_preferred_language(data.get("preferred_language")) if isinstance(data, dict) else None
    return language or DEFAULT_NOTIFICATION_LANGUAGE


def set_notification_language(raw: str) -> str:
    """Set the app's language, which the notifications follow: ``en`` or ``cn`` (``zh`` and
    other aliases the i18n catalog accepts work too); returns it normalized to ``zh``/``en``.
    The web UI shows it under Settings > General > Language.

    Raises:
        ValueError: ``raw`` is not a language the notifications come in.
    """
    language = try_normalize_preferred_language(raw)
    if language is None:
        raise ValueError(f"unsupported language {raw!r}; use EN or CN")
    path = language_config_file()
    if path.is_file():
        from jiuwenswarm.common.config import set_preferred_language_in_config_file

        set_preferred_language_in_config_file(path, language)  # keeps the rest of the file and its comments
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"preferred_language: {language}\n", encoding="utf-8")
    return language


# Where event prompts are answered: "auto" tries the Gateway, then a new process.
ROUTE_AUTO = "auto"
ROUTE_GATEWAY = "gateway"
ROUTE_LOCAL = "local"
ROUTES = (ROUTE_AUTO, ROUTE_GATEWAY, ROUTE_LOCAL)


def agent_route() -> str:
    """``auto``, ``gateway`` or ``local``, read fresh each time; ``auto`` when unset or unknown."""
    route = str(_read_settings().get("route") or "").strip().lower()
    return route if route in ROUTES else ROUTE_AUTO


def set_agent_route(raw: str) -> str:
    """Store where event prompts are answered; returns the stored route.

    Raises:
        ValueError: ``raw`` is not one of ``ROUTES``.
    """
    route = raw.strip().lower()
    if route not in ROUTES:
        raise ValueError(f"unsupported route {raw!r}; use {', '.join(ROUTES)}")
    settings = _read_settings()
    settings["route"] = route
    write_settings(settings)
    return route


def unplug_notification(language: str | None = None) -> tuple[str, str]:
    """The unplug notification's ``(title, body)`` in ``language`` (default: the stored
    notification language)."""
    from jiuwenswarm.desktop_events import preferences

    language = language or notification_language()
    return (
        preferences.message("unplugged", "title", language),
        preferences.message("unplugged", "body", language),
    )


def notify_power_changed(argument: str) -> None:
    """Default behavior for the built-in ``power-changed`` event: tell the user right away
    when they unplug (``argument == "battery"``), in the stored notification language;
    plugging back in stays silent."""
    if argument == "battery" and notification_allowed("unplugged"):
        notify(*unplug_notification())


CPU_POLL_INTERVAL_SECONDS = 5.0
CPU_HIGH_NOTIFICATION_TITLE = "JiuwenSwarm: high CPU usage"
TOP_CPU_PROCESS_COUNT = 3


def top_cpu_processes(limit: int = TOP_CPU_PROCESS_COUNT) -> list[tuple[int, str, float]]:
    """The ``limit`` processes most responsible for CPU load right now, as ``(pid, name,
    percent)``, highest first; best-effort, skipping any process that exits or refuses access
    while being read.

    Each process's ``cpu_percent()`` is relative to its own last call, so this is only
    meaningful once something else has already called it at least once before (``sample_cpu``
    does, every poll).
    """
    processes: list[tuple[int, str, float]] = []
    for proc in psutil.process_iter(["pid", "name", "cpu_percent"]):
        try:
            percent = proc.info["cpu_percent"]
            if percent is None:
                continue
            processes.append((proc.info["pid"], proc.info["name"] or "?", percent))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    processes.sort(key=lambda item: item[2], reverse=True)
    return processes[:limit]


def sample_cpu() -> tuple[float, list[tuple[int, str, float]]]:
    """One CPU poll tick: blocks ``CPU_POLL_INTERVAL_SECONDS``, then returns the overall
    percentage over that window and the processes most responsible for it over the same
    window."""
    percent = psutil.cpu_percent(interval=CPU_POLL_INTERVAL_SECONDS)
    return percent, top_cpu_processes()


def format_cpu_notification(percent: str, processes: list[tuple[int, str, float]]) -> str:
    lines = [f"CPU at {percent}%"]
    lines += [f"{name} (PID {pid}): {usage:.0f}%" for pid, name, usage in processes]
    return "\n".join(lines)


def notification_allowed(notification_id: str) -> bool:
    """Whether a built-in popup is switched on in the settings page; logs it when not."""
    from jiuwenswarm.desktop_events import preferences

    if preferences.notification_enabled(notification_id):
        return True
    log_line(f"notify: {notification_id} is turned off in settings")
    return False


def notify_cpu_high(percent: str, processes: list[tuple[int, str, float]]) -> None:
    """Default behavior for the built-in ``cpu-high`` event: show the overall percentage and
    the processes the listener already found most responsible for it (passed in by the poll
    loop, not recomputed here: a fresh ``top_cpu_processes()`` call right now would read ~0%,
    having had no time since its own last call to measure a real delta)."""
    from jiuwenswarm.desktop_events import preferences

    if not notification_allowed("cpu_high"):
        return
    # The Windows balloon keeps its own English default; the user's text replaces it once typed.
    language = notification_language()
    title = preferences.custom_message("cpu_high", "title", language) or CPU_HIGH_NOTIFICATION_TITLE
    lead = preferences.custom_message("cpu_high", "body", language, percent=percent)
    body = format_cpu_notification(percent, processes)
    notify(title, f"{lead}\n{body}" if lead else body)
