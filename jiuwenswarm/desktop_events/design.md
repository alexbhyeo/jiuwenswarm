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

This is an app event (macOS only). The listener, not the agent, does the watching: it reads the 同花顺 window with local OCR (`stock_ocr`) and fetches quotes and headlines from Tencent's public service (`stocks.py`). Only the summaries go through the Gateway: `stock-summary` when the app opens, `stock-details` when 详情 is clicked, and `stock-alert` when 分析 is clicked. The agent answers with `stock-report` or `notify`, which are both on the allow-list. Its prompts tell it not to search the web, because the headlines are passed in with the quotes.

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
            Note over W: stop, no events for this app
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
        W->>M: a rise (fall) reaches a new multiple of X% → 股价上涨 (股价下跌) popup + 分析 / 买卖
        W->>E: fire stock-price-up / stock-price-down "lang {quotes, headlines}" (hooks)
    end
    opt user clicks 分析
        U->>M: 分析 (stock-analyse)
        M->>Q: fresh quotes and headlines
        M->>E: fire stock-analysis "lang {quotes, headlines}"
        E->>A: via Gateway
        A->>A: a few web searches
        A->>M: details popup: deeper analysis per stock
    end
    opt user clicks 买卖
        U->>M: 买卖 (stock-trade)
        M->>M: code to the clipboard, 同花顺 to the front (no order is placed)
    end
    L->>L: 5 s poll: 同花顺 process gone
    L->>W: stop, fire stock-app-closed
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
| 2026-12-18 | alexbhyeo (user) | Add the 同花顺 stock watch to Normal flow | Added | New 5.5.3 sequence diagram (login wait and permission → `stock-app-opened` → watchlist → `stock-summary` through the Gateway → 详情 / rescan / alerts / 分析 → `stock-app-closed`); D-04 notes `stock-report` on the allow-list. Details in Appendix A. |
| 2026-12-18 | alexbhyeo (user) | Merge the stock-watch design into this document | Moved | The content of `design-stock-watch.md` is now Appendix A, and that file is removed. Fixed a Mermaid parse error in 5.5.3 (a `;` inside a message ends the statement). |
| 2026-12-18 | alexbhyeo (user) | List candidate system, file and app events | Added (proposals only) | New Appendix B: events that fit the current design with their actions, and ideas that were avoided and why. Nothing in it is built or approved. |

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

## Appendix A. 同花顺 stock watch

This appendix is the stock-watch design (D-20261217-1639-ths-stock-watch), moved here from `design-stock-watch.md` on 2026-12-18. The flow as it works now is in 5.5.3. Sections A.1 to A.8 are the design as approved on 2026-12-17, and the review log in A.9 records the changes made since (for example, no HTML report and no web search).

### A.1 What the user asked for

Decisions from the user on 2026-12-17:

| # | Question | Decision |
| --- | --- | --- |
| 1 | Where the watchlist comes from | **Take a screenshot** of 同花顺 to find the list. If no list is found, **ask the user to type it in**. |
| 2 | What information | A summary per stock, and an **alert when a stock moves more than X%**. |
| 3 | How long to monitor | **Once when 同花顺 opens, then every N minutes while it stays open.** |
| 4 | How to show it | The **bee popup** with a short summary of each stock, plus a **"details" button**. |

### A.2 Facts this design rests on (checked on this Mac, 2026-12-17)

- **The app:** `/Applications/同花顺.app`, bundle `cn.com.10jqka.macstock`, version 5.5.0, process name `同花顺`.
- **Its own data is not a reliable watchlist source.** It's in an undocumented format. The closest list (`HXCPQuoteForMultiStocksParamsKey` in its preferences) looks like the app's default list. This is why the user chose the screenshot.
- **The model can't read images.** Image input is off (`VISION_ENABLED=false`) and the default model, `deepseek-v4-flash`, is text-only. **macOS's built-in text recognition (Vision framework OCR) reads Chinese well.** A test image with "贵州茅台 600519 1512.00 -0.13%" was read exactly, in 0.9 s, after a one-time 17 s compile of a small Swift helper.
- **Quotes without the model:** Tencent's public quote service (`https://qt.gtimg.cn/q=sh600519,hk00700,usBABA`) returns name, price, previous close and change for A-shares, Hong Kong and US stocks in one request. So the every-N-minutes check costs no model calls.
- **App detection without new native hooks:** the listener already polls every 5 s for CPU use. The same poll can see whether the `同花顺` process is running, and the existing `EventTracker` turns running/not-running into opened/closed transitions.

### A.3 Overview

```mermaid
sequenceDiagram
    autonumber
    participant L as Listener (5 s poll)
    participant W as Stock watcher (thread in the listener)
    participant O as OCR helper (Swift, local)
    participant Q as Tencent quotes
    participant A as Agent via Gateway
    participant P as Bee popup
    L->>L: 同花顺 process appears → fire stock-app-opened
    L->>W: start watching
    W->>W: wait for the 同花顺 window (≤ 30 s), then 3 s to settle
    W->>O: capture that window only → recognise text
    O-->>W: text lines (the screenshot is deleted at once)
    W->>Q: check candidate codes, keep those whose name appears in the text
    alt list found
        W->>W: save it as the watchlist (source: screenshot)
    else no list found and none saved
        W->>P: form "输入你的自选股" with a text box → stock-list-set
    end
    W->>A: fire stock-summary with the quotes (JSON)
    A->>A: web search for news per stock
    A->>P: stock-report: one line per stock + 详情 button (HTML report)
    loop every N minutes while 同花顺 is open
        W->>Q: quotes for the watchlist
        W->>P: alert when |change| ≥ X% (once per level per day) + 分析 button
    end
    L->>W: 同花顺 process gone → fire stock-app-closed, stop watching
```

### A.4 Detailed design

#### A.4.1 Events

| Event | Fired by | Argument | Does |
| --- | --- | --- | --- |
| `stock-app-opened` | listener, on the not-running → running transition | language code | Starts the watcher thread. Hooks run as for any event. |
| `stock-app-closed` | listener, on running → not-running | language code | Stops the watcher. |
| `stock-summary` | the watcher, after it has the list | `<lang> <quotes JSON>` | Agent prompt: news and a short view per stock, then `stock-report`. |
| `stock-alert` | the 分析 button on an alert popup | `<lang> <code> <change%>` | Agent prompt: why it moved (news), answered with `notify`. Replaced on 2026-12-21 by `stock-price-up` / `stock-price-down` and `stock-analysis` (see 5.5.3). |
| `stock-list-set` | the key-in form's submit | `<lang> <typed text>` | No agent. Parses codes, saves the list, then runs the summary. |

The app to watch is a setting (default `/Applications/同花顺.app`, matched by its executable path), so another trading app could be added later without code changes.

#### A.4.2 Finding the watchlist from a screenshot

1. **Find the window:** the helper lists windows with `CGWindowListCopyWindowInfo` and picks the 同花顺 process's front main-sized window on the current desktop, even when other windows cover it. When there's none there, it takes the app's largest window elsewhere (another desktop, behind another app's full screen, or minimised), counting only windows at least 600×400: 同花顺 keeps its login window and a placeholder hidden after login, and reading the old login window would look like a logout. If there's no window within 30 s, it gives up (no list).
2. **Capture that window only:** `screencapture -x -o -l <windowID> <tmpfile>`, which draws the window from its own buffer, so covering windows don't show and a minimised window comes out as it last looked. The image goes to a private temp file and is deleted right after OCR. Nothing else on screen is captured, and the image is never sent anywhere.
3. **OCR:** `VNRecognizeTextRequest`, languages `zh-Hans` and `en-US`, accurate level. The output is text lines with positions.
4. **Pick stocks:** candidates are 6-digit A-share codes, 5-digit or `HKxxxx` Hong Kong codes, and US tickers on a row with a price. Each candidate is checked against the quote service. It's kept only if the quote's name also appears in the recognised text, which removes prices, volumes and dates that look like codes.
5. **Result:** a list of `{market, code, name}`, saved to `settings.json` under `stock_watch.stocks` with `source: screenshot` and a time.

If the screenshot finds nothing (wrong page, window hidden, or screen-recording permission refused), the last saved list is used. If there is none, the user is asked.

**Helper build:** `assets/stock_ocr.swift` is compiled once with `swiftc` into `<root>/run/bin/desktop-events-ocr` and rebuilt when the source changes. Without `swiftc`, it falls back to `swift assets/stock_ocr.swift` (slower). The helper also reports whether screen recording is allowed (`CGPreflightScreenCaptureAccess`), so the log can say why no list was found.

#### A.4.3 Asking the user to type the list

A bee form: "没有找到你的自选股，请输入股票代码或名称（用空格或逗号分隔）", with a text box and a 保存 button. This needs one addition to the popup: a **text input field** in `mascot_page` / `mascot_popup.html`, whose value is appended to the submit target like the existing checkbox values. Submit fires `stock-list-set` with the text. Each entry is resolved by code, or by name through Tencent's search (`smartbox.gtimg.cn`), and only matches are saved. Anything that didn't match is shown back in the next popup.

The same can be done from a terminal: `jiuwenswarm-events stocks set 600519 腾讯控股 BABA`.

#### A.4.4 Summary and the details button

- **The watcher** fetches quotes first, so the agent gets real numbers instead of guessing, then fires `stock-summary` through the Gateway (or a new process when the Gateway is off, as for every event).
- **The prompt** asks the agent to look up today's news and announcements per stock with web search. It then runs one command:
  `python -m jiuwenswarm.desktop_events stock-report --title "…" --line "贵州茅台 1512.00 -0.13%：…" … --details "<markdown>"`.
- **`stock-report`:**
  - writes the details as an HTML page under `<root>/logs/desktop_events/stock-report-<time>.html`;
  - shows the bee popup with one short line per stock and a **详情** button that opens that page in the browser.
- **Allow-list:** `stock-report` joins the Gateway route's allow-list (`brightness`, `stop-apps`, `optimise`, `notify`, and now `stock-report`). Nothing else changes in the permission rules.

#### A.4.5 Monitoring and alerts

- **Interval:** every `interval_minutes` (default **5**) while 同花顺 runs, the watcher fetches quotes. This is one HTTP request for the whole list and no model call.
- **Alert rule:** alert when today's change from the previous close reaches **±X%** (default **3**). Each stock alerts once per day per level: 3%, then 6%, then 9%, and so on, separately for up and down. That way a stock hovering around 3% doesn't alert every 5 minutes. The alert state lives in `<root>/run/desktop-events-stock-alerts.json` and resets each trading day.
- **Alert popup:** "贵州茅台 上涨 3.2%（1561.40）", with an **分析** button that fires `stock-alert` for the agent's explanation. Since 2026-12-21 rises and falls are separate events (`stock-price-up` / `stock-price-down`) with their own popups, and each popup has **分析** (a deeper analysis with web search, `stock-analysis`) and **买卖** (the code on the clipboard, 同花顺 in front).
- **Quiet periods:** if the quote time hasn't changed (market closed), no alerts. If the quote service fails, it's logged and retried at the next interval, with no popup.

#### A.4.6 Settings and commands

`settings.json`:

```json
"stock_watch": {
  "app": "/Applications/同花顺.app",
  "threshold_percent": 3,
  "interval_minutes": 5,
  "stocks": [{"market": "sh", "code": "600519", "name": "贵州茅台"}],
  "source": "screenshot",
  "updated": "2026-12-17T16:39:00+08:00"
}
```

Commands:

- `jiuwenswarm-events stocks` — show the list, threshold and interval.
- `stocks set <codes or names…>` — replace the list.
- `stocks threshold 3` and `stocks interval 5` — change the threshold and interval.
- `stocks scan` — take the screenshot now and show what was found, without saving.

The watcher only runs while the listener runs, so the 系统监控 switch turns it off too.

#### A.4.7 Text and languages

The popups (summary title, alert line, key-in form, 详情 / 分析 buttons) use the `desktop_events.stocks.*` catalog keys in `zh.yaml` and `en.yaml`, and follow the existing notification-language setting.

### A.5 Privacy and permissions

- **Screenshot:** only the 同花顺 window is captured. It stays on this Mac and is deleted immediately after OCR; only the recognised stock list is kept.
- **Screen recording permission:** macOS asks once to allow the listener's Python to record the screen. If the user refuses, no list is found and the key-in form appears instead.
- **Sent outside this Mac:** the stock codes go to Tencent's quote service, and to the model and web search for the summary and the 分析 explanations. Nothing else from the screenshot leaves the machine.

### A.6 Implementation steps

| Step | Change |
| --- | --- |
| I-01 | `assets/stock_ocr.swift` (find the window, check permission, capture, OCR) and `stock_ocr.py` (build or cache, run, parse). |
| I-02 | `stocks.py`: quote client (Tencent), name search, watchlist resolution, alert rule and state, the watcher thread. |
| I-03 | `macos.py`: detect the app in the 5 s poll (tracker transitions), start and stop the watcher; popup text input; `show_stock_report`, `show_stock_alert`. |
| I-04 | `events.py`: add the new events; `cli.py`: `stocks` and `stock-report` commands, sample prompts `stock-summary.md` and `stock-alert.md`; `gateway_route.ALLOWED_SUBCOMMANDS` gains `stock-report`. |
| I-05 | i18n catalog keys (zh, en). |
| I-06 | Tests: code parsing from OCR text, quote parsing, alert levels and daily reset, watcher start/stop, form input, CLI, allow-list. |
| I-07 | Docs: ARCHITECTURE.md, README.md, the protocol PDF, feature record. |

### A.7 Verification

| ID | Scenario | Pass condition |
| --- | --- | --- |
| V-01 | Open 同花顺 on the 自选 page | `stock-app-opened` logged; the list is found from the screenshot and saved with `source: screenshot`. |
| V-02 | Summary | Bee popup with one line per stock with real numbers (matching Tencent quotes at that time); 详情 opens the HTML report. Through the Gateway, in under about 30 s. |
| V-03 | No list on screen, nothing saved (or permission refused) | The key-in form appears; typing `600519 腾讯控股` saves both and the summary follows. |
| V-04 | Alerts | With a low threshold (e.g. 0.1%) and a 1-minute interval, an alert popup appears once per level, not again at the same level; 分析 answers through the Gateway. |
| V-05 | Close 同花顺 | `stock-app-closed` logged; no more quote requests. |
| V-06 | 系统监控 off | Opening 同花顺 does nothing. |
| V-07 | Market closed / quote service down | No alerts, one log line per failure, no crash. |
| V-08 | Unit and system tests | New and existing desktop_events tests pass. |

### A.8 Risks and limits

- **The 自选 page must be visible.** If 同花顺 opens on another page, the screenshot won't show the list; the saved list or the key-in form covers this. A later improvement could ask the user to switch to 自选 and retry.
- **OCR quality on a dense trading table** hasn't been tested on a real 同花顺 window yet (only on a rendered test image). Checking candidates against the quote service limits false matches.
- **Tencent's quote service** is public but undocumented, so its format could change. Parsing is isolated in one function with tests.
- **Screen recording for a background Python** shows up in System Settings as "python3.13", which may look unfamiliar to the user.
- **macOS only.** On Windows, app detection would be easy, but capture and OCR would need a different implementation (future work).

### A.9 Review log

| Date | Reviewer | Topic | Outcome |
| --- | --- | --- | --- |
| 2026-12-17 | — | First draft from the user's four decisions | Awaiting review |
| 2026-12-17 | alexbhyeo (user) | Whole design, with 3% and 5 minutes | Approved ("built it with 3% and 5 minutes") |
| 2026-12-17 | alexbhyeo (user) | 详情 should get the latest information and summarise it | Added: 详情 runs `stock-details`, which fetches fresh quotes and headlines and asks the agent for one or two sentences per stock; that popup wraps its rows and offers 完整报告 (the full page). |
| 2026-12-17 | alexbhyeo (user) | Remove 完整报告; don't open saved files | Removed: no report file is written any more and the details popup has no button; the prompts no longer ask for a Markdown report (详情 now about 16 s). |
| 2026-12-17 | alexbhyeo (user) | Bee on quit; pick up an added stock; fire only after login | Added: a closing popup with each stock's latest price; the window is read again at every 5-minute check (a new list replaces the saved one when it shares at least half of it); `stock-app-opened` fires only once the window is past 同花顺's login screen, and quitting before the login fires nothing. |
| 2026-12-17 | alexbhyeo (user) | Without screen recording, ask for it; otherwise do nothing for the app | Changed: no screen recording means no events and no saved-list fallback for 同花顺; a bee popup asks for the permission with 打开设置 (Screen Recording settings) and 重新检查 (restarts the listener, which macOS needs before a grant applies). |
| 2026-12-17 | alexbhyeo (user) | Re-read the window every 30 seconds (for a recording) | Changed: the window is read every `rescan_seconds` (default 30, at least 10; `stocks rescan`), separately from the 5-minute price check. |
| 2026-12-17 | — | Changes found while building (implementation) | (1) The key-in step is a native dialog with a text field and the bee icon, not a text box in the bee popup: the popup panel never takes keyboard focus. (2) The agent gets each stock's latest headlines (Tencent per-stock news) with the quotes and must not search the web: no search tool is configured here, and letting the agent browse took 185 s and once led it to explore the system; with headlines it takes 14–16 s. (3) Alert levels are stored with their threshold and start over when it changes. |

## Appendix B. Candidate events (proposals, not built)

These are ideas for more events, collected on 2026-12-18. None of them is built or approved. Each would get its own design section (as the stock watch did in Appendix A) before it is built.

"Fits the current design" means the listener can detect the event with what it already uses (the 5 s poll, macOS notifications, file watching, window OCR) and act through a local bee popup or the agent (Gateway first, or a new process, as in D-05). Effort: **S** is a few hours, **M** is about a day.

### B.1 New events that fit the current design

#### B.1.1 System

| Event | How to detect | Action | Permission | Effort |
| --- | --- | --- | --- | --- |
| **Disk almost full** (e.g. < 10%) | `psutil.disk_usage` in the poll | Popup listing the biggest folders (Downloads, caches, Trash) with **Clean**, then a form like Optimise where the user ticks what to delete | None | M |
| **Memory pressure high** | `psutil.virtual_memory` / `memory_pressure` | Same as `cpu-high`, sorted by memory, reusing the Optimise form | None | S |
| **Battery full while plugged in** | `power-changed` and battery at 100% | "Battery full, unplug to protect it" | None | S |
| **Battery low and unplugged** | Already detected (`battery-low`) | Offer **Power saving**, reusing the unplug action | None | S |
| **Mac overheating** | `pmset -g therm` (CPU speed limit) | Popup with the hottest apps plus **Optimise** | None | S |
| **Idle for a long time** | Seconds since the last input (`CGEventSourceSecondsSinceLastEventType`) | After N minutes: dim the screen or show "lock now?" | None | S |
| **Long session without a break** | Time since unlock or resume | Break reminder every 60–90 minutes | None | S |
| **External display connected** | Display reconfiguration callback | "Presentation mode?": turn on Do Not Disturb (via a Shortcuts shortcut) and hide noisy apps | None (Shortcuts) | M |
| **USB drive mounted** | Already detected (`device-added`) | Offer **Back up** (copy a chosen folder) or show what's on it; remind the user to eject before sleep | None | M |
| **Backup overdue** | `tmutil latestbackup` once a day | "No Time Machine backup for 7 days", with **Open Time Machine** | None | S |
| **macOS update available** | `softwareupdate -l` once a day (slow, so run it in the background) | Reminder with what the update fixes, summarised by the agent | None | S |
| **First unlock of the day** | `unlock` plus a date check | Morning brief: pre-market quotes and headlines for the watchlist, disk and battery health | None | M |

#### B.1.2 Files

| Event | How to detect | Action | Permission | Effort |
| --- | --- | --- | --- | --- |
| **Download finished** | Watch `~/Downloads` | Offer to sort it into a folder or rename it. For `.dmg`/`.pkg`, show where it came from (quarantine attribute) and warn if the source looks unknown. | Downloads folder access (asked once) | M |
| **Screenshot taken** | New file in the screenshot folder | Popup with **Copy text** (OCR with the existing Swift helper) and **Rename** | Desktop folder access | S |
| **App crashed** | New `.ips` file in `~/Library/Logs/DiagnosticReports` | Agent summarises the crash in plain words and suggests a fix (update, clear cache) | None | M |

#### B.1.3 Apps (same app detection as 同花顺)

| Event | How to detect | Action | Permission | Effort |
| --- | --- | --- | --- | --- |
| **Meeting app opened** (Zoom, Teams, 腾讯会议, Feishu meetings) | App start and quit, as for 同花顺 | On start: Do Not Disturb on, offer to stop heavy apps. On quit: Do Not Disturb off. | None (Shortcuts) | S |
| **Another trading app** (东方财富, 富途, Futu Mac) | The existing `stock_watch.app` setting | The same stock watch; only the OCR markers may need tuning | Screen recording | S–M |
| **Browser with too many tabs** | Count tabs in Chrome or Safari through AppleScript | "38 tabs using 4 GB", with **Close duplicates** | Automation permission for that browser | M |
| **Heavy app opened on battery** (Xcode, games, video editors) | App start plus `power-changed` | "On battery: plug in or turn on power saving?" | None | S |
| **App not used for a long time** | Track when apps were last opened | Weekly "unused apps" popup to free space | None | M |

Suggested first picks (quick, useful every day, no new permissions): memory pressure, the meeting-app Do Not Disturb, battery full / low, and the first-unlock morning brief.

### B.2 Possible, but avoided

| Idea | Why not |
| --- | --- |
| Reading chat apps (微信, Feishu) or email by OCR | Private messages sent to a model; high privacy risk |
| Watching the clipboard | Picks up passwords and secrets |
| Controlling other apps by clicking (Accessibility API) | Needs Accessibility permission and breaks easily; one wrong click has real effects |
| Placing trades in 同花顺 | A financial action. The stock watch stays alerts and analysis only. |
| Wi-Fi name (e.g. "public network, use VPN") | Newer macOS versions hide the network name without Location permission for a background Python process |
