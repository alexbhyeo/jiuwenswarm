"""Firecracker sandbox Web UI E2E check.

Launches the real jiuwenswarm backend + static Web UI with
``sandbox.type: jiuwenbox-firecracker`` (a separately-started jiuwenbox
server backed by real Firecracker microVMs), drives a chat turn through a
headless browser asking the agent to run a shell command, and verifies the
command's real output comes back through the full stack: frontend -> gateway
-> agent harness -> sysop_builder -> jiuwenbox HTTP API -> FirecrackerRuntime
-> real microVM -> guest agent -> back to the chat message.

Only runs where Firecracker/KVM is actually available (Linux + /dev/kvm);
not part of ``run_suite.py`` since it needs a jiuwenbox server pointed at
real Firecracker assets, started separately by the caller (see module docstring
usage below) rather than bootstrapped by this script.

Usage (inside a Linux container with KVM, jailer, and golden assets ready,
after a jiuwenbox-server is already listening per --sandbox-url/--sandbox-token):

    python3 -m tests.ui_e2e.firecracker_sandbox_e2e \\
        --home /tmp/jw-e2e-home --build \\
        --sandbox-url http://127.0.0.1:8321 --sandbox-token jw-e2e-fc-token
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import socket
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from playwright.async_api import Browser, Page, async_playwright

try:
    from .runtime_openjiuwen import (
        build_repo_pythonpath,
        build_workspace_env,
        resolve_browser_executable,
        resolve_npm_executable,
        resolve_runtime_python,
        terminate_process_tree,
    )
except ImportError:
    from runtime_openjiuwen import (
        build_repo_pythonpath,
        build_workspace_env,
        resolve_browser_executable,
        resolve_npm_executable,
        resolve_runtime_python,
        terminate_process_tree,
    )

UI_E2E_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = REPO_ROOT / "jiuwenswarm" / "channels" / "web" / "frontend"
WEB_DIST_DIR = WEB_DIR / "dist"
APP_WEB = REPO_ROOT / "jiuwenswarm" / "channels" / "web" / "app_web.py"


@dataclass
class Result:
    status: str
    details: str


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_process(cmd: list[str], *, env: dict[str, str], log_path: Path, cwd: Path) -> subprocess.Popen:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fp = open(log_path, "w", encoding="utf-8")
    return subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=log_fp, stderr=subprocess.STDOUT, text=True)


async def _wait_for_port(port: int, timeout: float = 90.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.0)
            try:
                sock.connect(("127.0.0.1", port))
                return
            except OSError:
                pass
        await asyncio.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for 127.0.0.1:{port} to accept connections")


_AGENT_READY_MARKER = "runtime worker agent_ready pid="


async def _wait_for_agent_ready(backend_log: Path, timeout: float = 240.0) -> None:
    """Wait for the runtime worker's success line in ``backend_log``.

    Right after the UI port opens, the AgentServer's runtime worker may still
    be mid bring-up (imports, extension install, warm-up) for tens of seconds
    -- sending the chat message before then races the gateway's per-request
    dispatch timeout and fails with an empty reply, regardless of whether the
    sandbox/agent logic itself works. Polling for this exact phrase (logged by
    ``jiuwenswarm.server.supervisor.runtime_supervisor`` only on a successful
    bring-up) avoids that race without changing any gateway/supervisor
    timeout. A bare ``"agent_ready"`` substring is NOT enough: routine
    connection-status lines also log a field literally named
    ``agent_ready=False`` while the worker is still warming up, which would
    match immediately and defeat the wait.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if backend_log.exists() and _AGENT_READY_MARKER in backend_log.read_text(encoding="utf-8", errors="ignore"):
            return
        await asyncio.sleep(1.0)
    raise RuntimeError(f"Timed out waiting for {_AGENT_READY_MARKER!r} in {backend_log}")


async def _launch_browser():
    playwright = await async_playwright().start()
    browser = await playwright.chromium.launch(
        headless=True,
        executable_path=resolve_browser_executable(),
        args=["--no-sandbox", "--disable-dev-shm-usage"],
    )
    return browser, playwright


async def _wait_for_shell(page: Page) -> None:
    # A real session id is only assigned once the first message is sent (App.tsx
    # keeps sessionId == "new" on the default chat-new route until then), so this
    # only waits for the shell to mount -- not for a non-"new" session id.
    await page.wait_for_selector('[data-testid="app-shell"]', timeout=60000)


async def _current_session_id(page: Page) -> str:
    return await page.locator('[data-testid="app-shell"]').get_attribute("data-session-id") or ""


async def _select_agent_mode(page: Page) -> None:
    trigger = page.locator('[data-testid="chat-panel-mode-select-trigger"]')
    if await trigger.count() == 0:
        return  # mode select not shown (e.g. locked mode) -- proceed with whatever default is active
    current_variant = await trigger.get_attribute("data-variant")
    if current_variant == "agent":
        return
    await trigger.click()
    option = page.locator('[data-testid="chat-panel-mode-select-option"][data-variant="agent"]')
    await option.wait_for(state="visible", timeout=5000)
    await option.click()


async def _run_flow(page: Page, *, ui_port: int, report_dir: Path) -> tuple[Result, str]:
    await page.goto(f"http://127.0.0.1:{ui_port}/", wait_until="domcontentloaded")
    await _wait_for_shell(page)
    await page.locator('[data-testid="chat-panel-input"]').wait_for(state="visible", timeout=30000)
    await _select_agent_mode(page)

    marker = f"FC-E2E-{uuid.uuid4().hex[:12]}"
    prompt = (
        "请只使用 shell/bash 工具在当前 sandbox 中执行命令：\n"
        f"echo {marker}\n"
        "执行后，把命令的标准输出原样回复给我，不要调用其他工具，不要附加别的文字。"
    )
    await page.locator('[data-testid="chat-panel-input"]').fill(prompt)
    await page.locator('[data-testid="chat-panel-input-send"]').click()

    # Scope to assistant bubbles only: the user's own echoed prompt also contains
    # the marker literally, which would otherwise match on the very first render.
    # Require the marker to be the *entire* reply (stripped): the prompt asks for
    # the raw stdout with nothing else, so a failure explanation that merely
    # mentions the marker (e.g. "could not echo back FC-E2E-xxx") must not pass.
    assistant_bubbles = page.locator('[data-testid="chat-panel-message-bubble"][data-variant="assistant"]')
    deadline = time.time() + 240
    found = False
    last_text = ""
    while time.time() < deadline:
        texts = await assistant_bubbles.all_inner_texts()
        if texts:
            last_text = texts[-1]
        if any(t.strip() == marker for t in texts):
            found = True
            break
        await asyncio.sleep(1)

    screenshot_path = report_dir / "firecracker-sandbox-e2e.png"
    with contextlib.suppress(Exception):
        await page.screenshot(path=str(screenshot_path), full_page=True, timeout=5000)
    session_id = await _current_session_id(page)

    if found:
        return (
            Result(
                status="PASS",
                details=(
                    f"Marker {marker!r} echoed back by the agent, proving the shell command ran inside the "
                    f"real Firecracker microVM sandbox and the output round-tripped through the full stack "
                    f"to the frontend. Last message: {last_text!r}"
                ),
            ),
            session_id,
        )
    return (
        Result(
            status="FAIL",
            details=f"Marker {marker!r} not found within timeout. Last message observed: {last_text!r}",
        ),
        session_id,
    )


async def async_main() -> int:
    parser = argparse.ArgumentParser(description="Firecracker sandbox Web UI E2E check.")
    parser.add_argument("--home", required=True, help="HOME for the isolated jiuwenswarm workspace.")
    parser.add_argument("--build", action="store_true", help="Build the frontend before running.")
    parser.add_argument("--runtime-python", default=resolve_runtime_python(REPO_ROOT))
    parser.add_argument("--report-dir", default="")
    parser.add_argument(
        "--sandbox-token", default="",
        help=(
            "Bearer token for the separately-started jiuwenbox-server (sandbox.startup_mode=external "
            "skips the internal-mode token sync, so this must be injected as JIUWENBOX_API_TOKEN here)."
        ),
    )
    args = parser.parse_args()

    if args.build:
        subprocess.run([resolve_npm_executable(), "run", "build"], cwd=str(WEB_DIR), check=True)
    elif not WEB_DIST_DIR.exists():
        raise SystemExit(f"Missing dist directory: {WEB_DIST_DIR}. Run with --build first.")

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report_dir = (
        Path(args.report_dir).expanduser().resolve()
        if args.report_dir
        else (UI_E2E_ROOT / "artifacts" / "firecracker_sandbox" / timestamp)
    )
    report_dir.mkdir(parents=True, exist_ok=True)

    agent_port = _pick_free_port()
    backend_port = _pick_free_port()
    ui_port = _pick_free_port()
    gateway_port = _pick_free_port()
    backend_log = report_dir / "backend.log"
    ui_log = report_dir / "ui.log"

    env = build_workspace_env(args.home)
    env.update(
        {
            "AGENT_PORT": str(agent_port),
            "AGENT_SERVER_PORT": str(agent_port),
            "WEB_PORT": str(backend_port),
            "GATEWAY_PORT": str(gateway_port),
            "JIUWENSWARM_CLI_PORTS": "1",
            "PYTHONUTF8": "1",
            "PYTHONPATH": build_repo_pythonpath(REPO_ROOT, env.get("PYTHONPATH")),
        }
    )
    if args.sandbox_token:
        env["JIUWENBOX_API_TOKEN"] = args.sandbox_token
    for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
        env.pop(key, None)

    backend_proc = _start_process(
        [args.runtime_python, "-m", "jiuwenswarm.app"], env=env, log_path=backend_log, cwd=REPO_ROOT,
    )
    ui_proc = None
    browser = None
    playwright = None
    result = Result(status="FAIL", details="runner did not complete")
    exit_code = 0

    try:
        await _wait_for_port(backend_port, timeout=120)
        ui_proc = _start_process(
            [
                args.runtime_python, str(APP_WEB),
                "--host", "127.0.0.1", "--port", str(ui_port),
                "--dist", str(WEB_DIST_DIR),
                "--proxy-target", f"http://127.0.0.1:{backend_port}",
            ],
            env=env, log_path=ui_log, cwd=REPO_ROOT,
        )
        await _wait_for_port(ui_port, timeout=60)
        await _wait_for_agent_ready(backend_log, timeout=420)

        browser, playwright = await _launch_browser()
        page = await browser.new_page(viewport={"width": 1440, "height": 1200})
        result, _session_id = await _run_flow(page, ui_port=ui_port, report_dir=report_dir)
    except Exception as exc:  # noqa: BLE001
        exit_code = 1
        result = Result(status="FAIL", details=f"Runner failure: {exc}")
    finally:
        if browser is not None and playwright is not None:
            with contextlib.suppress(Exception):
                await browser.close()
                await playwright.stop()
        for proc in (ui_proc, backend_proc):
            if proc is not None:
                terminate_process_tree(proc)

    print(f"[{result.status}] {result.details}")
    print(f"backend log: {backend_log}")
    print(f"ui log: {ui_log}")
    print(f"report dir: {report_dir}")
    return exit_code or (0 if result.status == "PASS" else 1)


def main() -> int:
    return asyncio.run(async_main())


if __name__ == "__main__":
    raise SystemExit(main())
