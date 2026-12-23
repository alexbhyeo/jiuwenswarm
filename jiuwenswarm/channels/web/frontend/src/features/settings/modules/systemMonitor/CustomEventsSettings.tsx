// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useMemo, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Button, EmptyState, Input, RadioGroup, Switch, Tabs, Tag, Textarea, toast } from '../../../../components/ui';
import type { TagVariant } from '../../../../components/ui';
import { FormDialog } from '../../../../components/form';
import { SettingRow } from '../../components';
import type { SettingsCustomItemProps } from '../../registry/types';
import { formatSettingsSaveError } from '../../services/settingsSaveFeedback';
import { useSettingsSource } from '../../services/SettingsSourceProvider';
import {
  CUSTOM_EVENT_LIMITS,
  CUSTOM_EVENT_MAX,
  CUSTOM_EVENT_MAX_COOLDOWN,
  CUSTOM_EVENT_PREFIX,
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
  type CustomEventDefinition,
} from './customEvents';
import './SystemMonitorSettings.css';

const EVENTS_KEY = 'system_monitor_custom_events';
// Template syntax shown in the text: passed as values, as i18next reads {{...}} in its strings.
const TOKENS = {
  fieldToken: '{{field}}',
  argumentToken: '{{argument}}',
  project: '{{project}}',
  seconds: '{{seconds}}',
  log: '{{log}}',
};
const TEST_KEY = 'system_monitor_custom_test';
const RESULT_TAGS: Record<string, TagVariant> = {
  done: 'success',
  finished: 'success',
  started: 'info',
  running: 'info',
  throttled: 'warning',
  rejected: 'neutral',
  invalid: 'danger',
  failed: 'danger',
};

/** The custom events, their runs and how to call them, from config.get; saves send the whole list. */
function useCustomEvents() {
  const { t } = useTranslation();
  const source = useSettingsSource();
  const items = useMemo(() => parseCustomEvents(source.values[EVENTS_KEY]), [source.values]);
  const runs = useMemo(() => parseCustomRuns(source.values.system_monitor_custom_runs), [source.values]);
  const call = useMemo(() => parseCallInfo(source.values.system_monitor_custom_call), [source.values]);
  const saving = source.savingKeys.has(EVENTS_KEY) || source.savingKeys.has(TEST_KEY);
  const [error, setError] = useState('');

  async function run(updates: Record<string, string>, operation: string, optimistic: boolean): Promise<boolean> {
    setError('');
    try {
      await source.save(updates, operation, { optimistic });
      return true;
    } catch (saveError) {
      setError(formatSettingsSaveError(saveError instanceof Error ? saveError.message : String(saveError), t));
      return false;
    }
  }
  const save = (next: CustomEventDefinition[], operation: string) =>
    run({ [EVENTS_KEY]: serializeCustomEvents(next) }, operation, true);
  // Fired in the background by the backend; its run appears once the values are read again.
  const test = async (name: string, data: string) => {
    const sent = await run({ [TEST_KEY]: JSON.stringify({ name, data }) }, `system-monitor-custom-test-${name}`, false);
    if (sent) {
      window.setTimeout(() => void source.reload?.(), 2500);
      window.setTimeout(() => void source.reload?.(), 12000);
    }
    return sent;
  };
  return { items, runs, call, saving, error, save, test, reload: () => source.reload?.() };
}

/** 自定义事件: the user's own events, fired by their apps, each with a bee message or an agent prompt. */
export function SystemMonitorCustomEvents({ disabled }: SettingsCustomItemProps) {
  const { t } = useTranslation();
  const monitor = useCustomEvents();
  const { items, runs, call, saving, error } = monitor;
  const [editing, setEditing] = useState<{ draft: CustomEventDefinition; existing: boolean } | null>(null);
  const [testing, setTesting] = useState<CustomEventDefinition | null>(null);
  const [history, setHistory] = useState<string | null>(null);
  const locked = disabled || saving;

  const toggle = (item: CustomEventDefinition, enabled: boolean) =>
    void monitor.save(withCustomEvent(items, { ...item, enabled }), `system-monitor-custom-toggle-${item.name}`);

  return (
    <>
      <SettingRow
        title={t('settingsPanel.systemMonitor.custom.callTitle')}
        description={
          call.launcher
            ? t('settingsPanel.systemMonitor.custom.callDescription', { launcher: call.launcher })
            : t('settingsPanel.systemMonitor.custom.callUnavailable')
        }
      >
        <Button
          size="sm"
          variant="primary"
          disabled={locked || items.length >= CUSTOM_EVENT_MAX}
          onClick={() => setEditing({ draft: emptyCustomEvent(), existing: false })}
          data-testid="settings-custom-event-add"
        >
          {t('settingsPanel.systemMonitor.custom.add')}
        </Button>
      </SettingRow>
      {items.length === 0 ? (
        <EmptyState id="settings-custom-events-empty" text={t('settingsPanel.systemMonitor.custom.empty')} />
      ) : null}
      {items.map((item) => (
        <SettingRow
          key={item.name}
          title={item.label || item.name}
          meta={
            <Tag variant={item.action === 'agent' ? 'info' : 'neutral'} data-testid="settings-custom-event-action">
              {t(`settingsPanel.systemMonitor.custom.actions.${item.action}`)}
            </Tag>
          }
          description={[item.description, `${CUSTOM_EVENT_PREFIX}${item.name}`].filter(Boolean).join(' · ')}
        >
          <div className="settings-system-monitor__controls" data-testid="settings-custom-event" data-variant={item.name}>
            <Button
              size="sm"
              disabled={locked || !item.enabled}
              onClick={() => setTesting(item)}
              data-testid="settings-custom-event-test"
              data-variant={item.name}
            >
              {t('settingsPanel.systemMonitor.custom.test')}
            </Button>
            <Button
              size="sm"
              variant="quiet"
              disabled={disabled}
              onClick={() => setHistory(item.name)}
              data-testid="settings-custom-event-runs"
              data-variant={item.name}
            >
              {t('settingsPanel.systemMonitor.custom.runs', { count: runs[item.name]?.length ?? 0 })}
            </Button>
            <Button
              size="sm"
              disabled={locked}
              onClick={() => setEditing({ draft: item, existing: true })}
              data-testid="settings-custom-event-edit"
              data-variant={item.name}
            >
              {t('settingsPanel.systemMonitor.custom.edit')}
            </Button>
            <Switch
              aria-label={item.label || item.name}
              data-testid="settings-custom-event-switch"
              data-variant={item.name}
              checked={item.enabled}
              disabled={locked}
              onChange={(next) => toggle(item, next)}
            />
          </div>
        </SettingRow>
      ))}
      {error ? (
        <div className="settings-page__error" role="alert" data-testid="settings-custom-event-error">
          {error}
        </div>
      ) : null}
      {editing ? (
        <CustomEventDialog
          initial={editing.draft}
          existing={editing.existing}
          otherNames={items.map((item) => item.name).filter((name) => !editing.existing || name !== editing.draft.name)}
          saving={saving}
          onCancel={() => setEditing(null)}
          onDelete={async () => {
            if (await monitor.save(withoutCustomEvent(items, editing.draft.name), `system-monitor-custom-delete-${editing.draft.name}`))
              setEditing(null);
          }}
          onSave={async (draft) => {
            const next = withCustomEvent(items, draft, editing.existing ? editing.draft.name : undefined);
            if (await monitor.save(next, `system-monitor-custom-save-${draft.name}`)) setEditing(null);
          }}
        />
      ) : null}
      {testing ? (
        <CustomEventTestDialog
          item={testing}
          call={call}
          saving={saving}
          onCancel={() => setTesting(null)}
          onFire={async (data) => {
            if (await monitor.test(testing.name, data)) {
              const name = testing.name;
              setTesting(null);
              toast.open({
                content: t('settingsPanel.systemMonitor.custom.fired', { name: testing.label || name }),
                variant: 'success',
                actions: [{ label: t('settingsPanel.systemMonitor.custom.viewRuns'), onClick: () => setHistory(name) }],
                duration: 6,
              });
            }
          }}
        />
      ) : null}
      {history ? (
        <CustomEventRunsDialog
          name={history}
          label={items.find((item) => item.name === history)?.label || history}
          runs={runs[history] ?? []}
          onRefresh={() => void monitor.reload()}
          onClose={() => setHistory(null)}
        />
      ) : null}
    </>
  );
}

function Field({
  label,
  hint,
  required = false,
  children,
}: {
  label: string;
  hint?: string;
  required?: boolean;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  return (
    <label className="settings-system-monitor__field">
      <span className="settings-custom-event__label">
        {label}
        {required ? (
          <span className="settings-custom-event__required" title={t('settingsPanel.systemMonitor.custom.required')} data-testid="settings-custom-event-required">
            {' *'}
          </span>
        ) : null}
      </span>
      {children}
      {hint ? <small className="settings-system-monitor__hint">{hint}</small> : null}
    </label>
  );
}

/** What the bee would show (or what the agent is asked) with the given data. */
function MessagePreview({ draft, data }: { draft: CustomEventDefinition; data: string }) {
  const { t } = useTranslation();
  return (
    <div className="settings-custom-event__preview" data-testid="settings-custom-event-preview">
      <span className="settings-custom-event__preview-label">
        {t(draft.action === 'agent' ? 'settingsPanel.systemMonitor.custom.previewAgent' : 'settingsPanel.systemMonitor.custom.previewNotify')}
      </span>
      {draft.action === 'agent' ? (
        <p data-testid="settings-custom-event-preview-prompt">{renderTemplate(draft.prompt, data) || '—'}</p>
      ) : (
        <>
          <strong data-testid="settings-custom-event-preview-title">{renderTemplate(draft.title, data) || '—'}</strong>
          {draft.body ? <p data-testid="settings-custom-event-preview-body">{renderTemplate(draft.body, data)}</p> : null}
        </>
      )}
    </div>
  );
}

function CustomEventDialog({
  initial,
  existing,
  otherNames,
  saving,
  onCancel,
  onDelete,
  onSave,
}: {
  initial: CustomEventDefinition;
  existing: boolean;
  otherNames: readonly string[];
  saving: boolean;
  onCancel: () => void;
  onDelete: () => Promise<void>;
  onSave: (draft: CustomEventDefinition) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<CustomEventDefinition>(initial);
  const [cooldown, setCooldown] = useState(String(initial.cooldown_seconds));
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [touched, setTouched] = useState(false);
  const update = (changes: Partial<CustomEventDefinition>) => setDraft((current) => ({ ...current, ...changes }));
  const candidate = { ...draft, cooldown_seconds: cooldown.trim() === '' ? Number.NaN : Number(cooldown) };
  const problem = customEventError(candidate, otherNames);
  const names = placeholdersOf(draft.title, draft.body, draft.prompt);
  const preview = sampleFor(draft);
  const field = (name: string) => ({ 'data-testid': 'settings-custom-event-field', 'data-variant': name });
  return (
    <FormDialog
      open
      title={t(existing ? 'settingsPanel.systemMonitor.custom.editTitle' : 'settingsPanel.systemMonitor.custom.addTitle')}
      description={t('settingsPanel.systemMonitor.custom.dialogDescription', TOKENS)}
      submitting={saving}
      confirmDisabled={saving}
      confirmLabel={t('common.save')}
      cancelLabel={t('common.cancel')}
      dialogClassName="settings-model-dialog"
      testIdPrefix="settings-custom-event-dialog"
      secondaryAction={
        existing ? (
          <Button
            size="sm"
            variant={confirmingDelete ? 'danger' : 'quiet'}
            disabled={saving}
            onClick={() => (confirmingDelete ? void onDelete() : setConfirmingDelete(true))}
            data-testid="settings-custom-event-delete"
          >
            {t(confirmingDelete ? 'settingsPanel.systemMonitor.custom.deleteConfirm' : 'settingsPanel.systemMonitor.custom.delete')}
          </Button>
        ) : undefined
      }
      onConfirm={() => {
        setTouched(true);
        if (!problem) void onSave(candidate);
      }}
      onCancel={onCancel}
    >
      <div className="settings-system-monitor__dialog">
        <Field required label={t('settingsPanel.systemMonitor.custom.fields.name')} hint={t('settingsPanel.systemMonitor.custom.hints.name')}>
          <Input
            value={draft.name}
            disabled={existing}
            maxLength={47}
            placeholder="build-done"
            aria-label={t('settingsPanel.systemMonitor.custom.fields.name')}
            onChange={(value) => update({ name: normalizeName(value) })}
            {...field('name')}
          />
        </Field>
        <Field label={t('settingsPanel.systemMonitor.custom.fields.label')} hint={t('settingsPanel.systemMonitor.custom.hints.label')}>
          <Input
            value={draft.label}
            maxLength={CUSTOM_EVENT_LIMITS.label}
            placeholder={t('settingsPanel.systemMonitor.custom.placeholders.label')}
            aria-label={t('settingsPanel.systemMonitor.custom.fields.label')}
            onChange={(value) => update({ label: value })}
            {...field('label')}
          />
        </Field>
        <Field label={t('settingsPanel.systemMonitor.custom.fields.description')} hint={t('settingsPanel.systemMonitor.custom.hints.description')}>
          <Textarea
            rows={2}
            value={draft.description}
            maxLength={CUSTOM_EVENT_LIMITS.description}
            placeholder={t('settingsPanel.systemMonitor.custom.placeholders.description')}
            aria-label={t('settingsPanel.systemMonitor.custom.fields.description')}
            onChange={(value) => update({ description: value })}
            {...field('description')}
          />
        </Field>
        <Field required label={t('settingsPanel.systemMonitor.custom.fields.action')}>
          <RadioGroup
            value={draft.action}
            aria-label={t('settingsPanel.systemMonitor.custom.fields.action')}
            options={[
              { value: 'notify', label: t('settingsPanel.systemMonitor.custom.actions.notify') },
              { value: 'agent', label: t('settingsPanel.systemMonitor.custom.actions.agent') },
            ]}
            onChange={(value) => update({ action: value === 'agent' ? 'agent' : 'notify' })}
          />
          <small className="settings-system-monitor__hint">
            {t('settingsPanel.systemMonitor.custom.hints.action')}
            {t(draft.action === 'agent' ? 'settingsPanel.systemMonitor.custom.hints.agent' : 'settingsPanel.systemMonitor.custom.hints.notify')}
          </small>
        </Field>
        {draft.action === 'notify' ? (
          <>
            <Field required label={t('settingsPanel.systemMonitor.custom.fields.title')} hint={t('settingsPanel.systemMonitor.custom.hints.title', TOKENS)}>
              <Input
                value={draft.title}
                maxLength={CUSTOM_EVENT_LIMITS.title}
                placeholder={t('settingsPanel.systemMonitor.custom.placeholders.title', TOKENS)}
                aria-label={t('settingsPanel.systemMonitor.custom.fields.title')}
                onChange={(value) => update({ title: value })}
                {...field('title')}
              />
            </Field>
            <Field label={t('settingsPanel.systemMonitor.custom.fields.body')} hint={t('settingsPanel.systemMonitor.custom.hints.body', TOKENS)}>
              <Textarea
                rows={3}
                value={draft.body}
                maxLength={CUSTOM_EVENT_LIMITS.body}
                placeholder={t('settingsPanel.systemMonitor.custom.placeholders.body', TOKENS)}
                aria-label={t('settingsPanel.systemMonitor.custom.fields.body')}
                onChange={(value) => update({ body: value })}
                {...field('body')}
              />
            </Field>
          </>
        ) : (
          <Field required label={t('settingsPanel.systemMonitor.custom.fields.prompt')} hint={t('settingsPanel.systemMonitor.custom.hints.prompt', TOKENS)}>
            <Textarea
              rows={5}
              value={draft.prompt}
              maxLength={CUSTOM_EVENT_LIMITS.prompt}
              placeholder={t('settingsPanel.systemMonitor.custom.placeholders.prompt', TOKENS)}
              aria-label={t('settingsPanel.systemMonitor.custom.fields.prompt')}
              onChange={(value) => update({ prompt: value })}
              {...field('prompt')}
            />
          </Field>
        )}
        <Field required label={t('settingsPanel.systemMonitor.custom.fields.cooldown')} hint={t('settingsPanel.systemMonitor.custom.hints.cooldown', { max: CUSTOM_EVENT_MAX_COOLDOWN })}>
          <Input
            type="number"
            min={0}
            max={CUSTOM_EVENT_MAX_COOLDOWN}
            value={cooldown}
            placeholder={t('settingsPanel.systemMonitor.custom.placeholders.cooldown')}
            aria-label={t('settingsPanel.systemMonitor.custom.fields.cooldown')}
            onChange={setCooldown}
            {...field('cooldown')}
          />
        </Field>
        <Field label={t('settingsPanel.systemMonitor.custom.fields.sample')} hint={t('settingsPanel.systemMonitor.custom.hints.sample')}>
          <Textarea
            rows={2}
            value={draft.sample}
            placeholder={sampleFor({ ...draft, sample: '' }) || t('settingsPanel.systemMonitor.custom.placeholders.sample')}
            aria-label={t('settingsPanel.systemMonitor.custom.fields.sample')}
            onChange={(value) => update({ sample: value })}
            {...field('sample')}
          />
        </Field>
        <p className="settings-system-monitor__hint">
          {names.length
            ? t('settingsPanel.systemMonitor.custom.placeholdersUsed', { names: names.map((name) => `{{${name}}}`).join(' ') })
            : t('settingsPanel.systemMonitor.custom.placeholdersHelp', TOKENS)}
        </p>
        <MessagePreview draft={draft} data={preview} />
        {touched && problem ? (
          <div className="settings-page__error" role="alert" data-testid="settings-custom-event-form-error">
            {t(`settingsPanel.systemMonitor.custom.errors.${problem}`, { max: CUSTOM_EVENT_MAX_COOLDOWN })}
          </div>
        ) : null}
      </div>
    </FormDialog>
  );
}

function CustomEventTestDialog({
  item,
  call,
  saving,
  onCancel,
  onFire,
}: {
  item: CustomEventDefinition;
  call: ReturnType<typeof parseCallInfo>;
  saving: boolean;
  onCancel: () => void;
  onFire: (data: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [data, setData] = useState(sampleFor(item));
  const snippets = callSnippets(call, item.name, data);
  const languages = Object.keys(snippets);
  const [language, setLanguage] = useState(languages[0]);
  const tooLarge = new TextEncoder().encode(data).length > CUSTOM_EVENT_LIMITS.sample;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(snippets[language]);
      toast.open({ content: t('settingsPanel.systemMonitor.custom.copied'), variant: 'success' });
    } catch {
      toast.open({ content: t('settingsPanel.systemMonitor.custom.copyFailed'), variant: 'error' });
    }
  };
  return (
    <FormDialog
      open
      title={t('settingsPanel.systemMonitor.custom.testTitle', { name: item.label || item.name })}
      description={t('settingsPanel.systemMonitor.custom.testDescription')}
      submitting={saving}
      confirmDisabled={saving || tooLarge}
      confirmLabel={t('settingsPanel.systemMonitor.custom.fire')}
      cancelLabel={t('common.cancel')}
      dialogClassName="settings-model-dialog"
      testIdPrefix="settings-custom-event-test-dialog"
      onConfirm={() => void onFire(data)}
      onCancel={onCancel}
    >
      <div className="settings-system-monitor__dialog">
        <Field label={t('settingsPanel.systemMonitor.custom.fields.data')} hint={t('settingsPanel.systemMonitor.custom.hints.data')}>
          <Textarea
            rows={4}
            value={data}
            aria-label={t('settingsPanel.systemMonitor.custom.fields.data')}
            onChange={setData}
            data-testid="settings-custom-event-test-data"
          />
        </Field>
        {tooLarge ? (
          <div className="settings-page__error" role="alert">
            {t('settingsPanel.systemMonitor.custom.errors.sample')}
          </div>
        ) : null}
        <MessagePreview draft={item} data={data} />
        <section className="settings-custom-event__call">
          <div className="settings-custom-event__call-head">
            <span>{t('settingsPanel.systemMonitor.custom.callCode')}</span>
            <Button size="sm" variant="quiet" onClick={() => void copy()} data-testid="settings-custom-event-copy">
              {t('settingsPanel.systemMonitor.custom.copy')}
            </Button>
          </div>
          <Tabs
            items={languages.map((value) => ({ value, label: t(`settingsPanel.systemMonitor.custom.languages.${value}`) }))}
            value={language}
            onChange={setLanguage}
            itemTestId="settings-custom-event-language"
          />
          <pre className="settings-custom-event__code" data-testid="settings-custom-event-code" data-variant={language}>
            {snippets[language]}
          </pre>
        </section>
      </div>
    </FormDialog>
  );
}

function CustomEventRunsDialog({
  name,
  label,
  runs,
  onRefresh,
  onClose,
}: {
  name: string;
  label: string;
  runs: ReturnType<typeof parseCustomRuns>[string];
  onRefresh: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  return (
    <FormDialog
      open
      title={t('settingsPanel.systemMonitor.custom.runsTitle', { name: label })}
      description={t('settingsPanel.systemMonitor.custom.runsDescription', { event: `${CUSTOM_EVENT_PREFIX}${name}` })}
      confirmLabel={t('settingsPanel.systemMonitor.custom.refresh')}
      cancelLabel={t('common.close', { defaultValue: t('common.cancel') })}
      dialogClassName="settings-model-dialog"
      testIdPrefix="settings-custom-event-runs-dialog"
      onConfirm={onRefresh}
      onCancel={onClose}
    >
      {runs.length === 0 ? (
        <EmptyState id="settings-custom-event-runs-empty" text={t('settingsPanel.systemMonitor.custom.noRuns')} />
      ) : (
        <ol className="settings-custom-event__runs">
          {runs.map((run, index) => (
            <li key={`${run.time}-${index}`} data-testid="settings-custom-event-run" data-variant={run.result}>
              <div className="settings-custom-event__run-head">
                <Tag variant={RESULT_TAGS[run.result] ?? 'neutral'}>
                  {t(`settingsPanel.systemMonitor.custom.results.${run.result}`, { defaultValue: run.result })}
                </Tag>
                <time>{run.time.replace('T', ' ').slice(0, 19)}</time>
              </div>
              {run.detail ? <p>{run.detail}</p> : null}
              {run.data ? <code>{run.data}</code> : null}
            </li>
          ))}
        </ol>
      )}
    </FormDialog>
  );
}
