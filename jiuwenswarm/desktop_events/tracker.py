# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Turning raw OS notifications into events, without any OS: the listener's decisions.

Windows reports the battery level on every percent, the theme on every settings change and
the network on every interface flap. This decides which of those are events worth a hook,
so the rules can be tested anywhere.
"""

from __future__ import annotations

DEFAULT_BATTERY_THRESHOLD = 10
DEFAULT_CPU_THRESHOLD = 60
DEVICE_REPEAT_SECONDS = 2.0

Fired = list[tuple[str, str]]


class EventTracker:
    """Remembers the last state seen and reports only real changes."""

    def __init__(
        self,
        battery_threshold: int = DEFAULT_BATTERY_THRESHOLD,
        cpu_threshold: int = DEFAULT_CPU_THRESHOLD,
    ) -> None:
        self.battery_threshold = battery_threshold
        self.cpu_threshold = cpu_threshold
        self._on_battery: bool | None = None
        self._percent: int | None = None
        self._battery_warned = False
        self._cpu_warned = False
        self._light: bool | None = None
        self._network: str | None = None
        self._devices: dict[tuple[str, str], float] = {}
        self._app_running: bool | None = None
        self._code_running: bool | None = None

    def power_source(self, on_battery: bool) -> Fired:
        """Plugged in or not; the first reading only sets the baseline, as Windows repeats it."""
        previous, self._on_battery = self._on_battery, on_battery
        fired: Fired = []
        if previous is not None and previous != on_battery:
            fired.append(("power-changed", "battery" if on_battery else "ac"))
        return fired + self._check_battery()

    def battery(self, percent: int) -> Fired:
        self._percent = percent
        return self._check_battery()

    def _check_battery(self) -> Fired:
        # Both values arrive separately when the listener registers, in either order.
        if self._on_battery is None or self._percent is None:
            return []
        low = self._on_battery and self._percent <= self.battery_threshold
        if not low:
            # Charging, or back above the line: the next drop warns again.
            self._battery_warned = False
            return []
        if self._battery_warned:
            return []
        self._battery_warned = True
        return [("battery-low", str(self._percent))]

    def cpu(self, percent: float) -> Fired:
        """CPU load sampled just now; warns once per stretch at or above the threshold."""
        high = percent >= self.cpu_threshold
        if not high:
            # Back below the line: the next climb above it warns again.
            self._cpu_warned = False
            return []
        if self._cpu_warned:
            return []
        self._cpu_warned = True
        return [("cpu-high", str(round(percent)))]

    def watched_app(self, running: bool, argument: str = "") -> Fired:
        """The watched trading app (stocks.py) running or not. Unlike the theme, the first
        reading counts: an app already open when the listener starts is watched too."""
        previous, self._app_running = self._app_running, running
        if previous == running or (previous is None and not running):
            return []
        return [("stock-app-opened" if running else "stock-app-closed", argument)]

    def code_app(self, running: bool, argument: str = "") -> Fired:
        """VS Code (code_watch.py) running or not; an editor already open at start counts."""
        previous, self._code_running = self._code_running, running
        if previous == running or (previous is None and not running):
            return []
        return [("code-app-opened" if running else "code-app-closed", argument)]

    def theme(self, light: bool) -> Fired:
        """Light or dark mode as read now; the first reading only sets the baseline."""
        previous, self._light = self._light, light
        if previous is None or previous == light:
            return []
        return [("theme-set", "light" if light else "dark")]

    def network(self, level: str) -> Fired:
        """Connectivity level as read now; the first reading only sets the baseline."""
        previous, self._network = self._network, level
        if previous is None or previous == level:
            return []
        return [("network-changed", level)]

    def device(self, added: bool, name: str, now: float) -> Fired:
        """One device arriving or leaving; the same one again within two seconds is the same plug."""
        event = "device-added" if added else "device-removed"
        last = self._devices.get((event, name))
        self._devices[(event, name)] = now
        if last is not None and now - last < DEVICE_REPEAT_SECONDS:
            return []
        return [(event, name)]
