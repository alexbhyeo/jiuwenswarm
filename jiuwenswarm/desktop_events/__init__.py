# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Desktop events: run the user's hooks and a JiuwenSwarm prompt when the OS raises an event.

This is the counterpart of Omarchy's ``omarchy-hook`` and ``omarchy-agent-event``. An event
such as ``post-boot`` or ``battery-low`` runs every script in
``<profile>/desktop_events/hooks/<event>.d/`` and, when
``<profile>/desktop_events/agent-events/<event>.md`` exists, one headless JiuwenSwarm turn
with that prompt in the background.

On Windows a hidden-window listener raises the events itself and Task Scheduler covers sign-in
and Windows Update; on macOS a run-loop listener does the same and two LaunchAgents cover
login and software updates. Commands such as an update or font command raise their own events with
``jiuwenswarm-events fire``.
"""
