# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The desktop events agent: one warm JiuwenSwarm Runtime that answers event prompts.

Without it, every event prompt starts ``jiuwenswarm-process``, which builds a whole Runtime
(Python, the runtime worker, the agent with its skills and rails) and throws it away after
one answer: about 17 of the 28 seconds a "Stop" took. This service keeps one Runtime
started and waits on a local socket; ``events.run_agent`` hands it each prompt and only
falls back to a new ``jiuwenswarm-process`` when the service is not running.

Each prompt still goes through ``process_cli.app.run``, the same path a one-shot command
takes, on its own new Session that is cleaned up afterwards; only the Runtime is shared
(``run(..., client=...)``). Prompts run one at a time, in arrival order.

Protocol: one JSON line in, one JSON line out, then the connection closes.

- ``{"prompt": "...", "timeout": 240}`` -> ``{"code": 0, "output": "..."}``
- ``{"ping": true}`` -> ``{"ready": true, "pid": 123, "jobs": 4, "started": "...",
  "busy": false}``

The socket lives under ``<root>/run/`` and is readable by the current user only.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import signal
import socket
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path

from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.desktop_events import events

SOCKET_NAME = "desktop-events-agent.sock"
CONNECT_TIMEOUT_SECONDS = 2.0
PING_TIMEOUT_SECONDS = 5.0
# A prompt may wait behind another one, so the caller waits for both.
REPLY_GRACE_SECONDS = 30.0
MAX_REQUEST_BYTES = 1024 * 1024

PromptRunner = Callable[[str, int], Awaitable[tuple[int, str]]]


def agent_socket_path() -> Path:
    """Where the agent listens: system state next to the listener's lock and state files."""
    return get_user_workspace_dir() / "run" / SOCKET_NAME


def supported() -> bool:
    return hasattr(socket, "AF_UNIX")


# --- the caller side ----------------------------------------------------------------------

class AgentLost(RuntimeError):
    """The agent took the prompt but no answer came back: it may have run, so the caller
    must not run it again elsewhere."""


def _exchange(path: Path, request: dict, reply_timeout: float) -> dict:
    """Send ``request`` and read the reply. Raises ``ConnectionError`` (or another
    ``OSError``) when nobody is listening, ``AgentLost`` once the request was sent."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(CONNECT_TIMEOUT_SECONDS)
        conn.connect(str(path))
        try:
            conn.settimeout(reply_timeout)
            conn.sendall(json.dumps(request).encode("utf-8") + b"\n")
            chunks: list[bytes] = []
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if chunk.endswith(b"\n"):
                    break
            reply = json.loads(b"".join(chunks).decode("utf-8"))
        except (OSError, ValueError) as error:
            raise AgentLost(f"no answer from the desktop agent: {error}") from error
    if not isinstance(reply, dict):
        raise AgentLost("the desktop agent sent an unexpected reply")
    return reply


def ask_agent(prompt: str, timeout: int, path: Path | None = None) -> tuple[int, str] | None:
    """Have the running agent answer ``prompt``; ``(exit code, output)``, or None when no
    agent is listening (the caller then runs the prompt itself). Once the agent has the
    prompt, a lost connection is reported as exit code -1, not None, so the prompt is never
    run twice."""
    if not supported():
        return None
    path = path or agent_socket_path()
    if not path.exists():
        return None
    try:
        reply = _exchange(path, {"prompt": prompt, "timeout": timeout}, timeout * 2 + REPLY_GRACE_SECONDS)
    except AgentLost as error:
        return -1, f"{error}\n"
    except OSError:
        return None
    try:
        return int(reply["code"]), str(reply.get("output", ""))
    except (KeyError, TypeError, ValueError):
        return -1, "the desktop agent sent an unexpected reply\n"


def ping_agent(path: Path | None = None) -> dict | None:
    """The running agent's status, or None when none answers."""
    if not supported():
        return None
    path = path or agent_socket_path()
    if not path.exists():
        return None
    try:
        reply = _exchange(path, {"ping": True}, PING_TIMEOUT_SECONDS)
    except (OSError, AgentLost):
        return None
    return reply if reply.get("ready") else None


# --- the service side ---------------------------------------------------------------------

async def _runtime_prompt_runner() -> tuple[PromptRunner, Callable[[], Awaitable[None]]]:
    """Start one Runtime; return a runner for prompts on it, and how to close it."""
    from jiuwenswarm.channels.process_cli.app import run
    from jiuwenswarm.channels.process_cli.client import InProcessRuntimeClient
    from jiuwenswarm.channels.process_cli.main import build_parser
    from jiuwenswarm.common.config import get_config_raw
    from jiuwenswarm.common.credentials import prewarm_from_config

    # What jiuwenswarm-process does before its Runtime builds a model client.
    prewarm_from_config(get_config_raw())
    client = InProcessRuntimeClient()
    await client.start()
    parser = build_parser()
    home = str(Path.home())

    async def run_prompt(prompt: str, timeout: int) -> tuple[int, str]:
        args = parser.parse_args(["--timeout", str(timeout), "--cwd", home, "--", prompt])
        output = io.StringIO()
        code = await run(args, stdout=output, stderr=output, client=client)
        return code, output.getvalue()

    return run_prompt, client.close


async def serve(
    path: Path | None = None,
    *,
    runner_factory: Callable[[], Awaitable[tuple[PromptRunner, Callable[[], Awaitable[None]]]]] | None = None,
    stop: asyncio.Event | None = None,
) -> int:
    """Start the Runtime, then answer prompts on the socket until SIGTERM/SIGINT (or
    ``stop``). Returns 0 after a clean stop, 1 if the Runtime or socket could not start."""
    path = path or agent_socket_path()
    # A blocking socket call: off the event loop, which may be serving that other agent.
    if await asyncio.to_thread(ping_agent, path) is not None:
        events.log_line("agent: another desktop agent is already running")
        return 0
    os.chdir(Path.home())
    started_at = time.monotonic()
    try:
        run_prompt, close = await (runner_factory or _runtime_prompt_runner)()
    except Exception as error:  # noqa: BLE001 - logged; launchd retries a failed start
        events.log_line(f"agent: could not start the JiuwenSwarm Runtime: {error}")
        return 1
    lock = asyncio.Lock()
    state = {"jobs": 0, "busy": False, "started": datetime.now().astimezone().isoformat()}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await reader.readline()
            if len(line) > MAX_REQUEST_BYTES:
                raise ValueError("request too large")
            request = json.loads(line.decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("request is not an object")
            if request.get("ping"):
                reply = {"ready": True, "pid": os.getpid(), "busy": state["busy"], **state}
            else:
                prompt = request.get("prompt")
                timeout = int(request.get("timeout") or events.AGENT_TIMEOUT_SECONDS)
                if not isinstance(prompt, str) or not prompt.strip():
                    raise ValueError("no prompt")
                async with lock:
                    state["busy"] = True
                    began = time.monotonic()
                    try:
                        code, output = await run_prompt(prompt, timeout)
                    except Exception as error:  # noqa: BLE001 - reported to the caller
                        code, output = 1, f"the desktop agent failed: {error}\n"
                    finally:
                        state["busy"] = False
                        state["jobs"] += 1
                    events.log_line(f"agent: answered a prompt with exit {code} in {time.monotonic() - began:.1f}s")
                reply = {"code": code, "output": output}
        except Exception as error:  # noqa: BLE001 - a bad request must not end the service
            reply = {"code": 2, "output": f"bad request: {error}\n"}
        try:
            writer.write(json.dumps(reply).encode("utf-8") + b"\n")
            await writer.drain()
        except (OSError, ConnectionError):
            pass
        finally:
            writer.close()

    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)  # a stale socket from a crash; a live agent answered the ping above
    try:
        server = await asyncio.start_unix_server(handle, path=str(path))
    except OSError as error:
        events.log_line(f"agent: could not listen on {path}: {error}")
        await close()
        return 1
    os.chmod(path, 0o600)
    stop = stop or asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(signum, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    events.log_line(f"agent: ready (pid {os.getpid()}) in {time.monotonic() - started_at:.1f}s, on {path}")
    try:
        await stop.wait()
    finally:
        server.close()
        await server.wait_closed()
        path.unlink(missing_ok=True)
        try:
            await close()
        finally:
            events.log_line(f"agent: stopped after {state['jobs']} prompt(s)")
    return 0
