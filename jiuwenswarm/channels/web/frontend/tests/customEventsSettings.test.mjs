import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  CUSTOM_EVENT_MAX_COOLDOWN,
  callSnippets,
  customEventError,
  emptyCustomEvent,
  normalizeName,
  parseCallInfo,
  parseCustomEvents,
  parseCustomRuns,
  placeholdersOf,
  renderTemplate,
  sampleFor,
  serializeCustomEvents,
  withCustomEvent,
  withoutCustomEvent,
} from '../node_modules/.cache/system-monitor/customEvents.js';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');
const BUILD = {
  ...emptyCustomEvent(),
  name: 'build-done',
  label: '构建完成',
  title: '构建完成：{{project}}',
  body: '{{project}} 用时 {{seconds}} 秒',
  sample: '{"project": "web", "seconds": 42}',
};

test('stored events read back, broken input reads as none', () => {
  for (const raw of [undefined, '', '[', '{}', 7]) assert.deepEqual(parseCustomEvents(raw), []);
  const parsed = parseCustomEvents(serializeCustomEvents([BUILD, { ...BUILD, name: '' }]));
  assert.deepEqual(parsed, [BUILD]); // an entry without a name is dropped
  const loose = parseCustomEvents('[{"name": "x", "action": "shell", "enabled": "no"}]')[0];
  assert.equal(loose.action, 'notify');
  assert.equal(loose.enabled, true);
  assert.equal(loose.cooldown_seconds, 10);
});

test('a draft is checked as the backend checks it', () => {
  assert.equal(customEventError(BUILD, []), '');
  assert.equal(customEventError({ ...BUILD, name: 'Build Done' }, []), 'name');
  assert.equal(customEventError({ ...BUILD, name: '' }, []), 'name');
  assert.equal(customEventError(BUILD, ['build-done']), 'nameTaken');
  assert.equal(customEventError({ ...BUILD, title: ' ' }, []), 'title');
  assert.equal(customEventError({ ...BUILD, action: 'agent', prompt: '' }, []), 'prompt');
  assert.equal(customEventError({ ...BUILD, cooldown_seconds: -1 }, []), 'cooldown');
  assert.equal(customEventError({ ...BUILD, cooldown_seconds: 1.5 }, []), 'cooldown');
  assert.equal(customEventError({ ...BUILD, cooldown_seconds: CUSTOM_EVENT_MAX_COOLDOWN + 1 }, []), 'cooldown');
  assert.equal(customEventError({ ...BUILD, cooldown_seconds: Number.NaN }, []), 'cooldown');
  assert.equal(customEventError({ ...BUILD, sample: '字'.repeat(3000) }, []), 'sample'); // 9000 bytes
  assert.equal(normalizeName(' custom-Build Done '), 'build-done');
});

test('the preview fills templates exactly like the backend', () => {
  const data = '{"project": "web", "seconds": 42, "tags": ["a"]}';
  assert.equal(renderTemplate('{{project}} {{ seconds }}s {{tags}}', data), 'web 42s ["a"]');
  assert.equal(renderTemplate('raw: {{argument}}', 'hello'), 'raw: hello');
  assert.equal(renderTemplate('{{project}} {{unknown}}', 'not json'), '{{project}} {{unknown}}');
  assert.deepEqual(placeholdersOf('{{project}}', '{{project}} {{seconds}} {{argument}}'), ['project', 'seconds', 'argument']);
  assert.equal(sampleFor(BUILD), BUILD.sample);
  assert.deepEqual(JSON.parse(sampleFor({ ...BUILD, sample: '' })), { project: '<project>', seconds: '<seconds>' });
});

test('the calling code uses the fixed launcher and quotes the data safely', () => {
  const mac = callSnippets({ launcher: '/Users/me/.jiuwenswarm/bin/jiuwenswarm-event', platform: 'darwin' }, 'build-done', `{"note": "it's"}`);
  assert.deepEqual(Object.keys(mac), ['shell', 'python', 'node']);
  assert.equal(mac.shell, `'/Users/me/.jiuwenswarm/bin/jiuwenswarm-event' 'build-done' '{"note": "it'"'"'s"}'`);
  assert.ok(mac.python.includes('subprocess.run(["/Users/me/.jiuwenswarm/bin/jiuwenswarm-event", "build-done", "{\\"note\\": \\"it\'s\\"}"]'));
  assert.ok(mac.node.includes('execFile("/Users/me/.jiuwenswarm/bin/jiuwenswarm-event", ["build-done","{\\"note\\": \\"it\'s\\"}"])'));
  const windows = callSnippets({ launcher: 'C:\\Users\\me\\.jiuwenswarm\\bin\\jiuwenswarm-event.cmd', platform: 'win32' }, 'x', '');
  assert.deepEqual(Object.keys(windows), ['powershell', 'python', 'node']);
  assert.equal(windows.powershell, `& 'C:\\Users\\me\\.jiuwenswarm\\bin\\jiuwenswarm-event.cmd' 'x'`);
  assert.deepEqual(parseCallInfo('{"launcher": "/l", "platform": "darwin"}'), { launcher: '/l', platform: 'darwin' });
  assert.deepEqual(parseCallInfo('oops'), { launcher: '', platform: '' });
});

test('runs and list edits', () => {
  const runs = parseCustomRuns('{"build-done": [{"time": "2026-12-22T10:00:00+08:00", "result": "done", "detail": "shown: x"}, 3]}');
  assert.equal(runs['build-done'].length, 1);
  assert.equal(runs['build-done'][0].result, 'done');
  assert.deepEqual(parseCustomRuns('[]'), {});
  const second = { ...BUILD, name: 'ci-failed' };
  const list = withCustomEvent([BUILD], second);
  assert.deepEqual(list.map((item) => item.name), ['build-done', 'ci-failed']);
  const edited = withCustomEvent(list, { ...BUILD, label: '新' }, 'build-done');
  assert.equal(edited[0].label, '新');
  assert.deepEqual(withoutCustomEvent(edited, 'build-done').map((item) => item.name), ['ci-failed']);
});

test('the frontend checks match the backend limits and every text exists in both languages', () => {
  const backend = read('../../../../desktop_events/custom_events.py');
  assert.ok(backend.includes('NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")'));
  assert.ok(backend.includes('LIMITS = {"label": 40, "description": 200, "title": 120, "body": 600, "prompt": 4000'));
  assert.ok(backend.includes('MAX_COOLDOWN = 3600') && backend.includes('MAX_EVENTS = 50'));
  const flatten = (value, prefix = '') =>
    Object.entries(value).flatMap(([key, item]) =>
      item && typeof item === 'object' ? flatten(item, `${prefix}${key}.`) : [`${prefix}${key}`]);
  const zh = JSON.parse(read('../src/i18n/locales/zh.json')).settingsPanel.systemMonitor.custom;
  const en = JSON.parse(read('../src/i18n/locales/en.json')).settingsPanel.systemMonitor.custom;
  assert.deepEqual(flatten(zh).sort(), flatten(en).sort());
  const component = read('../src/features/settings/modules/systemMonitor/CustomEventsSettings.tsx');
  for (const key of component.matchAll(/settingsPanel\.systemMonitor\.custom\.([A-Za-z.]+)'/g)) {
    assert.ok(flatten(zh).includes(key[1]), `missing text: ${key[1]}`);
  }
  // The page registers the section, and the config keys are in the settings contract.
  assert.ok(read('../src/features/settings/modules/systemMonitor/definition.ts').includes("id: 'system-monitor-custom-events'"));
  const contract = read('../src/features/settings/services/settingsContract.ts');
  assert.ok(contract.includes("'system_monitor_custom_events'") && contract.includes("'system_monitor_custom_test'"));
});

test('the form marks its required fields and gives every field a grey guide', () => {
  const source = read('../src/features/settings/modules/systemMonitor/CustomEventsSettings.tsx');
  const dialog = source.slice(source.indexOf('function CustomEventDialog'), source.indexOf('function CustomEventTestDialog'));
  const required = [...dialog.matchAll(/<Field required label=\{t\('settingsPanel\.systemMonitor\.custom\.fields\.(\w+)'\)/g)].map((m) => m[1]);
  assert.deepEqual(required, ['name', 'action', 'title', 'prompt', 'cooldown']);
  const fields = [...dialog.matchAll(/<Field[^>]*fields\.(\w+)'\)([^>]*)>/g)];
  assert.equal(fields.length, 9);
  for (const [, name, rest] of fields) {
    assert.ok(rest.includes('hint=') || name === 'action', `${name} has no hint`);
  }
  assert.match(dialog, /hints\.action/);
  for (const name of ['name', 'label', 'description', 'title', 'body', 'prompt', 'cooldown', 'sample']) {
    const input = dialog.slice(dialog.indexOf(`fields.${name}'`));
    const end = input.indexOf('</Field>');
    assert.match(input.slice(0, end), /placeholder=/, `${name} has no placeholder`);
  }
  for (const lang of ['zh', 'en']) {
    const custom = JSON.parse(read(`../src/i18n/locales/${lang}.json`)).settingsPanel.systemMonitor.custom;
    for (const key of ['name', 'label', 'description', 'action', 'notify', 'agent', 'title', 'body', 'prompt', 'cooldown', 'sample']) {
      assert.ok(custom.hints[key], `${lang} hints.${key}`);
    }
    for (const key of ['label', 'description', 'title', 'body', 'prompt', 'cooldown', 'sample']) {
      assert.ok(custom.placeholders[key], `${lang} placeholders.${key}`);
    }
    assert.ok(custom.required);
    assert.match(custom.dialogDescription, /\*/);
  }
});

test('field titles in the custom event form are black, hints stay grey', () => {
  const source = read('../src/features/settings/modules/systemMonitor/CustomEventsSettings.tsx');
  assert.match(source, /<span className="settings-custom-event__label">\s*\{label\}/);
  const css = read('../src/features/settings/modules/systemMonitor/SystemMonitorSettings.css');
  assert.match(css, /\.settings-custom-event__label \{\s*color: var\(--color-text-primary\);/);
  assert.match(css, /\.settings-system-monitor__hint \{[^}]*color: var\(--color-text-secondary\)/);
});
