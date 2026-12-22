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
    assert kwargs == {"action_label": "Open", "action_target": "/Applications/X.app", "actions": [], "wrap": True, "items": False}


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


def test_stop_apps_prints_each_outcome_and_fails_on_a_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(macos, "stop_apps", lambda pids: [
        (2328, "Google Chrome", "stopped"), (1, "launchd", "refused"), (7, "", "gone"),
    ])
    assert cli.main(["stop-apps", "2328", "1", "7"]) == 1
    out = capsys.readouterr().out
    assert "Stopped: Google Chrome (PID 2328)" in out
    assert "Refused (not safe to stop): launchd (PID 1)" in out
    assert "Already gone: ? (PID 7)" in out
    monkeypatch.setattr(macos, "stop_apps", lambda pids: [(2328, "Google Chrome", "stopped")])
    assert cli.main(["stop-apps", "2328"]) == 0


def test_optimise_opens_the_form_in_the_given_language(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(macos, "show_optimise_form", lambda language=None: calls.append(language) or True)
    assert cli.main(["optimise", "zh"]) == 0
    assert calls == ["zh"]


def test_samples_include_the_button_events_with_this_python(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr(events, "get_profile_data_dir", lambda: tmp_path / "profile")
    written = {path.name for path in cli.write_samples()}
    assert {"power-saving.md.sample", "cpu-optimise.md.sample"} <= written
    sample = (events.events_root() / "agent-events" / "cpu-optimise.md.sample").read_text(encoding="utf-8")
    assert f"{cli.sys.executable} -m jiuwenswarm.desktop_events stop-apps" in sample
    assert "{python}" not in sample and "{{argument}}" in sample


def test_route_shows_and_sets_where_prompts_are_answered(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(events, "get_profile_data_dir", lambda: tmp_path / "profile")
    assert cli.main(["route"]) == 0
    assert "Route: auto (the Gateway when it is running" in capsys.readouterr().out
    assert cli.main(["route", "LOCAL"]) == 0
    assert "Route set to local" in capsys.readouterr().out
    assert events.agent_route() == "local"
    with pytest.raises(SystemExit):
        cli.main(["route", "desktop-agent"])


def test_the_retired_agent_commands_are_gone() -> None:
    for retired in (["agent"], ["agent", "restart"], ["agent-serve"]):
        with pytest.raises(SystemExit):
            cli.main(retired)


def test_status_reports_the_gateway(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from jiuwenswarm.desktop_events import gateway_route

    monkeypatch.setattr(events, "get_profile_data_dir", lambda: tmp_path / "profile")
    monkeypatch.setattr(events, "get_logs_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(cli, "backend", lambda: None)
    monkeypatch.setattr(gateway_route, "discover_gateway", lambda: "ws://127.0.0.1:19001/tui")
    assert cli.main(["status"]) == 0
    assert "Gateway: ws://127.0.0.1:19001/tui (route auto)" in capsys.readouterr().out
    monkeypatch.setattr(gateway_route, "discover_gateway", lambda: None)
    assert cli.main(["status"]) == 0
    assert "Gateway: not running (route auto)" in capsys.readouterr().out
