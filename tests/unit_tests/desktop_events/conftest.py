# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared fixtures for the desktop events tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.desktop_events import events


@pytest.fixture(autouse=True)
def _own_language_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The notification language is the app's (config.yaml): never read or write the real one."""
    path = tmp_path / "config" / "config.yaml"
    monkeypatch.setattr(events, "language_config_file", lambda: path)
    return path
