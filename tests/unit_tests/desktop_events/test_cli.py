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
    assert kwargs == {"action_label": "Open", "action_target": "/Applications/X.app", "actions": []}


def test_notify_extra_action_adds_a_button(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: calls.append(kwargs) or True)
    cli.main(["notify", "--title", "t", "--extra-action", "Power saving", "event:power-saving:en", "line"])
    assert calls[0]["actions"] == [("Power saving", "event:power-saving:en")]


def test_brightness_dims_shows_and_restores(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(macos, "dim_screen", lambda points: (0.48, 0.48 - points))
    monkeypatch.setattr(macos, "get_brightness", lambda: 0.23)
    monkeypatch.setattr(macos, "restore_brightness", lambda: 0.48)
    assert cli.main(["brightness", "--dim", "25"]) == 0
    assert "Screen brightness: 48% -> 23%" in capsys.readouterr().out
    assert cli.main(["brightness"]) == 0
    assert "Screen brightness: 23%" in capsys.readouterr().out
    assert cli.main(["brightness", "--restore"]) == 0
    assert "restored to 48%" in capsys.readouterr().out


def test_brightness_reports_a_display_that_cannot_be_dimmed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli.sys, "platform", "darwin")

    def fail(points):
        raise OSError("cannot set the display brightness (status 7)")

    monkeypatch.setattr(macos, "dim_screen", fail)
    assert cli.main(["brightness", "--dim", "25"]) == 1
    assert "status 7" in capsys.readouterr().err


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


def test_language_shows_then_sets_en_or_cn(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(events, "get_profile_data_dir", lambda: tmp_path / "profile")
    assert cli.main(["language"]) == 0
    assert "EN (English)" in capsys.readouterr().out
    assert cli.main(["language", "CN"]) == 0
    assert "CN (Chinese)" in capsys.readouterr().out
    assert events.notification_language() == "zh"
    assert cli.main(["language", "fr"]) == 2
    assert "use EN or CN" in capsys.readouterr().err
    assert events.notification_language() == "zh"
