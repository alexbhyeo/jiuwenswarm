# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``jiuwenswarm-events``: fire desktop events, run the listener, and set the bridge up."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from jiuwenswarm.desktop_events.tracker import DEFAULT_CPU_THRESHOLD

# Each sample is a starting point that only reads and reports. A headless turn runs with
# JiuwenSwarm's own permission settings, which allow every tool by default, so a prompt that
# asks for changes gets them made with the user's rights.
SAMPLE_PROMPTS: dict[str, str] = {
    # Fired by the macOS popups' buttons (macos.agent_action), not by the OS itself.
    "power-saving": (
        "The user unplugged the charger and clicked Power saving in the JiuwenSwarm popup. Dim the "
        "screen by running {python} -m jiuwenswarm.desktop_events brightness --dim 25 (it prints "
        "Screen brightness: <before>% -> <after>%; plugging in restores it). Do nothing else to the "
        "system. Then report it with {python} -m jiuwenswarm.desktop_events notify --title <title> "
        "<line> <line>, in Simplified Chinese if this language code is zh, otherwise in English: "
        "{{argument}}"
    ),
    "cpu-optimise": (
        "In the JiuwenSwarm Optimise form the user ticked apps to stop. The selection is: "
        "{{argument}}. Its first word is the popup language code (zh or en), the rest are the PIDs "
        "of the chosen apps. Stop exactly those by running {python} -m jiuwenswarm.desktop_events "
        "stop-apps <the PIDs>; do not stop anything else or use any other command to stop "
        "processes, since stop-apps refuses apps that are not safe to stop. Then report what it "
        "printed with {python} -m jiuwenswarm.desktop_events notify --title <title> <line> <line>, "
        "one app per line, in Simplified Chinese if the language code is zh, otherwise in English."
    ),
    "post-boot": (
        "The user has just signed in to {os}. Check free space on the system drive and whether "
        "a restart is pending, and answer in two short lines. Do not change anything."
    ),
    "post-update": (
        "{os} has just installed the update {{argument}}. Say in one or two lines what this update "
        "is for and whether a restart is needed. Do not change anything."
    ),
    "pre-update": (
        "An update is about to start. List in one line anything that would be lost by a restart, "
        "such as unsaved work in open editors. Do not change anything."
    ),
    "theme-set": (
        "{os} has just switched to {{argument}} mode. Answer in one line which theme is active now. "
        "Do not change anything."
    ),
    "font-set": "The font was set to {{argument}}. Answer in one line. Do not change anything.",
    "battery-low": (
        "The battery is at {{argument}}% and discharging. Name, in one line, the apps using the most "
        "CPU right now. Do not change anything."
    ),
    "resume": "The computer has just woken from sleep. Answer in one line how long it was asleep. Do not change anything.",
    "network-changed": (
        "The network connection is now: {{argument}}. Answer in one line which network interface is in use. "
        "Do not change anything."
    ),
    "device-added": (
        "A device was just connected: {{argument}}. Answer in one line what the device is. "
        "Do not change anything."
    ),
}


def _set_data_dir(data_dir: str | None) -> None:
    # Before any path is resolved: the paths module caches the data root on first use.
    if data_dir:
        os.environ["JIUWENSWARM_DATA_DIR"] = str(Path(data_dir).resolve())


def backend():
    """The listener and its registrations for this OS, or None where there is none."""
    if sys.platform == "win32":
        from jiuwenswarm.desktop_events import windows

        return windows
    if sys.platform == "darwin":
        from jiuwenswarm.desktop_events import macos

        return macos
    return None


def _os_name() -> str:
    return {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "the system")


def write_samples() -> list[Path]:
    """Create the hook folders and the ``.md.sample`` prompts; never overwrite the user's files."""
    from jiuwenswarm.desktop_events import events

    written: list[Path] = []
    for event in events.EVENTS:
        events.hooks_dir(event).mkdir(parents=True, exist_ok=True)
    for event, prompt in SAMPLE_PROMPTS.items():
        sample = events.prompt_path(event).with_name(f"{event}.md.sample")
        sample.parent.mkdir(parents=True, exist_ok=True)
        if not sample.exists():
            text = prompt.replace("{os}", _os_name()).replace("{python}", sys.executable)
            sample.write_text(text + "\n", encoding="utf-8")
            written.append(sample)
    return written


def _cmd_fire(args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import events

    if not events.is_event_name(args.event):
        print(f"Invalid event name: {args.event}", file=sys.stderr)
        return 2
    log = events.fire(args.event, args.argument)
    if log is not None:
        print(f"JiuwenSwarm is running in the background; its answer goes to {log}")
    return 0


def _cmd_run_agent(args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import events

    return events.run_agent(args.event, args.argument, Path(args.log))


def _cmd_notify(args: argparse.Namespace) -> int:
    """Show a notification now: the bee mascot popup on macOS (a plain dialog if it cannot
    start), the platform notification elsewhere. Each ``lines`` item is one line."""
    from jiuwenswarm.desktop_events import events

    body = "\n".join(args.lines)
    if sys.platform == "darwin":
        from jiuwenswarm.desktop_events import macos

        shown = macos.show_mascot_notification(
            args.title, body, action_label=args.action_label, action_target=args.action_target,
            actions=[tuple(action) for action in args.extra_action],
        ) or macos.show_notification(args.title, body)
    else:
        shown = events.notify(args.title, body)
    return 0 if shown else 1


def _cmd_brightness(args: argparse.Namespace) -> int:
    """Show, dim or restore the main display's brightness (macOS)."""
    if sys.platform != "darwin":
        print("Screen brightness is supported on macOS only.", file=sys.stderr)
        return 1
    from jiuwenswarm.desktop_events import macos

    try:
        if args.dim is not None:
            before, after = macos.dim_screen(args.dim / 100)
            print(f"Screen brightness: {round(before * 100)}% -> {round(after * 100)}%")
        elif args.restore:
            restored = macos.restore_brightness()
            print("Nothing to restore." if restored is None else f"Screen brightness restored to {round(restored * 100)}%")
        else:
            print(f"Screen brightness: {round(macos.get_brightness() * 100)}%")
    except OSError as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


def _cmd_optimise(args: argparse.Namespace) -> int:
    """Show the optimise form: the busiest apps that are safe to stop (macOS)."""
    if sys.platform != "darwin":
        print("The optimise form is supported on macOS only.", file=sys.stderr)
        return 1
    from jiuwenswarm.desktop_events import macos

    return 0 if macos.show_optimise_form(args.language) else 1


def _cmd_stop_apps(args: argparse.Namespace) -> int:
    """Stop the apps with these main PIDs, if each is still safe to stop (macOS)."""
    if sys.platform != "darwin":
        print("Stopping apps is supported on macOS only.", file=sys.stderr)
        return 1
    from jiuwenswarm.desktop_events import macos

    results = macos.stop_apps(args.pids)
    for pid, name, outcome in results:
        label = {"stopped": "Stopped", "refused": "Refused (not safe to stop)", "gone": "Already gone"}[outcome]
        print(f"{label}: {name or '?'} (PID {pid})")
    return 0 if all(outcome != "refused" for _pid, _name, outcome in results) else 1


_LANGUAGE_NAMES = {"en": "EN (English)", "zh": "CN (Chinese)"}


def _cmd_language(args: argparse.Namespace) -> int:
    """Show or set the language of the built-in notifications (the unplug alert, and the
    cpu-high popup on macOS)."""
    from jiuwenswarm.desktop_events import events

    if args.language is None:
        print(f"Notification language: {_LANGUAGE_NAMES[events.notification_language()]}")
        return 0
    try:
        language = events.set_notification_language(args.language)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(f"Notification language set to {_LANGUAGE_NAMES[language]}; it applies from the next notification.")
    return 0


def _cmd_listen(args: argparse.Namespace) -> int:
    platform = backend()
    if platform is None:
        print("The listener runs on Windows and macOS; `jiuwenswarm-events fire` works here.", file=sys.stderr)
        return 1
    return platform.listen(args.boot, args.battery_threshold, args.cpu_threshold)


def _cmd_agent_serve(_args: argparse.Namespace) -> int:
    """What the desktop agent's LaunchAgent runs: a warm Runtime answering event prompts."""
    import asyncio

    from jiuwenswarm.desktop_events import agent_service

    if not agent_service.supported():
        print("The desktop agent needs Unix sockets (macOS or Linux).", file=sys.stderr)
        return 1
    return asyncio.run(agent_service.serve())


def _cmd_agent(args: argparse.Namespace) -> int:
    """Show, restart, start or stop the desktop agent (macOS)."""
    from jiuwenswarm.desktop_events import agent_service

    if args.action == "status":
        state = agent_service.ping_agent()
        if state is None:
            print("Desktop agent: not running (event prompts start a new jiuwenswarm-process)")
            return 1
        busy = "busy" if state.get("busy") else "idle"
        print(f"Desktop agent: running, pid {state.get('pid')}, {busy}, "
              f"{state.get('jobs', 0)} prompt(s) answered since {state.get('started')}")
        return 0
    if sys.platform != "darwin":
        print("Starting and stopping the desktop agent is supported on macOS only.", file=sys.stderr)
        return 1
    from jiuwenswarm.desktop_events import macos

    action = {"restart": macos.restart_agent, "start": macos.start_agent, "stop": macos.stop_agent}[args.action]
    if not action():
        print(f"Could not {args.action} the desktop agent; is it installed (jiuwenswarm-events install)?",
              file=sys.stderr)
        return 1
    print(f"Desktop agent: {args.action} requested")
    return 0


def _cmd_check_updates(_args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import macos

    return macos.check_updates()


def _cmd_install(args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import events

    for sample in write_samples():
        print(f"Wrote {sample}")
    print(f"Hooks: {events.events_root() / 'hooks' / '<event>.d'}")
    print(f"Prompts: rename a sample in {events.events_root() / 'agent-events'} to <event>.md to use it")
    platform = backend()
    if platform is None:
        print("The listener runs on Windows and macOS; `jiuwenswarm-events fire` works here.")
        return 0
    for name in platform.register_tasks(args.battery_threshold, args.cpu_threshold).values():
        print(f"Registered {name}")
    if not args.no_start and platform.read_state() is None:
        pid = events.spawn_detached(
            events.module_command(
                "listen",
                "--battery-threshold", str(args.battery_threshold),
                "--cpu-threshold", str(args.cpu_threshold),
            ),
        )
        print(f"Started the listener (pid {pid})")
    return 0


def _cmd_uninstall(_args: argparse.Namespace) -> int:
    platform = backend()
    if platform is None:
        print("Nothing is registered on this system.")
        return 0
    if platform.stop_listener():
        print("Stopped the listener")
    for name in platform.delete_tasks():
        print(f"Removed {name}")
    print("Hooks and prompts were kept.")
    return 0


def _cmd_stop(_args: argparse.Namespace) -> int:
    platform = backend()
    if platform is not None and platform.stop_listener():
        print("Stopped the listener")
        return 0
    print("No listener is running")
    return 1


def _cmd_status(_args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import events

    platform = backend()
    if platform is not None:
        state = platform.read_state()
        print(f"Listener: {'running, pid ' + str(state['pid']) if state else 'not running'}")
        if state and state.get("sources"):
            print(f"Listening for: {', '.join(state['sources'])}")
        for name in platform.task_names().values():
            print(f"{name}: {'registered' if platform.task_exists(name) else 'missing'}")
    from jiuwenswarm.desktop_events import agent_service

    state = agent_service.ping_agent()
    print(f"Desktop agent: {'running, pid ' + str(state['pid']) if state else 'not running'}")
    agent = events.find_agent()
    print(f"JiuwenSwarm: {agent[0] if agent else 'jiuwenswarm-process not found'}")
    print(f"Log: {events.log_dir() / 'events.log'}")
    print()
    print(f"{'event':<16} {'hooks':>5}  prompt")
    for event in events.EVENTS:
        hooks = len(events.list_hooks(event))
        prompt = "on" if events.render_prompt(event, "") is not None else "-"
        print(f"{event:<16} {hooks:>5}  {prompt}")
    return 0


def _cmd_events(_args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import events

    for event, argument in events.EVENTS.items():
        print(f"{event:<16} {{{{argument}}}}: {argument}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jiuwenswarm-events",
        description="Run your hooks and a JiuwenSwarm prompt when the desktop raises an event.",
    )
    parser.add_argument("--data-dir", help="JiuwenSwarm data root; default JIUWENSWARM_DATA_DIR or ~/.jiuwenswarm.")
    commands = parser.add_subparsers(dest="command", required=True)

    fire = commands.add_parser("fire", help="Fire an event: run its hooks, then its prompt in the background.")
    fire.add_argument("event")
    fire.add_argument("argument", nargs="?", default="")
    fire.set_defaults(handler=_cmd_fire)

    notify = commands.add_parser(
        "notify", help="Show a notification now (the bee mascot popup on macOS); each LINE is one line.",
    )
    notify.add_argument("--title", required=True)
    notify.add_argument("--action-label", default="", help="Add a button with this text (macOS).")
    notify.add_argument("--action-target", default="", help="What the button opens: an app path or a URL (macOS).")
    notify.add_argument(
        "--extra-action", nargs=2, action="append", default=[], metavar=("LABEL", "TARGET"),
        help="Another button (macOS); TARGET may also be event:<name>[:<argument>] to fire an event.",
    )
    notify.add_argument("lines", nargs="+", metavar="LINE")
    notify.set_defaults(handler=_cmd_notify)

    language = commands.add_parser(
        "language", help="Show, or set to EN or CN, the language of the built-in notifications (unplug, cpu-high popup).",
    )
    language.add_argument("language", nargs="?", metavar="EN|CN")
    language.set_defaults(handler=_cmd_language)

    brightness = commands.add_parser(
        "brightness", help="Show the screen brightness, dim it (remembering the level), or restore it (macOS).",
    )
    which = brightness.add_mutually_exclusive_group()
    which.add_argument(
        "--dim", type=int, metavar="POINTS",
        help="Lower the brightness by POINTS percent (not below 10%%); plugging in restores it.",
    )
    which.add_argument("--restore", action="store_true", help="Put back the brightness from before --dim.")
    brightness.set_defaults(handler=_cmd_brightness)

    optimise = commands.add_parser(
        "optimise", help="Show a form of the busiest apps that are safe to stop; Stop asks the agent (macOS).",
    )
    optimise.add_argument("language", nargs="?", help="en or zh; default the notification language.")
    optimise.set_defaults(handler=_cmd_optimise)

    stop_apps = commands.add_parser(
        "stop-apps", help="Stop these apps by main PID, refusing any that is not safe to stop (macOS).",
    )
    stop_apps.add_argument("pids", nargs="+", type=int, metavar="PID")
    stop_apps.set_defaults(handler=_cmd_stop_apps)

    listen = commands.add_parser("listen", help="Run the listener (Windows or macOS) in the foreground.")
    listen.add_argument("--boot", action="store_true", help="Fire post-boot once the listener is up.")
    listen.add_argument("--battery-threshold", type=int, default=10, help="Percentage for battery-low (default 10).")
    listen.add_argument(
        "--cpu-threshold", type=int, default=DEFAULT_CPU_THRESHOLD,
        help=f"Percentage for cpu-high (default {DEFAULT_CPU_THRESHOLD}).",
    )
    listen.set_defaults(handler=_cmd_listen)

    install = commands.add_parser("install", help="Write the sample prompts, register the tasks, start the listener.")
    install.add_argument("--battery-threshold", type=int, default=10, help="Percentage for battery-low (default 10).")
    install.add_argument(
        "--cpu-threshold", type=int, default=DEFAULT_CPU_THRESHOLD,
        help=f"Percentage for cpu-high (default {DEFAULT_CPU_THRESHOLD}).",
    )
    install.add_argument("--no-start", action="store_true", help="Register only; the listener starts at next sign-in.")
    install.set_defaults(handler=_cmd_install)

    commands.add_parser("uninstall", help="Stop the listener and remove the tasks; keeps hooks and prompts.").set_defaults(
        handler=_cmd_uninstall,
    )
    commands.add_parser("stop", help="Stop the running listener.").set_defaults(handler=_cmd_stop)
    commands.add_parser("status", help="Show the listener, the tasks, and which events have hooks or a prompt.").set_defaults(
        handler=_cmd_status,
    )
    commands.add_parser("events", help="List the events and what {{argument}} holds for each.").set_defaults(
        handler=_cmd_events,
    )

    commands.add_parser("check-updates", help=argparse.SUPPRESS).set_defaults(handler=_cmd_check_updates)
    commands.add_parser("agent-serve", help=argparse.SUPPRESS).set_defaults(handler=_cmd_agent_serve)
    agent = commands.add_parser(
        "agent", help="The desktop agent, a warm JiuwenSwarm that answers event prompts: status, restart, start, stop.",
    )
    agent.add_argument("action", nargs="?", default="status", choices=["status", "restart", "start", "stop"])
    agent.set_defaults(handler=_cmd_agent)

    run_agent = commands.add_parser("run-agent", help=argparse.SUPPRESS)
    run_agent.add_argument("event")
    run_agent.add_argument("argument")
    run_agent.add_argument("--log", required=True)
    run_agent.set_defaults(handler=_cmd_run_agent)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _set_data_dir(args.data_dir)
    return args.handler(args)
