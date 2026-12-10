# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``jiuwenswarm-events``: fire desktop events, run the listener, and set the bridge up."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Each sample is a starting point that only reads and reports. A headless turn runs with
# JiuwenSwarm's own permission settings, which allow every tool by default, so a prompt that
# asks for changes gets them made with the user's rights.
SAMPLE_PROMPTS: dict[str, str] = {
    "post-boot": (
        "The user has just signed in to Windows. Check free space on the system drive and whether "
        "a restart is pending, and answer in two short lines. Do not change anything."
    ),
    "post-update": (
        "Windows Update has just installed: {{argument}}. Say in one or two lines what this update "
        "is for and whether a restart is needed. Do not change anything."
    ),
    "pre-update": (
        "An update is about to start. List in one line anything that would be lost by a restart, "
        "such as unsaved work in open editors. Do not change anything."
    ),
    "theme-set": (
        "Windows has just switched to {{argument}} mode. Answer in one line which theme is active now. "
        "Do not change anything."
    ),
    "font-set": "The font was set to {{argument}}. Answer in one line. Do not change anything.",
    "battery-low": (
        "The battery is at {{argument}}% and discharging. Name, in one line, the apps using the most "
        "CPU right now. Do not change anything."
    ),
    "resume": "The computer has just woken from sleep. Answer in one line how long it was asleep. Do not change anything.",
    "network-changed": (
        "The network connection is now: {{argument}}. Answer in one line which adapter is in use. "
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
            sample.write_text(prompt + "\n", encoding="utf-8")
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


def _cmd_listen(args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import windows

    return windows.listen(args.boot, args.battery_threshold)


def _cmd_install(args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import events

    for sample in write_samples():
        print(f"Wrote {sample}")
    print(f"Hooks: {events.events_root() / 'hooks'}\\<event>.d\\")
    print(f"Prompts: rename a sample in {events.events_root() / 'agent-events'} to <event>.md to use it")
    if sys.platform != "win32":
        print("The listener and scheduled tasks are Windows only; `jiuwenswarm-events fire` works here.")
        return 0
    from jiuwenswarm.desktop_events import windows

    for name in windows.register_tasks(args.battery_threshold).values():
        print(f"Registered task {name}")
    if not args.no_start and windows.read_state() is None:
        pid = events.spawn_detached(
            events.module_command("listen", "--battery-threshold", str(args.battery_threshold)),
        )
        print(f"Started the listener (pid {pid})")
    return 0


def _cmd_uninstall(_args: argparse.Namespace) -> int:
    if sys.platform != "win32":
        print("Nothing is registered outside Windows.")
        return 0
    from jiuwenswarm.desktop_events import windows

    if windows.stop_listener():
        print("Stopped the listener")
    for name in windows.delete_tasks():
        print(f"Deleted task {name}")
    print("Hooks and prompts were kept.")
    return 0


def _cmd_stop(_args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import windows

    if windows.stop_listener():
        print("Stopped the listener")
        return 0
    print("No listener is running")
    return 1


def _cmd_status(_args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import events

    if sys.platform == "win32":
        from jiuwenswarm.desktop_events import windows

        state = windows.read_state()
        print(f"Listener: {'running, pid ' + str(state['pid']) if state else 'not running'}")
        for name in windows.task_names().values():
            print(f"Task {name}: {'registered' if windows.task_exists(name) else 'missing'}")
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

    listen = commands.add_parser("listen", help="Run the Windows listener in the foreground.")
    listen.add_argument("--boot", action="store_true", help="Fire post-boot once the listener is up.")
    listen.add_argument("--battery-threshold", type=int, default=10, help="Percentage for battery-low (default 10).")
    listen.set_defaults(handler=_cmd_listen)

    install = commands.add_parser("install", help="Write the sample prompts, register the tasks, start the listener.")
    install.add_argument("--battery-threshold", type=int, default=10, help="Percentage for battery-low (default 10).")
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
