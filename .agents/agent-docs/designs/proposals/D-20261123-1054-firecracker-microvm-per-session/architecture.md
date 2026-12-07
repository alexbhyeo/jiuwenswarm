---
title: Firecracker microVM Query Path -- Architecture & Flowchart
author: alexbhyeo
author_email: yeo.boon.hong@huawei.com
id: architecture
type: D
modules:
  - jiuwenbox/src/jiuwenbox/server/runtime
  - jiuwenswarm/server/runtime/agent_adapter
files: []
---

# Firecracker microVM Query Path -- Architecture & Flowchart

Companion to [`flow.md`](flow.md) and [`design.md`](design.md). `flow.md` documents
the single-agent path as first verified for the standalone runtime adapter
(`F_20261123_1420_firecracker-runtime-adapter.md`). This file documents the same
path **after** the session-manager-port rewrite (see
`D-20261204-0407-firecracker-session-manager-port`, developed on the
`firecracker-session-manager-port` branch): host-side VM lifecycle now lives in
`jiuwenbox.server.runtime.firecracker_manager` (ported as a library from
agent-core's `fc_session_manager`), with `firecracker.py` as the thin
`RuntimeAdapter` translation layer. It gives (1) a component-level architecture
diagram and (2) a step-by-step flowchart of one chat message travelling from the
browser down to a real Firecracker microVM and back.

## 1. Architecture (component view)

```mermaid
flowchart TB
    subgraph CLIENT["Client"]
        BROWSER["Browser<br/>channels/web/frontend"]
    end

    subgraph JW["jiuwenswarm (control process)"]
        GATEWAY["Gateway<br/>WebChannel (ws) + HTTP"]
        AGENTSRV["AgentServer"]
        HARNESS["Agent harness<br/>decides a shell/tool call is needed"]
        DEEPADAPTER["JiuWenSwarmDeepAdapter<br/>server/runtime/agent_adapter/interface_deep.py"]
        CONFIG["config.py<br/>get_sandbox_endpoint() / get_sandbox_runtime()<br/>reads sandbox.type = jiuwenbox-firecracker"]
        SYSOPBUILDER["sysop_builder.py<br/>create_sandbox_sysop_card()<br/>jiuwenbox-firecracker branch -><br/>extra_params.api_sandbox_runtime = 'firecracker'"]
    end

    subgraph JB["jiuwenbox (sandbox control plane, HTTP server)"]
        FASTAPI["FastAPI app<br/>server/routes/sandbox.py"]
        SANDBOXMGR["SandboxManager<br/>normalize_sandbox_runtime('firecracker')<br/>-> RUNTIME_FIRECRACKER -> FirecrackerRuntime()"]
        FCRUNTIME["FirecrackerRuntime<br/>server/runtime/firecracker.py<br/>RuntimeAdapter translation layer +<br/>guest-agent exec protocol (jiuwenbox's own)"]

        subgraph FCMGR["firecracker_manager (ported library)"]
            FCSTORE["store.py<br/>SessionRecord: CREATING / RUNNING"]
            FCNET["network.py<br/>per-VM netns, tap device, iptables"]
            FCVM["firecracker.py<br/>FirecrackerVm: spawn() via jailer,<br/>place() files into chroot, api() over UDS"]
        end
    end

    subgraph HOSTPROC["Host OS processes"]
        JAILER["jailer<br/>chroot + uid/gid drop + netns + cgroup v2"]
        FCPROC["firecracker<br/>(the actual VMM process)<br/>REST API on /api.sock"]
    end

    subgraph GUEST["Firecracker microVM"]
        KERNEL["Guest kernel (vmlinux)<br/>boots the per-sandbox rootfs.ext4 copy"]
        GUESTAGENT["guest-agent<br/>docker/firecracker/guest_agent.py<br/>listens on vsock port 52"]
    end

    BROWSER <--> GATEWAY <--> AGENTSRV <--> HARNESS --> DEEPADAPTER
    DEEPADAPTER --> CONFIG --> SYSOPBUILDER
    SYSOPBUILDER -- "HTTP POST /api/v1/sandboxes" --> FASTAPI
    FASTAPI --> SANDBOXMGR --> FCRUNTIME
    FCRUNTIME --> FCSTORE
    FCRUNTIME --> FCNET
    FCRUNTIME --> FCVM
    FCVM -- "subprocess.exec" --> JAILER -- "exec (chroot)" --> FCPROC
    FCRUNTIME -- "REST API over AF_UNIX<br/>(/machine-config, /boot-source, /drives,<br/>/network-interfaces, /vsock, /actions)" --> FCPROC
    FCPROC --> KERNEL --> GUESTAGENT
    FCRUNTIME <-- "vsock data channel<br/>CONNECT 52\n -> OK 52\n handshake,<br/>then JSON {op, command, ...}" --> GUESTAGENT
```

Three process boundaries worth noting:

- **jiuwenswarm <-> jiuwenbox** is a plain HTTP API (`sandbox.url`, e.g.
  `http://127.0.0.1:8321`) -- jiuwenbox is a separate long-lived server process,
  not a library jiuwenswarm imports.
- **jiuwenbox <-> firecracker** is *also* an HTTP API, but over a Unix domain
  socket (`api.sock`) inside the jailer chroot, not TCP -- this is Firecracker's
  own, upstream REST API, untouched by this port.
- **jiuwenbox <-> guest-agent** is not HTTP at all: it is a hand-rolled
  `CONNECT <port>\n` / `OK <port>\n` handshake over `AF_UNIX`, which Firecracker's
  vsock device then relays into the guest as a `vsock` connection on port 52.
  This is jiuwenbox's own protocol (see `design.md` §5.4), kept unchanged by the
  port because agent-core's original guest agent has no background-job support.

## 2. Flowchart (one query, step by step)

```mermaid
flowchart TD
    A["1. User types a message in the browser"] --> B["2. Frontend sends it over the<br/>Gateway WebChannel (ws)"]
    B --> C["3. AgentServer / agent harness decides<br/>a shell command is needed"]
    C --> D["4. JiuWenSwarmDeepAdapter asks config.py<br/>for sandbox.type / sandbox.url<br/>(= jiuwenbox-firecracker)"]
    D --> E["5. sysop_builder.py builds a SysOperationCard;<br/>jiuwenbox-firecracker branch sets<br/>extra_params.api_sandbox_runtime = 'firecracker'"]
    E --> F["6. openjiuwen SysOperation POSTs<br/>/api/v1/sandboxes to the jiuwenbox server"]
    F --> G["7. SandboxManager.create_sandbox()<br/>normalize_sandbox_runtime('firecracker')<br/>-> builds a FirecrackerRuntime"]
    G --> H["8. FirecrackerRuntime.create() --<br/>sparse-copy the golden rootfs.ext4<br/>into a per-sandbox workdir"]
    H --> I["9. network.create_vm_network() --<br/>per-VM network namespace + tap device"]
    I --> J["10. FirecrackerVm.spawn() --<br/>exec jailer, which chroots, drops to a<br/>per-VM uid/gid, joins the netns,<br/>applies cgroup v2 limits, then execs<br/>the real firecracker binary"]
    J --> K["11. Poll for api.sock to appear<br/>in the chroot (VM process is alive,<br/>but not yet configured)"]
    K --> L["12. place() hard-links kernel + rootfs<br/>into the chroot, owned by the VM's uid"]
    L --> M["13. Drive Firecracker's REST API over<br/>that socket: PUT /machine-config,<br/>/boot-source, /drives/rootfs,<br/>/network-interfaces/eth0, /vsock"]
    M --> N["14. PUT /actions {InstanceStart} --<br/>the guest kernel actually boots now"]
    N --> O["15. Poll vsock port 52 with a<br/>{op: ping} until guest-agent answers --<br/>this is the real readiness signal"]
    O --> P["16. VM is RUNNING; SessionRecord<br/>flips CREATING -> RUNNING in store.py"]
    P --> Q["17. Agent's exec call: AF_UNIX<br/>CONNECT 52\n -> OK 52\n handshake,<br/>then JSON {op: 'exec', command: ...}"]
    Q --> R["18. guest-agent runs the command<br/>inside the microVM via subprocess.run()"]
    R --> S["19. {exit_code, stdout, stderr} flows back:<br/>guest-agent -> vsock -> FirecrackerRuntime<br/>-> jiuwenbox HTTP response"]
    S --> T["20. -> openjiuwen sandbox client -><br/>agent harness -> Gateway -> frontend"]
    T --> U["21. Browser renders the command's<br/>real output in the chat"]
```

## Known limits on this path

- **Team / sub-agent sessions** currently never reach this path at all:
  `jiuwenswarm/agents/swarm/assembly.py::_build_member_sandbox_specs` hard-codes a
  `sandbox_type == "jiuwenbox"` check and silently falls back to running on the
  host for any other `sandbox_type` value, including `jiuwenbox-firecracker`. This
  predates this port (Conch is affected the same way) and is out of scope here --
  see `flow.md` §"当前已知的路径分叉（team 会话）".
- **File sharing / mounts** (`sandbox.files`) are rejected outright by the
  `jiuwenbox-firecracker` branch of `sysop_builder.py` -- deferred per `design.md`
  §5.3.
- **Fork/checkpoint/resume** exist in `firecracker_manager` and are exercised by
  the standalone smoke test, but nothing in the jiuwenswarm-facing API above
  triggers them yet (no frontend affordance) -- deferred per the port design's
  Phase M6.
