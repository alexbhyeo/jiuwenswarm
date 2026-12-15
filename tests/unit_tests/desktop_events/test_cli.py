# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The ``jiuwenswarm-events notify`` command: one LINE per line, the mascot on macOS."""

from __future__ import annotations

import pytest

from jiuwenswarm.desktop_events import cli, events, macos


def test_notify_on_macos_shows_the_mascot_with_one_line_per_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: calls.append((args, kwargs)) or True)
    monkeypatch.setattr(macos, "show_notification", lambda title, body: calls.append("dialog") or True)
    code = cli.main([
        "notify", "--title", "On battery", "--action-label", "Open", "--action-target", "/Applications/X.app",
        "Battery: 80%", "Top CPU:", "python3 (PID 1) 20%",
    ])
    assert code == 0
    ((args, kwargs),) = calls
    assert args == ("On battery", "Battery: 80%\nTop CPU:\npython3 (PID 1) 20%")
    assert kwargs == {"action_label": "Open", "action_target": "/Applications/X.app"}


def test_notify_on_macos_falls_back_to_a_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: False)
    monkeypatch.setattr(macos, "show_notification", lambda title, body: calls.append((title, body)) or False)
    assert cli.main(["notify", "--title", "t", "one", "two"]) == 1
    assert calls == [("t", "one\ntwo")]


def test_notify_elsewhere_uses_the_platform_notification(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(events, "notify", lambda title, body: calls.append((title, body)) or True)
    assert cli.main(["notify", "--title", "t", "only line"]) == 0
    assert calls == [("t", "only line")]
