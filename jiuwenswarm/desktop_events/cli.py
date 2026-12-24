# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``jiuwenswarm-events``: fire desktop events, run the listener, and set the bridge up."""

from __future__ import annotations

import argparse
import json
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

# The stock watch writes these on first use (stocks.ensure_prompts); install offers them as samples too.
from jiuwenswarm.desktop_events.stocks import PROMPTS as _STOCK_PROMPTS  # noqa: E402

SAMPLE_PROMPTS.update(_STOCK_PROMPTS)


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
    if args.event.startswith("custom-"):
        from jiuwenswarm.desktop_events import custom_events

        code, outcome = custom_events.fire(args.event, args.argument)
        print(outcome, file=sys.stdout if code == custom_events.DONE else sys.stderr)
        return code
    log = events.fire(args.event, args.argument)
    if log is not None:
        print(f"JiuwenSwarm is running in the background; its answer goes to {log}")
    return 0


def _cmd_custom(args: argparse.Namespace) -> int:
    """The custom events (Settings > System Monitoring): list them, fire one as a test, or show
    (and repair) the launcher apps call."""
    from jiuwenswarm.desktop_events import custom_events

    if args.action == "test":
        if not args.values:
            print("custom test: give the event's name (without custom-), and optionally its data", file=sys.stderr)
            return 2
        name, data = args.values[0], " ".join(args.values[1:])
        item = custom_events.find(custom_events.PREFIX + name)
        code, outcome = custom_events.fire(custom_events.PREFIX + name, data if data or item is None else item.sample, test=True)
        print(outcome, file=sys.stdout if code == custom_events.DONE else sys.stderr)
        return code
    if args.action == "launcher":
        path = custom_events.ensure_launcher()
        print(path if path else "Could not write the launcher.")
        return 0 if path else 1
    items = custom_events.load()
    if not items:
        print("No custom events yet: add them in Settings > System Monitoring.")
    for item in items:
        state = "on" if item.enabled else "off"
        print(f"{item.event:32} {item.action:6} {state:3}  {item.label or item.description}")
    path = custom_events.launcher_path()
    print(f"Apps fire them with: {path} <name> '<data>'")
    return 0


def _cmd_run_agent(args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import events

    return events.run_agent(args.event, args.argument, Path(args.log))


def _cmd_notify(args: argparse.Namespace) -> int:
    """Show a notification now: the bee mascot popup on macOS (a plain dialog if it cannot
    start), the platform notification elsewhere. Each ``lines`` item is one line; long lines
    wrap. The first line is a bold lead, unless ``--items`` makes every line an equal entry."""
    from jiuwenswarm.desktop_events import events

    if not events.notification_allowed("agent_messages"):
        print("Not shown: agent and hook notifications are turned off in settings.")
        return 0
    body = "\n".join(args.lines)
    if sys.platform == "darwin":
        from jiuwenswarm.desktop_events import macos

        shown = macos.show_mascot_notification(
            args.title, body, action_label=args.action_label, action_target=args.action_target,
            actions=[tuple(action) for action in args.extra_action], wrap=True, items=args.items,
        ) or macos.show_notification(args.title, body)
    else:
        shown = events.notify(args.title, body)
    return 0 if shown else 1


def _cmd_code(args: argparse.Namespace) -> int:
    """Show or change the VS Code run check: how often to look for the terminal panel while none is on screen."""
    from jiuwenswarm.desktop_events import code_watch

    if args.action == "interval":
        if not args.values:
            print("code interval: give seconds, e.g. 30", file=sys.stderr)
            return 2
        try:
            code_watch.set_interval(int(args.values[0]))
        except ValueError as error:
            print(f"code interval: {error}", file=sys.stderr)
            return 2
    settings = code_watch.watch_settings()
    print(f"App: {settings['app']}")
    print(f"Terminal panel searched for every {settings['interval_seconds']} seconds while none is on screen")
    return 0


def _cmd_code_analyse(args: argparse.Namespace) -> int:
    """要 on the run error alert: analyse the failed run (the model reads the terminal and the
    code around the error) and show what it found."""
    if sys.platform != "darwin":
        print("The code analysis popup is supported on macOS only.", file=sys.stderr)
        return 1
    from jiuwenswarm.desktop_events import code_watch, events, macos

    language = args.language or events.notification_language()
    macos.show_code_analysing(language)
    analysis = code_watch.analyse_failure(language)
    shown = macos.show_code_analysis(analysis, language)
    print("Shown." if shown else "The popup could not be shown.")
    return 0 if shown else 1


def _cmd_code_copy(args: argparse.Namespace) -> int:
    """复制 on the analysis: put that fix's code on the clipboard; the bee has closed (as any of
    its buttons does) and stays closed. ``spec`` is ``<number>[:<language>]``."""
    if sys.platform != "darwin":
        print("Copying a fix is supported on macOS only.", file=sys.stderr)
        return 1
    from jiuwenswarm.desktop_events import code_watch, events, macos

    number_text, _sep, _language = (args.spec or "").partition(":")
    analysis = code_watch.saved_analysis()
    fixes = (analysis or {}).get("fixes") or []
    try:
        number = int(number_text)
        code = str(fixes[number - 1].get("code") or "") if number >= 1 else ""
    except (ValueError, IndexError, AttributeError):
        code = ""
    if not code.strip():
        print("No such fix to copy.", file=sys.stderr)
        return 1
    if not macos.copy_text(code):
        return 1
    events.log_line(f"code: fix {number} copied to the clipboard")
    print(f"Fix {number} copied.")
    return 0


def _cmd_code_ignore(args: argparse.Namespace) -> int:
    """不用 on the run error alert: nothing more is done; the saved terminal picture is deleted."""
    from jiuwenswarm.desktop_events import code_watch, events

    code_watch.forget_failure()
    events.log_line("code: analysis declined")
    return 0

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


def _cmd_stocks(args: argparse.Namespace) -> int:
    """Show or change the stock watch: the list, the alert threshold and the interval."""
    from jiuwenswarm.desktop_events import stocks

    if args.action in ("set", "threshold", "interval", "rescan", "mode") and not args.values:
        need = {"set": "codes or names", "threshold": "a percent, e.g. 3", "interval": "minutes, e.g. 5",
                "rescan": "seconds, e.g. 30", "mode": "levels or every"}
        print(f"stocks {args.action}: give {need[args.action]}", file=sys.stderr)
        return 2
    try:
        if args.action == "set":
            found, unmatched = stocks.resolve_entries(stocks.split_entries(" ".join(args.values)))
            if found:
                stocks.save_watchlist(found, "typed")
            for entry in unmatched:
                print(f"Not found: {entry}", file=sys.stderr)
            if not found:
                return 1
        elif args.action == "threshold":
            stocks.set_threshold(float(args.values[0]))
        elif args.action == "interval":
            stocks.set_interval(int(args.values[0]))
        elif args.action == "rescan":
            stocks.set_rescan(int(args.values[0]))
        elif args.action == "mode":
            stocks.set_alert_mode(args.values[0])
        elif args.action == "scan":
            return _scan_stocks(args)
    except ValueError as error:
        print(f"stocks {args.action}: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"stocks {args.action}: could not reach the quote service: {error}", file=sys.stderr)
        return 1
    settings = stocks.watch_settings()
    print(f"App: {settings['app']}")
    if settings["alert_mode"] == "every":
        print(f"Alert on every rise or fall since the last check (mode every), every "
              f"{settings['interval_minutes']} minute(s)")
    else:
        print(f"Alert at: {settings['threshold_percent']:g}% (each multiple, once a day), every "
              f"{settings['interval_minutes']} minute(s)")
    print(f"Window read again every {settings['rescan_seconds']} seconds")
    source = f" ({settings['source']}, {settings['updated']})" if settings["source"] else ""
    print(f"Watchlist{source}:")
    for stock in settings["stocks"]:
        print(f"  {stock.symbol:<10} {stock.name}")
    if not settings["stocks"]:
        print("  (none yet: found from the app's window when it opens, or set with `stocks set`)")
    return 0


def _scan_stocks(args: argparse.Namespace) -> int:
    """Read the watchlist from the app's window (or an image) now; print it, save nothing."""
    from jiuwenswarm.desktop_events import stock_ocr, stocks

    if args.image:
        text = stock_ocr.read_image(Path(args.image))
    else:
        app = stocks.watch_settings()["app"]
        pid = stocks.app_pid(app)
        if pid is None:
            print(f"{app} is not running.", file=sys.stderr)
            return 1
        text = stock_ocr.read_window(pid)
    found = stocks.stocks_from_text(text.lines) if text.lines else []
    for stock in found:
        print(f"{stock.symbol:<10} {stock.name}")
    if not found:
        print(f"No stocks found ({text.error or 'no codes with matching names in the text'}; "
              f"screen recording {'allowed' if text.permission else 'not allowed'}).", file=sys.stderr)
        return 1
    return 0


def _cmd_stock_report(args: argparse.Namespace) -> int:
    """Show the bee stock popup (what the agent runs); nothing is saved."""
    if sys.platform != "darwin":
        print("The stock report popup is supported on macOS only.", file=sys.stderr)
        return 1
    from jiuwenswarm.desktop_events import events, macos

    if not events.notification_allowed("agent_messages"):
        print("Not shown: agent and hook notifications are turned off in settings.")
        return 0
    language = args.language or events.notification_language()
    shown = macos.show_stock_report(args.title, args.line, language, kind=args.kind)
    print("Shown." if shown else "The popup could not be shown.")
    return 0 if shown else 1


def _cmd_stock_recheck(_args: argparse.Namespace) -> int:
    """What 重新检查 runs: restart the listener, so a screen-recording grant applies to it and
    the stock watch looks at the trading app again."""
    if sys.platform != "darwin":
        print("The stock watch runs on macOS only.", file=sys.stderr)
        return 1
    from jiuwenswarm.desktop_events import macos

    if not macos.restart_listener():
        print("Could not restart the listener; is it installed (jiuwenswarm-events install)?", file=sys.stderr)
        return 1
    print("Restarted the listener.")
    return 0


def _cmd_stock_details(args: argparse.Namespace) -> int:
    """What 详情 runs: the latest quotes and headlines for the watchlist, summarised by the
    agent (``stock-details``); a popup says so at once, as the answer takes a few seconds."""
    from jiuwenswarm.common.i18n import t
    from jiuwenswarm.desktop_events import events, stocks

    language = args.language or events.notification_language()
    on_mac = sys.platform == "darwin"
    if on_mac:
        from jiuwenswarm.desktop_events import macos
    try:
        argument = stocks.latest_argument(language)
    except OSError as error:
        print(f"Could not reach the quote service: {error}", file=sys.stderr)
        return 1
    if argument is None:
        message = t("desktop_events.stocks.no_watchlist", language=language)
        print(message, file=sys.stderr)
        if on_mac:
            macos.show_mascot_notification(t("desktop_events.stocks.details_wait_title", language=language), message)
        return 1
    stocks.ensure_prompts()
    if on_mac:
        macos.show_stock_details_wait(language)
    log = events.fire(stocks.DETAILS_EVENT, argument)
    print(f"Asked for the latest summary; answer in {log}" if log else "No stock-details prompt to run.")
    return 0


def _cmd_stock_analyse(args: argparse.Namespace) -> int:
    """What 分析 on a price alert runs: fresh quotes and headlines for its stocks, analysed in
    depth by the agent (``stock-analysis``); a popup says so at once, as it takes a while."""
    from jiuwenswarm.desktop_events import events, stocks

    language, symbols = stocks.parse_button_argument(args.argument or "")
    language = language if language in ("zh", "en") else events.notification_language()
    if not symbols:
        print("Name the stocks: <language> <symbol,symbol...>, for example zh sh600519,sz000001.", file=sys.stderr)
        return 1
    try:
        argument = stocks.argument_for(language, symbols)
    except OSError as error:
        print(f"Could not reach the quote service: {error}", file=sys.stderr)
        return 1
    stocks.ensure_prompts()
    if sys.platform == "darwin":
        from jiuwenswarm.desktop_events import macos

        names = [row["name"] for row in json.loads(argument.partition(" ")[2])] or symbols
        macos.show_stock_analysis_wait(language, names)
    log = events.fire(stocks.ANALYSIS_EVENT, argument)
    print(f"Asked for the analysis; answer in {log}" if log else "No stock-analysis prompt to run.")
    return 0


def _cmd_stock_trade(args: argparse.Namespace) -> int:
    """What 买卖 on a price alert runs: the trading app in front with the first stock's code
    on the clipboard. It never places an order."""
    if sys.platform != "darwin":
        print("Opening the trading app is supported on macOS only.", file=sys.stderr)
        return 1
    from jiuwenswarm.desktop_events import events, macos, stocks

    language, symbols = stocks.parse_button_argument(args.argument or "")
    language = language if language in ("zh", "en") else events.notification_language()
    if not symbols:
        print("Name the stock: <language> <symbol>, for example zh sh600519.", file=sys.stderr)
        return 1
    names = {stock.symbol: stock.name for stock in stocks.watch_settings()["stocks"]}
    symbol = symbols[0]
    opened = macos.open_for_trade(symbol, names.get(symbol, symbol), language)
    print(f"Opened the trading app; {stocks.trade_code(symbol)} is on the clipboard." if opened
          else "Could not open the trading app.")
    return 0 if opened else 1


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
    print(f"Language set to {_LANGUAGE_NAMES[language]} (Settings > General > Language); it applies from the next notification.")
    return 0


def _cmd_listen(args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import custom_events

    # Point the custom events launcher at this install again (JiuwenSwarm may have moved).
    custom_events.ensure_launcher()
    platform = backend()
    if platform is None:
        print("The listener runs on Windows and macOS; `jiuwenswarm-events fire` works here.", file=sys.stderr)
        return 1
    return platform.listen(args.boot, args.battery_threshold, args.cpu_threshold)


def _cmd_route(args: argparse.Namespace) -> int:
    """Show or set where event prompts are answered: auto, gateway or local."""
    from jiuwenswarm.desktop_events import events

    if args.route is None:
        print(f"Route: {events.agent_route()} ({_ROUTE_HELP[events.agent_route()]})")
        return 0
    try:
        route = events.set_agent_route(args.route)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(f"Route set to {route} ({_ROUTE_HELP[route]}); it applies from the next event.")
    return 0


_ROUTE_HELP = {
    "auto": "the Gateway when it is running, else a new jiuwenswarm-process",
    "gateway": "the Gateway only; nothing runs while it is not running",
    "local": "always a new jiuwenswarm-process",
}


def _cmd_check_updates(_args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import macos

    return macos.check_updates()


def _cmd_install(args: argparse.Namespace) -> int:
    from jiuwenswarm.desktop_events import events

    from jiuwenswarm.desktop_events import custom_events

    for sample in write_samples():
        print(f"Wrote {sample}")
    launcher = custom_events.ensure_launcher()
    if launcher is not None:
        print(f"Apps fire custom events with {launcher}")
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
    from jiuwenswarm.desktop_events import custom_events

    if custom_events.remove_launcher():
        print("Removed the custom events launcher")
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
    from jiuwenswarm.desktop_events import gateway_route

    gateway = gateway_route.discover_gateway()
    print(f"Gateway: {gateway or 'not running'} (route {events.agent_route()})")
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

    custom = commands.add_parser(
        "custom", help="Custom events (Settings > System Monitoring): list, test <name> [data], or launcher.",
    )
    custom.add_argument("action", nargs="?", default="list", choices=["list", "test", "launcher"])
    custom.add_argument("values", nargs="*", help="test: the name (without custom-), then the data.")
    custom.set_defaults(handler=_cmd_custom)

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
    notify.add_argument(
        "--items", action="store_true",
        help="Every line an equal entry, each on its own (no bold first line), e.g. one error per line.",
    )
    notify.add_argument("lines", nargs="+", metavar="LINE")
    notify.set_defaults(handler=_cmd_notify)

    language = commands.add_parser(
        "language", help="Show, or set to EN or CN, the app language (Settings > General > Language), which the built-in notifications follow.",
    )
    language.add_argument("language", nargs="?", metavar="EN|CN")
    language.set_defaults(handler=_cmd_language)

    stocks_parser = commands.add_parser(
        "stocks", help="The stock watch (macOS, 同花顺): show it, set the list, the alert threshold or the interval.",
    )
    stocks_parser.add_argument("action", nargs="?", default="show",
                               choices=["show", "set", "threshold", "interval", "rescan", "mode", "scan"])
    stocks_parser.add_argument(
        "values", nargs="*",
        help="set: codes or names; threshold: percent; interval: minutes; rescan: seconds; "
             "mode: levels (new multiples of the threshold, the default) or every (any rise or fall, for demos).",
    )
    stocks_parser.add_argument("--image", help="scan: read this image instead of the app's window.")
    stocks_parser.set_defaults(handler=_cmd_stocks)

    code_parser = commands.add_parser("code", help="The VS Code run check (macOS): show it or set how often it looks for the terminal.")
    code_parser.add_argument("action", nargs="?", default="show", choices=["show", "interval"])
    code_parser.add_argument("values", nargs="*", help="interval: seconds (10 or more).")
    code_parser.set_defaults(handler=_cmd_code)

    code_analyse = commands.add_parser("code-analyse", help=argparse.SUPPRESS)
    code_analyse.add_argument("language", nargs="?")
    code_analyse.set_defaults(handler=_cmd_code_analyse)

    code_copy = commands.add_parser("code-copy", help=argparse.SUPPRESS)
    code_copy.add_argument("spec", nargs="?", help="<number>[:<language>]: which fix to copy.")
    code_copy.set_defaults(handler=_cmd_code_copy)

    code_ignore = commands.add_parser("code-ignore", help=argparse.SUPPRESS)
    code_ignore.add_argument("language", nargs="?")
    code_ignore.set_defaults(handler=_cmd_code_ignore)

    report = commands.add_parser("stock-report", help=argparse.SUPPRESS)
    report.add_argument("--title", required=True)
    report.add_argument("--line", action="append", default=[])
    report.add_argument("--details", default="", help=argparse.SUPPRESS)  # ignored: older prompts still pass it
    report.add_argument("--language")
    report.add_argument("--kind", choices=["summary", "details"], default="summary")
    report.set_defaults(handler=_cmd_stock_report)

    details = commands.add_parser(
        "stock-details", help="Summarise the latest quotes and news of the watchlist now, as 详情 does (macOS popup).",
    )
    details.add_argument("language", nargs="?", help="en or zh; default the notification language.")
    details.set_defaults(handler=_cmd_stock_details)

    recheck = commands.add_parser(
        "stock-recheck", help="Restart the listener after allowing screen recording, for the stock watch (macOS).",
    )
    recheck.add_argument("language", nargs="?", help=argparse.SUPPRESS)
    recheck.set_defaults(handler=_cmd_stock_recheck)

    analyse = commands.add_parser(
        "stock-analyse", help="Analyse stocks in depth now, as 分析 on a price alert does (macOS popup).",
    )
    analyse.add_argument("argument", nargs="?", help="<language> <symbol,symbol...>, for example zh sh600519,sz000001.")
    analyse.set_defaults(handler=_cmd_stock_analyse)

    trade = commands.add_parser(
        "stock-trade", help="Open the trading app with a stock's code on the clipboard, as 买卖 does (macOS).",
    )
    trade.add_argument("argument", nargs="?", help="<language> <symbol>, for example zh sh600519.")
    trade.set_defaults(handler=_cmd_stock_trade)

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
    route = commands.add_parser(
        "route", help="Where event prompts are answered: auto (Gateway, else a new process), gateway or local.",
    )
    route.add_argument("route", nargs="?", type=str.lower, choices=["auto", "gateway", "local"])
    route.set_defaults(handler=_cmd_route)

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
