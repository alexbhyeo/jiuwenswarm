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


def test_mascot_page_escapes_the_text_and_inlines_the_bee() -> None:
    page = macos.mascot_page("High <CPU>", "CPU at 86%\nevil<script> (PID 7): 99%", action_label="Open & go")
    assert '<div class="title">High &lt;CPU&gt;</div>' in page
    assert '<div class="lead">CPU at 86%</div><div class="row">evil&lt;script&gt; (PID 7): 99%</div>' in page
    assert ">Open &amp; go</button>" in page
    assert 'src="data:image/webp;base64,' in page
    assert f"const SECONDS = {macos.MASCOT_POPUP_SECONDS};" in page
    assert "{{" not in page


def test_mascot_popup_assets_ship_with_the_package() -> None:
    assert macos.MASCOT_SCRIPT_PATH.is_file()
    assert macos.MASCOT_PAGE_TEMPLATE_PATH.is_file()
    assert macos.MASCOT_IMAGE_PATH.read_bytes()[8:12] == b"WEBP"


class _FakePopup:
    def __init__(self, returncode, stderr: bytes = b"") -> None:
        import io

        self.returncode = returncode
        self.stderr = io.BytesIO(stderr)

    def wait(self, timeout):
        if self.returncode is None:
            raise macos.subprocess.TimeoutExpired("osascript", timeout)
        return self.returncode


def test_show_mascot_notification_is_true_while_the_popup_is_on_screen(monkeypatch) -> None:
    launched = []

    def fake_popen(args, **kwargs):
        launched.append(args)
        return _FakePopup(None)

    monkeypatch.setattr(macos.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(macos, "dismiss_mascot_popups", lambda: launched.append("dismissed"))
    assert macos.show_mascot_notification("title", "body", "Open", "/Applications/X.app") is True
    dismissed, args = launched
    assert dismissed == "dismissed"  # an older popup makes way before the new one starts
    assert args[:4] == ["osascript", "-l", "JavaScript", str(macos.MASCOT_SCRIPT_PATH)]
    assert args[-1] == "/Applications/X.app"
    page = macos.Path(args[4])
    assert '<div class="lead">body</div>' in page.read_text(encoding="utf-8")
    page.unlink()  # the real script deletes it when the popup closes


def test_show_mascot_notification_cleans_up_and_is_false_when_the_script_fails(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(macos.events, "get_logs_dir", lambda: tmp_path / "logs")
    pages = []

    def fake_popen(args, **kwargs):
        pages.append(macos.Path(args[4]))
        return _FakePopup(1, b"execution error: boom")

    monkeypatch.setattr(macos.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(macos, "dismiss_mascot_popups", lambda: None)
    assert macos.show_mascot_notification("title", "body") is False
    assert not pages[0].exists()
    log = (tmp_path / "logs/desktop_events/events.log").read_text(encoding="utf-8")
    assert "notify: mascot popup failed (1): execution error: boom" in log


_FRIENDLY_CPU_BODY = (
    "Phew! I'm running out of CPU.\n"
    "These apps are pushing my limits:\n"
    "hog (PID 4321): 55%"
)


def test_show_cpu_high_falls_back_to_a_dialog(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(macos.events, "get_profile_data_dir", lambda: tmp_path / "profile")
    calls = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: calls.append(("mascot", args, kwargs)) or False)
    monkeypatch.setattr(macos, "show_notification", lambda title, body: calls.append(("dialog", title, body)) or True)
    macos.show_cpu_high("75", [(4321, "hog", 55.0)])
    mascot, dialog = calls
    assert mascot[1] == ("High CPU usage", _FRIENDLY_CPU_BODY)
    assert mascot[2] == {"action_label": "Open Activity Monitor", "action_target": macos.ACTIVITY_MONITOR_PATH}
    assert dialog == ("dialog", "High CPU usage", _FRIENDLY_CPU_BODY)


def test_cpu_high_message_speaks_as_the_bee_in_either_language() -> None:
    processes = [(4321, "hog", 55.0), (8765, "other", 20.4)]
    assert macos.cpu_high_message("75", processes, "en") == (
        "High CPU usage", _FRIENDLY_CPU_BODY + "\nother (PID 8765): 20%",
    )
    assert macos.cpu_high_message("75", processes, "zh") == (
        "CPU 占用过高",
        "呼～我的 CPU 快不够用啦。\n这些应用正在把我逼到极限：\nhog (PID 4321): 55%\nother (PID 8765): 20%",
    )


def test_cpu_high_message_leaves_out_the_app_intro_when_no_apps_were_measured() -> None:
    assert macos.cpu_high_message("90", [], "en") == ("High CPU usage", "Phew! I'm running out of CPU.")


def test_show_cpu_high_follows_the_notification_language(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(macos.events, "get_profile_data_dir", lambda: tmp_path / "profile")
    macos.events.set_notification_language("CN")
    calls = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: calls.append((args, kwargs)) or True)
    macos.show_cpu_high("75", [])
    ((args, kwargs),) = calls
    assert args == ("CPU 占用过高", "呼～我的 CPU 快不够用啦。")
    assert kwargs == {"action_label": "打开活动监视器", "action_target": macos.ACTIVITY_MONITOR_PATH}


def test_show_cpu_high_shows_no_dialog_when_the_mascot_works(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: True)
    monkeypatch.setattr(macos, "show_notification", lambda title, body: calls.append(title) or True)
    macos.show_cpu_high("75", [])
    assert calls == []


def test_show_power_changed_shows_the_mascot_only_on_unplug(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(macos.events, "get_profile_data_dir", lambda: tmp_path / "profile")
    calls = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: calls.append((args, kwargs)) or True)
    monkeypatch.setattr(macos, "show_notification", lambda title, body: calls.append("dialog") or True)
    monkeypatch.setattr(macos, "restore_brightness", lambda: None)
    macos.show_power_changed("ac")
    assert calls == []
    macos.show_power_changed("battery")
    ((args, kwargs),) = calls
    assert args == (macos.events.UNPLUG_NOTIFICATION_TITLE, macos.events.UNPLUG_NOTIFICATION_BODY)
    assert kwargs == {
        "action_label": "Battery Settings",
        "action_target": macos.BATTERY_SETTINGS_URL,
        "actions": [("Power saving", "event:power-saving:en")],
    }


def test_show_power_changed_falls_back_to_a_dialog(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(macos.events, "get_profile_data_dir", lambda: tmp_path / "profile")
    calls = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: False)
    monkeypatch.setattr(macos, "show_notification", lambda title, body: calls.append((title, body)) or True)
    macos.show_power_changed("battery")
    assert calls == [(macos.events.UNPLUG_NOTIFICATION_TITLE, macos.events.UNPLUG_NOTIFICATION_BODY)]


def test_dismiss_mascot_popups_kills_only_mascot_popup_scripts(monkeypatch) -> None:
    runs = []
    monkeypatch.setattr(macos.subprocess, "run", lambda args, **kwargs: runs.append(args))
    macos.dismiss_mascot_popups()
    assert runs == [["pkill", "-f", str(macos.MASCOT_SCRIPT_PATH)]]


def test_show_power_changed_in_chinese(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(macos.events, "get_profile_data_dir", lambda: tmp_path / "profile")
    macos.events.set_notification_language("CN")
    calls = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: calls.append((args, kwargs)) or True)
    macos.show_power_changed("battery")
    ((args, kwargs),) = calls
    assert args == ("电源已断开", "现在正在使用电池供电。")
    assert kwargs == {
        "action_label": "电池设置",
        "action_target": macos.BATTERY_SETTINGS_URL,
        "actions": [("省电模式", "event:power-saving:zh")],
    }


def test_agent_action_names_the_event_and_its_argument() -> None:
    assert macos.agent_action("power-saving", "zh") == "event:power-saving:zh"
    assert macos.agent_action("power-saving") == "event:power-saving"


def test_mascot_page_lists_every_button_and_highlights_agent_ones() -> None:
    page = macos.mascot_page(
        "t", "b", action_label="Battery Settings",
        actions=[("Power saving", macos.agent_action("power-saving", "en"))],
    )
    assert '<button class="action" data-index="0">Battery Settings</button>' in page
    assert '<button class="action agent" data-index="1">Power saving</button>' in page


def test_show_mascot_notification_passes_python_and_one_target_per_button(monkeypatch) -> None:
    launched = []
    monkeypatch.setattr(macos, "dismiss_mascot_popups", lambda: None)
    monkeypatch.setattr(macos.subprocess, "Popen", lambda args, **kwargs: launched.append(args) or _FakePopup(None))
    assert macos.show_mascot_notification(
        "t", "b", "Battery Settings", macos.BATTERY_SETTINGS_URL, actions=[("Power saving", "event:power-saving:en")],
    )
    (args,) = launched
    assert args[8:] == [macos.sys.executable, macos.BATTERY_SETTINGS_URL, "event:power-saving:en"]
    macos.Path(args[4]).unlink()


class _FakeDisplay:
    def __init__(self, level: float) -> None:
        self.level = level

    def get(self) -> float:
        return self.level

    def set(self, level: float) -> float:
        self.level = min(max(level, 0.0), 1.0)
        return self.level


def _fake_display(monkeypatch, tmp_path, level: float) -> _FakeDisplay:
    display = _FakeDisplay(level)
    monkeypatch.setattr(macos, "get_brightness", display.get)
    monkeypatch.setattr(macos, "set_brightness", display.set)
    monkeypatch.setattr(macos, "get_user_workspace_dir", lambda: tmp_path)
    return display


def test_dim_screen_lowers_the_brightness_and_plugging_in_restores_it(monkeypatch, tmp_path) -> None:
    display = _fake_display(monkeypatch, tmp_path, 0.6)
    monkeypatch.setattr(macos.events, "get_logs_dir", lambda: tmp_path / "logs")
    before, after = macos.dim_screen(0.25)
    assert (before, round(after, 2)) == (0.6, 0.35)
    macos.show_power_changed("ac")
    assert display.level == 0.6
    assert "brightness restored to 60%" in (tmp_path / "logs/desktop_events/events.log").read_text(encoding="utf-8")
    assert macos.restore_brightness() is None  # restored once, then forgotten


def test_dimming_twice_still_restores_the_original_level(monkeypatch, tmp_path) -> None:
    display = _fake_display(monkeypatch, tmp_path, 0.6)
    macos.dim_screen(0.25)
    macos.dim_screen(0.25)
    assert round(display.level, 2) == 0.10  # never below MIN_DIM_BRIGHTNESS
    assert macos.restore_brightness() == 0.6


def test_dim_screen_never_brightens_an_already_dark_screen(monkeypatch, tmp_path) -> None:
    display = _fake_display(monkeypatch, tmp_path, 0.05)
    assert macos.dim_screen(0.25) == (0.05, 0.05)
    assert display.level == 0.05


def test_plugging_in_without_dimming_changes_nothing(monkeypatch, tmp_path) -> None:
    display = _fake_display(monkeypatch, tmp_path, 0.42)
    macos.show_power_changed("ac")
    assert display.level == 0.42
