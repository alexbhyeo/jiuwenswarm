# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Which raw OS notifications become desktop events."""

from __future__ import annotations

from jiuwenswarm.desktop_events.tracker import EventTracker


def test_battery_low_fires_once_per_discharge_and_only_on_battery() -> None:
    tracker = EventTracker(battery_threshold=10)
    # The level arrives before the power source when the listener registers.
    assert tracker.battery(9) == []
    assert tracker.power_source(on_battery=False) == []
    assert tracker.power_source(on_battery=True) == [("power-changed", "battery"), ("battery-low", "9")]
    assert tracker.battery(8) == []
    assert tracker.battery(5) == []
    # Plugged in: the next discharge below the line warns again.
    assert tracker.power_source(on_battery=False) == [("power-changed", "ac")]
    assert tracker.power_source(on_battery=True) == [("power-changed", "battery"), ("battery-low", "5")]
    assert tracker.battery(11) == []
    assert tracker.battery(10) == [("battery-low", "10")]


def test_cpu_high_fires_once_per_stretch_at_or_above_the_threshold() -> None:
    tracker = EventTracker(cpu_threshold=60)
    assert tracker.cpu(59) == []
    assert tracker.cpu(60) == [("cpu-high", "60")]
    assert tracker.cpu(75) == []
    assert tracker.cpu(60) == []
    # Back below the line: the next climb above it warns again.
    assert tracker.cpu(59) == []
    assert tracker.cpu(61) == [("cpu-high", "61")]


def test_power_changed_fires_on_each_plug_and_unplug_but_not_on_a_repeat() -> None:
    tracker = EventTracker(battery_threshold=10)
    assert tracker.battery(99) == []
    # Windows sends the current source when the listener registers, and again on resume.
    assert tracker.power_source(on_battery=False) == []
    assert tracker.power_source(on_battery=False) == []
    assert tracker.power_source(on_battery=True) == [("power-changed", "battery")]
    assert tracker.power_source(on_battery=True) == []
    assert tracker.power_source(on_battery=False) == [("power-changed", "ac")]


def test_theme_and_network_fire_on_a_change_not_on_the_first_reading() -> None:
    tracker = EventTracker()
    assert tracker.theme(light=True) == []
    assert tracker.theme(light=True) == []
    assert tracker.theme(light=False) == [("theme-set", "dark")]
    assert tracker.theme(light=True) == [("theme-set", "light")]

    assert tracker.network("internet") == []
    assert tracker.network("internet") == []
    assert tracker.network("none") == [("network-changed", "none")]


def test_the_same_device_within_two_seconds_is_one_plug() -> None:
    tracker = EventTracker()
    assert tracker.device(True, "E:", now=100.0) == [("device-added", "E:")]
    assert tracker.device(True, "E:", now=101.0) == []
    assert tracker.device(True, "F:", now=101.0) == [("device-added", "F:")]
    assert tracker.device(False, "E:", now=101.5) == [("device-removed", "E:")]
    assert tracker.device(True, "E:", now=110.0) == [("device-added", "E:")]
