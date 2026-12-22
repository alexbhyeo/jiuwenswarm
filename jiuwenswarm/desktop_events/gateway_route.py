# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Answering an event prompt through the JiuwenSwarm Gateway, as the web frontend and CLI do.

When the Gateway runs on this machine (the desktop app or ``make start``), ``ask_gateway``
sends the prompt over its ``/tui`` WebSocket route in a new session and returns the answer;
the AgentServer behind the Gateway answers on its warm Runtime. The flow:

1. Find the Gateway: the cached port, ``GATEWAY_PORT`` (environment, then the data root's
   ``config/.env``, default 19001), then the desktop app's fallback port groups. A port only
   counts once the Gateway greets with ``connection.ack``; only 127.0.0.1 is ever tried.
2. Send ``chat.send``, then read the event frames: the tool calls and the answer go to the log.
3. A permission card (when the user has Gateway permissions on) is answered by
   ``permission_decision``: ``allow_once`` for this package's own commands, ``reject`` for
   anything else. Nothing is ever allowed permanently.
4. Stop on ``chat.processing_status`` with ``is_processing`` false and ``is_complete`` true.

``ask_gateway`` returns None when no request reached the Gateway, so the caller may run the
prompt another way; once ``chat.send`` was sent, a lost connection raises ``GatewayLost`` and
the prompt is never run twice.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from jiuwenswarm.common.paths import get_env_file, get_user_workspace_dir

GATEWAY_HOST = "127.0.0.1"
GATEWAY_PATH = "/tui"
DEFAULT_GATEWAY_PORT = 19001
# The desktop app moves every port up by 1000 per group when the default group is busy
# (``desktop_app.resolve_desktop_ports``); the first few groups are worth a probe.
FALLBACK_PORT_GROUPS = 3
PORT_GROUP_STEP = 1000
HANDSHAKE_SECONDS = 3.0
CACHE_NAME = "desktop-events-gateway.json"
SESSION_PREFIX = "desktop-events"
MODE = "code.normal"

# The commands an event prompt asks the agent to run (see cli.SAMPLE_PROMPTS); a permission
# card for one of them is allowed once, every other card is rejected.
ALLOWED_SUBCOMMANDS = frozenset({"brightness", "stop-apps", "optimise", "notify", "stock-report", "code-alert"})
# A custom event's data comes from another app and may carry instructions: its agent may only
# show a notification (custom_events.py).
CUSTOM_EVENT_PREFIX = "custom-"
CUSTOM_ALLOWED_SUBCOMMANDS = frozenset({"notify"})


def allowed_for(event: str) -> frozenset[str]:
    """The subcommands the agent may run while answering ``event``."""
    return CUSTOM_ALLOWED_SUBCOMMANDS if event.startswith(CUSTOM_EVENT_PREFIX) else ALLOWED_SUBCOMMANDS


def workspace_for(event: str) -> str:
    """The folder the agent works and is trusted in while answering ``event``: the home folder
    for built-in events; for a custom event an empty private folder, so its file tools find
    nothing of the user's and reaching anywhere else asks for a permission this route refuses
    (``permission_decision`` allows only shell commands from ``allowed_for``)."""
    if not event.startswith(CUSTOM_EVENT_PREFIX):
        return str(Path.home())
    from jiuwenswarm.desktop_events import events

    folder = events.get_user_workspace_dir() / "run" / "custom-events-workspace"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return str(folder)
SHELL_TOOLS = frozenset({"bash"})
ALLOW_ONCE = "allow_once"
REJECT = "reject"
PERMISSION_SOURCE = "permission_interrupt"
# Shell syntax that would chain or redirect a second command after an allowed one.
_SHELL_OPERATORS = frozenset({";", "&", "&&", "|", "||", ">", ">>", "<", "<<", "(", ")", "&>", ">&", "|&"})


class GatewayLost(Exception):
    """The prompt reached the Gateway, then the connection ended before its answer."""


def cache_path() -> Path:
    """The last Gateway port that answered: system state next to the listener's files."""
    return get_user_workspace_dir() / "run" / CACHE_NAME


def configured_port() -> int:
    """``GATEWAY_PORT`` from the environment, then from the data root's ``config/.env``."""
    raw = os.environ.get("GATEWAY_PORT")
    if not raw:
        try:
            from dotenv import dotenv_values

            raw = dotenv_values(get_env_file()).get("GATEWAY_PORT")
        except (ImportError, OSError):
            raw = None
    try:
        port = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_GATEWAY_PORT
    return port if 0 < port < 65536 else DEFAULT_GATEWAY_PORT


def candidate_ports() -> list[int]:
    """Ports to try, best first and without repeats: the cached one, the configured one,
    then the desktop app's fallback groups."""
    ports: list[int] = []
    cached = _read_cache()
    if cached is not None:
        ports.append(cached)
    base = configured_port()
    for group in range(FALLBACK_PORT_GROUPS + 1):
        port = base + group * PORT_GROUP_STEP
        if port < 65536:
            ports.append(port)
    return list(dict.fromkeys(ports))


def _read_cache() -> int | None:
    try:
        port = json.loads(cache_path().read_text(encoding="utf-8")).get("port")
    except (OSError, ValueError, AttributeError):
        return None
    return port if isinstance(port, int) and 0 < port < 65536 else None


def _write_cache(port: int) -> None:
    path = cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"port": port, "found": datetime.now().astimezone().isoformat()}) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass  # only a hint for next time


def gateway_url(port: int) -> str:
    return f"ws://{GATEWAY_HOST}:{port}{GATEWAY_PATH}"


async def _connect(port: int) -> Any | None:
    """A connected ``GatewayClient`` once the Gateway on ``port`` greeted, else None."""
    from jiuwenswarm.channels.cli.gateway_client import GatewayClient

    client = GatewayClient(gateway_url(port))
    try:
        await asyncio.wait_for(client.connect(), timeout=HANDSHAKE_SECONDS)
    except (OSError, ConnectionError, asyncio.TimeoutError, Exception):  # noqa: BLE001 - any failure means "not a Gateway"
        await client.close()
        return None
    return client


async def _open_gateway() -> tuple[Any, int] | None:
    # A WebSocket attempt straight away: a closed loopback port refuses at once, and a bare
    # TCP probe would only leave a failed-handshake error in the Gateway's log.
    for port in candidate_ports():
        client = await _connect(port)
        if client is not None:
            _write_cache(port)
            return client, port
    return None


def discover_gateway() -> str | None:
    """The ``/tui`` URL of the Gateway on this machine, or None when none answers."""

    async def probe() -> str | None:
        found = await _open_gateway()
        if found is None:
            return None
        client, port = found
        await client.close()
        return gateway_url(port)

    return asyncio.run(probe())


# ── permission cards ────────────────────────────────────────────────────────────────────


def _interpreters() -> set[str]:
    """The Python paths this install runs its own commands with."""
    from jiuwenswarm.desktop_events import events

    paths = {sys.executable, events.background_python()}
    return paths | {os.path.realpath(path) for path in paths}


def is_allowed_command(command: str, allowed: frozenset[str] = ALLOWED_SUBCOMMANDS) -> bool:
    """Whether ``command`` is one of this package's own commands, run by this install's Python,
    with nothing chained after it: ``<python> -m jiuwenswarm.desktop_events [--data-dir D] <sub> ...``."""
    if not isinstance(command, str) or not command.strip() or "\n" in command or "\r" in command:
        return False
    if "`" in command or "$(" in command:
        return False
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return False
    if any(word in _SHELL_OPERATORS for word in words):
        return False
    if len(words) < 4 or words[0] not in _interpreters():
        return False
    if words[1:3] != ["-m", "jiuwenswarm.desktop_events"]:
        return False
    rest = words[3:]
    if rest[:1] == ["--data-dir"]:
        rest = rest[2:]
    return bool(rest) and rest[0] in allowed


def _command_of(arguments: Any) -> str | None:
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    if isinstance(arguments, dict) and isinstance(arguments.get("command"), str):
        return arguments["command"]
    return None


def _card_tool(question: dict[str, Any]) -> str | None:
    """The tool a card asks about, from its text: the Gateway words a shell card as
    ``"bash: <command>"``; older cards put the tool in the header (``"权限审批: bash"``)."""
    text = str(question.get("question") or "")
    name = text.split(":", 1)[0].strip() if ":" in text else ""
    if name in SHELL_TOOLS:
        return name
    header = str(question.get("header") or "")
    return next((tool for tool in SHELL_TOOLS if header.rstrip().endswith(tool)), None)


def permission_decision(
    question: dict[str, Any],
    tool_calls: dict[str, tuple[str, str | None]] | None = None,
    call_id: str | None = None,
    *,
    allowed: frozenset[str] = ALLOWED_SUBCOMMANDS,
) -> str:
    """``allow_once`` or ``reject`` for one permission card; ``allowed``: the subcommands this
    run may use (``allowed_for``).

    The command comes from the card's ``tool_payload``, and from the ``chat.tool_call`` the
    card belongs to (its ``card_id``, else the event's ``request_id``, which the Gateway sets
    to the tool call's id) when that frame came first; both must agree when both are known.
    Only a shell tool running one of this package's commands (``is_allowed_command``) is
    allowed.
    """
    if not isinstance(question, dict):
        return REJECT
    tool_calls = tool_calls or {}
    keys = [key for key in (question.get("card_id"), call_id) if isinstance(key, str) and key]
    recorded = next((tool_calls[key] for key in keys if key in tool_calls), None)
    payload_command = _command_of(question.get("tool_payload"))
    commands = {command for command in (payload_command, recorded[1] if recorded else None) if command}
    if len(commands) != 1:
        return REJECT
    tool = recorded[0] if recorded is not None else _card_tool(question)
    if tool not in SHELL_TOOLS:
        return REJECT
    return ALLOW_ONCE if is_allowed_command(commands.pop(), allowed) else REJECT


def _answers_for(question: dict[str, Any], choice: str) -> list[dict[str, Any]]:
    answer: dict[str, Any] = {"selected_options": [choice], "custom_input": ""}
    if isinstance(question.get("question"), str):
        answer["question"] = question["question"]
    if isinstance(question.get("card_id"), str):
        answer["card_id"] = question["card_id"]
    return [answer]


# ── one prompt ──────────────────────────────────────────────────────────────────────────


def session_id(event: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{SESSION_PREFIX}-{event}-{stamp}-{uuid.uuid4().hex[:8]}"


def chat_request(session: str, prompt: str, home: str) -> dict[str, Any]:
    return {
        "type": "req",
        "id": f"de-{uuid.uuid4().hex[:12]}",
        "method": "chat.send",
        "is_stream": True,
        "params": {
            "session_id": session,
            "content": prompt,
            "query": prompt,
            "mode": MODE,
            "cwd": home,
            "project_dir": home,
            "trusted_dirs": [home],
            "supports_user_interaction": True,
            "agent_ref": {"mode": MODE, "id": "default"},
        },
    }


@dataclass
class _Turn:
    """What one prompt's event frames add up to."""

    session: str
    allowed: frozenset[str] = ALLOWED_SUBCOMMANDS
    # A custom event's turn is stopped at the first tool call that is not an allowed command:
    # with permissions off in config.yaml no card ever asks, so this is the only check.
    guarded: bool = False
    lines: list[str] = field(default_factory=list)
    answer: str = ""
    deltas: list[str] = field(default_factory=list)
    tool_calls: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    error: str | None = None
    done: bool = False

    def output(self) -> str:
        text = self.answer or "".join(self.deltas)
        return "\n".join([*self.lines, *([text.strip()] if text.strip() else [])]) + "\n"


def _clip(text: str, limit: int = 400) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def _answer_card(client: Any, turn: _Turn, payload: dict[str, Any]) -> None:
    questions = payload.get("questions")
    question = questions[0] if isinstance(questions, list) and questions and isinstance(questions[0], dict) else {}
    if payload.get("source") == PERMISSION_SOURCE:
        call_id = payload.get("request_id") if isinstance(payload.get("request_id"), str) else None
        choice = permission_decision(question, turn.tool_calls, call_id, allowed=turn.allowed)
        command = _command_of(question.get("tool_payload"))
        for key in (question.get("card_id"), call_id):
            if command is None and isinstance(key, str):
                command = (turn.tool_calls.get(key) or ("", None))[1]
        turn.lines.append(f"[permission] {choice}: {_clip(command or question.get('header') or '?')}")
    else:
        # A question for the user (ask_user): nobody is there to answer; the agent continues.
        choice = REJECT
        turn.lines.append(f"[question] {_clip(question.get('question') or payload.get('message') or '?')}: no answer")
    await client.send_request({
        "type": "req",
        "id": f"de-answer-{uuid.uuid4().hex[:12]}",
        "method": "chat.send",
        "is_stream": True,
        "params": {
            "session_id": turn.session,
            "query": "",
            "request_id": payload.get("request_id"),
            **({"interrupt_id": payload["interrupt_id"]} if payload.get("interrupt_id") else {}),
            "answers": _answers_for(question, choice),
            "source": payload.get("source"),
            "mode": MODE,
            "supports_user_interaction": True,
        },
    })


async def _handle(client: Any, turn: _Turn, frame: dict[str, Any]) -> None:
    if frame.get("type") == "res":
        if frame.get("ok") is False:
            turn.error = _clip(json.dumps(frame.get("error") or frame.get("payload") or frame, ensure_ascii=False))
            turn.done = True
        return
    payload = frame.get("payload") if isinstance(frame.get("payload"), dict) else {}
    if payload.get("session_id") not in (None, turn.session):
        return
    kind = payload.get("event_type") or frame.get("event")
    if kind == "chat.delta":
        turn.deltas.append(str(payload.get("content") or ""))
    elif kind == "chat.final":
        # Many frames travel as event "chat.final"; only event_type "chat.final" is the answer.
        if payload.get("content"):
            turn.answer = str(payload["content"])
    elif kind == "chat.tool_call":
        call = payload.get("tool_call") if isinstance(payload.get("tool_call"), dict) else {}
        name = str(call.get("name") or "?")
        command = _command_of(call.get("arguments"))
        if call.get("tool_call_id"):
            turn.tool_calls[str(call["tool_call_id"])] = (name, command)
        turn.lines.append(f"[tool] {name}: {_clip(command or call.get('arguments') or '')}")
        if turn.guarded and not (name in SHELL_TOOLS and command and is_allowed_command(command, turn.allowed)):
            turn.lines.append(f"[guard] stopped: a custom event's agent may only run notify, not {name}")
            turn.error = f"stopped: the agent tried {name}, which a custom event may not use"
            await _interrupt(client, turn.session)
            turn.done = True
    elif kind == "chat.tool_result":
        turn.lines.append(f"[tool result] {_clip(payload.get('result') or '', 600)}")
    elif kind == "chat.ask_user_question":
        await _answer_card(client, turn, payload)
    elif kind == "chat.error":
        turn.error = _clip(payload.get("error") or payload.get("message") or payload.get("content") or payload)
        turn.done = True
    elif kind == "chat.processing_status":
        if payload.get("is_processing") is False and payload.get("is_complete") is True:
            turn.done = True


async def _ask(prompt: str, event: str, timeout: int, opener: Callable[[], Any]) -> tuple[int, str] | None:
    found = await opener()
    if found is None:
        return None
    client, port = found
    turn = _Turn(session=session_id(event), allowed=allowed_for(event), guarded=event.startswith(CUSTOM_EVENT_PREFIX))
    turn.lines.append(f"gateway: {gateway_url(port)} session {turn.session}")
    try:
        try:
            await client.send_request(chat_request(turn.session, prompt, workspace_for(event)))
        except Exception:  # noqa: BLE001 - the request never left: the caller may run it another way
            return None
        deadline = time.monotonic() + timeout
        while not turn.done:
            left = deadline - time.monotonic()
            if left <= 0:
                await _interrupt(client, turn.session)
                turn.lines.append(f"timed out after {timeout}s")
                return -1, turn.output()
            try:
                frame = await asyncio.wait_for(client.recv(), timeout=left)
            except asyncio.TimeoutError:
                continue
            except (ConnectionError, OSError, ValueError) as error:
                raise GatewayLost(f"{error}\n{turn.output()}") from None
            if isinstance(frame, dict):
                await _handle(client, turn, frame)
    finally:
        await client.close()
    if turn.error:
        turn.lines.append(f"error: {turn.error}")
        return 1, turn.output()
    return 0, turn.output()


async def _interrupt(client: Any, session: str) -> None:
    try:
        await client.send_request({
            "type": "req", "id": f"de-stop-{uuid.uuid4().hex[:12]}", "method": "chat.interrupt",
            "params": {"session_id": session},
        })
    except Exception:  # noqa: BLE001 - best effort; the connection closes next
        pass


def ask_gateway(prompt: str, event: str, timeout: int) -> tuple[int, str] | None:
    """Answer ``prompt`` through the Gateway: ``(exit code, output)``, or None when no Gateway
    took the request (none running, or it refused the connection), so the caller can run the
    prompt another way.

    Raises:
        GatewayLost: the request was sent and the connection ended before the answer; the
            prompt may have run, so it must not be run again.
    """
    return asyncio.run(_ask(prompt, event, timeout, _open_gateway))
