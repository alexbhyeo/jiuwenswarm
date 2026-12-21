# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Firing a desktop event: hook discovery and running, prompts, and the agent run's log."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from jiuwenswarm.desktop_events import events


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    monkeypatch.setattr(events, "get_profile_data_dir", lambda: root / "profile")
    monkeypatch.setattr(events, "get_logs_dir", lambda: root / "logs")
    monkeypatch.setattr(events, "get_user_workspace_dir", lambda: root)
    return root


def _hook(event: str, name: str, body: str) -> Path:
    directory = events.hooks_dir(event)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(body, encoding="utf-8")
    return path


@pytest.mark.parametrize("name", ["", "../post-boot", "hooks/post-boot", "Post-Boot", "a b", "."])
def test_event_names_that_would_leave_the_hooks_folder_are_refused(data_root: Path, name: str) -> None:
    assert not events.is_event_name(name)
    with pytest.raises(ValueError):
        events.fire(name)


def test_hooks_run_in_name_order_skip_samples_and_survive_a_failure(data_root: Path) -> None:
    out = data_root / "out.txt"
    record = (
        "import os, sys\n"
        f"OUT = {str(out)!r}\n"
        "line = ' '.join([os.path.basename(__file__), sys.argv[1], os.environ['JIUWENSWARM_EVENT']])\n"
        "open(OUT, 'a', encoding='utf-8').write(line + '\\n')\n"
    )
    _hook("theme-set", "20-second.py", record)
    _hook("theme-set", "10-fails.py", "raise SystemExit(3)\n")
    _hook("theme-set", "15-first.py", record)
    _hook("theme-set", "30-off.py.sample", "raise SystemExit('a sample must not run')\n")

    results = events.run_hooks("theme-set", "dark")

    assert [result.path.name for result in results] == ["10-fails.py", "15-first.py", "20-second.py"]
    assert [result.returncode for result in results] == [3, 0, 0]
    assert out.read_text(encoding="utf-8").splitlines() == [
        "15-first.py dark theme-set",
        "20-second.py dark theme-set",
    ]
    assert "hook 10-fails.py failed (3)" in (data_root / "logs/desktop_events/events.log").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32", reason="batch hooks are Windows only")
def test_a_batch_hook_gets_the_argument_without_cmd_reading_it_as_syntax(data_root: Path) -> None:
    # A USB device path holds '&'. On cmd's command line it would end the command and
    # start another; through the environment it stays one value.
    argument = r"USB\VID_046D&PID_C52B&echo injected>injected.txt"
    _hook(
        "device-added",
        "hook.cmd",
        '@echo off\r\nset JIUWENSWARM_EVENT_ARGUMENT> "%~dp0seen.txt"\r\n',
    )

    [result] = events.run_hooks("device-added", argument)

    directory = events.hooks_dir("device-added")
    assert result.returncode == 0
    assert (directory / "seen.txt").read_text().strip() == f"JIUWENSWARM_EVENT_ARGUMENT={argument}"
    assert not (directory / "injected.txt").exists()


def test_the_prompt_fills_in_the_argument_and_a_missing_or_blank_one_runs_nothing(data_root: Path) -> None:
    assert events.render_prompt("battery-low", "8") is None
    path = events.prompt_path("battery-low")
    path.parent.mkdir(parents=True)
    path.write_text("  \n", encoding="utf-8")
    assert events.render_prompt("battery-low", "8") is None
    path.write_text("Battery at {{argument}}%, then {{argument}}% again.", encoding="utf-8")
    assert events.render_prompt("battery-low", "8") == "Battery at 8%, then 8% again."
    assert events.start_agent("post-boot", "") is None


def test_the_agent_run_writes_its_answer_and_is_killed_when_it_overruns(
    data_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompt = events.prompt_path("resume")
    prompt.parent.mkdir(parents=True)
    prompt.write_text("Woke after {{argument}}.", encoding="utf-8")
    agent = tmp_path / "agent.py"
    agent.write_text(
        "import sys, time\n"
        "print('answer to:', sys.argv[-1], flush=True)\n"
        "if 'slow' in sys.argv[-1]:\n"
        "    time.sleep(30)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(events, "find_agent", lambda: [sys.executable, str(agent)])
    monkeypatch.setattr(events, "AGENT_KILL_SECONDS", 2)
    from jiuwenswarm.desktop_events import gateway_route

    monkeypatch.setattr(gateway_route, "ask_gateway", lambda prompt, event, timeout: None)  # no Gateway

    log = tmp_path / "fast.log"
    assert events.run_agent("resume", "an hour", log) == 0
    text = log.read_text(encoding="utf-8")
    assert "answer to: Woke after an hour." in text
    assert "exit: 0" in text
    assert "(new process)" in text

    log = tmp_path / "slow.log"
    assert events.run_agent("resume", "slow", log) == -1
    assert "killed after 2s" in log.read_text(encoding="utf-8")


def _resume_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A ``resume`` prompt, and a stand-in jiuwenswarm-process that records each run."""
    prompt = events.prompt_path("resume")
    prompt.parent.mkdir(parents=True, exist_ok=True)
    prompt.write_text("Woke after {{argument}}.", encoding="utf-8")
    runs: list[str] = []
    marker = tmp_path / "process-ran"
    agent = tmp_path / "agent.py"
    agent.write_text(f"import pathlib\npathlib.Path({str(marker)!r}).write_text('ran')\nprint('from the process')\n",
                     encoding="utf-8")
    monkeypatch.setattr(events, "find_agent", lambda: runs.append("process") or [sys.executable, str(agent)])
    return runs


def test_the_gateway_answers_first_and_no_process_starts(
    data_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.desktop_events import gateway_route

    runs = _resume_prompt(tmp_path, monkeypatch)
    asked = []
    monkeypatch.setattr(
        gateway_route, "ask_gateway",
        lambda prompt, event, timeout: asked.append((prompt, event, timeout)) or (0, "gateway answer\n"),
    )
    log = tmp_path / "gateway.log"
    assert events.run_agent("resume", "an hour", log) == 0
    text = log.read_text(encoding="utf-8")
    assert asked == [("Woke after an hour.", "resume", events.AGENT_TIMEOUT_SECONDS)]
    assert "route: auto" in text and "gateway answer" in text and "(gateway)" in text
    assert runs == []


def test_a_lost_gateway_connection_is_not_run_again(
    data_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.desktop_events import gateway_route

    runs = _resume_prompt(tmp_path, monkeypatch)

    def lost(prompt: str, event: str, timeout: int) -> None:
        raise gateway_route.GatewayLost("connection closed")

    monkeypatch.setattr(gateway_route, "ask_gateway", lost)
    log = tmp_path / "lost.log"
    assert events.run_agent("resume", "an hour", log) == -1
    text = log.read_text(encoding="utf-8")
    assert "not run again" in text and "exit: -1" in text and "(gateway)" in text
    assert runs == [] and not (tmp_path / "process-ran").exists()


def test_route_gateway_runs_nothing_without_a_gateway_and_route_local_skips_it(
    data_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.desktop_events import gateway_route

    runs = _resume_prompt(tmp_path, monkeypatch)
    asked = []
    monkeypatch.setattr(gateway_route, "ask_gateway", lambda prompt, event, timeout: asked.append(event))

    assert events.set_agent_route("Gateway") == "gateway"
    log = tmp_path / "gateway-only.log"
    assert events.run_agent("resume", "an hour", log) == 0
    assert "the Gateway is not running (route gateway)" in log.read_text(encoding="utf-8")
    assert asked == ["resume"] and runs == []

    assert events.set_agent_route("local") == "local"
    log = tmp_path / "local.log"
    assert events.run_agent("resume", "an hour", log) == 0
    text = log.read_text(encoding="utf-8")
    assert "from the process" in text and "(new process)" in text
    assert asked == ["resume"] and runs == ["process"]


def test_the_route_setting_defaults_to_auto_and_rejects_unknown_values(data_root: Path) -> None:
    assert events.agent_route() == "auto"
    events.settings_path().parent.mkdir(parents=True, exist_ok=True)
    events.settings_path().write_text('{"route": "sideways", "language": "zh"}', encoding="utf-8")
    assert events.agent_route() == "auto"
    with pytest.raises(ValueError):
        events.set_agent_route("desktop-agent")
    assert events.set_agent_route(" LOCAL ") == "local"
    assert events.agent_route() == "local"
    assert events.notification_language() == "en"  # follows config.yaml; the old "language" key is not read


def test_notify_dispatches_to_the_platform_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.desktop_events import macos, windows

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(events, "_IS_WINDOWS", True)
    monkeypatch.setattr(windows, "show_notification", lambda title, body: calls.append((title, body)) or True)
    assert events.notify("title", "body") is True
    assert calls == [("title", "body")]

    calls.clear()
    monkeypatch.setattr(events, "_IS_WINDOWS", False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(macos, "show_notification", lambda title, body: calls.append((title, body)) or True)
    assert events.notify("title", "body") is True
    assert calls == [("title", "body")]


def test_notify_power_changed_fires_only_on_unplug(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(events, "notify", lambda title, body: calls.append((title, body)) or True)

    events.notify_power_changed("battery")
    assert calls == [(events.UNPLUG_NOTIFICATION_TITLE, events.UNPLUG_NOTIFICATION_BODY)]

    calls.clear()
    events.notify_power_changed("ac")
    assert calls == []


def test_format_cpu_notification_lists_one_process_per_line() -> None:
    body = events.format_cpu_notification("75", [(4321, "hog.exe", 55.0), (8765, "other.exe", 20.0)])
    assert body == "CPU at 75%\nhog.exe (PID 4321): 55%\nother.exe (PID 8765): 20%"
    assert events.format_cpu_notification("60", []) == "CPU at 60%"


def test_notify_cpu_high_shows_the_percentage_and_the_given_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(events, "notify", lambda title, body: calls.append((title, body)) or True)

    events.notify_cpu_high("75", [(4321, "hog.exe", 55.0)])
    assert calls == [
        (events.CPU_HIGH_NOTIFICATION_TITLE, "CPU at 75%\nhog.exe (PID 4321): 55%"),
    ]


def test_notify_is_false_for_an_unsupported_platform_or_a_failing_backend(
    data_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.desktop_events import windows

    monkeypatch.setattr(events, "_IS_WINDOWS", False)
    monkeypatch.setattr(sys, "platform", "linux")
    assert events.notify("title", "body") is False

    def boom(title: str, body: str) -> bool:
        raise OSError("no notification backend available")

    monkeypatch.setattr(events, "_IS_WINDOWS", True)
    monkeypatch.setattr(windows, "show_notification", boom)
    assert events.notify("title", "body") is False
    assert "notify: failed" in (data_root / "logs/desktop_events/events.log").read_text(encoding="utf-8")


def test_notification_language_defaults_to_english(data_root: Path) -> None:
    assert events.notification_language() == "en"
    assert events.unplug_notification() == (events.UNPLUG_NOTIFICATION_TITLE, events.UNPLUG_NOTIFICATION_BODY)


@pytest.mark.parametrize(("raw", "stored"), [("CN", "zh"), ("cn", "zh"), ("zh", "zh"), ("EN", "en"), ("en-US", "en")])
def test_set_notification_language_accepts_en_and_cn(data_root: Path, raw: str, stored: str) -> None:
    assert events.set_notification_language(raw) == stored
    assert events.notification_language() == stored
    # The app's own language (Settings > General > Language), not a desktop events setting.
    assert yaml.safe_load(events.language_config_file().read_text(encoding="utf-8")) == {"preferred_language": stored}
    assert not events.settings_path().exists()


def test_set_notification_language_refuses_other_languages(data_root: Path) -> None:
    with pytest.raises(ValueError):
        events.set_notification_language("fr")
    assert not events.language_config_file().exists()


def test_set_notification_language_keeps_the_rest_of_config_yaml(data_root: Path) -> None:
    path = events.language_config_file()
    path.parent.mkdir(parents=True)
    path.write_text("# app settings\nother: 1\npreferred_language: en\n", encoding="utf-8")
    events.set_notification_language("CN")
    text = path.read_text(encoding="utf-8")
    assert yaml.safe_load(text) == {"other": 1, "preferred_language": "zh"}
    assert text.startswith("# app settings")


def test_an_unreadable_config_file_means_english(data_root: Path) -> None:
    path = events.language_config_file()
    path.parent.mkdir(parents=True)
    path.write_text("preferred_language: [unclosed", encoding="utf-8")
    assert events.notification_language() == "en"


def test_unplug_notification_in_chinese_comes_from_the_catalog(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events.set_notification_language("CN")
    assert events.unplug_notification() == ("电源已断开", "现在正在使用电池供电。")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(events, "notify", lambda title, body: calls.append((title, body)) or True)
    events.notify_power_changed("battery")
    assert calls == [("电源已断开", "现在正在使用电池供电。")]
