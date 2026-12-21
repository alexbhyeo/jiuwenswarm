// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

// The 系统监控 page's data: which desktop events the listener acts on, which built-in
// notifications it shows, and the user's own notification text. The backend
// (desktop_events/preferences.py) owns the rules and the defaults; config.get carries the
// user's choices as `system_monitor_preferences` and what to list as `system_monitor_catalog`,
// both JSON text. Saving sends the whole `system_monitor_preferences` document back.

export const SYSTEM_MONITOR_LANGUAGES = ['zh', 'en'] as const;
export type SystemMonitorLanguage = (typeof SYSTEM_MONITOR_LANGUAGES)[number];

/** Text the user typed, per language and line (`title` / `body`); a missing line keeps the default. */
export type NotificationText = Partial<Record<SystemMonitorLanguage, Record<string, string>>>;

export type SystemMonitorPreferences = {
  events: Record<string, boolean>;
  notifications: Record<string, { enabled: boolean; text: NotificationText }>;
};

export type CatalogField = {
  name: string;
  placeholders: string[];
  default: Record<SystemMonitorLanguage, string>;
};

export type SystemMonitorCatalog = {
  /**
   * `implemented`: the product acts on it; the rest are listed under 开发中事件 and start off.
   * `requires`: the event whose work raises this one (the price alerts need the stock watch).
   */
  events: { id: string; available: boolean; implemented: boolean; requires: string | null }[];
  /** `event`: the event switch the popup sits under on the page; null for a popup of its own. */
  notifications: { id: string; event: string | null; available: boolean; fields: CatalogField[] }[];
};

function parseJson(raw: unknown): unknown {
  if (typeof raw !== 'string') return raw;
  try {
    return JSON.parse(raw);
  } catch {
    return undefined;
  }
}

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

export function cleanText(raw: unknown): NotificationText {
  const text: NotificationText = {};
  if (!isObject(raw)) return text;
  for (const language of SYSTEM_MONITOR_LANGUAGES) {
    const lines = raw[language];
    if (!isObject(lines)) continue;
    const kept: Record<string, string> = {};
    for (const [name, value] of Object.entries(lines)) {
      if (typeof value === 'string' && value.trim()) kept[name] = value.trim();
    }
    if (Object.keys(kept).length) text[language] = kept;
  }
  return text;
}

/** The stored choices; anything missing or malformed reads as the built-in default (on). */
export function parsePreferences(raw: unknown): SystemMonitorPreferences {
  const value = parseJson(raw);
  const result: SystemMonitorPreferences = { events: {}, notifications: {} };
  if (!isObject(value)) return result;
  if (isObject(value.events)) {
    for (const [id, enabled] of Object.entries(value.events)) result.events[id] = enabled !== false;
  }
  if (isObject(value.notifications)) {
    for (const [id, entry] of Object.entries(value.notifications)) {
      if (!isObject(entry)) continue;
      result.notifications[id] = { enabled: entry.enabled !== false, text: cleanText(entry.text) };
    }
  }
  return result;
}

export function parseCatalog(raw: unknown): SystemMonitorCatalog {
  const value = parseJson(raw);
  if (!isObject(value)) return { events: [], notifications: [] };
  const events = Array.isArray(value.events)
    ? value.events.filter(isObject).map((item) => ({
        id: String(item.id ?? ''),
        available: item.available !== false,
        implemented: item.implemented !== false,
        requires: typeof item.requires === 'string' && item.requires ? item.requires : null,
      }))
    : [];
  const notifications = Array.isArray(value.notifications)
    ? value.notifications.filter(isObject).map((item) => ({
        id: String(item.id ?? ''),
        event: typeof item.event === 'string' && item.event ? item.event : null,
        available: item.available !== false,
        fields: Array.isArray(item.fields)
          ? item.fields.filter(isObject).map((field) => {
              const defaults = isObject(field.default) ? field.default : {};
              return {
                name: String(field.name ?? ''),
                placeholders: Array.isArray(field.placeholders) ? field.placeholders.map(String) : [],
                default: { zh: String(defaults.zh ?? ''), en: String(defaults.en ?? '') },
              };
            })
          : [],
      }))
    : [];
  return { events: events.filter((item) => item.id), notifications: notifications.filter((item) => item.id) };
}

export const eventEnabled = (preferences: SystemMonitorPreferences, id: string): boolean =>
  preferences.events[id] !== false;

export const notificationEnabled = (preferences: SystemMonitorPreferences, id: string): boolean =>
  preferences.notifications[id]?.enabled !== false;

export const notificationText = (preferences: SystemMonitorPreferences, id: string): NotificationText =>
  preferences.notifications[id]?.text ?? {};

export const hasCustomText = (preferences: SystemMonitorPreferences, id: string): boolean =>
  Object.keys(notificationText(preferences, id)).length > 0;

export function withEvent(preferences: SystemMonitorPreferences, id: string, enabled: boolean): SystemMonitorPreferences {
  return { ...preferences, events: { ...preferences.events, [id]: enabled } };
}

export function withNotification(
  preferences: SystemMonitorPreferences,
  id: string,
  patch: { enabled?: boolean; text?: NotificationText },
): SystemMonitorPreferences {
  const current = { enabled: notificationEnabled(preferences, id), text: notificationText(preferences, id) };
  const next = {
    enabled: patch.enabled ?? current.enabled,
    text: patch.text === undefined ? current.text : cleanText(patch.text),
  };
  return { ...preferences, notifications: { ...preferences.notifications, [id]: next } };
}

export function serializePreferences(preferences: SystemMonitorPreferences): string {
  return JSON.stringify(preferences);
}

/** The popups listed under ``eventId`` (or, with null, the ones that stand alone), in catalog order. */
export function notificationsOf(catalog: SystemMonitorCatalog, eventId: string | null): SystemMonitorCatalog['notifications'] {
  return catalog.notifications.filter((item) => item.event === eventId);
}
