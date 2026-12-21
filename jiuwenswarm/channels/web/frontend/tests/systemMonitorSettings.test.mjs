import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  eventEnabled,
  hasCustomText,
  notificationsOf,
  notificationEnabled,
  parseCatalog,
  parsePreferences,
  serializePreferences,
  withEvent,
  withNotification,
} from '../node_modules/.cache/system-monitor/systemMonitorPreferences.js';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');

test('missing or broken settings read as everything on', () => {
  for (const raw of [undefined, '', '{', '[]', 7]) {
    const preferences = parsePreferences(raw);
    assert.equal(eventEnabled(preferences, 'cpu-high'), true);
    assert.equal(notificationEnabled(preferences, 'unplugged'), true);
  }
});

test('a change keeps the rest and saves in the shape config.get returns', () => {
  const stored = '{"events":{"lock":false},"notifications":{"cpu_high":{"enabled":true,"text":{"zh":{"body":"CPU {percent}%"}}}}}';
  let preferences = parsePreferences(stored);
  preferences = withEvent(preferences, 'cpu-high', false);
  preferences = withNotification(preferences, 'unplugged', { enabled: false });
  const saved = parsePreferences(serializePreferences(preferences));
  assert.equal(eventEnabled(saved, 'lock'), false);
  assert.equal(eventEnabled(saved, 'cpu-high'), false);
  assert.equal(notificationEnabled(saved, 'unplugged'), false);
  assert.deepEqual(saved.notifications.cpu_high.text, { zh: { body: 'CPU {percent}%' } });
});

test('blank text is dropped, so it falls back to the default', () => {
  const preferences = withNotification(parsePreferences('{}'), 'unplugged', {
    text: { zh: { title: '  ', body: ' 拔电啦 ' }, en: { title: '' } },
  });
  assert.deepEqual(preferences.notifications.unplugged.text, { zh: { body: '拔电啦' } });
  assert.equal(hasCustomText(preferences, 'unplugged'), true);
  assert.equal(hasCustomText(withNotification(preferences, 'unplugged', { text: {} }), 'unplugged'), false);
});

test('the catalog keeps availability, placeholders and both defaults', () => {
  const catalog = parseCatalog(
    JSON.stringify({
      events: [
        { id: 'stock-watch', available: false, implemented: true },
        { id: 'stock-price-up', implemented: true, requires: 'stock-watch' },
        { id: 'lock', implemented: false },
        { id: '' },
      ],
      notifications: [
        { id: 'cpu_high', event: 'cpu-high', fields: [{ name: 'body', placeholders: ['percent'], default: { zh: '呼', en: 'Phew' } }] },
        { id: 'agent_messages', event: null, fields: [] },
      ],
    }),
  );
  assert.deepEqual(catalog.events, [
    { id: 'stock-watch', available: false, implemented: true, requires: null },
    // A price alert needs the stock watch: the page locks it while the watch is off.
    { id: 'stock-price-up', available: true, implemented: true, requires: 'stock-watch' },
    { id: 'lock', available: true, implemented: false, requires: null },
  ]);
  assert.deepEqual(catalog.notifications[0].fields[0], { name: 'body', placeholders: ['percent'], default: { zh: '呼', en: 'Phew' } });
  // Each popup is listed under its event; agent and hook messages stand alone.
  assert.deepEqual(notificationsOf(catalog, 'cpu-high').map((item) => item.id), ['cpu_high']);
  assert.deepEqual(notificationsOf(catalog, null).map((item) => item.id), ['agent_messages']);
});

test('every event and notification the backend lists has text in both languages', () => {
  const backend = read('../../../../desktop_events/preferences.py');
  const events = [...backend.matchAll(/EventToggle\("([a-z-]+)"/g)].map((match) => match[1]);
  const notifications = [...backend.matchAll(/Notification\("([a-z_]+)"/g)].map((match) => match[1]);
  assert.ok(events.length >= 10 && notifications.length >= 6, `${events} ${notifications}`);
  for (const lang of ['zh', 'en']) {
    const texts = JSON.parse(read(`../src/i18n/locales/${lang}.json`)).settingsPanel;
    assert.ok(texts.categories.systemMonitor);
    assert.equal(texts.fields.system_monitor_language, undefined, 'notifications follow 常规 > 语言');
    for (const id of events) assert.ok(texts.systemMonitor.events[id]?.title, `${lang} event ${id}`);
    for (const id of notifications) assert.ok(texts.systemMonitor.notifications[id]?.title, `${lang} notification ${id}`);
  }
});

test('the page is registered and the switch moved off Experimental', () => {
  const definition = read('../src/features/settings/registry/openSourceDefinition.ts');
  assert.match(definition, /systemMonitorModule,\n\s+experimentalModule/);
  assert.doesNotMatch(read('../src/features/settings/modules/experimental/definition.ts'), /system_control_enabled/);
  const page = read('../src/features/settings/modules/systemMonitor/definition.ts');
  assert.match(page, /key: 'system_control_enabled'/);
  assert.doesNotMatch(page, /system-monitor-notifications/, 'notifications sit under their events, not in a section of their own');
  assert.match(page, /id: 'system-monitor-events'[\s\S]*id: 'system-monitor-dev-events'/, '开发中事件 comes after 事件');
});
