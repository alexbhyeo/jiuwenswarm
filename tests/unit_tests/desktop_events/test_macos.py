# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The macOS listener's decisions, which need no Mac: updates, network level, volumes."""

from __future__ import annotations

import datetime as dt

import pytest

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
    monkeypatch.setattr(macos, "dismiss_mascot_popups", lambda include_forms: launched.append("dismissed"))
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
    monkeypatch.setattr(macos, "dismiss_mascot_popups", lambda include_forms: None)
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
    assert mascot[2] == {
        "action_label": "Open Activity Monitor",
        "action_target": macos.ACTIVITY_MONITOR_PATH,
        "actions": [("Optimise", "run:optimise:en")],
    }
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
    assert kwargs == {
        "action_label": "打开活动监视器",
        "action_target": macos.ACTIVITY_MONITOR_PATH,
        "actions": [("优化", "run:optimise:zh")],
    }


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
    monkeypatch.setattr(macos, "dismiss_mascot_popups", lambda include_forms: None)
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



# --- optimise form ---------------------------------------------------------------------

def test_mascot_page_form_has_checkboxes_a_note_and_a_last_submit_button() -> None:
    page = macos.mascot_page(
        "Optimise CPU", "Pick:", action_label="Open", actions=[("Optimise", "run:optimise:en")],
        choices=[("2328", "Google <Chrome>", "84%")], note="Unsaved work may be lost.",
        submit=("Stop", "event:cpu-optimise:en"),
    )
    assert '<input type="checkbox" value="2328"><span class="name">Google &lt;Chrome&gt;</span>' in page
    assert '<div class="note">Unsaved work may be lost.</div>' in page
    assert '<button class="action" data-index="0">Open</button>' in page
    assert '<button class="action agent" data-index="1">Optimise</button>' in page
    assert '<button class="action agent" data-index="2" data-submit="1">Stop</button>' in page


def test_show_mascot_notification_form_grows_and_sends_the_submit_target_last(monkeypatch) -> None:
    launched = []
    monkeypatch.setattr(macos, "dismiss_mascot_popups", lambda include_forms: None)
    monkeypatch.setattr(macos.subprocess, "Popen", lambda args, **kwargs: launched.append(args) or _FakePopup(None))
    choices = [("1", "a", "5%"), ("2", "b", "4%"), ("3", "c", "3%")]
    assert macos.show_mascot_notification(
        "t", "b", choices=choices, note="n", submit=("Stop", "event:cpu-optimise:en"), seconds=60,
    )
    (args,) = launched
    width, height, seconds = args[5:8]
    assert int(height) == macos.MASCOT_POPUP_SIZE[1] + 3 * macos.FORM_ROW_HEIGHT + macos.FORM_NOTE_HEIGHT
    # The page closes itself after 60 s (later while hovered); the script's hard stop leaves reading time.
    assert seconds == str(60 + macos.MASCOT_READING_SECONDS)
    assert args[8:] == [macos.sys.executable, "event:cpu-optimise:en"]
    assert "const SECONDS = 60;" in macos.Path(args[4]).read_text(encoding="utf-8")
    page = macos.Path(args[4]).read_text(encoding="utf-8")
    # A long body scrolls inside the card, and the pointer on the card holds the popup open.
    assert "overflow-y: auto" in page and "max-height: calc(100% - 28px)" in page
    assert "card.addEventListener('mouseenter', () => clearTimeout(timer))" in page
    macos.Path(args[4]).unlink()


def test_app_bundle_is_the_outermost_app() -> None:
    helper = "/Applications/Google Chrome.app/Contents/Frameworks/Helper (Renderer).app/Contents/MacOS/Helper"
    assert macos._app_bundle(helper) == "/Applications/Google Chrome.app"
    assert macos._app_bundle("/Users/me/bin/tool") is None


@pytest.mark.parametrize(
    ("info", "protected"),
    [
        ({"pid": 10, "name": "chronod", "exe": "/System/Library/PrivateFrameworks/x/chronod", "cmdline": []}, True),
        ({"pid": 11, "name": "heard", "exe": "/usr/libexec/heard", "cmdline": []}, True),
        ({"pid": 12, "name": "Finder", "exe": "/Applications/Finder.app/Contents/MacOS/Finder", "cmdline": []}, True),
        ({"pid": 19, "name": "Finder", "exe": "/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder",
          "cmdline": []}, True),
        ({"pid": 20, "name": "Notes", "exe": "/System/Applications/Notes.app/Contents/MacOS/Notes", "cmdline": []}, False),
        ({"pid": 13, "name": "python3.13", "exe": "/opt/py/bin/python3.13",
          "cmdline": ["python", "-m", "jiuwenswarm.desktop_events", "listen"]}, True),
        ({"pid": 14, "name": "no-exe", "exe": "", "cmdline": []}, True),
        ({"pid": 99, "name": "mine", "exe": "/Users/me/bin/mine", "cmdline": []}, True),  # an ancestor
        ({"pid": 15, "name": "python3.13", "exe": "/opt/py/bin/python3.13", "cmdline": ["python", "train.py"]}, False),
        ({"pid": 18, "name": "python3.13", "exe": "/opt/py/bin/python3.13",
          "cmdline": ["/repo/jiuwenswarm/.venv/bin/python", "-m", "agent_gateway.app_gateway"]}, True),
        ({"pid": 16, "name": "CPU-Stress-Demo",
          "exe": "/Users/me/.jiuwenswarm/profile/desktop_events/demo/CPU-Stress-Demo", "cmdline": []}, False),
        ({"pid": 17, "name": "Google Chrome",
          "exe": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "cmdline": []}, False),
    ],
)
def test_is_protected_keeps_macos_and_jiuwenswarm_off_the_list(info, protected) -> None:
    assert macos._is_protected(info, own_pids={99}) is protected


class _Uids:
    def __init__(self, real: int) -> None:
        self.real = real


class _FakeProc:
    def __init__(self, pid, name, exe, uid=None, cmdline=()):
        self.pid = pid
        self.info = {
            "pid": pid, "name": name, "exe": exe, "cmdline": list(cmdline),
            "uids": _Uids(uid if uid is not None else macos.os.getuid()),
        }


def test_stoppable_groups_group_an_app_and_stop_it_through_its_main_process(monkeypatch) -> None:
    chrome = "/Applications/Google Chrome.app/Contents"
    procs = [
        _FakeProc(100, "Google Chrome", f"{chrome}/MacOS/Google Chrome"),
        _FakeProc(101, "Google Chrome Helper", f"{chrome}/Frameworks/Helper.app/Contents/MacOS/Helper"),
        _FakeProc(200, "CPU-Stress-Demo", "/Users/me/demo/CPU-Stress-Demo"),
        _FakeProc(300, "orphan helper", "/Applications/Gone.app/Contents/Frameworks/H.app/Contents/MacOS/H"),
        _FakeProc(400, "someone else", "/Users/other/bin/x", uid=macos.os.getuid() + 1),
        _FakeProc(500, "chronod", "/System/Library/x/chronod"),
    ]
    monkeypatch.setattr(macos.psutil, "process_iter", lambda attrs=None: iter(procs))
    monkeypatch.setattr(macos, "_own_pids", lambda: set())
    apps = macos._stoppable_groups({100: 10.0, 101: 50.0, 200: 30.0})
    assert [(app.pid, app.name, app.cpu, app.members) for app in apps] == [
        (100, "Google Chrome", 60.0, (100, 101)),
        (200, "CPU-Stress-Demo", 30.0, (200,)),
    ]


def test_stoppable_apps_keeps_the_busiest_above_the_minimum(monkeypatch) -> None:
    groups = [
        macos.StoppableApp(pid=1, name="a", cpu=90.0, members=(1,)),
        macos.StoppableApp(pid=2, name="b", cpu=40.0, members=(2,)),
        macos.StoppableApp(pid=3, name="c", cpu=0.5, members=(3,)),
    ]
    monkeypatch.setattr(macos.psutil, "process_iter", lambda attrs=None: iter([]))
    monkeypatch.setattr(macos, "_stoppable_groups", lambda cpu=None: groups)
    monkeypatch.setattr(macos, "open_app_pids", lambda: set())
    assert [app.pid for app in macos.stoppable_apps(limit=1, sample_seconds=0)] == [1]
    assert [app.pid for app in macos.stoppable_apps(sample_seconds=0)] == [1, 2]


def test_stoppable_apps_adds_a_few_open_apps_biggest_first(monkeypatch) -> None:
    groups = [
        macos.StoppableApp(pid=1, name="busy", cpu=90.0, members=(1,), memory=100),
        macos.StoppableApp(pid=2, name="Notes", cpu=0.0, members=(2,), memory=200),
        macos.StoppableApp(pid=3, name="Terminal", cpu=0.0, members=(3,), memory=900),
        macos.StoppableApp(pid=4, name="daemon", cpu=0.0, members=(4,), memory=5000),  # not open
        macos.StoppableApp(pid=5, name="Mail", cpu=0.0, members=(5,), memory=50),
    ]
    monkeypatch.setattr(macos.psutil, "process_iter", lambda attrs=None: iter([]))
    monkeypatch.setattr(macos, "_stoppable_groups", lambda cpu=None: groups)
    monkeypatch.setattr(macos, "open_app_pids", lambda: {1, 2, 3, 5})
    assert [app.pid for app in macos.stoppable_apps(sample_seconds=0, open_apps=2)] == [1, 3, 2]
    assert [app.pid for app in macos.stoppable_apps(limit=2, sample_seconds=0)] == [1, 3]


def test_open_app_pids_is_empty_when_osascript_fails(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise OSError("no osascript")

    monkeypatch.setattr(macos.subprocess, "run", boom)
    assert macos.open_app_pids() == set()


def test_format_memory() -> None:
    assert macos._format_memory(350 * 1024**2) == "350 MB"
    assert macos._format_memory(int(1.25 * 1024**3)) == "1.2 GB"


def test_show_optimise_form_lists_the_apps_with_a_stop_button(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(macos, "stoppable_apps", lambda: [
        macos.StoppableApp(2328, "Google Chrome", 84.4, (2328,), memory=2 * 1024**3),
    ])
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: calls.append((args, kwargs)) or True)
    assert macos.show_optimise_form("zh") is True
    ((args, kwargs),) = calls
    assert args == ("优化 CPU", "选择要我帮你停止的应用：")
    assert kwargs["choices"] == [("2328", "Google Chrome", "84% · 2.0 GB")]
    assert kwargs["submit"] == ("停止", "event:cpu-optimise:zh")
    assert kwargs["seconds"] == macos.OPTIMISE_FORM_SECONDS


def test_show_optimise_form_says_so_when_nothing_is_safe_to_stop(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(macos, "stoppable_apps", lambda: [])
    monkeypatch.setattr(macos, "show_mascot_notification", lambda *args, **kwargs: calls.append((args, kwargs)) or True)
    macos.show_optimise_form("en")
    ((args, kwargs),) = calls
    assert args[0] == "Optimise CPU" and "part of macOS" in args[1]
    assert kwargs == {}


def _sleeper(ignore_term: bool = False) -> "subprocess.Popen":
    code = "import signal, time\n"
    if ignore_term:
        code += "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    code += "print('ready', flush=True)\ntime.sleep(60)\n"
    # The real interpreter, not the repo's .venv one: a Python started from a path holding
    # "jiuwenswarm" counts as part of JiuwenSwarm and is protected on purpose.
    python = macos.os.path.realpath(macos.sys.executable)
    proc = macos.subprocess.Popen([python, "-c", code], stdout=macos.subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "ready"
    return proc


def _gone(proc) -> bool:
    proc.wait(5)
    return not macos.psutil.pid_exists(proc.pid)


_REAL_PROCESSES = pytest.mark.skipif(
    macos.sys.platform != "darwin"
    or macos.os.path.realpath(macos.sys.executable).startswith(macos.SYSTEM_PATH_PREFIXES),
    reason="needs macOS and a Python outside the protected system folders",
)


@_REAL_PROCESSES
def test_stop_apps_stops_a_real_safe_process() -> None:
    proc = _sleeper()
    try:
        name = macos.psutil.Process(proc.pid).name()
        assert macos.stop_apps([proc.pid], grace_seconds=2) == [(proc.pid, name, "stopped")]
        # stop_apps' psutil.wait_procs reaps the child, so check it is gone, not its status.
        assert _gone(proc)
    finally:
        if proc.poll() is None:
            proc.kill()


@_REAL_PROCESSES
def test_stop_apps_forces_a_process_that_ignores_sigterm() -> None:
    proc = _sleeper(ignore_term=True)
    try:
        results = macos.stop_apps([proc.pid], grace_seconds=0.5)
        assert [(pid, outcome) for pid, _name, outcome in results] == [(proc.pid, "stopped")]
        assert _gone(proc)
    finally:
        if proc.poll() is None:
            proc.kill()


@pytest.mark.skipif(macos.sys.platform != "darwin", reason="PID 1 is launchd on macOS")
def test_stop_apps_refuses_system_processes_and_reports_gone_ones() -> None:
    results = macos.stop_apps([1, 99999999, 1])
    assert results == [(1, "launchd", "refused"), (99999999, "", "gone")]



def test_a_notification_spares_an_open_form_but_a_form_replaces_everything(monkeypatch) -> None:
    dismissed, pages = [], []
    monkeypatch.setattr(macos, "dismiss_mascot_popups", lambda include_forms: dismissed.append(include_forms))

    def fake_popen(args, **kwargs):
        pages.append(macos.Path(args[4]))
        return _FakePopup(None)

    monkeypatch.setattr(macos.subprocess, "Popen", fake_popen)
    macos.show_mascot_notification("note", "b")
    macos.show_mascot_notification("form", "b", choices=[("1", "a", "5%")], submit=("Stop", "event:x"))
    assert dismissed == [False, True]
    assert pages[0].name.startswith(macos.MASCOT_NOTE_PREFIX)
    assert pages[1].name.startswith(macos.MASCOT_FORM_PREFIX)
    for page in pages:
        page.unlink()


def test_dismissing_only_notifications_matches_note_pages(monkeypatch) -> None:
    runs = []
    monkeypatch.setattr(macos.subprocess, "run", lambda args, **kwargs: runs.append(args))
    macos.dismiss_mascot_popups(include_forms=False)
    assert runs == [["pkill", "-f", f"{macos.MASCOT_SCRIPT_PATH} .*{macos.MASCOT_NOTE_PREFIX}"]]


def test_the_desktop_agent_is_retired_on_install_and_uninstall(tmp_path, monkeypatch) -> None:
    assert "agent" not in macos.task_names()
    agents_dir = tmp_path / "LaunchAgents"
    agents_dir.mkdir()
    monkeypatch.setattr(macos, "plist_path", lambda label: agents_dir / f"{label}.plist")
    monkeypatch.setattr(macos, "get_user_workspace_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(macos.events, "log_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(macos, "check_updates", lambda: 0)
    calls = []
    loaded = {macos.retired_agent_label()}

    def launchctl(*args):
        calls.append(args)
        # bootout of the retired agent succeeds once, while launchd still has it loaded
        hit = args[0] == "bootout" and macos.retired_agent_label() in args[-1] and bool(loaded)
        if hit:
            loaded.clear()
        return macos.subprocess.CompletedProcess(args, 0 if hit or args[0] != "bootout" else 3, "", "")

    monkeypatch.setattr(macos, "_launchctl", launchctl)
    old_plist = agents_dir / f"{macos.retired_agent_label()}.plist"
    old_plist.write_bytes(b"old")
    old_socket = tmp_path / "data" / "run" / macos.RETIRED_AGENT_SOCKET
    old_socket.parent.mkdir(parents=True)
    old_socket.write_text("")

    names = macos.register_tasks()
    assert set(names) == {"listener", "post-update"}
    assert ("bootout", f"gui/{macos.os.getuid()}/{macos.retired_agent_label()}") in calls
    assert not old_plist.exists() and not old_socket.exists()
    assert not any(args[0] == "bootstrap" and macos.retired_agent_label() in args[-1] for args in calls)

    assert macos.retire_desktop_agent() is False  # nothing left to remove
    old_plist.write_bytes(b"old")  # an install from before the retirement
    deleted = macos.delete_tasks()
    assert macos.retired_agent_label() in deleted and not old_plist.exists()
