# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import json
import shlex
import socket
import sys
import threading
from pathlib import Path
from typing import Any, Callable

import pytest
from websockets.asyncio.server import serve

from jiuwenswarm.desktop_events import gateway_route

PY = sys.executable
OWN = f"{shlex.quote(PY)} -m jiuwenswarm.desktop_events"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(autouse=True)
def run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep the port cache out of the real data root, and the real Gateway out of reach."""
    monkeypatch.setattr(gateway_route, "get_user_workspace_dir", lambda: tmp_path / "data")
    monkeypatch.delenv("GATEWAY_PORT", raising=False)
    monkeypatch.setattr(gateway_route, "get_env_file", lambda: tmp_path / "missing.env")
    return tmp_path / "data" / "run"


# A scripted Gateway: ``script(send, recv, request)`` plays one chat after the greeting.
Script = Callable[[Callable[[dict], Any], Callable[[], Any], dict], Any]


class FakeGateway:
    """A /tui-like WebSocket server on 127.0.0.1 in its own thread, recording what it got."""

    def __init__(self, script: Script | None = None, *, greet: bool = True) -> None:
        self.script = script
        self.greet = greet
        self.received: list[dict] = []
        self.port = _free_port()
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._stop: asyncio.Future | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> "FakeGateway":
        self._thread.start()
        assert self._ready.wait(5)
        return self

    def __exit__(self, *exc: object) -> None:
        self._loop.call_soon_threadsafe(self._stop.set_result, None)
        self._thread.join(5)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._main())

    async def _main(self) -> None:
        self._stop = self._loop.create_future()
        async with serve(self._handler, "127.0.0.1", self.port):
            self._ready.set()
            await self._stop

    async def _handler(self, ws: Any) -> None:
        if self.greet:
            await ws.send(json.dumps({"type": "event", "event": "connection.ack", "payload": {}}))
        else:
            await ws.send(json.dumps({"type": "event", "event": "hello", "payload": {}}))
            return

        async def send(frame: dict) -> None:
            await ws.send(json.dumps(frame))

        async def recv() -> dict:
            frame = json.loads(await ws.recv())
            self.received.append(frame)
            return frame

        try:
            request = await recv()
        except Exception:  # noqa: BLE001 - a probe that only greets and leaves
            return
        if self.script is not None:
            await self.script(send, recv, request)


def _event(session: str, event_type: str, **payload: Any) -> dict:
    return {"type": "event", "event": "chat.final" if event_type.startswith("chat.llm") else event_type,
            "payload": {"event_type": event_type, "session_id": session, **payload}}


def _done(session: str) -> dict:
    return _event(session, "chat.processing_status", is_processing=False, is_complete=True)


def _use(monkeypatch: pytest.MonkeyPatch, *ports: int) -> None:
    monkeypatch.setattr(gateway_route, "candidate_ports", lambda: list(ports))


# ── permission decisions (V-03) ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("command", [
    f"{OWN} brightness --dim 25",
    f"{OWN} stop-apps 2328 1954",
    f'{OWN} notify --title "CPU optimised" "I stopped these apps:" "Google Chrome (PID 2328)"',
    f"{OWN} --data-dir /tmp/root optimise zh",
])
def test_this_packages_own_commands_are_allowed_once(command: str) -> None:
    assert gateway_route.is_allowed_command(command)
    card = {"card_id": "call-1", "tool_payload": {"command": command}, "header": "权限审批: bash"}
    assert gateway_route.permission_decision(card, {"call-1": ("bash", command)}) == "allow_once"
    assert gateway_route.permission_decision(card) == "allow_once"  # the card alone names the tool


@pytest.mark.parametrize("command", [
    "rm -rf ~/x",
    f"{OWN} stop-apps 1; rm -rf ~/x",
    f"{OWN} stop-apps 1 && curl http://example.com",
    f"{OWN} stop-apps 1 | sh",
    f"{OWN} notify --title x $(whoami)",
    f"{OWN} notify --title x `whoami`",
    f"{OWN} brightness > /etc/passwd",
    f"{OWN} stop-apps 1\nrm -rf ~/x",
    f"{OWN} fire post-boot",
    f"{OWN} uninstall",
    f"{OWN}",
    "python3 -m jiuwenswarm.desktop_events stop-apps 1",
    f"{shlex.quote(PY)} -m jiuwenswarm.other stop-apps 1",
    f"{shlex.quote(PY)} -c 'import os' -m jiuwenswarm.desktop_events stop-apps 1",
    f'{OWN} notify --title "unterminated',
])
def test_anything_else_is_rejected(command: str) -> None:
    assert not gateway_route.is_allowed_command(command)
    card = {"card_id": "call-1", "tool_payload": {"command": command}}
    assert gateway_route.permission_decision(card, {"call-1": ("bash", command)}) == "reject"


def test_a_card_must_agree_with_its_tool_call_and_be_a_shell_tool() -> None:
    allowed = f"{OWN} stop-apps 1"
    # The card and the recorded call disagree: never trust either.
    card = {"card_id": "c", "tool_payload": {"command": allowed}}
    assert gateway_route.permission_decision(card, {"c": ("bash", "rm -rf ~")}) == "reject"
    # Not a shell tool.
    assert gateway_route.permission_decision(card, {"c": ("write_file", allowed)}) == "reject"
    assert gateway_route.permission_decision({"tool_payload": {"command": allowed}, "header": "写文件"}) == "reject"
    # No command anywhere.
    assert gateway_route.permission_decision({"card_id": "c"}, {}) == "reject"
    assert gateway_route.permission_decision("not a card") == "reject"  # type: ignore[arg-type]
    # The recorded call alone is enough when the card carries no payload.
    assert gateway_route.permission_decision({"card_id": "c"}, {"c": ("bash", allowed)}) == "allow_once"


# ── finding the Gateway (V-04) ────────────────────────────────────────────────────────────


def test_candidate_ports_try_the_cache_the_configured_port_then_the_fallback_groups(
    run_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    assert gateway_route.candidate_ports() == [19001, 20001, 21001, 22001]
    env = tmp_path / "config.env"
    env.write_text("GATEWAY_PORT=25001\n", encoding="utf-8")
    monkeypatch.setattr(gateway_route, "get_env_file", lambda: env)
    assert gateway_route.candidate_ports() == [25001, 26001, 27001, 28001]
    monkeypatch.setenv("GATEWAY_PORT", "30001")  # the environment wins over the file
    assert gateway_route.candidate_ports()[0] == 30001
    monkeypatch.setenv("GATEWAY_PORT", "not-a-port")
    assert gateway_route.candidate_ports()[0] == 19001
    run_dir.mkdir(parents=True)
    (run_dir / gateway_route.CACHE_NAME).write_text('{"port": 20001}', encoding="utf-8")
    assert gateway_route.candidate_ports() == [20001, 19001, 21001, 22001]


def test_discovery_skips_closed_ports_and_servers_that_are_not_the_gateway(
    run_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = _free_port()
    with FakeGateway(greet=False) as impostor, FakeGateway() as gateway:
        _use(monkeypatch, closed, impostor.port, gateway.port)
        assert gateway_route.discover_gateway() == f"ws://127.0.0.1:{gateway.port}/tui"
    cached = json.loads((run_dir / gateway_route.CACHE_NAME).read_text(encoding="utf-8"))
    assert cached["port"] == gateway.port


def test_no_gateway_means_no_request(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _free_port())
    assert gateway_route.discover_gateway() is None
    assert gateway_route.ask_gateway("hello", "resume", 5) is None


# ── one prompt through the Gateway ───────────────────────────────────────────────────────


def test_a_prompt_runs_with_its_permission_card_allowed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    command = f"{OWN} stop-apps 2328"

    async def script(send, recv, request) -> None:
        session = request["params"]["session_id"]
        await send({"type": "res", "id": request["id"], "ok": True, "payload": {"accepted": True}})
        await send(_event(session, "chat.llm_call_end", content="thinking"))  # not the answer
        await send(_event(session, "chat.tool_call",
                          tool_call={"name": "bash", "tool_call_id": "call-9",
                                     "arguments": json.dumps({"command": command})}))
        await send(_event(session, "chat.ask_user_question", source="permission_interrupt",
                          request_id="rq-1", interrupt_id="int-1",
                          questions=[{"question": "Run it?", "header": "权限审批: bash", "card_id": "call-9",
                                      "tool_payload": {"command": command},
                                      "options": [{"value": "allow_once"}, {"value": "reject"}]}]))
        await recv()  # the answer
        await send(_event(session, "chat.tool_result", result="Stopped: Google Chrome (PID 2328)"))
        await send(_event(session, "chat.delta", content="I stopped "))
        await send(_event("someone-else", "chat.final", content="not ours"))
        await send(_event(session, "chat.final", content="I stopped Google Chrome."))
        await send(_done(session))

    with FakeGateway(script) as gateway:
        _use(monkeypatch, gateway.port)
        code, output = gateway_route.ask_gateway("Stop Chrome", "cpu-optimise", 30)

    request, answer = gateway.received
    params = request["params"]
    assert request["method"] == "chat.send" and request["is_stream"] is True
    assert params["session_id"].startswith("desktop-events-cpu-optimise-")
    assert params["content"] == params["query"] == "Stop Chrome"
    assert params["mode"] == "code.normal" and params["supports_user_interaction"] is True
    assert params["cwd"] == str(Path.home())
    assert answer["method"] == "chat.send"
    assert answer["params"]["source"] == "permission_interrupt"
    assert answer["params"]["request_id"] == "rq-1" and answer["params"]["interrupt_id"] == "int-1"
    assert answer["params"]["answers"] == [
        {"selected_options": ["allow_once"], "custom_input": "", "question": "Run it?", "card_id": "call-9"},
    ]
    assert code == 0
    assert f"[tool] bash: {command}" in output
    assert "[permission] allow_once" in output
    assert "[tool result] Stopped: Google Chrome (PID 2328)" in output
    assert output.rstrip().endswith("I stopped Google Chrome.")
    assert "not ours" not in output and "thinking" not in output


def _real_card(command: str) -> dict:
    """A permission card as the personal-edition Gateway really sends it (captured 2026-12-17):
    no card_id, a generic header, the tool named in the question text, the call id in request_id."""
    return {
        "question": f"bash: {command}\n\n\n> 选择「会话内记住」可在本会话内自动放行 ``bash:{command}`` 类调用",
        "header": "检测到需确认的命令执行，需要确认后才能执行",
        "options": [{"value": "allow_once"}, {"value": "session_allow"}, {"value": "always_allow"},
                    {"value": "reject"}],
        "multi_select": False,
        "tool_payload": {"command": command, "description": "Dim the screen"},
    }


def test_the_real_gateway_card_shape_is_decided_from_its_own_text() -> None:
    allowed = f"{OWN} brightness --dim 25"
    assert gateway_route.permission_decision(_real_card(allowed), {}, "call_00_x") == "allow_once"
    assert gateway_route.permission_decision(_real_card("rm -rf ~/x"), {}, "call_00_x") == "reject"
    # The tool call, when it came first, must agree with the card.
    assert gateway_route.permission_decision(_real_card(allowed), {"call_00_x": ("bash", "rm -rf ~")},
                                             "call_00_x") == "reject"
    card = _real_card(allowed) | {"question": f"write_file: {allowed}"}
    assert gateway_route.permission_decision(card, {}, "call_00_x") == "reject"


def test_a_real_shape_card_before_its_tool_call_is_allowed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    command = f"{OWN} brightness --dim 25"

    async def script(send, recv, request) -> None:
        session = request["params"]["session_id"]
        # The Gateway sends the card first, then the tool call once it is approved.
        await send(_event(session, "chat.ask_user_question", source="permission_interrupt",
                          request_id="call_00_dim", interrupt_id="intr_1", kind="permission",
                          questions=[_real_card(command)]))
        await recv()
        await send(_event(session, "chat.tool_call",
                          tool_call={"name": "bash", "tool_call_id": "call_00_dim",
                                     "arguments": json.dumps({"command": command})}))
        await send(_event(session, "chat.tool_result", result="Screen brightness: 48% -> 23%"))
        await send(_event(session, "chat.final", content="Dimmed."))
        await send(_done(session))

    with FakeGateway(script) as gateway:
        _use(monkeypatch, gateway.port)
        code, output = gateway_route.ask_gateway("Dim", "power-saving", 30)

    answer = gateway.received[1]["params"]
    assert answer["request_id"] == "call_00_dim" and answer["interrupt_id"] == "intr_1"
    assert answer["answers"][0]["selected_options"] == ["allow_once"]
    assert "card_id" not in answer["answers"][0]
    assert code == 0 and f"[permission] allow_once: {command}" in output


def test_an_unknown_command_and_a_question_for_the_user_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(send, recv, request) -> None:
        session = request["params"]["session_id"]
        await send(_event(session, "chat.tool_call",
                          tool_call={"name": "bash", "tool_call_id": "c1",
                                     "arguments": json.dumps({"command": "rm -rf ~/x"})}))
        await send(_event(session, "chat.ask_user_question", source="permission_interrupt", request_id="r1",
                          questions=[{"question": "Run?", "card_id": "c1",
                                      "tool_payload": {"command": "rm -rf ~/x"}}]))
        await recv()
        await send(_event(session, "chat.ask_user_question", source="ask_user_interrupt", request_id="r2",
                          questions=[{"question": "Which app?"}]))
        await recv()
        await send(_event(session, "chat.final", content="I did not delete anything."))
        await send(_done(session))

    with FakeGateway(script) as gateway:
        _use(monkeypatch, gateway.port)
        code, output = gateway_route.ask_gateway("Clean up", "resume", 30)

    first, second = (frame["params"] for frame in gateway.received[1:])
    assert first["answers"][0]["selected_options"] == ["reject"] and first["source"] == "permission_interrupt"
    assert second["answers"][0]["selected_options"] == ["reject"] and second["source"] == "ask_user_interrupt"
    assert code == 0
    assert "[permission] reject: rm -rf ~/x" in output
    assert "[question] Which app?: no answer" in output


def test_a_connection_lost_after_the_request_is_not_a_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(send, recv, request) -> None:
        await send(_event(request["params"]["session_id"], "chat.tool_call",
                          tool_call={"name": "bash", "tool_call_id": "c", "arguments": "{}"}))
        # then the server hangs up

    with FakeGateway(script) as gateway:
        _use(monkeypatch, gateway.port)
        with pytest.raises(gateway_route.GatewayLost):
            gateway_route.ask_gateway("Dim the screen", "power-saving", 30)
    assert len(gateway.received) == 1


def test_an_error_ends_the_prompt_with_exit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(send, recv, request) -> None:
        await send(_event(request["params"]["session_id"], "chat.error", error="model unavailable"))

    with FakeGateway(script) as gateway:
        _use(monkeypatch, gateway.port)
        code, output = gateway_route.ask_gateway("hello", "resume", 30)
    assert code == 1 and "error: model unavailable" in output


def test_a_refused_request_ends_with_exit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(send, recv, request) -> None:
        await send({"type": "res", "id": request["id"], "ok": False, "error": {"message": "busy"}})

    with FakeGateway(script) as gateway:
        _use(monkeypatch, gateway.port)
        code, output = gateway_route.ask_gateway("hello", "resume", 30)
    assert code == 1 and "busy" in output


def test_a_timeout_interrupts_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(send, recv, request) -> None:
        await recv()  # waits for the interrupt
        await asyncio.sleep(0.5)

    with FakeGateway(script) as gateway:
        _use(monkeypatch, gateway.port)
        code, output = gateway_route.ask_gateway("hello", "resume", 1)
    assert code == -1 and "timed out after 1s" in output
    interrupt = gateway.received[1]
    assert interrupt["method"] == "chat.interrupt"
    assert interrupt["params"]["session_id"] == gateway.received[0]["params"]["session_id"]
