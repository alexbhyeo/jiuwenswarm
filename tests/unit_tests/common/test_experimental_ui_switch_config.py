# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Experimental UI switches share the same config contract only."""

import pytest
import yaml

from jiuwenswarm.common import config, runtime_platform
from jiuwenswarm.common.config_panel.config_set_handlers import ConfigChangeSet
from jiuwenswarm.server.control import config_service

SWITCHES = [
    ("comfyui_workflow_enabled", config.update_comfyui_workflow_enabled_in_config),
    ("team_organization_ui_enabled", config.update_team_organization_ui_in_config),
]
SWITCH_IDS = [flag for flag, _ in SWITCHES]


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("win32", "windows"),
        ("cygwin", "windows"),
        ("darwin", "macos"),
        ("linux", "linux"),
        ("linux2", "linux"),
        ("freebsd14", "unknown"),
    ],
)
def test_runtime_os_maps_host_platform(monkeypatch, platform, expected):
    monkeypatch.setattr(runtime_platform.sys, "platform", platform)

    assert runtime_platform.get_runtime_os() == expected


def test_panel_exposes_runtime_os(monkeypatch):
    monkeypatch.setattr(runtime_platform.sys, "platform", "linux")

    assert config_service.get_panel()["runtime_os"] == "linux"


@pytest.mark.parametrize(
    ("section", "flag"),
    [("rsi", "rsi_enabled"), ("rea", "rea_enabled")],
)
@pytest.mark.parametrize(
    ("enabled", "expected"),
    [
        (False, "false"),
        ("false", "false"),
        (0, "false"),
        ("0", "false"),
        (True, "true"),
        ("true", "true"),
    ],
)
def test_panel_exposes_persisted_entry_switch(
    monkeypatch, section, flag, enabled, expected
):
    monkeypatch.setattr(
        config_service,
        "_read_raw_config",
        lambda: {section: {"enabled": enabled}},
    )

    assert config_service.get_panel()[flag] == expected


@pytest.mark.parametrize(
    ("section", "flag"),
    [("rsi", "rsi_enabled"), ("rea", "rea_enabled")],
)
def test_panel_entry_switch_defaults_on_when_missing(monkeypatch, section, flag):
    monkeypatch.setattr(config_service, "_read_raw_config", lambda: {})

    assert config_service.get_panel()[flag] == "true"


@pytest.mark.parametrize(("flag", "update"), SWITCHES, ids=SWITCH_IDS)
@pytest.mark.parametrize("enabled", [False, True])
def test_switch_round_trip_preserves_other_settings(monkeypatch, tmp_path, flag, update, enabled):
    path = tmp_path / "config.yaml"
    path.write_text(
        "# user configuration\nexperimental:\n  task_asr_enabled: true\n"
        "modes:\n  team:\n    enabled: true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", path)
    update(enabled)
    text = path.read_text(encoding="utf-8")
    payload = yaml.safe_load(text)
    assert payload["experimental"][flag] is enabled
    assert payload["experimental"]["task_asr_enabled"] is True
    assert payload["modes"]["team"]["enabled"] is True
    assert "# user configuration" in text


@pytest.mark.parametrize(("flag", "update"), SWITCHES, ids=SWITCH_IDS)
@pytest.mark.parametrize(
    ("raw_factory", "expected"),
    [
        (lambda _flag: {}, "false"),
        (lambda _flag: {"experimental": None}, "false"),
        (lambda flag: {"experimental": {flag: True}}, "true"),
    ],
    ids=["empty", "experimental-none", "enabled"],
)
def test_panel_defaults_to_off(monkeypatch, flag, update, raw_factory, expected):
    monkeypatch.setattr(config_service, "_read_raw_config", lambda: raw_factory(flag))
    assert config_service.get_panel()[flag] == expected


@pytest.mark.parametrize("flag", SWITCH_IDS)
def test_switch_reload_is_ui_only(flag):
    changes = ConfigChangeSet(env_updates={}, yaml_updated=[flag])
    assert changes.reload_scopes == {"web_ui"}


def test_system_control_switch_turns_the_listener_on_and_off(monkeypatch):
    from jiuwenswarm.common.config_panel import config_set_handlers as handlers
    from jiuwenswarm.desktop_events import control

    calls = []
    monkeypatch.setattr(control, "set_listener_enabled", lambda enabled: calls.append(enabled) or enabled)
    monkeypatch.setattr(handlers, "get_config_raw", lambda: {})
    for value, expected in (("true", True), (False, False)):
        result = handlers.apply_config_payload({"system_control_enabled": value})
        assert "system_control_enabled" in result.yaml_updated
    assert calls == [True, False]
    assert ConfigChangeSet(env_updates={}, yaml_updated=["system_control_enabled"]).reload_scopes == {"web_ui"}


def test_system_control_failure_reaches_the_panel(monkeypatch):
    from jiuwenswarm.common.config_panel import config_set_handlers as handlers
    from jiuwenswarm.common.config_panel.models_handlers import ConfigPanelBadRequest
    from jiuwenswarm.desktop_events import control

    def refuse(enabled):
        raise control.ListenerControlError("system monitoring needs macOS or Windows")

    monkeypatch.setattr(control, "set_listener_enabled", refuse)
    monkeypatch.setattr(handlers, "get_config_raw", lambda: {})
    with pytest.raises(ConfigPanelBadRequest, match="macOS or Windows"):
        handlers.apply_config_payload({"system_control_enabled": "true"})


@pytest.mark.parametrize(("running", "expected"), [(True, "true"), (False, "false")])
def test_panel_reports_whether_the_listener_runs(monkeypatch, running, expected):
    from jiuwenswarm.desktop_events import control

    monkeypatch.setattr(config_service, "_read_raw_config", lambda: {})
    monkeypatch.setattr(control, "listener_running", lambda: running)
    monkeypatch.setattr(control.sys, "platform", "darwin")
    panel = config_service.get_panel()
    assert panel["system_control_enabled"] == expected
    assert panel["system_control_available"] == "true"


def test_system_monitor_preferences_are_saved(monkeypatch):
    from jiuwenswarm.common.config_panel import config_set_handlers as handlers
    from jiuwenswarm.desktop_events import preferences

    stored = []
    monkeypatch.setattr(preferences, "apply_text", lambda value: stored.append(value))
    monkeypatch.setattr(handlers, "get_config_raw", lambda: {})
    result = handlers.apply_config_payload({"system_monitor_preferences": '{"events":{"cpu-high":false}}'})
    assert stored == ['{"events":{"cpu-high":false}}']
    assert "system_monitor_preferences" in result.yaml_updated
    assert ConfigChangeSet(env_updates={}, yaml_updated=["system_monitor_preferences"]).reload_scopes == {"web_ui"}


def test_bad_system_monitor_preferences_reach_the_panel(monkeypatch):
    from jiuwenswarm.common.config_panel import config_set_handlers as handlers
    from jiuwenswarm.common.config_panel.models_handlers import ConfigPanelBadRequest
    from jiuwenswarm.desktop_events import preferences

    def refuse(value):
        raise ValueError("unknown event 'nope'")

    monkeypatch.setattr(preferences, "apply_text", refuse)
    monkeypatch.setattr(handlers, "get_config_raw", lambda: {})
    with pytest.raises(ConfigPanelBadRequest, match="unknown event"):
        handlers.apply_config_payload({"system_monitor_preferences": '{"events":{"nope":true}}'})


def test_panel_carries_the_system_monitor_page(monkeypatch):
    from jiuwenswarm.desktop_events import control

    monkeypatch.setattr(config_service, "_read_raw_config", lambda: {})
    monkeypatch.setattr(control, "listener_running", lambda: False)
    monkeypatch.setattr(control, "system_monitor_values", lambda: {
        "system_monitor_preferences": "{}", "system_monitor_catalog": '{"events":[]}',
    })
    panel = config_service.get_panel()
    assert panel["system_monitor_catalog"] == '{"events":[]}'
    assert "system_monitor_language" not in panel
