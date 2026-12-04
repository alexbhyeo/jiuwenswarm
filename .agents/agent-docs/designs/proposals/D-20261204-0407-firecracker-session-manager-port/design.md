---
id: D-20261204-0407-firecracker-session-manager-port
title: Port agent-core's FcSessionManager into jiuwenswarm as a library inside jiuwenbox's RuntimeAdapter, frontend unchanged
slug: firecracker-session-manager-port
status: in-review
stage: proposals
approved-date:
author: alexbhyeo
author_email: yeo.boon.hong@huawei.com
reviewers: []
created: 2026-12-04
updated: 2026-12-04
domain: jiuwenbox
modules:
  - jiuwenbox/src/jiuwenbox/server/runtime
  - jiuwenbox/src/jiuwenbox/server/sandbox_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py
  - agent-core/deploy/firecracker/manager/fc_session_manager
tags: [jiuwenbox, firecracker, microvm, kvm, sandbox, vsock, runtime-adapter]
scope: >-
  Designs the port of the host-side capabilities under
  deploy/firecracker/manager/fc_session_manager from agent-core's
  docs/firecracker-session-manager branch into jiuwenswarm, replacing/
  upgrading jiuwenbox's existing, simplified FirecrackerRuntime
  adapter, while keeping jiuwenswarm's existing frontend (the web chat
  UI) completely unchanged — agent-core's own playground frontend and
  backend are explicitly NOT ported, and (per §5.4) agent-core's
  guest/fc_guest_agent.py is explicitly NOT ported either; jiuwenbox's
  own existing guest agent is kept. Covers the integration-shape
  trade-off (library vs. standalone service), the deployment model
  (Linux-only backend vs. the cross-platform product constraint), how
  this connects to prior design/implementation records, a phased
  migration plan, and open questions.
related:
  - D-20261123-1054-firecracker-microvm-per-session
  - F_20261123_1420_firecracker-runtime-adapter
type: D
files: []
---

# Port agent-core's FcSessionManager into jiuwenswarm as a library inside jiuwenbox's RuntimeAdapter, frontend unchanged

## 0. How this document relates to existing design work

This repo (jiuwenswarm) already has a full round of Firecracker work on
the unmerged `manage-firecracker` branch:

- `D-20261123-1054-firecracker-microvm-per-session` (hereafter D-1054) —
  benchmarked against DigitalOcean's Managed Agents, designed a
  per-session microVM approach from scratch, including the guest-agent
  vsock protocol, a credential proxy, OCI→rootfs packaging, the
  `RuntimeAdapter` integration approach, and production cloud-vendor
  selection.
- `F_20261123_1420_firecracker-runtime-adapter` (hereafter F-1420) — the
  implementation record for D-1054: what was actually built, where it
  deviated, what bugs were fixed, performance numbers, and an explicit
  list of what's left outstanding (no jailer, idle-reaper not wired to
  pause, no host-directory mounting, no checkpoint governance, no CoW
  rootfs, insufficient network rate-limiting/DNS granularity, etc.).

**This document is not a from-scratch redesign. Working from the
integration point D-1054/F-1420 already settled on (a `RuntimeAdapter`
implementation inside `jiuwenbox`, reached from the jiuwenswarm side via
the `jiuwenbox-firecracker` sandbox_type in `sysop_builder.py`), it
answers a new question: should the more mature `FcSessionManager`
implementation on agent-core's other branch be "moved in" to replace
jiuwenbox's current hand-rolled, noticeably thinner
`FirecrackerRuntime` — and if so, in what shape?**

Bottom line up front: this document recommends **keeping** the
integration point D-1054/F-1420 already chose (still a `RuntimeAdapter`
inside jiuwenbox, still reached through the `jiuwenbox-firecracker`
branch of `sysop_builder.py`), but **replacing its internal
implementation** — porting the **host-side** code under
`agent-core/deploy/firecracker/manager/fc_session_manager/` **as a
library**, rather than running `fc_session_manager` as a standalone
sidecar REST service the way agent-core deploys it itself.
`agent-core/deploy/firecracker/guest/fc_guest_agent.py` is explicitly
**not** ported — jiuwenbox's own existing guest agent is kept
unchanged, for a concrete reason found while scoping this work (§5.4),
not merely "out of scope by assumption." The trade-off is detailed in
§3. This closes out most of the items on F-1420's outstanding list
(jailer, SQLite persistence, idle→pause lifecycle, snapshot sealing,
VM/disk-level fork — things agent-core has already built), while a few
remaining items (host directory mounting/virtiofs, credential/secrets
delivery, guest-side fork safety) still need local adaptation or are
deferred, listed separately in §5.

## 1. Current state: what each of the two independent implementations covers

### 1.1 agent-core's FcSessionManager (branch `docs/firecracker-session-manager`)

A mature, independently-deployed aiohttp REST service, with these core
modules:

| Module | Responsibility |
|---|---|
| `api.py` | REST routes + `auth_and_errors` middleware (bearer token, `SessionError`→status code, no traceback leakage) |
| `sessions.py` (1371 lines) | `SessionManager`: create/pause/resume/persist/restore/fork/destroy/workspace snapshot-and-swap/messaging/egress/metrics/idle reclamation/warm pool |
| `store.py` | SQLite persistence (`SessionRecord`, state-machine constants) |
| `tiers.py` | Per-user quota/rate-limit tiers (`standard`/`small`/`restricted`) |
| `network.py` | Per-VM dedicated netns + veth + tap + NAT + iptables (**hard Linux dependency**) |
| `egress.py` | Outbound domain-allowlist proxy + conntrack auditing |
| `firecracker.py` | jailer launch, Firecracker Unix-socket API client, snapshot create/load |
| `snapcodec.py` | zstd+AES-256-CTR sealing/unsealing of snapshots on disk |
| `proxy.py` | vsock↔TCP stable-port proxy (wake-on-request) |
| `guest/fc_guest_agent.py` | Pure-stdlib Python, offers an AIO-sandbox subset over vsock (`v1/file/*`, `v1/shell/exec`) + CDP/MCP bridging + `fc-notify`/`fc-ask` — **not ported, see §5.4** |

State machine: `CREATING → RUNNING ⇄ PAUSED → PERSISTED →(restore)→
RUNNING`, with any state able to transition `→ DESTROYED`, driven by
per-user-tier idle policies (`ttl_pause_s`/`ttl_persist_s`/
`ttl_destroy_s` + a reclamation task), and supporting "wake-on-request"
(the stable port stays live through pause/persist; the next request
triggers resume/restore first).

`playground/` (agent-core's own demo frontend+backend) is one consumer
of this, and is **explicitly out of scope for this port** — the user
has explicitly asked to keep jiuwenswarm's own frontend.

### 1.2 jiuwenswarm's existing implementation (`manage-firecracker` branch)

`jiuwenbox/src/jiuwenbox/server/runtime/firecracker.py`
(895 lines) — `FirecrackerRuntime(RuntimeAdapter)`, dispatched to via
`jiuwenbox/src/jiuwenbox/server/sandbox_manager.py`'s runtime
dispatcher, triggered from `jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py`'s
`jiuwenbox-firecracker` sandbox_type (`extra_params["api_sandbox_runtime"]
= "firecracker"`, see lines 1068-1088 of that file).

It independently implements: create/exec/exec_background/pause/resume/
checkpoint/fork/destroy, a vsock `CONNECT <port>\n`/`OK <port>\n`
handshake proxy, and one tap device per sandbox + global NAT (for
pip/wget/npm outbound traffic).

It explicitly **lacks** (F-1420's outstanding list, mapped item-by-item
against agent-core's corresponding capability):

| jiuwenswarm gap | agent-core's corresponding capability |
|---|---|
| Runs the bare `firecracker` binary directly as root, no jailer isolation | `firecracker.py`'s jailer chroot/uid/cgroup v2 spawn |
| idle-reaper hasn't been changed to pause Firecracker sandboxes instead of destroying them | `sessions.py`'s ttl_pause_s/ttl_persist_s reclamation task |
| No host-directory mounting (virtiofs/9p); `jiuwenbox-firecracker` outright rejects `sandbox.files` | agent-core doesn't have this either (see its README's "Known limits") — **this port does not solve it** |
| Full sparse copy of a 1G→4G golden rootfs per session; create latency ~4.65s (vs. ~0.76s for bwrap) | agent-core is likewise not CoW (its README's "Known limits" admits this too) — **this port does not solve it**, see §5.3 |
| Poor fork ergonomics for teams/sub-agents | `sessions.py`'s `fork` endpoint handles the VM/disk-level fork; the guest-side token reset/RNG reseeding that makes forking *safe* lives in `guest/fc_guest_agent.py`, which is **not ported** (§5.4) — this part is deferred, not solved |
| Insufficient rate-limit granularity, weak DNS control | `tiers.py` quotas + `egress.py` domain-allowlist proxy + conntrack auditing |
| No credential/secrets proxy | `api.py`'s `set_secrets` + guest-side MMDS token delivery — the guest-side half lives in `guest/fc_guest_agent.py`, which is **not ported** (§5.4), so this capability is **deferred**, not solved; see revised §5.2 |

**Conclusion**: agent-core's implementation covers most of the
"high engineering effort, high value" half of F-1420's outstanding list
on the **host side** (jailer, persistence, idle lifecycle, VM-level
fork, egress auditing). Two items that depend on the **guest-side**
agent-core code (safe fork reseeding, MMDS secret delivery) are
deferred rather than solved by this port, since §5.4 found a reason not
to port the guest agent at all. The other outstanding half ("high
engineering effort, value unclear, or agent-core hasn't built it
either" — CoW rootfs, host-directory mounting) **cannot be solved by
porting alone** and needs to be pursued separately after the port, per
D-1054/F-1420's original plan; it is out of scope here.

## 2. The role jiuwenbox already plays — the key finding

Walking through `jiuwenbox/src/jiuwenbox/server/sandbox_manager.py`:

- `SandboxManager` is a **single process** that manages multiple
  sandboxes at once (one per session), dispatching by the
  `sandbox_runtime` field (`normalize_sandbox_runtime()`, line 130) to
  `ProcessRuntime` (bwrap, default), `ConchRuntime` (Docker, lazily
  instantiated, lines 2320-2323), or (on the `manage-firecracker`
  branch) `FirecrackerRuntime`.
- Optional capabilities are probed via `getattr(runtime, "xxx", None)`
  before being called (e.g. `get_exit_diagnostics`, `recreate`,
  `update_network_policy`, around lines 974/1079/2030/2513) — not every
  runtime has to implement all of them. The `RuntimeAdapter` base class
  (`runtime/base.py`) only mandates `create`/`stop`/`is_running`/
  `exec`/`exec_background`/`get_background_job`/`list_background_jobs`/
  `kill_background_job`/`cleanup`; `pause`/`resume`/`checkpoint`/`fork`
  are all optional extension methods.
- The jiuwenswarm side (`sysop_builder.py`) never directly knows any
  implementation detail beyond the word "firecracker" — it just stuffs
  `api_sandbox_runtime="firecracker"` into
  `PreDeployLauncherConfig.extra_params`; everything else happens
  inside jiuwenbox.
- jiuwenswarm's **frontend** (the web chat UI) doesn't know, and
  doesn't need to know, whether the sandbox is bwrap, Docker, or
  Firecracker — it only talks to jiuwenswarm's own agent-server, which
  internally constructs the `SysOperationCard`.

**In other words, jiuwenbox already architecturally plays the role
agent-core's `FcSessionManager` plays**: a multiplexing manager that
spins up one isolated instance per session and exposes a uniform
interface to the layer above, just with a thinner feature set. This is
the decisive fact behind the trade-off made in §3 — there is no need to
introduce a second "manager" concept.

## 3. The core trade-off: integration shape

### Option A — standalone sidecar service (mirroring agent-core's own deployment shape)

Deploy `manager/fc_session_manager/` as-is, as its own
process/container (its own port, its own REST contract); rewrite
jiuwenbox's `FirecrackerRuntime` as an HTTP client of that service — or,
more aggressively, point `sysop_builder.py`'s `jiuwenbox-firecracker`
branch directly at that new service's `base_url`, bypassing jiuwenbox
entirely.

- Pros: smallest change to agent-core's source, lowest merge cost when
  agent-core's mainline updates in the future.
- Cons:
  - A new deployment unit (new port, new health checks, new log
    directory, a new "who restarts it" question), creating **two
    services both managing session lifecycle**, with overlapping
    responsibility.
  - If `sysop_builder.py` points directly at the new service and
    bypasses jiuwenbox, jiuwenbox's existing idle reclamation,
    auditing, and sandbox_id namespace all become dead code for this
    one runtime, producing two parallel management systems.
  - If jiuwenbox is not bypassed and `FirecrackerRuntime` instead calls
    this new service, that's now two layers of forwarding
    (jiuwenswarm→jiuwenbox→new service→jailer) — an extra network hop
    and an extra auth scheme (agent-core's bearer token) to manage
    inside the internal network, with no corresponding benefit given
    there is currently only one local sandbox backend to serve.

### Option B — merge in as a library inside jiuwenbox (recommended)

Move the `manager/fc_session_manager/` modules (`sessions.py`,
`store.py`, `tiers.py`, `network.py`, `egress.py`, `firecracker.py`,
`snapcodec.py`, `proxy.py`) into `jiuwenbox` as-is (e.g.
under `jiuwenbox/src/jiuwenbox/server/runtime/firecracker/`, split by
module, replacing the current single-file `firecracker.py`); `guest/`
is explicitly excluded (§5.4). This turns
the existing `FirecrackerRuntime(RuntimeAdapter)` into a **thin
adapter layer** over these modules — translating jiuwenbox
`SandboxManager`'s `create`/`stop`/`exec`/`pause`/`resume`/`checkpoint`/
`fork`/`cleanup` calls into corresponding `SessionManager` method
calls, rather than into an HTTP request.

- Pros:
  - No new deployment unit, no new port, no new internal
    authentication — jiuwenbox is already the answer to "where does
    Firecracker run" in this product (the finding in §2).
  - agent-core's session persistence (SQLite), idle reclamation, fork,
    egress auditing, snapshot sealing, etc. are reused as-is, directly
    closing out most of F-1420's outstanding list without reinventing
    any of it inside jiuwenbox.
  - Completely invisible to the frontend — the `jiuwenbox-firecracker`
    branch of `sysop_builder.py` needs no changes at all (details in
    §4).
- Costs/risks:
  - agent-core's `SessionManager` was designed on the assumption that
    "the whole service serves exactly one session model (Firecracker)"
    (its own SQLite table, its own tiers quotas, its own idle
    reclamation task). Once moved into jiuwenbox, it needs to share
    the same `SandboxManager` idle-reclamation loop and the same
    `sandbox_id` namespace as `ProcessRuntime`/`ConchRuntime` — this
    requires one round of interface alignment (details in §5.1).
  - The uid allocation (10000+n), cgroup v2 creation, `/dev/kvm`
    access, and `CAP_NET_ADMIN` (netns/veth/tap/iptables) that jailer
    requires still need to be available to the jiuwenbox process (or
    its child process) — and, verified hands-on (§5.1), this **is a
    new permission requirement**: jailer additionally needs
    `CAP_SYS_ADMIN` plus disabling the default seccomp/AppArmor
    confinement (`pivot_root` is blocked otherwise), beyond what
    jiuwenbox's current Dockerfile grants. This is a real deployment
    change, not a bare-process-to-jailer-child-process swap at the
    same privilege level; see §5.1 for the exact verified set.
  - agent-core's SQLite persistence path needs to be aligned with
    jiuwenswarm's data-root conventions (`AGENTS.md`'s "runtime data
    locations" section: system state stays at the data root in place,
    not on the `profile/` shared volume — Firecracker/KVM is Linux-only,
    Pod-local system state, consistent with how `auth/` is classified).

### Option C — split out a privileged-operations-only local sidecar

Split only the privileged parts (launching jailer, netns/veth/tap
operations) into a minimal sidecar reached over a local Unix socket, so
the jiuwenbox process itself doesn't need `CAP_NET_ADMIN`/`/dev/kvm`;
everything else (SQLite, tiers, egress auditing, guest-agent proxying)
stays inside jiuwenbox.

- This is a local optimization on the larger, pre-existing question of
  whether jiuwenbox as a whole should run with reduced privilege — it
  is not something this port needs to solve. Under the current state
  (F-1420), jiuwenbox already needs elevated privilege to run the
  Firecracker runtime; Option C merely narrows the privileged surface
  to a smaller child process. This is **optional follow-on hardening**
  and doesn't affect the main decision for this port. Not included in
  phase one of this document; left as a follow-on item in §6.

### Decision

**Adopt Option B**: merge `fc_session_manager` (host side only; see
§5.4 on `guest/`) into `jiuwenbox` as a library, keeping the
`FirecrackerRuntime(RuntimeAdapter)`
integration point D-1054/F-1420 already chose, and only replacing its
internal implementation. Option A's "standalone service" shape makes
sense in agent-core's own deployment scenario (multiple upstream
products sharing one Firecracker backend), but in jiuwenswarm,
jiuwenbox is already that shared backend — Option A would just
reinvent it. Option C is kept as optional hardening for later.

## 4. How "keep jiuwenswarm's frontend" is satisfied

This needs no extra design — it's a natural consequence of Option B
(and of Option A's "don't bypass jiuwenbox" variant) — but it's worth
spelling out explicitly so a future implementation doesn't accidentally
break it:

- jiuwenswarm's web chat frontend only drives sandboxes through its
  agent-server's existing session/tool-call interface, and never
  constructs a Firecracker or jiuwenbox URL directly itself.
- The `jiuwenbox-firecracker` branch of `sysop_builder.py` (lines
  1068-1088) is already the sole coupling point between the frontend
  and Firecracker, and that coupling point only exists in **backend**
  code. Under Option B this code **needs no changes** — it still
  constructs a `SysOperationCard` pointing at jiuwenbox's `base_url`,
  with the same `extra_params` shape.
- As a result, this port **does not exclude** (and does not need)
  agent-core's `playground/` frontend and backend — they were never on
  jiuwenswarm's request path to begin with, so there is no "replace the
  existing frontend" choice to make; this just confirms they won't be
  accidentally dragged in by the port.
- The one scenario that does need the frontend to be aware of
  something is F-1420's outstanding "poor fork ergonomics for
  teams/sub-agents" item: per the decision on open question 3 (§9),
  agent-core's `fork` capability **is** planned to be exposed as a
  user-visible "branch a new session off the current one" feature once
  the port lands. That is a **new frontend feature** on top of this
  migration, not part of this document's "migrate existing capability
  as-is, frontend unchanged" scope — it needs its own D/F document
  (frontend affordance, which session metadata to show, how a forked
  session is labeled/discovered) and is tracked as a follow-on phase in
  §7 rather than designed here.

## 5. Points needing local adaptation

### 5.1 Aligning SessionManager with jiuwenbox's SandboxManager

agent-core's `sessions.py` `SessionManager` comes with:
- Its own SQLite `SessionStore` (`store.py`) — need to confirm whether
  this conflicts with jiuwenbox's existing sandbox metadata storage (if
  any), or stands alone as `FirecrackerRuntime`'s own private
  sub-storage (recommended: the latter — `FirecrackerRuntime` holds a
  `SessionManager` instance internally, maps `sandbox_id` to
  agent-core's `session_id`, and keeps the SQLite file under
  jiuwenbox's own data directory, not shared with
  `ProcessRuntime`/`ConchRuntime`).
- Its own idle-reclamation task (the reaper in `sessions.py`) — need to
  confirm whether this should be folded into `SandboxManager`'s
  existing reclamation loop (around line 671 of `sandbox_manager.py`,
  `_try_claim_idle_sandbox_for_delete`), or run as
  `FirecrackerRuntime`'s own independent background task (recommended:
  the latter, smaller change surface — just need to ensure the two
  reclamation paths never race on the same sandbox_id.
  `FirecrackerRuntime`'s own reaper only drives the RUNNING→PAUSED→
  PERSISTED state transition; actual `destroy`/`cleanup` is still
  triggered uniformly by `SandboxManager`, preserving the existing
  "whoever creates it, destroys it" boundary).
- `tiers.py`'s multi-user quota tiers — **decided** (open question 2,
  §9): phase one enables a single `standard` tier only; multi-tier
  configuration tied to `AGENTS.md`'s tenant-isolation model
  (`profile_{tk}`) is deferred until enterprise multi-tenancy actually
  needs differentiated quotas for the Firecracker runtime.

Permission verification — **tested hands-on, and the earlier
"no new permissions" conclusion was wrong**. Reading
`jiuwenbox/docker/Dockerfile.firecracker`'s comment first suggested
jailer would need nothing beyond what's already granted
(`--device=/dev/kvm --cap-add=NET_ADMIN --device=/dev/net/tun`, root).
Actually running `jailer` under exactly that capability set (Ubuntu
24.04 container, Firecracker/jailer v1.18.0) disproved it in two
stages:
1. `jailer ... --chroot-base-dir ...` first failed with
   `Failed to unshare into new mount namespace: Operation not
   permitted` — fixed by adding `--cap-add=SYS_ADMIN` (jailer's chroot
   setup needs `unshare(CLONE_NEWNS)`, which plain root in a container
   does not have by default).
2. With `SYS_ADMIN` added, it then failed with
   `Failed to pivot root: Operation not permitted` — Docker's default
   seccomp and AppArmor profiles block `pivot_root` even with the
   capability granted. Fixed by adding
   `--security-opt seccomp=unconfined --security-opt
   apparmor=unconfined`. With `/dev/kvm`, `NET_ADMIN`, `SYS_ADMIN`,
   `/dev/net/tun`, and both security-opts, `jailer --exec-file
   firecracker -- --help` runs cleanly end-to-end.

So the actual new requirement, verified, not assumed, is:
`CAP_SYS_ADMIN` plus disabling the default seccomp/AppArmor
confinement. This **does** widen jiuwenbox's current privilege
boundary (`/dev/kvm` + `NET_ADMIN` + `/dev/net/tun` alone is not
enough) — correcting the earlier conclusion in this section and in §9
open question 1. It stops well short of agent-core's own
`run_manager.sh`, which sidesteps this entirely with full
`--privileged`; the narrower set above is what jiuwenbox's deployment
manifests should actually request. This also applies to
`network.py`'s `ip netns add` (netns creation also needs
`CLONE_NEWNET`/mount-namespace operations gated behind `SYS_ADMIN`),
so the same capability covers both the jailer and the per-VM netns
work in §1.1's `network.py`.

A third, separate requirement surfaced only once jailer actually ran
and tried to create its cgroup: `jailer` (via Firecracker's own cgroup
v2 setup) writes `+memory +pids` to its cgroup's
`cgroup.subtree_control` so it can delegate the `memory`/`pids`
controllers down to each VM's own cgroup. This write failed with
`Not supported (os error 95)` even with `CAP_SYS_ADMIN` **and** full
`--privileged` — neither is the actual cause. The real cause is
**cgroup namespace scope**: Docker gives every container its own
private cgroup namespace by default, and `/sys/fs/cgroup` inside the
container is the root of that namespace, not the host's real cgroup
tree. A private namespace's "root" only exposes whichever controllers
the host already delegated to the specific host-side cgroup Docker
placed the container under when the namespace was created — on Docker
Desktop's WSL2 backend, that cgroup's `memory`/`pids` delegation isn't
pre-enabled, and nothing done *inside* the container (no capability,
no `--privileged`) can retroactively widen what its own namespace root
inherited. Running the container with `--cgroupns=host` instead
confirmed this: with the real host cgroup tree visible,
`cgroup.subtree_control` already has every controller enabled at the
root, `+memory +pids` delegation to jailer's own `fc/` cgroup succeeds,
and the full lifecycle (create / exec / background exec / pause/resume
/ checkpoint / fork / cleanup) ran end to end against real Firecracker
microVMs.

So the complete, verified permission/runtime picture for the
Firecracker backend's host environment is:
`CAP_SYS_ADMIN` + `seccomp=unconfined` + `apparmor=unconfined` +
**the container must run in the host's cgroup namespace
(`--cgroupns=host` under Docker, or equivalently ensure `memory`/`pids`
are pre-delegated to whatever cgroup scope the container's private
namespace would otherwise root at)**. This is a platform/host
provisioning concern, not something `FirecrackerRuntime` can work
around in code — it needs to be called out explicitly in jiuwenbox's
Firecracker deployment docs and Dockerfile/compose manifests, separate
from the `CAP_SYS_ADMIN` capability grant above. (Testing only
exercised the Docker Desktop/WSL2 case; a bare-metal Linux host running
dockerd directly, or a Kubernetes node, may already have `memory`/`pids`
delegated at the relevant cgroup scope by default — worth re-checking
once this lands on a real deployment target rather than assuming the
same `--cgroupns=host` workaround is universally required.)

### 5.2 Credential/secrets proxy — deferred, not solved by this port

agent-core's `set_secrets` is a host-side API call, but the consumer is
guest-side: the VM reads its injected secrets via an MMDS client inside
`guest/fc_guest_agent.py`. Since §5.4 excludes `guest/` from this port,
there is no ported MMDS client to receive what `set_secrets` would
write — porting the host-side half alone would be dead code with
nothing on the other end. This capability is therefore **deferred**,
not solved: jiuwenswarm continues to handle credential injection the
way it does today (if at all, for this runtime) until a follow-on
decision is made to either (a) add MMDS-client support to jiuwenbox's
own guest agent, or (b) revisit porting `guest/fc_guest_agent.py` once
it also gains background-job support (§5.4). D-1054's original
Inference Privacy Proxy plan is unaffected either way and remains a
separate, independent option.

### 5.4 Guest agent: kept as jiuwenbox's own, not ported

**Finding**: `jiuwenbox`'s `RuntimeAdapter` base class mandates
`exec_background`/`get_background_job`/`list_background_jobs`/
`kill_background_job` as *abstract* methods — every runtime, including
Firecracker, must support background job execution, which
jiuwenswarm's sandbox tool surface relies on (e.g. starting a
long-running dev server and polling it). Reading agent-core's
`guest/fc_guest_agent.py` route table directly
(`JSON_ROUTES = {("POST", "v1/file/read"): ..., ("POST",
"v1/shell/exec"): ...}`) shows it exposes exactly one shell route,
`v1/shell/exec` — a synchronous, run-to-completion call with a hard
timeout (`api_shell_exec`, waits on `proc.wait(timeout=...)`). There is
**no background-job start/poll/kill route at all** in agent-core's
guest protocol.

Porting `guest/` as originally scoped in this document's first draft
would have silently dropped background-execution support — a
regression, not a neutral trade-off. jiuwenbox's **existing** guest
agent already supports this today, via its own ad hoc op-based vsock
protocol (`{"op": "exec_background", ...}`, `{"op": "bg_status", ...}`,
etc. — see `firecracker.py`'s current `exec_background`/
`get_background_job`).

**Decision**: do not port `guest/fc_guest_agent.py`. Keep jiuwenbox's
existing guest agent running inside the VM unchanged. Only the
host-side `manager/fc_session_manager/` modules are ported (§3 Option
B, revised). Consequences, all accepted as deferred rather than
solved by this port:
- No CDP/MCP bridging, no `fc-notify`/`fc-ask` — these are guest-side
  agent-core features with no equivalent in jiuwenbox's guest agent.
- Fork's guest-side safety (token reset/RNG reseeding so a forked VM
  doesn't share randomness/identity with its source) is not ported —
  see the revised gap table in §1.2 and Phase M6 (§7) scope note.
- Credential/secrets delivery via MMDS is not usable as ported — see
  revised §5.2.

The alternative — extending agent-core's guest agent with
background-job routes before porting it, to keep CDP/MCP and
`fc-notify`/`fc-ask` — was considered and explicitly declined: that is
new engineering on top of the port, not porting, and was judged higher
risk and lower priority than landing the host-side lifecycle
capabilities first.

### 5.3 Outstanding items this port does not solve (explicitly out of scope)

- rootfs CoW/incremental snapshots (agent-core itself does full copies
  too — its README's "Known limits" already admits this).
- Host-directory mounting (virtiofs/9p) — `sandbox.files` remains
  unavailable for `jiuwenbox-firecracker`; `sysop_builder.py`'s
  existing rejection logic (lines 1073-1079) stays unchanged.

If either of these is wanted, it requires investment on both the
agent-core and jiuwenswarm sides (not a free benefit the "port" itself
delivers) — recommend treating it as an independent D document after
the port is complete; out of scope here.

## 6. Deployment model: Linux-only backend vs. the cross-platform product constraint

`AGENTS.md` requires that "file and process operations account for
Windows, macOS, and Linux," but Firecracker/KVM/jailer/netns/
iptables/cgroup v2 are hard Linux dependencies (agent-core's
`network.py`/`firecracker.py` call `ip netns`, `iptables`, and the bare
jailer binary directly). D-1054 §7 already listed this as an open
question; this document gives a firm answer rather than leaving it
open:

- The `jiuwenbox-firecracker` value of `sandbox_runtime` is **only
  available on Linux hosts**, alongside bwrap (`ProcessRuntime`, also
  Linux-only) and Docker/Conch (cross-platform); whether to enable it
  is a deployment-time decision based on host platform, and does not
  require Windows/macOS dev machines to run Firecracker locally — this
  matches F-1420's existing status quo (this runtime has only ever
  been verified on Linux dev/CI environments from the start); the port
  does not change this premise.
- jiuwenswarm's main services (server/gateway/channel entry points)
  remain cross-platform; when a `jiuwenbox` process chooses Firecracker
  as its `sandbox_runtime`, it only needs **that jiuwenbox instance**
  to be running on a Linux host/container — the jiuwenswarm side points
  at that Linux-hosted jiuwenbox via the existing
  `sandbox_url`/`PreDeployLauncherConfig` mechanism, and the requesting
  client (a Windows/macOS desktop) itself never needs KVM.
- Local development (non-Linux) continues to default to `ProcessRuntime`
  (bwrap, also Linux-only but lighter) or Conch (Docker,
  cross-platform) as the default `sandbox_runtime`; Firecracker remains
  a production/staging-only option, matching the status quo — not a
  new constraint.

## 7. Phased migration plan

Continuing F-1420's phase-numbering convention, adding new phases
rather than redoing completed work:

1. **Phase M1 — Land the code**: before copying anything, rebase (or at
   minimum diff) `docs/firecracker-session-manager` onto current
   `upstream/develop` — the branch is 93 commits behind and was never
   pushed to `upstream`, so it is not on any merge path and carries
   real staleness risk (§9 open question 4). Then copy the
   `manager/fc_session_manager/` modules (host side only — `guest/` is
   excluded, §5.4) into `jiuwenbox` without wiring them up yet, and get
   agent-core's existing unit/integration test suite passing
   (confirming the port itself introduces no behavioral drift).
2. **Phase M2 — Adapter layer**: rewrite
   `FirecrackerRuntime(RuntimeAdapter)` to translate `create`/`stop`/
   `exec`/`pause`/`resume`/`checkpoint`/`fork`/`cleanup` onto the new
   `SessionManager`; finish localizing the SQLite path, idle-
   reclamation boundary, and tier configuration per §5.1.
3. **Phase M3 — Align with sysop_builder.py**: confirm that the
   `extra_params` shape of the `jiuwenbox-firecracker` branch still
   works after the adapter-layer rewrite, with no changes needed on the
   jiuwenswarm side (per §4's conclusion); if a new field genuinely
   turns out to be needed (e.g. exposing tier selection), review it
   separately on top of this section.
4. **Phase M4 — End-to-end verification**: run through the verification
   plan in §8, extending F-1420's existing bwrap-vs-firecracker
   performance comparison table with data from the new implementation,
   confirming the direction and magnitude of the create/exec/pause/
   resume latency change after adding jailer.
5. **Phase M5 (follow-on, out of scope here)**: Option C's privilege
   narrowing, and §5.3's rootfs CoW/host-directory mounting, each as
   their own separate initiative.
6. **Phase M6 (follow-on, out of scope here)**: expose agent-core's
   `fork` capability as a user-visible "branch a new session" frontend
   feature (per the decision on open question 3, §9) — its own D/F
   document, started only after M1-M4 land the backend capability.
   Note: per §5.4, the ported `fork` only covers the VM/disk-level
   snapshot-and-copy; guest-side token/RNG reseeding for safe forking
   is not ported, so this phase's D/F document must also decide how
   (or whether) to add that safety to jiuwenbox's own guest agent
   before exposing fork to end users.

## 8. Verification plan

- Unit tests: run agent-core's existing tests against the ported
  modules first (confirming the port doesn't change behavior), then add
  new tests for the `FirecrackerRuntime` adapter layer (covering
  correctness of the pause/resume/checkpoint/fork translation, the
  idle-reclamation boundary, and SQLite path isolation).
- Integration tests: reuse the scenarios F-1420 already verified
  (the full create/exec/checkpoint/fork/destroy chain), comparing the
  old and new implementations' behavior on Linux CI.
- End-to-end: run a complete session through the jiuwenswarm frontend
  (touching no frontend code at all, just switching the backend to
  `sandbox_runtime=jiuwenbox-firecracker`), confirming there is no
  user-visible difference.
- Performance: extend F-1420's create/exec/delete latency comparison
  table with new data points from the jailer-equipped implementation.

## 9. Open questions

1. **Resolved, and corrected from the first pass.** What capabilities
   does jiuwenbox's current deployment manifest declare, and is that
   enough for jailer? `jiuwenbox/docker/Dockerfile.firecracker` shows
   today's invocation (`--device=/dev/kvm --cap-add=NET_ADMIN
   --device=/dev/net/tun`, root). The first pass of this document took
   that as confirmation jailer needs nothing more — **actually running
   jailer under that exact set disproved it**: it needs
   `--cap-add=SYS_ADMIN` (mount-namespace unshare) plus
   `--security-opt seccomp=unconfined --security-opt
   apparmor=unconfined` (Docker's default profiles block `pivot_root`
   even with the capability granted), **and** the container's cgroup
   namespace must expose the real host cgroup tree (`--cgroupns=host`
   under Docker) so jailer's `memory`/`pids` controller delegation to
   its own cgroup succeeds — before it runs end-to-end. This **does**
   widen jiuwenbox's current privilege boundary — see the corrected
   §5.1 text. Reading a Dockerfile comment is not the same as running
   the binary; this is now verified end-to-end (full create/exec/
   pause/resume/checkpoint/fork/cleanup lifecycle against real
   Firecracker microVMs, not just `jailer --help`), not inferred.
2. **Resolved.** Phase one enables a single `standard` tier only;
   agent-core's multi-tenant `tiers.py` quota capability is deferred
   until jiuwenswarm's enterprise multi-tenancy (`profile_{tk}`)
   actually needs differentiated quotas for this runtime.
3. **Resolved.** `sessions.py`'s `fork` capability will be exposed as a
   user-visible "branch a new session off the current one" frontend
   feature. This is tracked as follow-on Phase M6 (§7) with its own D/F
   document — not designed in this document, and not started until the
   backend port (M1-M4) lands. §4 has been updated accordingly.
4. **Investigated, not fully resolved.** Is agent-core's
   `docs/firecracker-session-manager` branch on agent-core's mainline
   merge path? Checked: the branch exists only on the author's own fork
   (`origin` = `alexbhyeo/agent-core`) — it has **not** been pushed to
   `upstream` (`openJiuwen-ai/agent-core`) at all, and sits 25 commits
   ahead / **93 commits behind** `upstream/develop`. So there is no
   "wait for it to merge" risk (it isn't on any merge path to begin
   with), but there is real staleness risk: before Phase M1 (code
   landing), the branch should be rebased onto — or at minimum diffed
   against — current `upstream/develop` so the port doesn't carry
   forward 93 commits' worth of already-superseded behavior or miss
   fixes made upstream in the meantime. This diff/rebase step should be
   added explicitly to Phase M1's entry criteria.
