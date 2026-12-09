"""MicroVM status aggregation for the web sidebar's status dot."""
from __future__ import annotations

import httpx
import pytest

from jiuwenswarm.server.runtime.agent_adapter import sandbox_status

_real_session_has_tool_call = sandbox_status._session_has_tool_call
_real_is_recently_active = sandbox_status._is_recently_active
_real_session_metadata = sandbox_status._session_metadata


def _patch_cached_sandboxes(monkeypatch, mapping: dict[str, tuple[str, str]]) -> None:
    monkeypatch.setattr(sandbox_status, "_cached_sandboxes", lambda: dict(mapping))


def _patch_isolation_keys(monkeypatch, mapping: dict[str, str]) -> None:
    """``mapping`` is keyed by session_id; relies on the autouse
    ``_default_session_metadata`` fixture stashing each session_id into its
    own fake metadata dict so this can look it back up."""

    def _fake(meta: dict) -> str | None:
        return mapping.get(meta["session_id"])

    monkeypatch.setattr(sandbox_status, "_isolation_key_from_metadata", _fake)


def _patch_fetch(monkeypatch, colors: dict[str, str | None]) -> None:
    """``colors`` keyed by sandbox_id, matching the (base_url, sandbox_id) tuples."""

    def _fake(base_url: str, sandbox_id: str):
        return colors.get(sandbox_id)

    monkeypatch.setattr(sandbox_status, "_fetch_one", _fake)


@pytest.fixture(autouse=True)
def _default_session_metadata(monkeypatch):
    """Isolation-key/recency/tool-call tests below care about one filter at a
    time -- give every requested session a trivial metadata dict carrying
    just its own session_id, so the other fakes can key off it."""
    monkeypatch.setattr(sandbox_status, "_session_metadata", lambda session_id: {"session_id": session_id})


@pytest.fixture(autouse=True)
def _default_all_sessions_recently_active(monkeypatch):
    """Default recency to "yes" so a bare matching isolation_key produces a
    dot unless a test overrides it (see test_stale_session_*)."""
    monkeypatch.setattr(sandbox_status, "_is_recently_active", lambda meta, **_: True)


def _patch_recently_active(monkeypatch, recently_active_session_ids: set[str]) -> None:
    monkeypatch.setattr(
        sandbox_status,
        "_is_recently_active",
        lambda meta, **_: meta["session_id"] in recently_active_session_ids,
    )


@pytest.fixture(autouse=True)
def _default_all_sessions_have_tool_calls(monkeypatch):
    """Isolation-key matching tests below care about matching, not this
    separate filter -- default it to "yes" so a bare matching isolation_key
    produces a dot unless a test overrides it (see test_session_without_tool_call_*)."""
    monkeypatch.setattr(sandbox_status, "_session_has_tool_call", lambda session_id: True)


def _patch_tool_calls(monkeypatch, session_ids_with_tool_calls: set[str]) -> None:
    monkeypatch.setattr(
        sandbox_status, "_session_has_tool_call", lambda session_id: session_id in session_ids_with_tool_calls
    )


async def test_ready_firecracker_sandbox_maps_to_green(monkeypatch):
    _patch_cached_sandboxes(monkeypatch, {"iso-1": ("http://box", "sb-1")})
    _patch_isolation_keys(monkeypatch, {"s1": "iso-1"})
    _patch_fetch(monkeypatch, {"sb-1": "green"})

    status = await sandbox_status.get_microvm_status(["s1"])

    assert status == {"s1": "green"}


async def test_provisioning_and_paused_map_to_orange_and_blue(monkeypatch):
    _patch_cached_sandboxes(
        monkeypatch, {"iso-1": ("http://box", "sb-1"), "iso-2": ("http://box", "sb-2")}
    )
    _patch_isolation_keys(monkeypatch, {"s1": "iso-1", "s2": "iso-2"})
    _patch_fetch(monkeypatch, {"sb-1": "orange", "sb-2": "blue"})

    status = await sandbox_status.get_microvm_status(["s1", "s2"])

    assert status == {"s1": "orange", "s2": "blue"}


async def test_sessions_sharing_a_project_report_the_same_status(monkeypatch):
    """A sandbox created by one session is still correctly attributed to a
    sibling session that later reuses it, since matching is by isolation_key
    rather than by which session happened to trigger the lazy jiuwenbox
    provider's first creation."""
    _patch_cached_sandboxes(monkeypatch, {"iso-1": ("http://box", "sb-1")})
    _patch_isolation_keys(monkeypatch, {"creator": "iso-1", "reuser": "iso-1"})
    _patch_fetch(monkeypatch, {"sb-1": "green"})

    status = await sandbox_status.get_microvm_status(["creator", "reuser"])

    assert status == {"creator": "green", "reuser": "green"}


async def test_no_dot_when_fetch_returns_none(monkeypatch):
    """Covers both a non-firecracker runtime and an unreachable sandbox --
    both surface as ``_fetch_one`` returning ``None``; the runtime-filtering
    and exception-handling inside ``_fetch_one`` itself are covered below."""
    _patch_cached_sandboxes(monkeypatch, {"iso-1": ("http://box", "sb-1")})
    _patch_isolation_keys(monkeypatch, {"s1": "iso-1"})
    _patch_fetch(monkeypatch, {"sb-1": None})

    status = await sandbox_status.get_microvm_status(["s1"])

    assert status == {}


async def test_sessions_with_no_matching_record_are_ignored(monkeypatch):
    _patch_cached_sandboxes(monkeypatch, {"iso-1": ("http://box", "sb-1")})
    _patch_isolation_keys(monkeypatch, {"s1": "iso-other"})
    _patch_fetch(monkeypatch, {"sb-1": "green"})

    status = await sandbox_status.get_microvm_status(["s1"])

    assert status == {}


async def test_empty_session_id_list_short_circuits(monkeypatch):
    _patch_cached_sandboxes(monkeypatch, {})

    status = await sandbox_status.get_microvm_status([])

    assert status == {}


async def test_session_without_tool_call_is_ignored_despite_matching_isolation_key(monkeypatch):
    """A matching isolation_key only means a tool call from this session
    *would* route to the sandbox -- an otherwise-idle sibling session (e.g.
    an empty probe chat sharing the "no project_dir" fallback with a real
    shell-command session) must not borrow its dot."""
    _patch_cached_sandboxes(monkeypatch, {"iso-1": ("http://box", "sb-1")})
    _patch_isolation_keys(monkeypatch, {"active": "iso-1", "idle": "iso-1"})
    _patch_tool_calls(monkeypatch, {"active"})
    _patch_fetch(monkeypatch, {"sb-1": "green"})

    status = await sandbox_status.get_microvm_status(["active", "idle"])

    assert status == {"active": "green"}


async def test_recently_active_session_reports_real_tiered_state(monkeypatch):
    """A session that was itself recently active truthfully shows the
    sandbox's real tiered-idle state (paused -> blue) rather than green,
    since idling into blue/gray is now the product behavior for a session
    that is really the one going idle."""
    _patch_cached_sandboxes(monkeypatch, {"iso-1": ("http://box", "sb-1")})
    _patch_isolation_keys(monkeypatch, {"s1": "iso-1"})
    _patch_fetch(monkeypatch, {"sb-1": "blue"})

    status = await sandbox_status.get_microvm_status(["s1"])

    assert status == {"s1": "blue"}


async def test_stale_session_is_ignored_despite_matching_isolation_key_and_tool_call(monkeypatch):
    """A project's sandbox only goes idle against its *own* last activity --
    as long as some sibling session keeps using it, the sandbox stays green
    (or blue/gray) forever. An old session that ran a tool once, hours ago,
    must not keep borrowing that live color just because it shares the
    project's isolation_key; it should show no dot once it is itself stale,
    regardless of the shared sandbox's current real phase."""
    _patch_cached_sandboxes(monkeypatch, {"iso-1": ("http://box", "sb-1")})
    _patch_isolation_keys(monkeypatch, {"fresh": "iso-1", "stale": "iso-1"})
    _patch_recently_active(monkeypatch, {"fresh"})
    _patch_fetch(monkeypatch, {"sb-1": "green"})

    status = await sandbox_status.get_microvm_status(["fresh", "stale"])

    assert status == {"fresh": "green"}


def test_is_recently_active_true_within_window(monkeypatch):
    now = 1_000_000.0
    meta = {"last_message_at": now - 60}

    assert _real_is_recently_active(meta, now=now) is True


def test_is_recently_active_false_outside_window(monkeypatch):
    now = 1_000_000.0
    meta = {"last_message_at": now - sandbox_status._IDLE_PAUSE_AFTER_SECONDS - 1}

    assert _real_is_recently_active(meta, now=now) is False


def test_is_recently_active_falls_back_to_created_at_when_no_message_timestamps():
    now = 1_000_000.0
    meta = {"created_at": now - 60}

    assert _real_is_recently_active(meta, now=now) is True


def test_is_recently_active_false_when_no_timestamp_at_all():
    assert _real_is_recently_active({}, now=1_000_000.0) is False


def test_session_metadata_reads_real_raw_metadata(monkeypatch):
    import jiuwenswarm.server.runtime.session.lifecycle as lifecycle_mod

    monkeypatch.setattr(lifecycle_mod, "raw_metadata", lambda session_id: {"project_dir": "/tmp/proj"})

    assert _real_session_metadata("sess-1") == {"project_dir": "/tmp/proj"}


def test_session_metadata_returns_none_on_lookup_failure(monkeypatch):
    import jiuwenswarm.server.runtime.session.lifecycle as lifecycle_mod

    def _raise(session_id: str) -> dict:
        raise FileNotFoundError("no such session")

    monkeypatch.setattr(lifecycle_mod, "raw_metadata", _raise)

    assert _real_session_metadata("sess-1") is None


def test_session_has_tool_call_reads_real_history(monkeypatch, tmp_path):
    import jiuwenswarm.server.runtime.session.session_history as session_history_mod

    history_path = tmp_path / "history.jsonl"
    history_path.write_text('{"event_type": "chat.tool_call", "tool_call": {"name": "bash"}}\n', encoding="utf-8")
    monkeypatch.setattr(session_history_mod, "get_read_history_path", lambda session_id, **_: history_path)

    assert _real_session_has_tool_call("sess-1") is True


def test_session_has_tool_call_false_without_any_tool_call(monkeypatch, tmp_path):
    import jiuwenswarm.server.runtime.session.session_history as session_history_mod

    history_path = tmp_path / "history.jsonl"
    history_path.write_text('{"event_type": "chat.final"}\n', encoding="utf-8")
    monkeypatch.setattr(session_history_mod, "get_read_history_path", lambda session_id, **_: history_path)

    assert _real_session_has_tool_call("sess-1") is False


class _FakeJiuwenboxResponse:
    def __init__(self, payload: dict | None, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", "http://box")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                f"status {self.status_code}", request=request, response=response
            )

    def json(self) -> dict:
        return self._payload or {}


class _FakeJiuwenboxClient:
    def __init__(self, payload: dict | None, status_code: int = 200) -> None:
        self._payload = payload
        self._status_code = status_code

    def __enter__(self) -> "_FakeJiuwenboxClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def get(self, path: str) -> _FakeJiuwenboxResponse:
        if self._payload is None and self._status_code == 200:
            raise ConnectionError("unreachable")
        return _FakeJiuwenboxResponse(self._payload, self._status_code)


def _patch_http_client(monkeypatch, payload: dict | None, status_code: int = 200) -> None:
    import openjiuwen.extensions.sys_operation.sandbox.providers.jiuwenbox as jiuwenbox_mod

    monkeypatch.setattr(
        jiuwenbox_mod,
        "build_jiuwenbox_http_client",
        lambda base_url, timeout_seconds=None: _FakeJiuwenboxClient(payload, status_code),
    )


def test_fetch_one_ready_firecracker_maps_to_green(monkeypatch):
    _patch_http_client(monkeypatch, {"runtime": "firecracker", "phase": "ready"})

    assert sandbox_status._fetch_one("http://box", "sb-1") == "green"


def test_fetch_one_stopped_or_deleting_firecracker_maps_to_gray(monkeypatch):
    _patch_http_client(monkeypatch, {"runtime": "firecracker", "phase": "stopped"})

    assert sandbox_status._fetch_one("http://box", "sb-1") == "gray"


def test_fetch_one_non_firecracker_runtime_has_no_color(monkeypatch):
    _patch_http_client(monkeypatch, {"runtime": "process", "phase": "ready"})

    assert sandbox_status._fetch_one("http://box", "sb-1") is None


def test_fetch_one_unreachable_sandbox_has_no_color(monkeypatch):
    _patch_http_client(monkeypatch, None)

    assert sandbox_status._fetch_one("http://box", "sb-1") is None


def test_fetch_one_confirmed_404_maps_to_gray(monkeypatch):
    """jiuwenbox purges state on delete -- a confirmed 404 means the idle
    reaper's delete tier (or a manual delete) already released the sandbox,
    so report it as released rather than omitting the dot entirely."""
    _patch_http_client(monkeypatch, {}, status_code=404)

    assert sandbox_status._fetch_one("http://box", "sb-1") == "gray"


def test_fetch_one_other_http_error_has_no_color(monkeypatch):
    """A non-404 HTTP error (5xx, etc.) is a transient blip, not a confirmed
    release -- it must not be misreported as "released"."""
    _patch_http_client(monkeypatch, {}, status_code=500)

    assert sandbox_status._fetch_one("http://box", "sb-1") is None


def test_record_and_read_back_sandbox_registry(tmp_path, monkeypatch):
    """``record_sandbox_created`` (called from the Worker process's jiuwenbox
    lifecycle_hook) and ``_cached_sandboxes`` (called from the Front process
    serving ``project.get_microvm_status``) only communicate through this
    on-disk directory -- verify a write is readable back as a fresh lookup."""
    monkeypatch.setattr(sandbox_status, "_sandbox_registry_dir", lambda: tmp_path)

    sandbox_status.record_sandbox_created("iso-1", "http://box", "sb-1")

    assert sandbox_status._cached_sandboxes() == {"iso-1": ("http://box", "sb-1")}


def test_record_sandbox_created_ignores_empty_sandbox_id(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_status, "_sandbox_registry_dir", lambda: tmp_path)

    sandbox_status.record_sandbox_created("iso-1", "http://box", "")

    assert sandbox_status._cached_sandboxes() == {}


def test_cached_sandboxes_skips_unreadable_record(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_status, "_sandbox_registry_dir", lambda: tmp_path)
    (tmp_path / "iso-1.json").write_text("not json", encoding="utf-8")

    assert sandbox_status._cached_sandboxes() == {}


def test_cached_sandboxes_with_no_registry_directory_yet(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_status, "_sandbox_registry_dir", lambda: tmp_path / "missing")

    assert sandbox_status._cached_sandboxes() == {}
