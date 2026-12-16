# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Build jiuwenswarm/desktop_events/desktop_events_protocol.pdf, the desktop events developer guide.

The PDF is generated, so edit the text here and rebuild. ReportLab is not a project
dependency; run it in a throwaway environment from the repository root:

    uv run --no-project --with reportlab python scripts/build_desktop_events_protocol_pdf.py [OUT]

OUT defaults to jiuwenswarm/desktop_events/desktop_events_protocol.pdf. Keep the text ASCII:
the built-in Helvetica/Courier fonts have no CJK glyphs.
"""

import sys
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    KeepTogether, ListFlowable, ListItem, PageBreak, Paragraph, Preformatted, SimpleDocTemplate,
    Spacer, Table, TableStyle,
)

OUT = sys.argv[1] if len(sys.argv) > 1 else str(
    Path(__file__).resolve().parents[1] / "jiuwenswarm" / "desktop_events" / "desktop_events_protocol.pdf"
)

base = getSampleStyleSheet()
INK = colors.HexColor("#1f1f24")
MUTED = colors.HexColor("#5b5b66")
ACCENT = colors.HexColor("#c77d00")
CODE_BG = colors.HexColor("#f5f3fa")
RULE = colors.HexColor("#d9d5e6")

title = ParagraphStyle("title", parent=base["Title"], fontName="Helvetica-Bold", fontSize=24, leading=30,
                       textColor=INK, spaceAfter=4)
subtitle = ParagraphStyle("subtitle", parent=base["Normal"], fontName="Helvetica", fontSize=13, leading=18,
                          alignment=TA_CENTER, textColor=MUTED, spaceAfter=18)
h1 = ParagraphStyle("h1", parent=base["Heading1"], fontName="Helvetica-Bold", fontSize=16, leading=21,
                    textColor=INK, spaceBefore=16, spaceAfter=8, keepWithNext=1)
h2 = ParagraphStyle("h2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=12.5, leading=17,
                    textColor=INK, spaceBefore=10, spaceAfter=5, keepWithNext=1)
body = ParagraphStyle("body", parent=base["Normal"], fontName="Helvetica", fontSize=10, leading=14.5,
                      textColor=INK, spaceAfter=7)
small = ParagraphStyle("small", parent=body, fontSize=9, leading=12.5, textColor=MUTED)
cell = ParagraphStyle("cell", parent=body, fontSize=9, leading=12.5, spaceAfter=0)
cell_head = ParagraphStyle("cellhead", parent=cell, fontName="Helvetica-Bold")
code = ParagraphStyle("code", parent=base["Code"], fontName="Courier", fontSize=8.6, leading=11.2,
                      textColor=INK, backColor=CODE_BG, borderPadding=(6, 8, 6, 8), leftIndent=8,
                      rightIndent=8, spaceBefore=4, spaceAfter=10)
callout = ParagraphStyle("callout", parent=body, backColor=colors.HexColor("#fff6e0"),
                         borderColor=colors.HexColor("#f2c661"), borderWidth=0.8,
                         borderPadding=(7, 9, 7, 9), leftIndent=6, rightIndent=6, spaceBefore=6,
                         spaceAfter=12)


def c(text: str) -> str:
    """Inline code."""
    return f'<font face="Courier" size="9">{escape(text)}</font>'


def P(text: str, style=body) -> Paragraph:
    return Paragraph(text, style)


def code_block(text: str) -> Preformatted:
    return Preformatted(text.strip("\n"), code)


def table(rows, widths) -> Table:
    data = [[P(rows[0][i], cell_head) for i in range(len(rows[0]))]]
    data += [[P(value, cell) for value in row] for row in rows[1:]]
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#ece8fb")),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, RULE),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, RULE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return t


def bullets(items) -> ListFlowable:
    return ListFlowable(
        [ListItem(P(item), leftIndent=12) for item in items],
        bulletType="bullet", start="•", leftIndent=14, bulletFontSize=9,
    )


def steps(items) -> ListFlowable:
    return ListFlowable(
        [ListItem(P(item), leftIndent=14) for item in items],
        bulletType="1", leftIndent=16, bulletFontName="Helvetica-Bold", bulletFontSize=10,
    )


def footer(canvas, doc) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(MUTED)
    canvas.drawString(inch, 0.6 * inch, "JiuwenSwarm desktop events - developer guide")
    canvas.drawRightString(LETTER[0] - inch, 0.6 * inch, f"Page {doc.page}")
    canvas.restoreState()


story = []

# --- title ------------------------------------------------------------------------------------
story += [
    Spacer(1, 0.3 * inch),
    P("Desktop Events", title),
    P("Registering a Custom Event Source, and How Events Reach the Agent", subtitle),
    P(f"{c('jiuwenswarm.desktop_events')} is a protocol for developers to turn their own signal (a file "
      "watch, a poll against an SDK, a timer) into a JiuwenSwarm desktop event, without writing or "
      "registering a new long-running process."),
    P(f"Module: {c('jiuwenswarm/desktop_events/')}"),
    P(f"Protocol file: {c('jiuwenswarm/desktop_events/registry.py')}"),
    P("This edition also covers where an event's prompt runs - the always-on <b>desktop agent</b> "
      f"({c('agent_service.py')}), with a new {c('jiuwenswarm-process')} only as a fallback - and how the "
      "built-in macOS events show the bee mascot popup, its buttons and its forms.", small),
    P("<b>What changed in this edition.</b> Prompts are answered by a warm, always-running JiuwenSwarm "
      "Runtime instead of a new process per event (section 6). On macOS, " + c("notify()") + " shows a "
      "dialog rather than a Notification Center banner, which macOS dropped without permission, and the "
      "built-in events use the bee mascot popup with buttons that open apps, fire events or open forms "
      "(section 5).", callout),
]

# --- 1 ----------------------------------------------------------------------------------------
story += [
    P("1. What this protocol is for", h1),
    P(f"desktop_events already runs your hooks and a JiuwenSwarm prompt whenever an event fires - "
      f"{c('events.fire(event, argument)')} accepts any event name, not just the built-in ones. What was "
      f"missing was a supported way to decide when a new event should fire from your own signal, other "
      f"than editing {c('windows.py')} or {c('macos.py')} directly."),
    P(f"The {c('EventSource')} protocol in {c('registry.py')} closes that gap: you register an object "
      "that the already-running desktop-events listener starts once it is up, and stops when it shuts "
      "down. Your source owns its own thread, timer, or callback and calls back into the listener only "
      "when it has decided a real event happened."),
    P("<b>Scope:</b> this is a poll/callback protocol, not a native-message hook. A source cannot "
      "subscribe to a brand-new raw Windows message or macOS notification kind that the listener does "
      f"not already watch - that still requires changing {c('windows.py')}/{c('macos.py')}. It covers the "
      "common case: watch a file, poll a sensor or third-party SDK, run on a timer, and decide for "
      "yourself when that counts as an event."),
    P("1.1 Where it fits", h2),
    P("Two long-running processes do the work, both started at login by the platform's scheduler "
      "(LaunchAgents on macOS, Task Scheduler on Windows):"),
    table([
        ["Process", "What it does", "AI?"],
        ["Listener", "Turns raw OS signals (power, sleep, lock, theme, network, USB, volumes, CPU load) into "
         "events through its built-in sources - and your registered ones, each on its own thread so it "
         "never blocks the native message pump. Runs hooks, shows the built-in popups.", "No"],
        ["Desktop agent (macOS)", "Keeps one JiuwenSwarm Runtime started and answers each event prompt on "
         "it, one at a time, each in a fresh session. Without it, a new " + c("jiuwenswarm-process") +
         " runs every prompt (section 6).", "Yes, per prompt"],
    ], [1.25 * inch, 4.15 * inch, 1.1 * inch]),
    Spacer(1, 8),
    P("1.2 Firing an event vs. showing something", h2),
    P(f"These are two separate concerns, and the protocol keeps them separate. {c('emit(event, argument)')} "
      "runs the event's hooks and, if one exists, its JiuwenSwarm prompt - neither is visible to the user "
      "by itself (hooks run silently; the agent's answer lands in a log file unless the prompt tells the "
      f"agent to show a popup with {c('jiuwenswarm-events notify')}). To put something on screen the moment "
      f"your source decides something happened, call {c('events.notify(title, body)')} instead, or in "
      "addition - see section 5."),
]

# --- 2 ----------------------------------------------------------------------------------------
story += [
    P("2. The EventSource interface", h1),
    P(f"Implement an object with this shape (a {c('typing.Protocol')}, so no base class is required):"),
    code_block("""
from collections.abc import Callable
from typing import Protocol

EmitFn = Callable[[str, str], None]

class EventSource(Protocol):
    name: str                      # stable id; registration-conflict / log key only
    platforms: frozenset[str]      # which sys.platform values this source supports

    def start(self, emit: EmitFn) -> None:
        ...  # called once, after the listener's native window/run loop exists

    def stop(self) -> None:
        ...  # called once, when the listener shuts down
"""),
    table([
        ["Member", "Meaning"],
        [c("name"), "A stable string id. Used only to detect a duplicate registration and to label log "
                    "lines - it does not become an event name by itself."],
        [c("platforms"), f"The {c('sys.platform')} values this source runs on: {c('frozenset({\"win32\"})')}, "
                         f"{c('frozenset({\"darwin\"})')}, or both."],
        [c("start(emit)"), f"Called once the listener is up. Begin your own thread/timer/callback here. Call "
                           f"{c('emit(event, argument)')} whenever you decide a real event occurred. Raising "
                           "here is caught and logged by the listener; it does not stop the listener or any "
                           "other source."],
        [c("stop()"), "Called once, when the listener shuts down. Release whatever start set up. On Windows "
                      "this always runs before the process exits. On macOS the listener is normally ended "
                      "with SIGTERM, which this process never sees in Python, so stop is best-effort there."],
    ], [1.2 * inch, 5.3 * inch]),
    P("2.1 The emit callback", h2),
    P(f"{c('emit(event, argument)')} does exactly what every built-in source does on a real detection: it "
      f"writes a line to {c('events.log')} and spawns {c('fire_in_background')}, which runs your event's "
      "hooks and, if one exists, its JiuwenSwarm prompt - answered by the desktop agent when it is running, "
      f"otherwise by a new {c('jiuwenswarm-process')} (section 6). {c('event')} must match "
      f"{c('[a-z0-9-]+')}; {c('argument')} becomes {c('{{argument}}')} in your prompt and "
      f"{c('JIUWENSWARM_EVENT_ARGUMENT')} for your hooks."),
]

# --- 3 ----------------------------------------------------------------------------------------
story += [
    P("3. Step-by-step: registering your source", h1),
    steps([
        f"<b>Pick an event name.</b> Choose a name matching {c('[a-z0-9-]+')}, e.g. "
        f"{c('bluetooth-connected')}. You do not need to add it to {c('events.EVENTS')} - that dict is "
        "documentation metadata for the events/status CLI commands only, not an allow-list.",
        f"<b>Write hooks and/or a prompt for it</b> (optional, same as any event). Hooks: drop scripts in "
        f"{c('<profile>/desktop_events/hooks/<event>.d/')}. Prompt: create "
        f"{c('<profile>/desktop_events/agent-events/<event>.md')} with {c('{{argument}}')} where you want the "
        "argument substituted. Neither is required - with no prompt only hooks run; with neither, firing "
        "the event just logs it.",
        f"<b>Implement the EventSource class.</b> Give it {c('name')}, {c('platforms')}, {c('start(emit)')} and "
        f"{c('stop()')} as in section 2. Keep start non-blocking: spawn a thread, register a timer, or hand a "
        "callback to whatever SDK you are polling, then return.",
        f"<b>Register it at import time.</b> Call {c('register_source(MySource())')} from a module that is "
        "guaranteed to be imported before the listener starts - see section 7.",
        f"<b>Run the listener and verify.</b> Restart it ({c('jiuwenswarm-events stop')} then "
        f"{c('jiuwenswarm-events listen')}, or reinstall with {c('jiuwenswarm-events install')}). Trigger your "
        f"source's condition and confirm your event appears in {c('<root>/logs/desktop_events/events.log')}, "
        "that your hooks ran, and that the prompt's answer log says " + c("(desktop agent)") + ".",
    ]),
]

# --- 4 ----------------------------------------------------------------------------------------
story += [
    P("4. Worked example: polling a file for changes", h1),
    P(f"A minimal source that checks a marker file every five seconds and fires {c('marker-changed')} "
      f"whenever its contents change. Save it as, e.g., {c('my_company/desktop_sources.py')} anywhere on "
      f"{c('PYTHONPATH')}:"),
    code_block("""
import threading
from pathlib import Path

from jiuwenswarm.desktop_events.registry import register_source

MARKER = Path.home() / ".my-company" / "marker.txt"

class MarkerFileSource:
    name = "marker-file"
    platforms = frozenset({"win32", "darwin"})

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._last: str | None = None
        self._thread: threading.Thread | None = None

    def start(self, emit) -> None:
        def poll() -> None:
            while not self._stop.wait(5.0):
                try:
                    text = MARKER.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                if self._last is not None and text != self._last:
                    emit("marker-changed", text)
                self._last = text

        self._thread = threading.Thread(target=poll, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

register_source(MarkerFileSource())
"""),
    P("4.1 Common mistakes", h2),
    bullets([
        "<b>Firing on the first read.</b> Record a baseline on the first observation and only call emit on a "
        "real change after that - otherwise every listener restart fires a spurious event.",
        "<b>Blocking inside start().</b> It runs on the listener's own startup path; a blocking call there "
        "delays every other source and, on Windows, the hidden window itself.",
        f"<b>Reusing another source's name.</b> {c('register_source')} raises {c('ValueError')} on a duplicate "
        "name; pick something namespaced to your project.",
        "<b>Assuming stop() always runs on macOS.</b> The normal stop path there is SIGTERM, which this "
        "process never sees in Python.",
        "<b>Writing a prompt that acts without guard rails.</b> The desktop agent acts on your prompt with "
        "the user's permissions. Point it at a checked command (as the built-in " + c("cpu-optimise") +
        " prompt does with " + c("stop-apps") + ") rather than letting it improvise system changes.",
    ]),
]

# --- 5 ----------------------------------------------------------------------------------------
story += [
    P("5. Showing something immediately", h1),
    P(f"{c('emit()')} never puts anything on screen by itself. If your source should also show something the "
      f"moment it decides an event happened, call {c('jiuwenswarm.desktop_events.events.notify(title, body)')} "
      "- independently of emit: use one, the other, or both."),
    code_block("""
from jiuwenswarm.desktop_events import events

def start(self, emit) -> None:
    ...
    events.notify("Marker changed", text)    # on screen, right now
    emit("marker-changed", text)              # hooks + prompt, in the background
"""),
    table([
        ["Platform", "Mechanism"],
        ["Windows", f"{c('windows.show_notification()')} creates a hidden window that exists only for this one "
                    f"call, then raises a notification-area balloon via {c('Shell_NotifyIconW')}."],
        ["macOS", f"{c('macos.show_notification()')} opens a dialog ({c('osascript')} "
                  f"{c('display dialog')}) with the bee icon and one OK button, detached, closing itself after "
                  "30 seconds. It needs no permission: the old Notification Center banner posted as Script "
                  "Editor and was silently dropped unless the user had granted it notifications."],
    ], [1.0 * inch, 5.5 * inch]),
    P("Best-effort, like every built-in source: a failure or an unsupported platform logs a line and returns "
      f"False; it never raises out of {c('notify()')} into your source."),
    P("5.1 The bee mascot popup (macOS)", h2),
    P(f"The built-in macOS events use a richer popup, {c('macos.show_mascot_notification(title, body, ...)')}: "
      "the animated bee flies in from the bottom-right corner and a card pops up beside it. It is a "
      f"borderless, transparent WebKit panel run by {c('assets/mascot_popup.js')} under "
      f"{c('osascript -l JavaScript')} (no new dependency, no permission), rendering "
      f"{c('assets/mascot_popup.html')}. A newer popup replaces one still on screen, except that a "
      "notification never replaces an open form."),
    table([
        ["Button target", "What a click does"],
        ["App path or URL", f"Opens it, e.g. Activity Monitor, or {c('x-apple.systempreferences:...')}."],
        [c("event:<name>[:<argument>]"), f"Fires that desktop event ({c('macos.agent_action()')}): its hooks, and "
                                         "its prompt on the desktop agent. Highlighted on the card."],
        [c("run:optimise:<language>"), "Runs that CLI command at once (only commands the script allows), "
                                       "e.g. opening the Optimise form without waiting for the agent."],
        ["Form submit", f"A form adds checkbox choices; its submit button sends the ticked values, appended "
                        f"to the event's argument (e.g. {c('cpu-optimise')} gets {c('zh 2328 1954')})."],
    ], [1.75 * inch, 4.75 * inch]),
    Spacer(1, 6),
    P(f"Hooks and prompts can show the same popup: {c('jiuwenswarm-events notify --title T [--action-label L --action-target X] [--extra-action LABEL TARGET] LINE...')}."),
    P("5.2 Built-in examples", h2),
    table([
        ["Event", "On screen (macOS)", "When a button is clicked"],
        [c("power-changed battery"), "Bee popup \"Unplugged\" with Battery Settings and Power saving. "
                                     "Language follows " + c("jiuwenswarm-events language EN|CN") + ".",
         f"Power saving fires {c('power-saving')}; its prompt dims the screen "
         f"({c('jiuwenswarm-events brightness --dim 25')}). Plugging in "
         f"({c('power-changed ac')}) restores the brightness, no popup."],
        [c("cpu-high"), "Bee popup \"High CPU usage\": the bee's own words, then the top processes with "
                        "PIDs, with Open Activity Monitor and Optimise.",
         "Optimise opens a form of apps that are safe to stop (busiest first, then a few open apps, with "
         f"CPU and memory). Stop fires {c('cpu-optimise')}; its prompt runs {c('jiuwenswarm-events stop-apps')}, "
         "which re-checks every PID and refuses system processes and JiuwenSwarm itself."],
    ], [1.25 * inch, 2.45 * inch, 2.8 * inch]),
    Spacer(1, 6),
    P(f"Both listeners dispatch these on a background daemon thread from {c('Listener._emit()')}, never on "
      "the message-pump / run-loop thread itself - any source of yours that calls a slow notify path from a "
      "shared thread should do the same."),
]

# --- 6 ----------------------------------------------------------------------------------------
story += [
    P("6. Where prompts run: the desktop agent", h1),
    P(f"Every event with a prompt reaches JiuwenSwarm through {c('events.run_agent()')}. On macOS, "
      f"{c('jiuwenswarm-events install')} also registers the <b>desktop agent</b>, LaunchAgent "
      f"{c('com.jiuwenswarm.desktop-events.agent')}: at login it starts one JiuwenSwarm Runtime and keeps it "
      "warm, so a prompt skips starting Python, the Runtime and building the agent each time."),
    P("6.1 How a prompt is answered", h2),
    steps([
        f"{c('run_agent')} calls {c('agent_service.ask_agent(prompt, 240)')}, which connects to "
        f"{c('<root>/run/desktop-events-agent.sock')} (a Unix socket readable by the user only).",
        f"The agent runs the prompt through {c('process_cli.app.run(..., client=...)')} - the same request "
        "path as a one-shot " + c("jiuwenswarm-process") + " command, on its own new session, but borrowing "
        "the warm Runtime instead of building and closing one. Prompts queue and run one at a time.",
        f"If nobody is listening (agent stopped, not installed, or restarting), {c('ask_agent')} returns None "
        f"and {c('run_agent')} starts a new {c('jiuwenswarm-process')} exactly as before.",
        "If the agent took the prompt but the answer was lost, the result is exit code -1 and the prompt is "
        "<b>not</b> run again elsewhere - it may already have acted (stopped an app, dimmed the screen).",
    ]),
    P(f"The answer log records which path ran: {c('exit: 0 after 7s (desktop agent)')} or "
      f"{c('(new process)')}; {c('events.log')} says the same, and the agent logs "
      f"{c('agent: ready / answered a prompt with exit N in Xs')}."),
    P("6.2 Protocol", h2),
    P("One JSON line in, one JSON line out, then the connection closes:"),
    code_block("""
{"prompt": "...", "timeout": 240}   ->  {"code": 0, "output": "..."}
{"ping": true}                      ->  {"ready": true, "pid": 9696, "busy": false,
                                          "jobs": 5, "started": "2026-12-16T18:16:41+08:00"}
"""),
    P("6.3 Operating it", h2),
    table([
        ["Command", "Effect"],
        [c("jiuwenswarm-events agent"), "Status: running or not, pid, idle/busy, prompts answered."],
        [c("jiuwenswarm-events agent restart"), "Restart it - needed after changing the model or configuration, "
                                                "which the warm Runtime loaded at start."],
        [c("jiuwenswarm-events agent stop | start"), "Unload / load the LaunchAgent. While stopped, prompts fall "
                                                     "back to a new process each."],
    ], [2.4 * inch, 4.1 * inch]),
    Spacer(1, 6),
    P("launchd restarts the agent after a crash or a failed start (at most once a minute), but not after "
      f"{c('agent stop')}. It holds about 270 MB while waiting."),
    P("6.4 Measured on macOS (2026-12-16)", h2),
    table([
        ["Scenario", "Before (new process)", "Desktop agent"],
        ["Power saving (dim + report)", "12 s", "9 s first, 7 s after"],
        ["Optimise > Stop (stop 2 apps + report)", "21-28 s", "8 s from click to done"],
        ["Two events at once", "-", "7 s + 7 s, queued, both correct"],
        ["Agent stopped", "-", "11 s, falls back to a new process"],
    ], [2.6 * inch, 1.7 * inch, 2.2 * inch]),
    Spacer(1, 6),
    P("What remains is the model's own work: thinking and calling the tools the prompt asks for.", small),
]

# --- 7 ----------------------------------------------------------------------------------------
story += [
    P("7. Getting the listener to load your module", h1),
    P("Registration only takes effect if your module is actually imported before the listener starts "
      "watching for events. There is no plugin auto-discovery in this version - wire the import in "
      "explicitly, one of two ways:"),
    P("7.1 Import from your own entry point", h2),
    P(f"If you already have code that runs before {c('jiuwenswarm-events listen')} starts, import your source "
      f"module there. Since {c('register_source')} stores state in a module-level list inside the listener's "
      "own process, the import must happen inside that same process - so this works when your own code "
      "launches the listener itself:"),
    code_block("""
import my_company.desktop_sources        # noqa: F401 (registers on import)

from jiuwenswarm.desktop_events import cli
cli.main(["listen"])
"""),
    P("7.2 Patch the module invocation (no source changes)", h2),
    P(f"The listener is always started as {c('python -m jiuwenswarm.desktop_events listen ...')} (by Task "
      f"Scheduler/LaunchAgents, or by {c('jiuwenswarm-events install')}). That entry point takes no argument "
      f"for an extra module to import, and {c('PYTHONSTARTUP')} is not honoured for {c('-m')} runs. So replace "
      "that one launch step with your own thin wrapper script that does the import from 7.1 and then calls "
      f"{c('cli.main([\"listen\", ...])')} with the same arguments. Your source's events reach the desktop "
      "agent like any other: nothing to wire on that side."),
    P("This is a deliberate v1 boundary: the protocol is scoped to poll/callback sources started by code you "
      "control, not to dynamic plugin discovery (entry points, drop-in directories).", small),
]

# --- 8 ----------------------------------------------------------------------------------------
story += [
    P("8. Reference", h1),
    table([
        ["File", "Role"],
        [c("registry.py"), f"EventSource protocol, {c('register_source')}, {c('unregister_source')}, "
                           f"{c('sources_for')}."],
        [c("events.py"), f"{c('fire()')}, {c('run_hooks()')}, {c('render_prompt()')}, {c('run_agent()')} (desktop "
                         f"agent first, new process as fallback), {c('notify()')}, the notification language "
                         "setting and the localized unplug text."],
        [c("agent_service.py"), f"The desktop agent: {c('serve()')} (warm Runtime, Unix socket, one prompt at a "
                                f"time), {c('ask_agent()')} and {c('ping_agent()')} for callers."],
        [c("macos.py"), f"The macOS listener and its LaunchAgents (listener, post-update, agent); "
                        f"{c('show_notification()')} (dialog), {c('show_mascot_notification()')} (bee popup, "
                        "buttons, forms), the Optimise form and " + c("stop_apps()") + ", screen brightness."],
        [c("windows.py"), "The Windows listener, its Task Scheduler tasks and the notification balloon."],
        [c("assets/mascot_popup.html"), "The bee popup page: card, buttons, checkbox forms, animations."],
        [c("assets/mascot_popup.js"), "The transparent always-on-top panel and button targets "
                                      f"({c('event:')}, {c('run:')}, apps, URLs)."],
        [c("cli.py"), f"{c('jiuwenswarm-events')}: install, listen, fire, notify, language, brightness, optimise, "
                      f"stop-apps, agent, status, and the sample prompts (including {c('power-saving')} and "
                      f"{c('cpu-optimise')})."],
        [c("chrome-cpu-demo.html"), "Demo page that loads every core from Chrome to show the cpu-high flow "
                                    f"({c('chrome-cpu-demo-zh.html')}: always Chinese)."],
        [c("ARCHITECTURE.md"), "Full system architecture, per-event flowchart, the desktop agent's design and "
                               "its end-to-end verification."],
    ], [1.75 * inch, 4.75 * inch]),
]

doc = SimpleDocTemplate(
    OUT, pagesize=LETTER, leftMargin=inch, rightMargin=inch, topMargin=0.85 * inch, bottomMargin=0.9 * inch,
    title="Desktop Events - Registering a Custom Event Source", author="JiuwenSwarm",
    subject="jiuwenswarm.desktop_events developer guide",
)
doc.build(story, onFirstPage=footer, onLaterPages=footer)
print("wrote", OUT)
