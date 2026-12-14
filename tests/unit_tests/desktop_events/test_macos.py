# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The macOS listener's decisions, which need no Mac: updates, network level, volumes."""

from __future__ import annotations

import datetime as dt

from jiuwenswarm.desktop_events import macos


def _install(day: int, process: str, name: str, version: str = "") -> dict:
    return {
        "date": dt.datetime(2026, 12, day, 9, 0),
        "processName": process,
        "displayName": name,
        "displayVersion": version,
    }


def test_post_update_fires_for_new_macos_updates_only() -> None:
    history = [
        _install(1, "softwareupdated", "macOS Tahoe", "26.1"),
        _install(2, "appstoreagent", "Xcode", "26.2"),
    ]
    # The first look records where the history stands and fires nothing.
    titles, since = macos.new_system_updates(history, None)
    assert titles == []
    assert since == dt.datetime(2026, 12, 2, 9, 0)

    history += [
        _install(3, "installer", "Some Package"),
        _install(4, "softwareupdated", "Background Security Improvement", "26.1.1"),
        _install(4, "softwareupdated", "XProtectPlistConfigData"),
    ]
    titles, since = macos.new_system_updates(history, since)
    assert titles == ["Background Security Improvement 26.1.1", "XProtectPlistConfigData"]
    assert since == dt.datetime(2026, 12, 4, 9, 0)

    assert macos.new_system_updates(history, since) == ([], since)


def test_network_level_needs_a_route_that_needs_no_connection_first() -> None:
    assert macos.network_level(macos.REACHABLE) == "internet"
    assert macos.network_level(macos.REACHABLE | macos.CONNECTION_REQUIRED) == "none"
    assert macos.network_level(0) == "none"


def test_volume_changes_ignore_hidden_entries() -> None:
    before = {"Macintosh HD", ".timemachine"}
    after = {"Macintosh HD", "JWTEST", ".hidden-new"}
    assert macos.volume_changes(before, after) == (["JWTEST"], [])
    assert macos.volume_changes(after, before) == ([], ["JWTEST"])


def test_applescript_string_escapes_quotes_and_backslashes() -> None:
    assert macos.applescript_string('He said "hi" \\ bye') == '"He said \\"hi\\" \\\\ bye"'
    assert macos.applescript_string("plain text") == '"plain text"'


def test_notification_script_is_a_self_closing_dialog_with_the_bee_icon() -> None:
    script = macos.notification_script("JiuwenSwarm: high CPU usage", 'CPU at 75%\nhog "x" (PID 1): 55%')
    assert script.startswith('display dialog "CPU at 75%\nhog \\"x\\" (PID 1): 55%" with title "JiuwenSwarm: high CPU usage" ')
    assert f'with icon (POSIX file "{macos.NOTIFICATION_ICON_PATH}")' in script
    assert script.endswith(f'buttons {{"OK"}} default button "OK" giving up after {macos.NOTIFICATION_DIALOG_SECONDS}')
    assert "display notification" not in script


def test_notification_script_leaves_out_a_missing_icon(tmp_path) -> None:
    script = macos.notification_script("title", "body", icon=tmp_path / "missing.png")
    assert "with icon" not in script
    assert macos.notification_script("title", "body", icon=None) == script


def test_show_notification_launches_the_dialog_detached(monkeypatch) -> None:
    launched = []

    def fake_popen(args, **kwargs):
        launched.append((args, kwargs))

    monkeypatch.setattr(macos.subprocess, "Popen", fake_popen)
    assert macos.show_notification("title", "body") is True
    (args, kwargs), = launched
    assert args == ["osascript", "-e", macos.notification_script("title", "body")]
    assert kwargs["start_new_session"] is True


def test_show_notification_is_false_when_osascript_cannot_start(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(macos.events, "get_logs_dir", lambda: tmp_path / "logs")

    def boom(args, **kwargs):
        raise FileNotFoundError("osascript")

    monkeypatch.setattr(macos.subprocess, "Popen", boom)
    assert macos.show_notification("title", "body") is False
    log = (tmp_path / "logs/desktop_events/events.log").read_text(encoding="utf-8")
    assert "notify: dialog failed" in log
