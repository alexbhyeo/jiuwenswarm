"""attach_sandbox_status_lifecycle_hook: wiring for the microVM status dot.

Deliberately a separate call from create_sandbox_sysop_card (see its
docstring): that builder is shared with team-member spec construction, whose
SysOperationCard must survive a JSON round-trip for distribution -- a raw
callable in extra_params breaks that (test_team_sandbox_injection.py covers
the regression this guards against).
"""
from __future__ import annotations

import pytest

from jiuwenswarm.server.runtime.agent_adapter import sandbox_status, sysop_builder


def test_attach_hook_records_sandbox_on_after_create(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox_status, "_sandbox_registry_dir", lambda: tmp_path)

    card = sysop_builder.create_sandbox_sysop_card(
        "http://sandbox.local",
        "jiuwenbox-firecracker",
        files_runtime={},
        isolation_custom_id="iso-1",
    )
    sysop_builder.attach_sandbox_status_lifecycle_hook(card)

    hook = card.gateway_config.launcher_config.extra_params["lifecycle_hook"]
    hook("before_create", {"reason": "initial"})  # ignored, no sandbox_id yet
    assert sandbox_status._cached_sandboxes() == {}

    hook("after_create", {"reason": "initial", "sandbox_id": "sb-1"})

    assert sandbox_status._cached_sandboxes() == {"iso-1": ("http://sandbox.local", "sb-1")}


def test_attach_hook_is_a_noop_for_none_card():
    sysop_builder.attach_sandbox_status_lifecycle_hook(None)  # must not raise


def test_attach_hook_skips_non_jiuwenbox_card(tmp_path):
    card = sysop_builder.create_sandbox_sysop_card("http://sandbox.local", "yuanrong")

    sysop_builder.attach_sandbox_status_lifecycle_hook(card)

    assert "lifecycle_hook" not in card.gateway_config.launcher_config.extra_params


def test_hook_survives_only_when_not_attached_before_team_serialization():
    """Sanity check mirroring the real bug this design avoids: a card built by
    create_sandbox_sysop_card alone (as team-member specs do) never gets a
    callable in extra_params unless attach_sandbox_status_lifecycle_hook is
    called explicitly."""
    card = sysop_builder.create_sandbox_sysop_card(
        "http://sandbox.local", "jiuwenbox-firecracker", files_runtime={}
    )

    assert "lifecycle_hook" not in card.gateway_config.launcher_config.extra_params
