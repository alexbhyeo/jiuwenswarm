# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The desktop agent: a warm Runtime answering event prompts over a Unix socket.

A fake prompt runner stands in for the JiuwenSwarm Runtime, so these need no model; the
socket, the protocol, the queueing and the fallback are real.
"""

from __future__ import annotations

import asyncio
import shutil
import socket
import sys
import tempfile
from pathlib import Path

import pytest

from jiuwenswarm.desktop_events import agent_service, events

pytestmark = pytest.mark.skipif(not agent_service.supported(), reason="needs Unix sockets")


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    monkeypatch.setattr(events, "get_profile_data_dir", lambda: root / "profile")
    monkeypatch.setattr(events, "get_logs_dir", lambda: root / "logs")
    monkeypatch.setattr(events, "get_user_workspace_dir", lambda: root)
    return root


@pytest.fixture
def sock() -> Path:
    # A Unix socket path must stay under ~104 bytes, which pytest's tmp_path can exceed.
    directory = Path(tempfile.mkdtemp(prefix="jwa", dir="/tmp"))
    yield directory / "agent.sock"
    shutil.rmtree(directory, ignore_errors=True)


class FakeRuntime:
    def __init__(self, delay: float = 0.0, fail: bool = False) -> None:
        self.delay = delay
        self.fail = fail
        self.prompts: list[tuple[str, int]] = []
        self.running = 0
        self.most_at_once = 0
        self.closed = False

    async def factory(self):
        return self.run, self.close

    async def run(self, prompt: str, timeout: int) -> tuple[int, str]:
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        try:
            await asyncio.sleep(self.delay)
            if self.fail:
                raise RuntimeError("model unavailable")
            self.prompts.append((prompt, timeout))
            return 0, f"answered: {prompt}\n"
        finally:
            self.running -= 1

    async def close(self) -> None:
        self.closed = True


async def _start(sock: Path, runtime: FakeRuntime) -> tuple[asyncio.Task, asyncio.Event]:
    stop = asyncio.Event()
    task = asyncio.create_task(agent_service.serve(sock, runner_factory=runtime.factory, stop=stop))
    for _ in range(100):
        if await asyncio.to_thread(agent_service.ping_agent, sock):
            return task, stop
        await asyncio.sleep(0.02)
    raise AssertionError("the agent did not come up")


def test_nobody_listening_means_none_so_the_caller_falls_back(sock: Path) -> None:
    assert agent_service.ask_agent("hi", 10, sock) is None
    assert agent_service.ping_agent(sock) is None
    sock.parent.mkdir(parents=True, exist_ok=True)
    sock.touch()  # a stale file left by a crash: still nobody listening
    assert agent_service.ask_agent("hi", 10, sock) is None


@pytest.mark.asyncio
async def test_the_agent_answers_prompts_and_reports_its_state(sock: Path, data_root: Path) -> None:
    runtime = FakeRuntime()
    task, stop = await _start(sock, runtime)
    try:
        assert await asyncio.to_thread(agent_service.ask_agent, "dim the screen", 240, sock) == (
            0, "answered: dim the screen\n",
        )
        state = await asyncio.to_thread(agent_service.ping_agent, sock)
        assert state["ready"] is True and state["jobs"] == 1 and state["busy"] is False
        assert runtime.prompts == [("dim the screen", 240)]
        assert oct(sock.stat().st_mode & 0o777) == "0o600"
    finally:
        stop.set()
        assert await task == 0
    assert runtime.closed and not sock.exists()
    log = (data_root / "logs/desktop_events/events.log").read_text(encoding="utf-8")
    assert "agent: ready" in log and "answered a prompt with exit 0" in log and "stopped after 1 prompt(s)" in log


@pytest.mark.asyncio
async def test_prompts_run_one_at_a_time_in_order(sock: Path, data_root: Path) -> None:
    runtime = FakeRuntime(delay=0.2)
    task, stop = await _start(sock, runtime)
    try:
        first = asyncio.create_task(asyncio.to_thread(agent_service.ask_agent, "first", 30, sock))
        await asyncio.sleep(0.05)
        second = asyncio.create_task(asyncio.to_thread(agent_service.ask_agent, "second", 30, sock))
        assert await first == (0, "answered: first\n")
        assert await second == (0, "answered: second\n")
        assert runtime.most_at_once == 1
        assert [prompt for prompt, _ in runtime.prompts] == ["first", "second"]
    finally:
        stop.set()
        await task


@pytest.mark.asyncio
async def test_a_failing_prompt_or_a_bad_request_does_not_end_the_agent(sock: Path, data_root: Path) -> None:
    runtime = FakeRuntime(fail=True)
    task, stop = await _start(sock, runtime)
    try:
        code, output = await asyncio.to_thread(agent_service.ask_agent, "x", 30, sock)
        assert code == 1 and "model unavailable" in output
        reply = await asyncio.to_thread(agent_service._exchange, sock, {"prompt": ""}, 5)
        assert reply["code"] == 2 and "no prompt" in reply["output"]
        assert await asyncio.to_thread(agent_service.ping_agent, sock) is not None
    finally:
        stop.set()
        await task


@pytest.mark.asyncio
async def test_a_runtime_that_cannot_start_exits_1_for_launchd_to_retry(sock: Path, data_root: Path) -> None:
    async def broken():
        raise RuntimeError("no model configured")

    assert await agent_service.serve(sock, runner_factory=broken, stop=asyncio.Event()) == 1
    assert not sock.exists()
    assert "could not start the JiuwenSwarm Runtime: no model configured" in (
        data_root / "logs/desktop_events/events.log"
    ).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_second_agent_leaves_the_running_one_alone(sock: Path, data_root: Path) -> None:
    runtime = FakeRuntime()
    task, stop = await _start(sock, runtime)
    try:
        second = FakeRuntime()
        assert await agent_service.serve(sock, runner_factory=second.factory, stop=asyncio.Event()) == 0
        assert await asyncio.to_thread(agent_service.ping_agent, sock) is not None  # still the first one
    finally:
        stop.set()
        await task


def test_a_lost_answer_is_not_retried_elsewhere(sock: Path) -> None:
    # An agent that takes the prompt and dies: the prompt may have run, so no fallback.
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.parent.mkdir(parents=True, exist_ok=True)
    server.bind(str(sock))
    server.listen(1)

    def accept_and_drop() -> None:
        conn, _ = server.accept()
        conn.recv(65536)
        conn.close()

    import threading

    thread = threading.Thread(target=accept_and_drop)
    thread.start()
    try:
        code, output = agent_service.ask_agent("stop chrome", 5, sock)
        assert code == -1 and "no answer from the desktop agent" in output
    finally:
        thread.join(5)
        server.close()


# --- events.run_agent: the agent first, a new process otherwise ---------------------------

def _prompt(data_root: Path, event: str = "power-saving") -> None:
    path = events.prompt_path(event)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Dim the screen; the language is {{argument}}.", encoding="utf-8")


def test_run_agent_uses_the_desktop_agent_when_it_answers(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _prompt(data_root)
    asked = []
    monkeypatch.setattr(agent_service, "ask_agent", lambda prompt, timeout: asked.append(prompt) or (0, "dimmed\n"))
    monkeypatch.setattr(events, "find_agent", lambda: pytest.fail("must not start a new process"))
    log = data_root / "logs/desktop_events/power-saving-test.log"
    assert events.run_agent("power-saving", "zh", log) == 0
    assert asked == ["Dim the screen; the language is zh."]
    text = log.read_text(encoding="utf-8")
    assert "answer:\ndimmed\n" in text and "(desktop agent)" in text
    assert "exit 0 (desktop agent)" in (data_root / "logs/desktop_events/events.log").read_text(encoding="utf-8")


def test_run_agent_falls_back_to_a_new_process_without_the_agent(
    data_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    _prompt(data_root)
    monkeypatch.setattr(agent_service, "ask_agent", lambda prompt, timeout: None)
    script = tmp_path / "fake_process.py"
    script.write_text("import sys\nprint('ran in a new process:', sys.argv[-1])\n", encoding="utf-8")
    monkeypatch.setattr(events, "find_agent", lambda: [sys.executable, str(script)])
    log = data_root / "logs/desktop_events/power-saving-test.log"
    assert events.run_agent("power-saving", "en", log) == 0
    text = log.read_text(encoding="utf-8")
    assert "ran in a new process: Dim the screen; the language is en." in text
    assert "(new process)" in text


def test_run_agent_reports_a_lost_agent_without_running_twice(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _prompt(data_root)
    monkeypatch.setattr(agent_service, "ask_agent", lambda prompt, timeout: (-1, "no answer from the desktop agent\n"))
    monkeypatch.setattr(events, "find_agent", lambda: pytest.fail("must not run the prompt a second time"))
    log = data_root / "logs/desktop_events/power-saving-test.log"
    assert events.run_agent("power-saving", "en", log) == -1
