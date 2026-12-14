# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Registering your own desktop event source, hosted inside the existing listener.

``events.fire()`` already accepts any event name: hooks and the agent prompt resolve by
name, not from a fixed list. What is missing is a way to turn your own signal -- a file
watch, a poll against some SDK, a timer -- into a ``fire_in_background`` call without
writing and registering your own long-running process. A registered :class:`EventSource`
is started once the platform listener's native window (Windows) or run loop (macOS) exists,
on its own thread, and stopped when the listener shuts down.

This is a poll/callback surface, not a native-message hook: a source owns its own thread,
timer, or callback and decides for itself when a real event happened (the same job
``EventTracker`` does for the built-in sources). It cannot subscribe to a new raw Windows
message or macOS notification kind -- that still means changing ``windows.py``/``macos.py``
directly, the same as today.

Firing an event (through ``emit``) and showing something on screen are separate concerns:
``emit`` runs the event's hooks and, if one exists, its JiuwenSwarm prompt -- neither of
which is visible to the user by itself. To put up a native OS notification the moment your
source decides something happened, call :func:`jiuwenswarm.desktop_events.events.notify`
from inside ``start()`` (or anywhere else), independently of whether you also call ``emit``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

EmitFn = Callable[[str, str], None]


class EventSource(Protocol):
    """One pluggable origin of desktop events.

    Attributes:
        name: Stable identifier; only used for registration conflicts and log lines.
        platforms: The ``sys.platform`` values this source supports, e.g. ``{"win32"}``.
    """

    name: str
    platforms: frozenset[str]

    def start(self, emit: EmitFn) -> None:
        """Start watching for events; called once the listener is up.

        Call ``emit(event, argument)`` whenever this source decides a real event
        happened. Raising here is caught by the listener and logged; it does not stop
        the listener or any other source.
        """
        ...

    def stop(self) -> None:
        """Release whatever ``start`` set up. Called once, when the listener shuts down.

        On Windows this always runs before the listener process exits. On macOS the
        listener is normally ended with ``SIGTERM``, which this process never sees in
        Python, so ``stop`` is best-effort there: it only runs when the listener's run
        loop is stopped from inside the process itself (as the unit tests do), the same
        caveat that already applies to every built-in macOS source's own cleanup.
        """
        ...


_sources: list[EventSource] = []


def register_source(source: EventSource) -> None:
    """Register ``source``.

    Raises:
        ValueError: ``source.name`` is already registered.
    """
    if any(existing.name == source.name for existing in _sources):
        raise ValueError(f"event source already registered: {source.name}")
    _sources.append(source)


def unregister_source(name: str) -> None:
    """Remove a registered source by name; a no-op if nothing is registered under it."""
    _sources[:] = [source for source in _sources if source.name != name]


def sources_for(platform: str) -> list[EventSource]:
    """Registered sources that support ``platform`` (a ``sys.platform`` value), in registration order."""
    return [source for source in _sources if platform in source.platforms]
