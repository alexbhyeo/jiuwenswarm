# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The 系统监控 page's choices: events and notifications on or off, and the user's own text."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from jiuwenswarm.desktop_events import cli, control, events, macos, preferences


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    monkeypatch.setattr(events, "get_profile_data_dir", lambda: root / "profile")
    monkeypatch.setattr(events, "get_logs_dir", lambda: root / "logs")
    monkeypatch.setattr(events, "get_user_workspace_dir", lambda: root)
    return root


def test_by_default_only_implemented_events_are_on_with_the_catalog_text(data_root: Path) -> None:
    assert preferences.event_enabled("cpu-high") and preferences.event_enabled("stock-app-opened")
    assert preferences.event_enabled("power-changed")
    # Detected but with no built-in behaviour yet (开发中事件): off until the user turns them on.
    for event in ("battery-low", "network-changed", "theme-set", "device-added", "unlock", "resume", "post-boot", "post-update"):
        assert not preferences.event_enabled(event), event
    assert preferences.notification_enabled("unplugged")
    assert preferences.message("unplugged", "title", "zh") == "电源已断开"
    assert preferences.message("stock_price_up", "body", "en", threshold="3") == "Stocks you watch rose more than 3% today:"
    assert preferences.message("stock_price_down", "title", "zh") == "股价下跌"
    assert preferences.event_enabled("stock-price-up") and preferences.event_enabled("stock-price-down")
    current = preferences.current()
    implemented = {toggle.id for toggle in preferences.EVENT_TOGGLES if toggle.implemented}
    assert implemented == {"power-changed", "cpu-high", "stock-watch", "stock-price-up", "stock-price-down", "code-watch"}
    assert current["events"] == {toggle.id: toggle.implemented for toggle in preferences.EVENT_TOGGLES}
    assert all(entry["enabled"] for entry in current["notifications"].values())
    assert all(entry["text"] == {} for entry in current["notifications"].values())


def test_an_event_switch_covers_all_its_events_and_unknown_events_stay_on(data_root: Path) -> None:
    preferences.apply({"events": {"device": False, "stock-watch": False}})
    assert not preferences.event_enabled("device-added") and not preferences.event_enabled("device-removed")
    assert not preferences.event_enabled("stock-app-closed")
    assert preferences.event_enabled("power-saving")  # fired by a popup button, not on the page
    preferences.apply({"events": {"lock": True}})
    assert preferences.event_enabled("lock") and preferences.event_enabled("unlock")  # turned on by the user


def test_custom_text_per_language_falls_back_to_the_default(data_root: Path) -> None:
    preferences.apply({"notifications": {"cpu_high": {"enabled": True, "text": {
        "zh": {"body": " CPU 到 {percent}% 了 {unknown} "}, "en": {"title": ""},
    }}}})
    assert preferences.message("cpu_high", "body", "zh", percent="88") == "CPU 到 88% 了 {unknown}"
    assert preferences.message("cpu_high", "title", "zh") == "CPU 占用过高"
    assert preferences.message("cpu_high", "body", "en", percent="88") == "Phew! I'm running out of CPU."
    assert preferences.custom_message("cpu_high", "title", "en") == ""
    # Empty text is not stored, so the page reads back only what was typed.
    assert preferences.current()["notifications"]["cpu_high"]["text"] == {"zh": {"body": "CPU 到 {percent}% 了 {unknown}"}}


def test_a_stray_brace_in_custom_text_is_shown_as_typed(data_root: Path) -> None:
    preferences.apply({"notifications": {"unplugged": {"text": {"en": {"title": "Unplugged {"}}}}})
    assert preferences.message("unplugged", "title", "en") == "Unplugged {"


def test_ids_left_out_keep_their_value_and_other_settings_survive(data_root: Path) -> None:
    events.set_notification_language("cn")
    events.set_agent_route("local")
    preferences.apply({"events": {"lock": False}})
    preferences.apply({"notifications": {"unplugged": {"enabled": False}}})
    assert not preferences.event_enabled("lock") and not preferences.notification_enabled("unplugged")
    assert events.notification_language() == "zh" and events.agent_route() == "local"


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"events": {"nope": True}}, "unknown event"),
        ({"events": {"lock": "off"}}, "true or false"),
        ({"notifications": {"nope": {}}}, "unknown notification"),
        ({"notifications": {"unplugged": {"text": {"fr": {"title": "x"}}}}}, "unsupported language"),
        ({"notifications": {"unplugged": {"text": {"en": {"subtitle": "x"}}}}}, "no field"),
        ({"notifications": {"unplugged": {"text": {"en": {"title": "x" * 121}}}}}, "longer than 120"),
        ({"notifications": {"agent_messages": {"text": {"en": {"title": "x"}}}}}, "no field"),
    ],
)
def test_bad_input_is_refused_and_nothing_is_written(data_root: Path, document: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        preferences.apply(document)
    assert not events.settings_path().exists()


def test_the_panel_text_round_trips(data_root: Path) -> None:
    preferences.apply_text(json.dumps({"events": {"cpu-high": False}}))
    assert preferences.apply(json.loads(preferences.current_text())) == preferences.current()
    with pytest.raises(ValueError, match="not valid JSON"):
        preferences.apply_text("{")


def test_the_catalog_marks_mac_only_entries_and_gives_both_defaults(data_root: Path) -> None:
    windows = preferences.catalog("win32")
    assert {item["id"]: item["available"] for item in windows["events"]}["stock-watch"] is False
    assert [item["id"] for item in windows["events"] if item["implemented"]] == [
        "power-changed", "cpu-high", "stock-watch", "stock-price-up", "stock-price-down", "code-watch",
    ]
    # The price alerts come from the stock watch, so the page locks them while it is off.
    requires = {item["id"]: item["requires"] for item in windows["events"]}
    assert requires["stock-price-up"] == requires["stock-price-down"] == "stock-watch" and requires["cpu-high"] is None
    cpu = next(item for item in windows["notifications"] if item["id"] == "cpu_high")
    body = next(field for field in cpu["fields"] if field["name"] == "body")
    assert body["placeholders"] == ["percent"]
    assert body["default"] == {"zh": "呼～我的 CPU 快不够用啦。", "en": "Phew! I'm running out of CPU."}
    assert next(item for item in windows["notifications"] if item["id"] == "agent_messages")["fields"] == []
    # Each popup sits under the event that shows it; agent and hook messages stand alone.
    owners = {item["id"]: item["event"] for item in windows["notifications"]}
    assert owners == {
        "unplugged": "power-changed", "cpu_high": "cpu-high",
        "stock_price_up": "stock-price-up", "stock_price_down": "stock-price-down", "code_error": "code-watch",
        "stock_changed": "stock-watch", "stock_closed": "stock-watch", "agent_messages": None,
    }
    assert set(owners.values()) - {None} <= {item["id"] for item in windows["events"]}


def test_panel_values_never_break_the_settings_page(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    values = control.system_monitor_values()
    assert json.loads(values["system_monitor_preferences"])["events"]["cpu-high"] is True

    def broken() -> str:
        raise OSError("disk gone")

    monkeypatch.setattr(preferences, "current_text", broken)
    assert control.system_monitor_values()["system_monitor_preferences"] == "{}"


# --- where the listener and the popups read them ----------------------------------------


def _listener(spawned: list) -> macos.Listener:
    listener = object.__new__(macos.Listener)
    listener.spawn = lambda event, argument: spawned.append((event, argument))
    listener._stock_watcher = None
    listener._stock_opened = False
    listener._watched_pid = None
    listener._last_cpu_processes = []
    return listener


def test_a_switched_off_event_fires_nothing(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    preferences.apply({"events": {"cpu-high": False, "lock": True}})
    popups: list = []
    monkeypatch.setattr(threading, "Thread", lambda target, args, daemon: popups.append(target) or _Started())
    spawned: list = []
    _listener(spawned)._emit([("cpu-high", "90"), ("lock", "")])
    assert spawned == [("lock", "")] and popups == []
    assert "cpu-high is turned off in settings" in (events.log_dir() / "events.log").read_text(encoding="utf-8")


class _Started:
    def start(self) -> None:
        return None


def test_a_switched_off_notification_hides_only_the_popup(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    preferences.apply({"notifications": {"unplugged": {"enabled": False}, "cpu_high": {"enabled": False}}})
    shown: list = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: shown.append(args) or True)
    macos.show_power_changed("battery")
    macos.show_cpu_high("90", [])
    assert shown == []
    monkeypatch.setattr(events, "notify", lambda title, body: shown.append((title, body)) or True)
    events.notify_power_changed("battery")
    events.notify_cpu_high("90", [])
    assert shown == []


def test_popups_show_the_users_text(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events.set_notification_language("zh")
    preferences.apply({"notifications": {
        "unplugged": {"text": {"zh": {"title": "拔电啦"}}},
        "cpu_high": {"text": {"zh": {"body": "CPU {percent}%！"}}},
    }})
    shown: list = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: shown.append(args) or True)
    macos.show_power_changed("battery")
    macos.show_cpu_high("91", [])
    assert shown == [("拔电啦", "现在正在使用电池供电。"), ("CPU 占用过高", "CPU 91%！")]


def test_windows_cpu_alert_keeps_its_default_until_text_is_typed(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list = []
    monkeypatch.setattr(events, "notify", lambda title, body: shown.append((title, body)) or True)
    events.notify_cpu_high("75", [])
    preferences.apply({"notifications": {"cpu_high": {"text": {"en": {"title": "Busy", "body": "At {percent}%"}}}}})
    events.notify_cpu_high("75", [])
    assert shown == [(events.CPU_HIGH_NOTIFICATION_TITLE, "CPU at 75%"), ("Busy", "At 75%\nCPU at 75%")]


def test_agent_messages_off_silences_notify_and_stock_report(
    data_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    preferences.apply({"notifications": {"agent_messages": {"enabled": False}}})
    shown: list = []
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: shown.append(args) or True)
    assert cli.main(["notify", "--title", "Power saving on", "Dimmed"]) == 0
    assert cli.main(["stock-report", "--title", "自选股", "--line", "贵州茅台 1500 +1%"]) == 0
    assert shown == [] and "turned off in settings" in capsys.readouterr().out


def test_events_in_development_fire_nothing_out_of_the_box(data_root: Path) -> None:
    spawned: list = []
    _listener(spawned)._emit([("lock", ""), ("battery-low", "9"), ("post-boot", ""), ("network-changed", "none")])
    assert spawned == []
