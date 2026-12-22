# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Which events the listener acts on and which notifications it shows, with the user's own text.

The web settings page 系统监控 edits these; the listener reads them fresh for every event, so a
change applies without restarting it. They live in ``settings.json`` beside the notification
language and route:

```json
"events": {"cpu-high": false},
"notifications": {"unplugged": {"enabled": true, "text": {"zh": {"title": "拔电啦"}, "en": {}}}}
```

Anything missing means the built-in behaviour: implemented events on, events still in
development off, every notification on, and the i18n catalog's text. An event that is off fires nothing: no popup, no hooks, no agent prompt.
A notification that is off only hides that popup; its event still runs hooks and prompts.
"""

from __future__ import annotations

import json
import string
import sys
from dataclasses import dataclass

from jiuwenswarm.common.i18n import t
from jiuwenswarm.desktop_events import events

LANGUAGES = ("zh", "en")
TITLE_MAX = 120
BODY_MAX = 600
_BOTH = frozenset({"darwin", "win32"})


@dataclass(frozen=True)
class EventToggle:
    """One switch on the page; ``events`` are the event names it covers.

    ``implemented``: the product does something with it (a popup, an action). The others are
    detected but have no built-in behaviour yet; they are listed under 开发中事件 and are off
    until the user turns them on (for example after adding a hook or prompt). ``requires``: the
    switch whose work raises this event, so the page locks this one while that one is off.
    """

    id: str
    events: tuple[str, ...]
    implemented: bool
    platforms: frozenset[str] = _BOTH
    requires: str | None = None


# In the order the page lists them: the implemented ones first.
EVENT_TOGGLES: tuple[EventToggle, ...] = (
    EventToggle("power-changed", ("power-changed",), True),
    EventToggle("cpu-high", ("cpu-high",), True),
    # The 同花顺 watch: opening starts it, closing ends it (stocks.py).
    EventToggle("stock-watch", ("stock-app-opened", "stock-app-closed"), True, frozenset({"darwin"})),
    # Raised by that watch when a stock's change today reaches a new multiple of the threshold.
    EventToggle("stock-price-up", ("stock-price-up",), True, frozenset({"darwin"}), "stock-watch"),
    EventToggle("stock-price-down", ("stock-price-down",), True, frozenset({"darwin"}), "stock-watch"),
    # VS Code: while it is open its window is read and the code reviewed (code_watch.py).
    EventToggle("code-watch", ("code-app-opened", "code-app-closed"), True, frozenset({"darwin"})),
    EventToggle("battery-low", ("battery-low",), False),
    EventToggle("network-changed", ("network-changed",), False),
    EventToggle("theme-set", ("theme-set",), False),
    EventToggle("device", ("device-added", "device-removed"), False),
    EventToggle("lock", ("lock", "unlock"), False),
    EventToggle("sleep", ("suspend", "resume"), False),
    EventToggle("post-boot", ("post-boot",), False),
    EventToggle("post-update", ("post-update",), False),
)
_TOGGLES = {toggle.id: toggle for toggle in EVENT_TOGGLES}
_TOGGLE_OF_EVENT = {event: toggle.id for toggle in EVENT_TOGGLES for event in toggle.events}


@dataclass(frozen=True)
class Field:
    """One editable line of a notification; its default is the i18n catalog key."""

    name: str
    key: str
    placeholders: tuple[str, ...] = ()


@dataclass(frozen=True)
class Notification:
    """A built-in popup; ``event`` is the switch on the page it sits under (None: on its own)."""

    id: str
    event: str | None
    fields: tuple[Field, ...]
    platforms: frozenset[str] = _BOTH


# Built-in popups the user may switch off or reword, in page order. Interactive popups (the
# optimise form, the watchlist dialog, the screen-recording request) are not listed: turning
# them off would only break the step that needs them.
NOTIFICATIONS: tuple[Notification, ...] = (
    Notification("unplugged", "power-changed", (
        Field("title", "desktop_events.unplugged.title"),
        Field("body", "desktop_events.unplugged.body"),
    )),
    Notification("cpu_high", "cpu-high", (
        Field("title", "desktop_events.cpu_high.title"),
        Field("body", "desktop_events.cpu_high.lead", ("percent",)),
    )),
    Notification("stock_price_up", "stock-price-up", (
        Field("title", "desktop_events.stocks.up_title"),
        Field("body", "desktop_events.stocks.up_lead", ("threshold",)),
    ), frozenset({"darwin"})),
    Notification("stock_price_down", "stock-price-down", (
        Field("title", "desktop_events.stocks.down_title"),
        Field("body", "desktop_events.stocks.down_lead", ("threshold",)),
    ), frozenset({"darwin"})),
    Notification("stock_changed", "stock-watch", (
        Field("title", "desktop_events.stocks.changed_title"),
    ), frozenset({"darwin"})),
    Notification("stock_closed", "stock-watch", (
        Field("title", "desktop_events.stocks.closed_title"),
        Field("body", "desktop_events.stocks.closed_body"),
    ), frozenset({"darwin"})),
    Notification("code_error", "code-watch", (
        Field("title", "desktop_events.code.error_title"),
        Field("body", "desktop_events.code.error_lead"),
    ), frozenset({"darwin"})),
    # What the agent (power saving done, CPU optimised, the stock summary) and the user's own
    # hooks show with ``notify`` / ``stock-report``: their text is written by them.
    Notification("agent_messages", None, ()),
)
_NOTIFICATIONS = {notification.id: notification for notification in NOTIFICATIONS}


def _stored() -> tuple[dict, dict]:
    settings = events._read_settings()
    toggles = settings.get("events")
    notifications = settings.get("notifications")
    return (
        toggles if isinstance(toggles, dict) else {},
        notifications if isinstance(notifications, dict) else {},
    )


def _toggle_on(toggle: EventToggle, stored: dict) -> bool:
    """The user's choice, else on for an implemented event and off for one in development."""
    value = stored.get(toggle.id)
    return value if isinstance(value, bool) else toggle.implemented


def event_enabled(event: str) -> bool:
    """Whether the listener acts on ``event``; events not on the page (such as the ones popup
    buttons fire) are always on."""
    toggle_id = _TOGGLE_OF_EVENT.get(event)
    if toggle_id is None:
        return True
    return _toggle_on(_TOGGLES[toggle_id], _stored()[0])


def notification_enabled(notification_id: str) -> bool:
    entry = _stored()[1].get(notification_id)
    return not (isinstance(entry, dict) and entry.get("enabled") is False)


class _KeepUnknown(dict):
    """``{name}`` placeholders the text names but the caller has no value for stay as typed."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _fill(text: str, params: dict) -> str:
    try:
        return string.Formatter().vformat(text, (), _KeepUnknown(params))
    except (ValueError, IndexError, AttributeError):
        return text  # a stray brace in the user's text: show it as typed


def _custom(notification_id: str, field: str, language: str) -> str:
    entry = _stored()[1].get(notification_id)
    texts = entry.get("text") if isinstance(entry, dict) else None
    per_language = texts.get(language) if isinstance(texts, dict) else None
    value = per_language.get(field) if isinstance(per_language, dict) else None
    return value.strip() if isinstance(value, str) else ""


def custom_message(notification_id: str, field: str, language: str, **params: object) -> str:
    """Only the user's own text for this line, filled in; empty when they kept the default."""
    custom = _custom(notification_id, field, language)
    return _fill(custom, params) if custom else ""


def message(notification_id: str, field: str, language: str, **params: object) -> str:
    """The user's text for this line in ``language``, else the catalog's, with ``params`` filled in."""
    spec = next(item for item in _NOTIFICATIONS[notification_id].fields if item.name == field)
    custom = _custom(notification_id, field, language)
    if custom:
        return _fill(custom, params)
    return t(spec.key, language=language, **params)


def catalog(platform: str | None = None) -> dict:
    """What the page needs besides the user's choices: ids, availability, defaults, placeholders."""
    platform = platform or sys.platform
    return {
        "events": [
            {
                "id": toggle.id,
                "available": platform in toggle.platforms,
                "implemented": toggle.implemented,
                "requires": toggle.requires,
            }
            for toggle in EVENT_TOGGLES
        ],
        "notifications": [
            {
                "id": notification.id,
                "event": notification.event,
                "available": platform in notification.platforms,
                "fields": [
                    {
                        "name": field.name,
                        "placeholders": list(field.placeholders),
                        "default": {
                            language: t(field.key, language=language, **{name: "{" + name + "}" for name in field.placeholders})
                            for language in LANGUAGES
                        },
                    }
                    for field in notification.fields
                ],
            }
            for notification in NOTIFICATIONS
        ],
    }


def current() -> dict:
    """The user's choices in the shape the page saves: every switch, and only the text they typed."""
    toggles, notifications = _stored()
    result_notifications: dict[str, dict] = {}
    for notification in NOTIFICATIONS:
        entry = notifications.get(notification.id)
        entry = entry if isinstance(entry, dict) else {}
        text: dict[str, dict[str, str]] = {}
        for language in LANGUAGES:
            lines = {}
            for field in notification.fields:
                value = _custom(notification.id, field.name, language)
                if value:
                    lines[field.name] = value
            if lines:
                text[language] = lines
        result_notifications[notification.id] = {"enabled": entry.get("enabled") is not False, "text": text}
    return {
        "events": {toggle.id: _toggle_on(toggle, toggles) for toggle in EVENT_TOGGLES},
        "notifications": result_notifications,
    }


def _clean_text(notification: Notification, raw: object) -> dict[str, dict[str, str]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{notification.id}: text must be an object")
    limits = {"title": TITLE_MAX, "body": BODY_MAX}
    names = {field.name for field in notification.fields}
    text: dict[str, dict[str, str]] = {}
    for language, lines in raw.items():
        if language not in LANGUAGES:
            raise ValueError(f"{notification.id}: unsupported language {language!r}")
        if not isinstance(lines, dict):
            raise ValueError(f"{notification.id}: text.{language} must be an object")
        kept: dict[str, str] = {}
        for name, value in lines.items():
            if name not in names:
                raise ValueError(f"{notification.id}: no field {name!r}")
            if not isinstance(value, str):
                raise ValueError(f"{notification.id}: {name} must be text")
            value = value.strip()
            if len(value) > limits[name]:
                raise ValueError(f"{notification.id}: {name} is longer than {limits[name]} characters")
            if value:
                kept[name] = value
        if kept:
            text[language] = kept
    return text


def apply(document: dict) -> dict:
    """Store the page's choices; returns them as :func:`current` reads them back.

    ``document`` has the shape :func:`current` returns. Ids it leaves out keep their stored
    value; empty text means the default again.

    Raises:
        ValueError: an unknown id or language, a value of the wrong type, or text too long.
    """
    if not isinstance(document, dict):
        raise ValueError("the system monitoring settings must be an object")
    settings = events._read_settings()
    toggles = dict(settings.get("events") or {}) if isinstance(settings.get("events"), dict) else {}
    stored = settings.get("notifications")
    notifications = dict(stored) if isinstance(stored, dict) else {}
    known_events = {toggle.id for toggle in EVENT_TOGGLES}
    for toggle_id, value in (document.get("events") or {}).items():
        if toggle_id not in known_events:
            raise ValueError(f"unknown event {toggle_id!r}")
        if not isinstance(value, bool):
            raise ValueError(f"event {toggle_id!r} must be true or false")
        toggles[toggle_id] = value
    for notification_id, entry in (document.get("notifications") or {}).items():
        notification = _NOTIFICATIONS.get(notification_id)
        if notification is None:
            raise ValueError(f"unknown notification {notification_id!r}")
        if not isinstance(entry, dict):
            raise ValueError(f"notification {notification_id!r} must be an object")
        enabled = entry.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError(f"notification {notification_id!r}: enabled must be true or false")
        notifications[notification_id] = {"enabled": enabled, "text": _clean_text(notification, entry.get("text"))}
    settings["events"] = toggles
    settings["notifications"] = notifications
    events.write_settings(settings)
    events.log_line("settings: system monitoring events and notifications updated")
    return current()


def current_text() -> str:
    """:func:`current` as JSON, for the settings panel, which carries every value as text."""
    return json.dumps(current(), ensure_ascii=False, separators=(",", ":"))


def catalog_text() -> str:
    return json.dumps(catalog(), ensure_ascii=False, separators=(",", ":"))


def apply_text(raw: object) -> None:
    """What ``config.set`` passes on: the page's JSON text (or an already parsed object).

    Raises:
        ValueError: not JSON, or :func:`apply` refused it.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as error:
            raise ValueError(f"the system monitoring settings are not valid JSON: {error}") from error
    apply(raw)
