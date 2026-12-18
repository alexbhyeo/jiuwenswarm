---
type: D
files: []
id: D-20261217-1328-desktop-events-via-gateway
title: Route desktop events to JiuwenSwarm through the Gateway
slug: desktop-events-via-gateway
status: in-development
stage: active
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
reviewers: [alexbhyeo]
created: 2026-12-17
updated: 2026-12-18
domain: messaging
modules:
  - jiuwenswarm/desktop_events
  - jiuwenswarm/channels/cli
tags: [desktop-events, gateway, channel, permissions]
scope: Send desktop_events prompts through the Gateway first instead of a local Runtime, and retire the always-on desktop agent; a one-off jiuwenswarm-process remains the fallback; no changes to the Gateway, AgentServer or web frontend
related: []
approved-date: 2026-12-17
---

# Route desktop events to JiuwenSwarm through the Gateway

## 1. Purpose and how to read this document

Desktop events answer their prompts on a JiuwenSwarm Runtime they start themselves, which bypasses the Gateway. The events
include unplugging the power, high CPU use, and the `power-saving` / `cpu-optimise` events fired by popup buttons.

This document proposes sending event prompts through the Gateway into the AgentServer, the same way the web frontend does. It covers:

- which Gateway route to use
- sessions
- permission approval
- the fallback when the Gateway is offline
- retiring the always-on desktop agent
- the order of implementation

Suggested reading order:

- Chapter 2: current state and goals
- Chapter 4: approach and trade-offs
- Chapter 5: protocol and flow
- Chapter 8: acceptance checks

For current behaviour, see sections 2 and 6 of [desktop_events/ARCHITECTURE.md](ARCHITECTURE.md), and [F_20261216_1825_desktop-events-warm-agent](../../.agents/agent-docs/features/F_20261216_1825_desktop-events-warm-agent.md).

## 2. Background, goals and scope

### 2.1 Background and problem

Current path on macOS, verified in the code:

```text
listener / popup button ──fire──▶ child process events.run_agent
   ├─ 1) agent_service.ask_agent ──Unix socket──▶ always-on desktop agent (in-process InProcessRuntimeClient)
   └─ 2) no desktop agent ──▶ new jiuwenswarm-process (one-off Runtime)
```

Both paths build their own Runtime outside the Gateway, which causes these problems:

| Problem | Evidence |
| --- | --- |
| One machine can run two Runtimes: the AgentServer started by the desktop app or `make start`, plus the desktop agent (measured at about 271 MB RSS). | ARCHITECTURE.md 6.5 measurements |
| Event sessions skip the Gateway's session routing, auditing and observability, so the web UI can't see what an event triggered. | Sessions are written directly by `process_cli`; the Gateway never sees them. |
| Permissions go through the conservative admission in `process_cli/permissions.py`, not the permission cards that Web/TUI use. | `permissions.py` module docstring |
| The desktop agent has to pre-warm models, credentials and extensions itself (`prewarm_from_config`); after a config change the `agent` task must be restarted. | `agent_service._runtime_prompt_runner` |

### 2.2 Goals and key scenarios

| Scenario / trigger | Current behaviour | Target behaviour |
| --- | --- | --- |
| An event such as `power-saving` or `cpu-optimise` fires while the Gateway is online. | The desktop agent or a new process answers on a local Runtime. | The event goes through the Gateway to the AgentServer. The log is marked `(gateway)`, and the answer is still written to `agent-runs/*.log`. |
| The agent needs to run `python -m jiuwenswarm.desktop_events brightness/stop-apps`. | Allowed by `process_cli` admission. | The Gateway sends a permission card. The desktop_events client approves only allow-listed commands and rejects everything else. |
| The Gateway is offline (desktop app not open). | Desktop agent, then a new process. | A new one-off `jiuwenswarm-process` answers, so no event is lost. It is slower (about 12–28 s) but needs no always-on process. |
| Nothing is happening. | The always-on desktop agent holds a warm Runtime (about 271 MB). | No always-on desktop agent; only the listener stays running. |
| The user browses history in the web UI. | Event sessions are not visible. | Event sessions are stored in the AgentServer session store with a fixed prefix. They don't need to appear in the web sidebar (Q-02, decided). |

### 2.3 Scope and non-goals

**In scope:**

- A new Gateway client path inside desktop_events.
- Finding the Gateway's port.
- Answering permission cards from an allow-list.
- A route setting.
- Logs and docs.
- A new route order in `events.run_agent`.
- Retiring the always-on desktop agent: `agent_service.py`, the `com.jiuwenswarm.desktop-events.agent` LaunchAgent and the `agent` / `agent-serve` CLI commands, and removing the LaunchAgent from machines that already have it.

**Out of scope:**

- Changing `agent_gateway` (an external package), the AgentServer or the web frontend.
- Registering a dedicated `desktop_events` channel in the Gateway (see R-03).
- Showing event sessions in the web sidebar (Q-02).
- Starting the Gateway from desktop_events or launchd when it is offline (Q-03).
- Windows-specific work. Windows also calls `events.run_agent`, and the Gateway path is cross-platform, but this phase only tests against a real Gateway on macOS.

### 2.4 Terms and context

- **Gateway:** the external package `agent_gateway`, started in this repo by `channels/desktop/gateway_entry.py`. In the personal edition it listens on `GATEWAY_PORT=19001` by default, and serves `/tui` (used by the TUI and CLI) and the web channel `/ws`.
- **How the web frontend connects:**
  - The browser connects to `/ws`.
  - Request frames are `{"type":"req","id","method","params"}`; event frames are `{"type":"event","event":"chat.*"}`.
  - It creates a session with `session.create` and sends messages with `chat.send` (see `frontend/src/services/webClient.ts`).
  - The enterprise edition also has `/api/v1/chat/send` over HTTP+SSE, but the personal edition does not mount it: `agent_gateway/enterprise/plane.py` calls `register_web_http_api_routes` only for the enterprise plane.
- **CLI gateway client:** `GatewayClient` in `jiuwenswarm/channels/cli/gateway_client.py`.
  - It connects to `/tui`, and the handshake only waits for `connection.ack`.
  - `channels/cli/chat.py` already sends `chat.send`, consumes the event stream and answers `permission_interrupt` prompts.

## 3. Constraints, assumptions and open questions

**Confirmed constraints:**

- `agent_gateway` is an external dependency and this repo does not change its code. Only its existing `/tui` and `/ws` protocols can be used.
- The Gateway's port can change:
  - When the default ports are taken, `desktop_app.resolve_desktop_ports()` picks a fallback port group (`base + index * 1000`).
  - Those ports exist only in the child processes' environment.
  - `.gateway.lock` records only `pid/started_at/workspace`, not the port.
- The listener (a LaunchAgent) always runs, but the Gateway is online only while the desktop app or `make start` runs. Because their lifetimes differ, the fallback path must stay.
- Event prompts need to run local commands (change brightness, stop apps). Switching routes must not loosen permissions.

**Key assumptions.** These are checked in the first implementation step. If any fails, D-02 and D-04 are affected.

- A-01: on this machine, `/tui` needs no login credentials for loopback connections. That's how the CLI `jiuwenswarm chat` works today.
- A-02: when `chat.send` carries `supports_user_interaction: true`, the agent's bash permission prompts arrive as `chat.ask_user_question` with `source=permission_interrupt` and a `card_id`. They can be resumed with a `chat.send` that carries `answers/source/request_id/interrupt_id`, as the existing flow in `channels/cli/chat.py` does.
- A-03: an event has finished when `chat.final` is followed by `chat.processing_status(is_processing=False)`. This holds outside team and plan modes, the same as the CLI.

**Questions decided by the user (2026-12-17):**

- Q-01: should the always-on desktop agent be retired, or kept as the quick fallback for when the Gateway is offline?
  **Decided: retire it.** When the Gateway is offline, a new one-off `jiuwenswarm-process` answers instead (see D-05, D-07).
- Q-02: must event sessions be visible in the web sidebar?
  **Decided: no.** Whether `/tui` sessions appear in the web `session.list` doesn't matter for this design, so R-01 and R-03 stay rejected.
- Q-03: should desktop_events start the Gateway itself when it is offline?
  **Decided: no.** R-05 stays rejected.

**Open questions:** none.

## 4. Overall approach and trade-offs

### 4.1 Overview

`events.run_agent` gains a new first-choice path:

1. Find a Gateway running on this machine.
2. Open one WebSocket connection to `/tui`.
3. Send `chat.send` with a new session, `code.normal` mode and `supports_user_interaction: true`.
4. Write text to the answer log as events arrive.
5. Answer any permission card automatically, using desktop_events' own command allow-list.
6. Close the connection after the final event.

If the Gateway is offline or the handshake fails, it falls back to a new one-off `jiuwenswarm-process`. The always-on desktop agent is retired.

```mermaid
flowchart LR
    L[Listener / popup button] -->|fire| R[events.run_agent]
    R -->|1 find port + connection.ack| GW[(Gateway /tui)]
    GW -->|chat.send| AS[AgentServer<br/>shared Runtime]
    AS -->|chat.delta / tool_* / ask_user_question / final| GW
    GW -->|event frames| R
    R -.->|2 Gateway offline| P[New jiuwenswarm-process]
    R -->|answer| LOG[agent-runs/*.log]
```

Solid lines are the preferred path and dashed lines the fallbacks. Arrows show the direction of requests or events.

### 4.2 Key decisions

#### D-01 Make desktop_events a Gateway client, rather than having the Gateway call desktop_events

- **Choice and reasons:** events start on this machine, inside desktop_events. The smallest change is to make it one more Gateway client, alongside the web frontend and the CLI. The Gateway and AgentServer don't need to know where the event came from.
- **Cost:** desktop_events must find the port, consume the event stream and answer permission cards. CLI code can be reused for this.
- **Where it shows up:** `gateway_route.py` in 5.2; checks V-01 and V-02.

#### D-02 Use the `/tui` route, not the browser's `/ws`

- **Choice and reasons:** `/tui` already has a Python client (`GatewayClient`), its handshake is just `connection.ack`, and the CLI uses it in production today.
  - `/ws` is bound to browser client capabilities (`browserClientCapabilities.bindWebSocket`, `waitForClientContext`) and browser conventions such as cookies and `auth_session`.
  - Copying that in Python is costly and would break when the frontend changes.
  - Both routes send `chat.send` with the same parameters and end up at the same AgentServer.
- **Cost:** event sessions belong to the `tui` channel and may not appear in the web sidebar. That is acceptable (Q-02).
- **Related candidates:** R-01, R-03.

#### D-03 One new session per event, with a fixed session-ID prefix

- **Choice and reasons:** this matches today, where `process_cli` creates a new session each time, and keeps events from polluting each other's context.
  - Session ID: `desktop-events-<event>-<YYYYMMDD-HHMMSS>-<8 random chars>`.
  - The prefix makes them easy to find and bulk-clean in `<root>/profile/agent/sessions/` and the Gateway logs.
- **Cost:** the number of sessions grows with events. They follow the existing empty-session and history clean-up. Phase 2 can add age-based clean-up by prefix.

#### D-04 Permissions: auto-approve an allow-list, reject everything else

- **Choice and reasons:** through the Gateway, commands no longer go through `process_cli` admission. Instead the Gateway sends permission cards, and nobody is there to click them, so the client answers by rule:
  - Approve (this time only, never saved) when the command parses as `<current interpreter> -m jiuwenswarm.desktop_events <subcommand>` and the subcommand is one of `{brightness, stop-apps, optimise, notify}`. The stock watch later added `stock-report` (5.5.3).
  - Reject any other command.
  - Reject non-permission questions (`ask_user`) and let the agent continue.
- **Cost:** the allow-list must be kept in step with the event prompts. If the agent runs the same operation a different way, it is rejected. Failing closed is acceptable.
- **Basis:** this matches the SDK docs: "without a callback, permission cards offering `reject` are rejected automatically and the agent continues". DENY is never widened.

#### D-05 Fall back to a new process, and make the route configurable

- **Choice and reasons:** the Gateway is online only while the desktop app runs, but the listener always runs. A new one-off `jiuwenswarm-process` when the Gateway is offline is what guarantees no event is lost. `settings.json` gets a `route` setting:
  - `auto` (default): Gateway → new process.
  - `gateway`: Gateway only. When it's offline, log it and give up. Useful for testing and strict auditing.
  - `local`: skip the Gateway and always use a new process.
- **Cost:** both paths need tests, and the log must say which path each run took. With the Gateway offline, an event takes about 12–28 s instead of the desktop agent's 7–9 s.

#### D-07 Retire the always-on desktop agent

- **Choice and reasons:** the user decided this (Q-01). When the Gateway is online, the AgentServer already holds a warm Runtime, so a second one in the desktop agent only costs memory (about 271 MB). When the Gateway is offline, events are rare enough that the slower one-off process is acceptable.
- **What is removed:**
  - `desktop_events/agent_service.py` and its tests.
  - The `com.jiuwenswarm.desktop-events.agent` LaunchAgent: `agent_plist`, `start_agent`, `restart_agent`, `stop_agent`, and `agent` in `task_names` / `register_tasks` in `macos.py`.
  - The `agent` and `agent-serve` commands in `cli.py`.
  - The desktop-agent step in `events.run_agent`.
  - The `client=` parameter that `process_cli.app.run` gained for the desktop agent may stay, since it is a harmless optional parameter. Removing it is a separate clean-up.
- **Existing installs:** when tasks are registered (install or `post-update`), `bootout` the old `com.jiuwenswarm.desktop-events.agent` LaunchAgent if it is loaded, delete its plist, and remove a stale `<root>/run/desktop-events-agent.sock`.
- **Cost:** events take longer while the Gateway is offline. This trade-off was accepted.
- **Where it shows up:** I-04 and I-05 in 6.1; checks V-05 and V-10.

#### D-06 Finding the port: probe candidate ports and confirm with the handshake

- **Choice and reasons:** the port is not written to disk, so it has to be probed.
  - Candidates in order:
    1. The `GATEWAY_PORT` environment variable.
    2. `GATEWAY_PORT` in the data root's `config/.env` (default 19001).
    3. The desktop app's fallback port groups: `19001 + k*1000`, for k = 1 to 3.
  - Try a TCP connection to each candidate (0.3 s timeout). On success, connect to `/tui`. It counts as found only if `connection.ack` arrives.
  - The found port is cached in `<root>/run/desktop-events-gateway.json`, with the `pid`, and the cache is checked first next time.
- **Cost:** up to about 1 s of probing in the worst case. A port held by some other program is ruled out by the missing `connection.ack`.
- **Revisit when:** the Gateway starts writing its port to `.gateway.lock`. Then read it directly.

### 4.3 Alternatives and why they were rejected

| Candidate | Key difference | Why rejected or deferred | Revisit when |
| --- | --- | --- | --- |
| R-01 Use the browser's `/ws` | Exactly the same entry point as the web frontend; sessions naturally appear in the web sidebar. | Would need to copy the browser capability handshake and login conventions, which ties it to the frontend code. Sidebar visibility isn't needed (Q-02). | Event sessions must appear in the web sidebar after all. |
| R-02 Point the always-on desktop agent at the Gateway (Unix socket protocol unchanged) | Callers don't change at all; the desktop agent becomes a relay. | One more hop and one more always-on process. Connecting to the Gateway directly takes only milliseconds, so the relay adds nothing. The desktop agent is retired anyway (Q-01). | Central scheduling such as queueing or merging events is needed later. |
| R-06 Keep the desktop agent as the fallback when the Gateway is offline | Faster offline events (7–9 s instead of 12–28 s). | Keeps an always-on process with about 271 MB of memory; rejected by the user (Q-01). | Offline events become frequent and their speed matters. |
| R-03 Add a dedicated `desktop_events` channel to `agent_gateway` | Sessions carry a source tag and can have their own outbound policy and auditing. | Needs a cross-repo change to an external package, with a long review cycle. Source tagging for the sidebar isn't needed (Q-02). | There is a real need to tell event sessions apart in the Gateway. |
| R-04 Enterprise `/api/v1/chat/send` over HTTP+SSE | No WebSocket needed. | The personal edition doesn't mount this route. | Desktop events are deployed on the enterprise edition. |
| R-05 Have desktop_events start the Gateway when it is offline | The Gateway route always works. | Conflicts with the desktop app's dynamic ports and single-instance lock; heavy start-up. Rejected by the user (Q-03). | Design it separately if the user asks later. |

## 5. Detailed design

### 5.1 Module responsibilities and invariants

| Module | Responsibility |
| --- | --- |
| `desktop_events/gateway_route.py` (new) | Find the port, connect to `/tui`, send `chat.send`, consume the event stream, answer permission cards, and return `(code, output)`. |
| `desktop_events/events.py` | `run_agent` tries the two paths in the order set by `route`, and logs which path ran. |
| `desktop_events/agent_service.py` | Removed (D-07). |
| `desktop_events/macos.py`, `desktop_events/cli.py` | Drop the desktop agent's LaunchAgent and commands; remove the old LaunchAgent from existing installs (D-07). |
| `channels/cli/gateway_client.py` | Reused as is. |
| `channels/cli/chat.py` | Reuse pure functions such as `_permission_answer_for_card`. If needed, move them into a small shared module without changing their behaviour. |

Invariants:

- **INV-01, no looser permissions:** commands outside the allow-list are always rejected. "Always allow" or other options that save a decision are never sent.
- **INV-02, no lost events:**
  - If the Gateway path fails **before** `chat.send` is sent, fall back to the next path.
  - If it fails **after** (connection lost, timeout), do **not** fall back and rerun, so the same event never runs twice. This matches the existing `AgentLost` behaviour.
- **INV-03, one log per event:** every event gets exactly one answer log. Its first line names the path: `(gateway)` or `(new process)`.
- **INV-04, loopback only:** connect only to `127.0.0.1`. Prompts are never sent to another host.

### 5.2 Key functions (target design)

| Function / module | Signature | Description |
| --- | --- | --- |
| `gateway_route.discover_gateway` | `def discover_gateway() -> str \| None` (sync) | Returns `ws://127.0.0.1:<port>/tui` or `None`; uses the cache from D-06. |
| `gateway_route.ask_gateway` | `def ask_gateway(prompt: str, event: str, timeout: int) -> tuple[int, str] \| None` (sync, `asyncio.run` inside) | `None` means no request was sent and the caller can fall back. Otherwise it returns `(exit code, answer text)`, the shape `run_agent` already expects. |
| `gateway_route.GatewayLost` | `class GatewayLost(Exception)` | The connection was lost after the request was sent. `run_agent` records `-1` and does not fall back. |
| `gateway_route.permission_decision` | `def permission_decision(question: dict) -> str` (pure) | Parses the command on the card and returns `approve` or `reject`. |
| `events.run_agent` | Signature unchanged | Route order follows D-05. |

### 5.3 Message contract (the Gateway's existing `/tui` protocol; not a new contract)

Request:

```json
{"type": "req", "id": "de-<12hex>", "method": "chat.send", "is_stream": true,
 "params": {"session_id": "desktop-events-power-saving-20261217-132800-1a2b3c4d",
            "content": "<rendered prompt>", "query": "<same as content>",
            "mode": "code.normal", "cwd": "<home directory>", "project_dir": "<home directory>",
            "trusted_dirs": ["<home directory>"], "supports_user_interaction": true,
            "agent_ref": {"mode": "code.normal", "id": "default"}}}
```

How events are handled:

| Event | Handling |
| --- | --- |
| `connection.ack` | Handshake succeeded. Without it, treat the Gateway as offline and fall back. |
| `chat.delta` / `chat.final` | Append the text to the answer log. |
| `chat.tool_call` / `chat.tool_result` | Log a one-line summary (tool name, exit status) for troubleshooting. |
| `chat.ask_user_question` with `source=permission_interrupt` | Answer with `permission_decision`, then resume with `chat.send` carrying `answers/source/request_id/interrupt_id`. |
| `chat.ask_user_question` from any other source | Answer `reject` or empty input, and let the agent continue. |
| `chat.error` | Log the error; exit code 1. |
| `chat.processing_status(is_processing=false)` after `chat.final` | Finished; exit code 0. |

Timeout: reuse `AGENT_TIMEOUT_SECONDS`. On timeout, send `chat.interrupt` (best effort), close the connection and record `-1`.

### 5.4 Configuration

- `<root>/profile/desktop_events/settings.json` gains `"route": "auto" | "gateway" | "local"`. The default is `auto`.
- A new CLI command, `jiuwenswarm-events route [auto|gateway|local]`, works the same way as the existing `language` command.
- `jiuwenswarm-events status` gains a line for the Gateway: the port it found, or "offline". It replaces the retired `agent status` command.

### 5.5 Normal flow

Three examples follow. In each, the Gateway is online and the agent's commands are on the allow-list.

#### 5.5.1 Power saving (unplug popup)

```mermaid
sequenceDiagram
    participant B as Popup button / listener
    participant E as events.run_agent (child process)
    participant G as Gateway /tui
    participant A as AgentServer
    B->>E: fire power-saving zh
    E->>E: discover_gateway (cache or probe)
    E->>G: WebSocket connect
    G-->>E: connection.ack
    E->>G: chat.send (new session)
    G->>A: forward
    A-->>G: chat.tool_call (bash: … brightness dim)
    A-->>G: chat.ask_user_question (permission_interrupt)
    G-->>E: permission card
    E->>E: permission_decision → approve (allow-listed)
    E->>G: chat.send (answers, source, request_id)
    A-->>G: chat.tool_result / chat.final / processing_status(false)
    G-->>E: event frames
    E->>E: write answer log (gateway), close connection
```

#### 5.5.2 CPU over-usage (cpu-high popup → Optimise → Stop)

The first half runs on this machine with no agent. The `cpu-high` event has no agent prompt (there is no `agent-events/cpu-high.md`). The popup and the Optimise form are built locally by `macos.py`. Only the form's Stop button sends a prompt, as the `cpu-optimise` event, and that part goes through the Gateway.

```mermaid
sequenceDiagram
    actor U as User
    participant L as Listener (macos.Listener)
    participant M as Bee popup / Optimise form
    participant E as events.run_agent (child process)
    participant G as Gateway /tui
    participant A as AgentServer
    loop every 5 s
        L->>L: psutil CPU poll
    end
    L->>L: total CPU ≥ 60% → emit cpu-high
    L->>M: show_cpu_high (top apps + Optimise button)
    U->>M: click Optimise
    M->>M: run:optimise:lang → show_optimise_form<br/>(stoppable_apps: safe-to-stop apps with CPU / memory)
    U->>M: tick apps (e.g. Google Chrome), click Stop
    M->>E: fire cpu-optimise "lang pid pid …"
    E->>E: render cpu-optimise.md, discover_gateway
    E->>G: WebSocket connect
    G-->>E: connection.ack
    E->>G: chat.send (session desktop-events-cpu-optimise-…)
    G->>A: forward
    A-->>G: chat.tool_call (bash: … desktop_events stop-apps PIDs)
    A-->>G: chat.ask_user_question (permission_interrupt)
    G-->>E: permission card
    E->>E: permission_decision → approve (stop-apps is allow-listed)
    E->>G: chat.send (answers, source, request_id)
    A->>A: stop-apps re-checks each PID → SIGTERM, SIGKILL after 3 s
    A-->>G: chat.tool_result ("Stopped: Google Chrome (PID …)")
    A-->>G: chat.tool_call (bash: … desktop_events notify --title …)
    A-->>G: chat.ask_user_question (permission_interrupt)
    G-->>E: permission card
    E->>E: permission_decision → approve (notify is allow-listed)
    E->>G: chat.send (answers, source, request_id)
    A->>M: bee popup "CPU optimised / I stopped these apps: …"
    A-->>G: chat.final / processing_status(false)
    G-->>E: event frames
    E->>E: write answer log (gateway), close connection
```

Notes:

- The safety checks don't depend on the route. `stoppable_apps` filters what the form offers, and `stop-apps` checks every PID again before stopping it. An unsafe PID such as `launchd (PID 1)` is refused and reported, even if the agent were tricked into asking.
- The agent never uses `kill` directly. The prompt forbids it, and the allow-list would reject it anyway (INV-01).
- The `stop-apps` and `notify` commands are run by the AgentServer's shell tool, as the current user, on this machine. Today the desktop agent runs them the same way. If the AgentServer runs shell commands in a sandbox, they may not be able to dim the screen, stop apps or show the popup; see the risks in 9.1.
- If the Gateway is offline when Stop is clicked, the same prompt runs in a new `jiuwenswarm-process` (D-05). The result is the same but slower.

#### 5.5.3 同花顺 stock watch (app opened → summary → alerts → app quit)

This is an app event (macOS only). The listener, not the agent, does the watching: it reads the 同花顺 window with local OCR (`stock_ocr`) and fetches quotes and headlines from Tencent's public service (`stocks.py`). Only the summaries go through the Gateway: `stock-summary` when the app opens, `stock-details` when 详情 is clicked, and `stock-alert` when 分析 is clicked. The agent answers with `stock-report` or `notify`, which are both on the allow-list. Its prompts tell it not to search the web, because the headlines are passed in with the quotes. The full design is in [design-stock-watch.md](design-stock-watch.md).

```mermaid
sequenceDiagram
    actor U as User
    participant L as Listener (macos.Listener)
    participant W as StockWatcher (thread)
    participant O as stock_ocr (Swift + Vision)
    participant Q as Tencent quotes / news
    participant M as Bee popup
    participant E as events.run_agent (child process)
    participant G as Gateway /tui
    participant A as AgentServer
    L->>L: 5 s poll: 同花顺 process appears
    L->>W: start (nothing fired yet)
    loop until past the login screen
        W->>O: capture the 同花顺 window → text
        alt screen recording not allowed
            W->>M: permission popup (打开设置 / 重新检查)
            Note over W: stop; no events for this app
        end
    end
    W->>L: logged_in → fire stock-app-opened
    W->>O: read the window → watchlist (else saved list, else key-in dialog)
    W->>Q: quotes + latest headlines
    W->>E: fire stock-summary "lang {quotes, headlines}"
    E->>G: chat.send (session desktop-events-stock-summary-…)
    G->>A: forward
    A-->>G: chat.tool_call (bash: … desktop_events stock-report)
    G-->>E: permission card → approve (stock-report is allow-listed)
    A->>M: summary popup: one entry per stock + 详情
    A-->>G: chat.final / processing_status(false)
    E->>E: write answer log (gateway), close connection
    opt user clicks 详情
        U->>M: 详情
        M->>E: run:stock-details → fresh quotes + headlines → fire stock-details
        E->>A: via Gateway, same as above
        A->>M: details popup (stock-report --kind details)
    end
    loop while 同花顺 is open
        W->>O: every rescan_seconds (default 30): read the window again
        W->>M: stock added / removed → change popup
        W->>Q: every interval_minutes (default 5): quotes
        W->>M: |change| reaches a new multiple of X% → alert popup + 分析
    end
    opt user clicks 分析
        U->>M: 分析
        M->>E: fire stock-alert "lang {quotes, headlines}"
        E->>A: via Gateway
        A->>M: notify: why it moved
    end
    L->>L: 5 s poll: 同花顺 process gone
    L->>W: stop; fire stock-app-closed
    L->>M: closing popup with each stock's latest price
```

Notes:

- **Opened only after login:** `stock-app-opened` fires when the window is past 同花顺's login screen, not when the process starts. Quitting before logging in fires nothing, and shows no closing popup.
- **No screen recording, no events:** the watcher asks once with the permission popup and stops. It doesn't fall back to the saved list. 重新检查 (`stock-recheck`) restarts the listener, which macOS needs before a new grant applies.
- **No agent between summaries:** OCR, quotes, change detection and the alert, change and closing popups all run locally with no model calls. Only the 详情 and 分析 buttons and the opening summary use the agent.
- **Alerts:** an alert fires once per level per day, where the levels are multiples of the threshold. Levels are stored with their threshold and start over when it changes. The opening summary already covers today's moves, so alerts count from there.
- **Settings:** in `settings.json` under `stock_watch`: `threshold_percent` (default 3), `interval_minutes` (default 5), `rescan_seconds` (default 30, at least 10), and the saved `stocks`. All of them can be changed with `jiuwenswarm-events stocks …`.
- **Route:** as for the other events. If the Gateway is offline, the three agent events run in a new `jiuwenswarm-process` (D-05). The 系统监控 switch turns off the whole listener, and the stock watch with it.

### 5.6 Errors and fallback

| Situation | Result |
| --- | --- |
| No candidate port, the TCP connection fails, or no `connection.ack` arrives | `ask_gateway` returns `None`; under `auto`, fall back to a new `jiuwenswarm-process`. |
| Connection lost after `chat.send` was sent | `GatewayLost`; record `-1`; no rerun (INV-02). |
| Timeout | Best-effort `chat.interrupt`; record `-1`. |
| A command outside the allow-list | `reject`; the agent continues and says in its answer that it didn't run the command. |
| Concurrent events | Each event gets its own connection and session, and the AgentServer handles concurrency. The desktop agent's serial lock goes away with the desktop agent. |

## 6. Impact and implementation plan

### 6.1 Changes and order

| Item | File / symbol | Change | Depends on / checked by |
| --- | --- | --- | --- |
| I-01 | Check A-01 to A-03 | Run `make start-debug`, send one `chat.send` that triggers bash using `GatewayClient` by hand, and record the real event sequence. | None / findings go into the F record |
| I-02 | `desktop_events/gateway_route.py` | Port discovery and cache, `ask_gateway`, `permission_decision`. | I-01 / V-01 to V-04 |
| I-03 | `desktop_events/events.py` | Route order in `run_agent` (Gateway → new process); read and write the `route` setting; drop the `agent_service.ask_agent` step. | I-02 / V-05, V-06 |
| I-04 | `desktop_events/cli.py` | Add the `route` command and a `status` line showing the Gateway port or "offline"; remove the `agent` and `agent-serve` commands. | I-03 |
| I-05 | `desktop_events/macos.py`, `desktop_events/agent_service.py` | Retire the desktop agent (D-07): delete `agent_service.py`; remove the agent LaunchAgent functions and its entry in `task_names` / `register_tasks`; during task registration, boot out and delete an existing `com.jiuwenswarm.desktop-events.agent` and its socket. | I-03 / V-10 |
| I-06 | Tests | Add `tests/unit_tests/desktop_events/test_gateway_route.py` with a fake WebSocket server; delete `test_agent_service.py` and the agent cases in `test_cli.py` / `test_macos.py` / `test_events.py`; add a system test against a real Gateway. | I-02, I-05 |
| I-07 | Docs | Update ARCHITECTURE.md (architecture diagram, 1.1 process table, 1.2 sequence diagram; rewrite section 6 for the Gateway route), README.md and the protocol PDF; create the F record. | I-03, I-05 |

Existing callers checked:

- `events.run_agent` keeps its signature.
- `agent_service` is only called from `events.run_agent` and `cli.py`, both changed here.
- `process_cli` is not changed. Its optional `client=` parameter stays (see D-07).

### 6.2 Documentation updates

- **spec:** none exists. This design reuses the Gateway's existing `/tui` protocol and creates no new contract.
- **Module docs:** ARCHITECTURE.md, README.md and `desktop_events_protocol.pdf` (rebuilt with `scripts/build_desktop_events_protocol_pdf.py`).
- **Implementation record:** create `features/F_<time>_desktop-events-via-gateway.md`, with `designs` pointing to this D.
- **i18n:** only CLI output and log lines are added, with no new user-facing popup text. If the new `status` line needs both languages, use the existing `desktop_events.*` catalog.

## 7. Compatibility and migration

- **Gateway online:** events go through the Gateway. Users see the same popups and results.
- **Gateway offline:** events run in a new `jiuwenswarm-process`. Results are the same but take about 12–28 s instead of 7–9 s, because the desktop agent is gone (D-07).
- **Existing installs:** the next task registration (install or `post-update`) boots out the old `com.jiuwenswarm.desktop-events.agent` LaunchAgent, deletes its plist and removes its socket. Nothing else needs migrating; answer logs and settings stay where they are.
- **Rollback:**
  - `jiuwenswarm-events route local` skips the Gateway immediately, with no data to migrate.
  - Bringing back the desktop agent needs the previous code version (`git revert`), then `jiuwenswarm-events install` to re-register its LaunchAgent.

## 8. Verification and pass conditions

| Check ID | Scenario | Action | Pass condition | Level |
| --- | --- | --- | --- | --- |
| V-01 | Gateway online, `power-saving` | Click the popup's Power saving button. | The screen dims; the answer log's first line says `(gateway)`; a `desktop-events-power-saving-*` session directory appears. | Real Gateway, macOS |
| V-02 | CPU over-usage flow (5.5.2) | Run the Chrome demo page until the cpu-high popup shows; click Optimise, tick Google Chrome, click Stop. | The form lists Chrome; Chrome stops; both permission cards (`stop-apps`, `notify`) are approved automatically; the "CPU optimised" bee popup shows; the answer log says `(gateway)`; the existing refusal to stop PID 1 still holds. | Real Gateway |
| V-03 | Command outside the allow-list | The fake server sends a permission card for `rm -rf ~/x`. | Answers `reject`, with no save option. | Unit test |
| V-04 | Port discovery | Fake servers listen on 19001 and 20001; another port is held by a non-Gateway program. | The right port is found; the non-Gateway port is ruled out by the missing `connection.ack`; a cache hit skips probing. | Unit test |
| V-05 | Gateway offline | Quit the desktop app, then fire `power-saving` and `cpu-optimise`. | Each runs in a new process; the log says `(new process)`; the results match the Gateway path. | Real environment |
| V-06 | Connection lost after the request | The fake server disconnects after receiving `chat.send`. | Records `-1`; no fallback, no rerun. | Unit test |
| V-07 | `route gateway` while offline | Set the route, then fire an event. | No fallback; the log says the Gateway is offline. | Unit test |
| V-08 | Concurrent events | Fire two events within 2 seconds. | Both separate sessions finish, with one answer log each. | Real Gateway |
| V-09 | Timing comparison | Run the same prompt 3 times through the Gateway and 3 times in a new process. | Times are recorded against the retired desktop agent's 7–9 s baseline. Expected: the Gateway path is no slower than 7–9 s. Results go into the F record. | Real Gateway |
| V-10 | Desktop agent retired on an existing install | On a machine with the old agent LaunchAgent loaded, install the new version and register tasks. | `launchctl print gui/$(id -u)/com.jiuwenswarm.desktop-events.agent` finds nothing; the plist and `desktop-events-agent.sock` are gone; the listener and post-update tasks still run. | Real environment |

## 9. Risks and known limits

### 9.1 Risks

| Risk | Impact | Mitigation | How to check |
| --- | --- | --- | --- |
| A-02 doesn't hold: permission prompts on `/tui` look different or can't be answered automatically. | D-04 fails, and bash commands hang until the timeout. | Check in I-01 first. If it fails, switch to `supports_user_interaction: false` and pre-allow the commands in the Gateway's user permission rules. | I-01 |
| Port probing connects to some other service. | The request goes to the wrong place. | Accept only `connection.ack`; loopback only. | V-04 |
| The Gateway's permission settings (`user_permissions`) allow or deny event sessions outright. | The auto-answer logic never runs. | Both are acceptable: allow means the user already granted it; deny fails closed. Record the actual behaviour in the F record. | V-01, V-02 |
| The AgentServer runs shell commands in a sandbox (for example jiuwenbox) that can't reach the display, other apps' processes or the GUI session. | `brightness`, `stop-apps` and `notify` fail through the Gateway even though they work in a new process. | Check during I-01. If they're blocked, run them outside the sandbox only for the allow-listed desktop_events commands if the Gateway's settings allow it; otherwise recommend `route local` on such machines. The automatic fallback doesn't help here, because it only applies before the prompt is sent. | I-01, V-01, V-02 |
| Event sessions pile up. | The session directory grows. | Fixed prefix; phase 2 adds age-based clean-up. | — |

### 9.2 Known limits

- The Gateway is available only while the desktop app or `make start` runs, and desktop_events never starts it (Q-03).
- With the Gateway offline, each event starts a new process and takes about 12–28 s, since the desktop agent is retired (Q-01).
- Event sessions sit under the `tui` channel with no separate source tag and may not show in the web sidebar. That's accepted (Q-02).
- Windows uses the same code path, but phase 1 only commits to testing against a real Gateway on macOS.

## 10. Reviews and revisions by date

| Date | Reviewer / approver | Topic | Outcome | Changes and basis |
| --- | --- | --- | --- | --- |
| 2026-12-17 | — | First draft | Awaiting review; Q-01 to Q-03 need the user's decision. | Created |
| 2026-12-17 | — | Translated into English at the user's request | Content unchanged | Whole document |
| 2026-12-17 | alexbhyeo (user) | Open questions Q-01 to Q-03 | Q-01: retire the desktop agent. Q-02: event sessions don't need to be in the web sidebar. Q-03: desktop_events doesn't start the Gateway. | Added D-07 and R-06. Changed D-05 to Gateway → new process. Updated 2.2, 2.3, 3, 4.1, 4.3, 5.1, 5.6, 6.1, 7, 8 and 9.2. The design itself is not yet approved. |
| 2026-12-17 | alexbhyeo (user) | Add the CPU over-usage flow to Normal flow | Added | New 5.5.2 sequence diagram (cpu-high popup → Optimise form → Stop → `cpu-optimise` through the Gateway); V-02 now follows that flow. |
| 2026-12-17 | alexbhyeo (user) | Whole design (D-01 to D-07) | Approved ("The design is good. implement it.") | Status approved, then in-development; moved to `active/`. Implementation, deviations and verification are recorded in the F record, not here. |
| 2026-12-18 | alexbhyeo (user) | Add the 同花顺 stock watch to Normal flow | Added | New 5.5.3 sequence diagram (login wait and permission → `stock-app-opened` → watchlist → `stock-summary` through the Gateway → 详情 / rescan / alerts / 分析 → `stock-app-closed`); D-04 notes `stock-report` on the allow-list. Details in [design-stock-watch.md](design-stock-watch.md). |

## 11. References and handover

- **Related docs:**
  - [desktop_events/ARCHITECTURE.md](ARCHITECTURE.md)
  - [F_20261216_1825_desktop-events-warm-agent](../../.agents/agent-docs/features/F_20261216_1825_desktop-events-warm-agent.md)
  - [sdks/PROTOCOL.md](../../sdks/PROTOCOL.md) (the shape of permission-card answers)
- **Code references:**
  - `jiuwenswarm/channels/cli/gateway_client.py`
  - `jiuwenswarm/channels/cli/chat.py` (`_build_request`, `_permission_answer_for_card`, and the `permission_interrupt` resume flow)
  - `jiuwenswarm/channels/desktop/desktop_app.py` (`resolve_desktop_ports`)
  - `agent_gateway/channel_manager/web/web_connect.py`
  - `agent_gateway/enterprise/plane.py`
- **Handover to development:** Q-01 to Q-03 are decided. Once D-01 to D-07 are reviewed and confirmed, start with I-01.
- **Implementation record:** [F_20261217_1432_desktop-events-via-gateway](../../.agents/agent-docs/features/F_20261217_1432_desktop-events-via-gateway.md).
