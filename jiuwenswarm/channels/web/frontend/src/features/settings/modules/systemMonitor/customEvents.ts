// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * Custom desktop events on the 系统监控 page: the definitions (desktop_events/custom_events.py),
 * their checks, the message preview and the code apps call them with. Pure functions, so the
 * page and the tests share them.
 */

export const CUSTOM_EVENT_PREFIX = 'custom-';
export const CUSTOM_EVENT_ACTIONS = ['notify', 'agent'] as const;
export type CustomEventAction = (typeof CUSTOM_EVENT_ACTIONS)[number];
export const CUSTOM_EVENT_LIMITS = { label: 40, description: 200, title: 120, body: 600, prompt: 4000, sample: 8192 };
export const CUSTOM_EVENT_MAX = 50;
export const CUSTOM_EVENT_DEFAULT_COOLDOWN = 10;
export const CUSTOM_EVENT_MAX_COOLDOWN = 3600;
const NAME_PATTERN = /^[a-z0-9][a-z0-9-]{0,39}$/;
const PLACEHOLDER = /\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}/g;

export interface CustomEventDefinition {
  name: string;
  label: string;
  description: string;
  enabled: boolean;
  action: CustomEventAction;
  title: string;
  body: string;
  prompt: string;
  cooldown_seconds: number;
  sample: string;
}

export interface CustomEventRun {
  time: string;
  event: string;
  data: string;
  result: string;
  detail: string;
}

export interface CustomEventCallInfo {
  launcher: string;
  platform: string;
}

function parseJson(raw: unknown): unknown {
  if (typeof raw !== 'string') return raw;
  try {
    return JSON.parse(raw);
  } catch {
    return undefined;
  }
}

const text = (value: unknown) => (typeof value === 'string' ? value : '');

export function emptyCustomEvent(): CustomEventDefinition {
  return {
    name: '',
    label: '',
    description: '',
    enabled: true,
    action: 'notify',
    title: '',
    body: '',
    prompt: '',
    cooldown_seconds: CUSTOM_EVENT_DEFAULT_COOLDOWN,
    sample: '',
  };
}

export function parseCustomEvents(raw: unknown): CustomEventDefinition[] {
  const value = parseJson(raw);
  if (!Array.isArray(value)) return [];
  return value
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((item) => ({
      name: text(item.name),
      label: text(item.label),
      description: text(item.description),
      enabled: item.enabled !== false,
      action: (item.action === 'agent' ? 'agent' : 'notify') as CustomEventAction,
      title: text(item.title),
      body: text(item.body),
      prompt: text(item.prompt),
      cooldown_seconds:
        typeof item.cooldown_seconds === 'number' ? item.cooldown_seconds : CUSTOM_EVENT_DEFAULT_COOLDOWN,
      sample: text(item.sample),
    }))
    .filter((item) => item.name);
}

export function serializeCustomEvents(items: readonly CustomEventDefinition[]): string {
  return JSON.stringify(items);
}

export function parseCustomRuns(raw: unknown): Record<string, CustomEventRun[]> {
  const value = parseJson(raw);
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  return Object.fromEntries(
    Object.entries(value as Record<string, unknown>).map(([name, runs]) => [
      name,
      (Array.isArray(runs) ? runs : [])
        .filter((run): run is Record<string, unknown> => Boolean(run) && typeof run === 'object')
        .map((run) => ({
          time: text(run.time),
          event: text(run.event),
          data: text(run.data),
          result: text(run.result),
          detail: text(run.detail),
        })),
    ]),
  );
}

export function parseCallInfo(raw: unknown): CustomEventCallInfo {
  const value = parseJson(raw);
  const item = value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
  return { launcher: text(item.launcher), platform: text(item.platform) };
}

/** What is wrong with a draft, as an i18n key suffix (settingsPanel.systemMonitor.custom.errors.*); '' when fine. */
export function customEventError(draft: CustomEventDefinition, otherNames: readonly string[]): string {
  if (!NAME_PATTERN.test(draft.name)) return 'name';
  if (otherNames.includes(draft.name)) return 'nameTaken';
  if (draft.action === 'notify' && !draft.title.trim()) return 'title';
  if (draft.action === 'agent' && !draft.prompt.trim()) return 'prompt';
  const cooldown = draft.cooldown_seconds;
  if (!Number.isInteger(cooldown) || cooldown < 0 || cooldown > CUSTOM_EVENT_MAX_COOLDOWN) return 'cooldown';
  if (new TextEncoder().encode(draft.sample).length > CUSTOM_EVENT_LIMITS.sample) return 'sample';
  return '';
}

/** A name typed with the prefix, spaces or capitals, as the backend stores it. */
export function normalizeName(name: string): string {
  const trimmed = name.trim().toLowerCase().replace(/\s+/g, '-');
  return trimmed.startsWith(CUSTOM_EVENT_PREFIX) ? trimmed.slice(CUSTOM_EVENT_PREFIX.length) : trimmed;
}

/** The top-level fields of JSON object data, as text (strings as they are, the rest as JSON). */
export function fieldsOf(data: string): Record<string, string> {
  try {
    const parsed: unknown = JSON.parse(data);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    return Object.fromEntries(
      Object.entries(parsed as Record<string, unknown>).map(([key, value]) => [
        key,
        typeof value === 'string' ? value : JSON.stringify(value),
      ]),
    );
  } catch {
    return {};
  }
}

/** The template with {{argument}} and {{field}} filled in, as the backend does; unknown ones stay. */
export function renderTemplate(template: string, data: string): string {
  const values: Record<string, string> = { ...fieldsOf(data), argument: data };
  return template.replace(PLACEHOLDER, (match, name: string) => (name in values ? values[name] : match));
}

export function placeholdersOf(...templates: string[]): string[] {
  const seen: string[] = [];
  for (const template of templates) {
    for (const match of template.matchAll(PLACEHOLDER)) {
      if (!seen.includes(match[1])) seen.push(match[1]);
    }
  }
  return seen;
}

/** Sample data with every field the templates use, for a new event or an empty sample. */
export function sampleFor(draft: CustomEventDefinition): string {
  if (draft.sample.trim()) return draft.sample;
  const names = placeholdersOf(draft.title, draft.body, draft.prompt).filter((name) => name !== 'argument');
  if (!names.length) return '';
  return JSON.stringify(Object.fromEntries(names.map((name) => [name, `<${name}>`])));
}

const shellQuote = (value: string) => `'${value.replace(/'/g, `'"'"'`)}'`;
const powershellQuote = (value: string) => `'${value.replace(/'/g, "''")}'`;

/** The code an app fires the event with, per language, using the fixed launcher (D-08). */
export function callSnippets(info: CustomEventCallInfo, name: string, data: string): Record<string, string> {
  const launcher = info.launcher || '~/.jiuwenswarm/bin/jiuwenswarm-event';
  const args = data ? [name, data] : [name];
  if (info.platform === 'win32') {
    return {
      powershell: `& ${powershellQuote(launcher)} ${args.map(powershellQuote).join(' ')}`,
      python: `import subprocess\nsubprocess.run([${JSON.stringify(launcher)}, ${args.map((arg) => JSON.stringify(arg)).join(', ')}], check=False)`,
      node: `const { execFile } = require("child_process");\nexecFile(${JSON.stringify(launcher)}, ${JSON.stringify(args)}, { shell: true });`,
    };
  }
  return {
    shell: `${shellQuote(launcher)} ${args.map(shellQuote).join(' ')}`,
    python: `import subprocess\nsubprocess.run([${JSON.stringify(launcher)}, ${args.map((arg) => JSON.stringify(arg)).join(', ')}], check=False)`,
    node: `const { execFile } = require("child_process");\nexecFile(${JSON.stringify(launcher)}, ${JSON.stringify(args)});`,
  };
}

/** Replace (or add, when new) one event in the list, keeping the order. */
export function withCustomEvent(
  items: readonly CustomEventDefinition[],
  next: CustomEventDefinition,
  previousName?: string,
): CustomEventDefinition[] {
  const index = items.findIndex((item) => item.name === (previousName ?? next.name));
  if (index < 0) return [...items, next];
  return items.map((item, position) => (position === index ? next : item));
}

export function withoutCustomEvent(items: readonly CustomEventDefinition[], name: string): CustomEventDefinition[] {
  return items.filter((item) => item.name !== name);
}
