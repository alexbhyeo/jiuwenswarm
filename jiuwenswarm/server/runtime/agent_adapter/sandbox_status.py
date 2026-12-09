# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""MicroVM status lookup for the web sidebar's per-session status dot.

A sandbox is shared per *project* (keyed by an isolation_key derived from
``project_dir``, see ``sysop_builder._sandbox_isolation_custom_id``), not per
session. Firecracker sandbox provisioning does not go through
``SandboxGateway``'s own ``SandboxRecord`` store at all: jiuwenbox providers
(``_JiuwenBoxProviderMixin`` in
``openjiuwen.extensions.sys_operation.sandbox.providers.jiuwenbox``) lazily
create the sandbox on first use and keep the only live mapping in an
in-process, class-level cache. That cache is invisible across the process
boundary between jiuwenswarm's Front process (which serves
``project.get_microvm_status`` over the WS connection) and the per-session
Worker subprocess that actually runs the agent and lazily creates the
sandbox -- so this module cannot read it directly. Instead, ``sysop_builder``
registers a jiuwenbox lifecycle_hook (see ``create_sandbox_sysop_card``) that
calls ``record_sandbox_created`` from inside the Worker process right
after creation, persisting ``isolation_key -> (base_url, sandbox_id)`` to one
file per isolation_key under the agent root; this module reads that
directory back from whichever process happens to call it.

Each requested session's own isolation_key is recomputed from its on-disk
``project_dir`` (the exact same deterministic function ``sysop_builder`` uses
to resolve the sandbox in the first place) so sessions sharing a project_dir
-- or sharing the "no project_dir" fallback -- correctly report the same
status regardless of which one of them happened to create the sandbox.

Matching by isolation_key alone over-attributes, though: it only says a tool
call from this session *would* route to that sandbox, not that it ever has.
Sessions sharing the "no project_dir" fallback in particular can include
many unrelated, otherwise-idle chats that never invoked any tool -- those
should not borrow a sibling's dot. ``_session_has_tool_call`` additionally
requires at least one ``chat.tool_call`` in the session's own history before
it is considered to be using the matched sandbox at all.

The sandbox itself now carries a real tiered idle lifecycle (see
``sysop_builder.create_sandbox_sysop_card``'s ``jiuwenbox-firecracker``
branch and jiuwenbox's ``TimeoutPolicy``): idle past
``_IDLE_PAUSE_AFTER_SECONDS`` it is paused (releasing CPU, keeping memory),
and idle past ``_IDLE_RELEASE_AFTER_SECONDS`` it is fully deleted (releasing
CPU and memory). But that idling is measured against the *sandbox's* last
activity, not any one session's -- as long as the shared project sandbox
keeps getting used by *some* session, it never goes idle, so a stale session
from hours ago that happens to share the same isolation_key would otherwise
keep showing that sandbox's live color forever, which is exactly the
over-attribution bug this module exists to avoid. ``_is_recently_active``
additionally requires the session's own last activity (``last_message_at``,
falling back to ``last_user_message_at``/``created_at``) to be within
``_IDLE_PAUSE_AFTER_SECONDS`` of now -- a session that hasn't itself been
touched that recently gets no dot, regardless of the shared sandbox's
current real phase.

Only sessions whose sandbox is actually running the Firecracker microVM
runtime (jiuwenbox ``"runtime": "firecracker"``) get a status; everything
else (plain chat, bwrap/process jiuwenbox, unreachable sandboxes) is omitted
from the result rather than forced into one of the colors below.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger(__name__)

MicrovmColor = Literal["green", "blue", "orange", "gray"]

_STATUS_TIMEOUT_SECONDS = 1.5

# Idle-lifecycle thresholds wired into sysop_builder.create_sandbox_sysop_card
# for jiuwenbox-firecracker sandboxes -- kept here, as named constants, so the
# dot's assumptions and the actually-configured server policy can never
# drift apart. Idle past _IDLE_PAUSE_AFTER_SECONDS: paused (CPU released,
# memory kept). Idle past _IDLE_RELEASE_AFTER_SECONDS (measured from the same
# last-activity timestamp, not from the pause): deleted (CPU + memory
# released).
_IDLE_PAUSE_AFTER_SECONDS = 15 * 60
_IDLE_RELEASE_AFTER_SECONDS = 45 * 60

_PHASE_TO_COLOR: dict[str, MicrovmColor] = {
    "ready": "green",
    "provisioning": "orange",
    "paused": "blue",
    "stopped": "gray",
    "deleting": "gray",
}


def _session_metadata(session_id: str) -> dict[str, Any] | None:
    from jiuwenswarm.server.runtime.session.lifecycle import raw_metadata

    try:
        return raw_metadata(session_id)
    except Exception as exc:  # noqa: BLE001 - stale/missing session, just skip it
        logger.debug("[sandbox_status] metadata lookup failed for %s: %s", session_id, exc)
        return None


def _isolation_key_from_metadata(meta: dict[str, Any]) -> str | None:
    """The isolation_key this session's project sandbox would live under.

    Mirrors ``sysop_builder``'s own creation-time key derivation so lookups
    stay correct even when a session reused a sandbox it didn't create.
    """
    from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import (
        _sandbox_isolation_custom_id,
    )

    project_dir = meta.get("project_dir") or None
    return _sandbox_isolation_custom_id(project_dir)


def _is_recently_active(meta: dict[str, Any], *, now: float | None = None) -> bool:
    """Whether this session has had any activity within the recency window.

    Prefers ``last_message_at`` (updated on every message, either side);
    falls back to ``last_user_message_at`` then ``created_at`` for sessions
    missing that field. Needed because the shared project sandbox's own
    idling is measured against *its* last activity, not this session's -- a
    session can be stale for hours while a sibling session keeps the sandbox
    alive, and without this check the stale session would keep showing the
    sandbox's live color forever.
    """
    last_activity = meta.get("last_message_at") or meta.get("last_user_message_at") or meta.get("created_at")
    if not isinstance(last_activity, (int, float)):
        return False
    return (now if now is not None else time.time()) - last_activity <= _IDLE_PAUSE_AFTER_SECONDS


def _session_has_tool_call(session_id: str) -> bool:
    """Whether this session has ever actually invoked a tool.

    A matching isolation_key only means a tool call from this session
    *would* route to the matched sandbox -- not that it ever has. Without
    this check, any session sharing a project_dir (or the "no project_dir"
    fallback) with a session that really did run something would borrow its
    status dot even if it never touched a tool itself.
    """
    from jiuwenswarm.server.runtime.session.session_history import load_history_records

    try:
        records = load_history_records(session_id)
    except Exception as exc:  # noqa: BLE001 - stale/missing session, just skip it
        logger.debug("[sandbox_status] history lookup failed for %s: %s", session_id, exc)
        return False
    return any(record.get("event_type") == "chat.tool_call" for record in records)


def _sandbox_registry_dir() -> Path:
    from jiuwenswarm.common.utils import get_agent_root_dir

    return get_agent_root_dir() / "sandbox_status"


def record_sandbox_created(isolation_key: str, base_url: str, sandbox_id: str) -> None:
    """Persist ``isolation_key -> (base_url, sandbox_id)`` so a lookup from a
    different OS process can find a sandbox this Worker process just created.

    Called from ``sysop_builder``'s jiuwenbox lifecycle_hook, inside the
    Worker process that owns the in-process provider cache.
    """
    if not isolation_key or not sandbox_id:
        return
    try:
        directory = _sandbox_registry_dir()
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{isolation_key}.json").write_text(
            json.dumps({"base_url": base_url, "sandbox_id": sandbox_id}),
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001 - best-effort, never fail sandbox creation
        logger.warning("[sandbox_status] persisting sandbox record failed: %s", exc)


def _cached_sandboxes() -> dict[str, tuple[str, str]]:
    """``{isolation_key: (base_url, sandbox_id)}`` for every jiuwenbox sandbox
    recorded by any Worker process via ``record_sandbox_created``.
    """
    directory = _sandbox_registry_dir()
    if not directory.is_dir():
        return {}

    by_key: dict[str, tuple[str, str]] = {}
    for path in directory.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            base_url = data["base_url"]
            sandbox_id = data["sandbox_id"]
        except Exception as exc:  # noqa: BLE001 - tolerate a concurrent writer
            logger.debug("[sandbox_status] skipping unreadable record %s: %s", path, exc)
            continue
        if base_url and sandbox_id:
            by_key[path.stem] = (base_url, sandbox_id)
    return by_key


def _fetch_one(base_url: str, sandbox_id: str) -> MicrovmColor | None:
    import httpx
    from openjiuwen.extensions.sys_operation.sandbox.providers.jiuwenbox import (
        build_jiuwenbox_http_client,
    )

    try:
        with build_jiuwenbox_http_client(base_url, timeout_seconds=_STATUS_TIMEOUT_SECONDS) as client:
            resp = client.get(f"/api/v1/sandboxes/{sandbox_id}")
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        # A confirmed 404 means jiuwenbox has purged the sandbox (the idle
        # reaper's delete tier, or a manual delete) -- our own registry still
        # names this sandbox_id as "the" one for this project, so report it
        # as released rather than omitting the dot entirely.
        if exc.response is not None and exc.response.status_code == 404:
            return "gray"
        logger.debug("[sandbox_status] sandbox %s status fetch failed: %s", sandbox_id, exc)
        return None
    except Exception as exc:  # noqa: BLE001 - transient/network issue, never fail the caller
        logger.debug("[sandbox_status] sandbox %s status fetch failed: %s", sandbox_id, exc)
        return None
    if data.get("runtime") != "firecracker":
        return None
    phase = str(data.get("phase", "")).lower()
    return _PHASE_TO_COLOR.get(phase)


async def get_microvm_status(session_ids: list[str]) -> dict[str, MicrovmColor]:
    """Return ``{session_id: color}`` for sessions whose project sandbox is a
    reachable Firecracker microVM; sessions with no dot are simply omitted.
    """
    wanted = set(session_ids)
    if not wanted:
        return {}

    try:
        record_by_key = await asyncio.to_thread(_cached_sandboxes)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sandbox_status] reading cached sandboxes failed: %s", exc)
        return {}
    if not record_by_key:
        return {}

    sessions_by_key: dict[str, list[str]] = {}
    for session_id in wanted:
        meta = await asyncio.to_thread(_session_metadata, session_id)
        if meta is None:
            continue
        key = _isolation_key_from_metadata(meta)
        if key is None or key not in record_by_key:
            continue
        if not _is_recently_active(meta):
            continue
        if not await asyncio.to_thread(_session_has_tool_call, session_id):
            continue
        sessions_by_key.setdefault(key, []).append(session_id)
    if not sessions_by_key:
        return {}

    keys = list(sessions_by_key)
    results = await asyncio.gather(
        *(asyncio.to_thread(_fetch_one, *record_by_key[key]) for key in keys)
    )

    status: dict[str, MicrovmColor] = {}
    for key, color in zip(keys, results):
        if color is None:
            continue
        for session_id in sessions_by_key[key]:
            status[session_id] = color
    return status
