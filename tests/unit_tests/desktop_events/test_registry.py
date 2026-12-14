# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Registering a custom desktop event source."""

from __future__ import annotations

import pytest

from jiuwenswarm.desktop_events import registry


class _FakeSource:
    def __init__(self, name: str, platforms: frozenset[str]) -> None:
        self.name = name
        self.platforms = platforms
        self.started_with: object | None = None
        self.stopped = False

    def start(self, emit) -> None:
        self.started_with = emit

    def stop(self) -> None:
        self.stopped = True


@pytest.fixture(autouse=True)
def _clean_registry():
    registry._sources.clear()
    yield
    registry._sources.clear()


def test_sources_for_filters_by_platform_and_keeps_registration_order() -> None:
    win = _FakeSource("win-only", frozenset({"win32"}))
    both = _FakeSource("both", frozenset({"win32", "darwin"}))
    mac = _FakeSource("mac-only", frozenset({"darwin"}))
    registry.register_source(win)
    registry.register_source(both)
    registry.register_source(mac)

    assert registry.sources_for("win32") == [win, both]
    assert registry.sources_for("darwin") == [both, mac]
    assert registry.sources_for("linux") == []


def test_register_source_rejects_a_duplicate_name() -> None:
    registry.register_source(_FakeSource("dup", frozenset({"win32"})))
    with pytest.raises(ValueError, match="dup"):
        registry.register_source(_FakeSource("dup", frozenset({"darwin"})))


def test_unregister_source_is_a_no_op_for_an_unknown_name() -> None:
    registry.register_source(_FakeSource("known", frozenset({"win32"})))
    registry.unregister_source("unknown")
    assert len(registry.sources_for("win32")) == 1

    registry.unregister_source("known")
    assert registry.sources_for("win32") == []
