// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button, Input, Switch, Tag, Textarea } from '../../../../components/ui';
import { FormDialog } from '../../../../components/form';
import { SettingRow } from '../../components';
import type { SettingsCustomItemProps } from '../../registry/types';
import { parseConfigBoolean } from '../../services/settingsContract';
import { formatSettingsSaveError } from '../../services/settingsSaveFeedback';
import { useSettingsSource } from '../../services/SettingsSourceProvider';
import {
  SYSTEM_MONITOR_LANGUAGES,
  eventEnabled,
  hasCustomText,
  notificationEnabled,
  notificationText,
  notificationsOf,
  parseCatalog,
  parsePreferences,
  serializePreferences,
  withEvent,
  withNotification,
  type NotificationText,
  type SystemMonitorCatalog,
  type SystemMonitorPreferences,
} from './systemMonitorPreferences';
import './SystemMonitorSettings.css';

const PREFERENCES_KEY = 'system_monitor_preferences';

/** The page's data from config.get, and a save that sends the whole document back. */
function useSystemMonitor() {
  const { t } = useTranslation();
  const source = useSettingsSource();
  const preferences = useMemo(() => parsePreferences(source.values[PREFERENCES_KEY]), [source.values]);
  const catalog = useMemo(() => parseCatalog(source.values.system_monitor_catalog), [source.values]);
  const available = parseConfigBoolean(source.values.system_control_available);
  const saving = source.savingKeys.has(PREFERENCES_KEY);
  const [error, setError] = useState('');

  async function save(next: SystemMonitorPreferences, operation: string): Promise<boolean> {
    setError('');
    try {
      await source.save({ [PREFERENCES_KEY]: serializePreferences(next) }, operation);
      return true;
    } catch (saveError) {
      setError(formatSettingsSaveError(saveError instanceof Error ? saveError.message : String(saveError), t));
      return false;
    }
  }
  return { preferences, catalog, available, saving, error, save };
}

function SaveError({ error }: { error: string }) {
  return error ? (
    <div className="settings-page__error" role="alert" data-testid="settings-system-monitor-error">
      {error}
    </div>
  ) : null;
}

type CatalogNotification = SystemMonitorCatalog['notifications'][number];

/** One popup's row: its show/hide switch and, when it has built-in text, 编辑通知. */
function NotificationRow({
  notification,
  locked,
  monitor,
  onEdit,
}: {
  notification: CatalogNotification;
  locked: boolean;
  monitor: ReturnType<typeof useSystemMonitor>;
  onEdit: (notification: CatalogNotification) => void;
}) {
  const { t } = useTranslation();
  const { preferences, saving, save } = monitor;
  const label = t(`settingsPanel.systemMonitor.notifications.${notification.id}.title`, { defaultValue: notification.id });
  const blocked = locked || !notification.available || saving;
  return (
    <SettingRow
      title={label}
      meta={
        hasCustomText(preferences, notification.id) ? (
          <Tag variant="info">{t('settingsPanel.systemMonitor.customised')}</Tag>
        ) : null
      }
      description={t(`settingsPanel.systemMonitor.notifications.${notification.id}.description`, { defaultValue: '' })}
    >
      <div className="settings-system-monitor__controls">
        {notification.fields.length ? (
          <Button
            size="sm"
            disabled={blocked}
            onClick={() => onEdit(notification)}
            data-testid="settings-system-monitor-edit"
            data-variant={notification.id}
          >
            {t('settingsPanel.systemMonitor.editText')}
          </Button>
        ) : null}
        <Switch
          aria-label={label}
          data-testid="settings-system-monitor-notification"
          data-variant={notification.id}
          checked={notificationEnabled(preferences, notification.id)}
          disabled={blocked}
          onChange={(next) =>
            void save(
              withNotification(preferences, notification.id, { enabled: next }),
              `system-monitor-notification-${notification.id}`,
            )
          }
        />
      </div>
    </SettingRow>
  );
}

/** The text dialog for whichever popup is being edited, shared by every row. */
function useTextEditor(monitor: ReturnType<typeof useSystemMonitor>) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState<CatalogNotification | null>(null);
  const dialog = editing ? (
    <NotificationTextDialog
      title={t(`settingsPanel.systemMonitor.notifications.${editing.id}.title`, { defaultValue: editing.id })}
      fields={editing.fields}
      initial={notificationText(monitor.preferences, editing.id)}
      saving={monitor.saving}
      onCancel={() => setEditing(null)}
      onSave={async (text) => {
        if (await monitor.save(withNotification(monitor.preferences, editing.id, { text }), `system-monitor-text-${editing.id}`)) {
          setEditing(null);
        }
      }}
    />
  ) : null;
  return { edit: setEditing, dialog };
}

/** The event switches of one section, with the popups each shows as sub-rows (switched off with it). */
function EventList({ disabled, implemented }: SettingsCustomItemProps & { implemented: boolean }) {
  const { t } = useTranslation();
  const monitor = useSystemMonitor();
  const { preferences, catalog, available, saving, error, save } = monitor;
  const editor = useTextEditor(monitor);
  // The rows go straight into the section's item, so the grouped section draws them in one box.
  return (
    <>
      {catalog.events.filter((event) => event.implemented === implemented).map((event) => {
        const label = t(`settingsPanel.systemMonitor.events.${event.id}.title`, { defaultValue: event.id });
        // An event raised by another one's work (a price alert by the stock watch) waits for it.
        const needs = event.requires && !eventEnabled(preferences, event.requires) ? event.requires : null;
        const locked = disabled || !available || !event.available || needs !== null;
        const on = eventEnabled(preferences, event.id);
        const popups = notificationsOf(catalog, event.id);
        // An event with a single popup is one row: 编辑通知 sits beside the event switch, which
        // turns the event and its popup on or off together. Several popups stay as sub-rows.
        const single = popups.length === 1 && event.available ? popups[0] : null;
        const toggle = (next: boolean) => {
          const updated = withEvent(preferences, event.id, next);
          void save(single ? withNotification(updated, single.id, { enabled: next }) : updated, `system-monitor-event-${event.id}`);
        };
        return (
          <SettingRow
            key={event.id}
            title={label}
            meta={
              single && hasCustomText(preferences, single.id) ? (
                <Tag variant="info">{t('settingsPanel.systemMonitor.customised')}</Tag>
              ) : null
            }
            description={
              !event.available
                ? t('settingsPanel.systemMonitor.macOnly')
                : needs
                  ? t('settingsPanel.systemMonitor.requires', {
                      name: t(`settingsPanel.systemMonitor.events.${needs}.title`, { defaultValue: needs }),
                    })
                  : t(`settingsPanel.systemMonitor.events.${event.id}.description`, { defaultValue: '' })
            }
            subSettings={
              // Rendered straight into the shared sub-settings slot, which indents them under the event.
              popups.length > 1 && event.available
                ? popups.map((notification) => (
                    <NotificationRow
                      key={notification.id}
                      notification={notification}
                      locked={locked || !on}
                      monitor={monitor}
                      onEdit={editor.edit}
                    />
                  ))
                : null
            }
          >
            <div className="settings-system-monitor__controls">
              {single && single.fields.length ? (
                <Button
                  size="sm"
                  disabled={locked || !on || saving}
                  onClick={() => editor.edit(single)}
                  data-testid="settings-system-monitor-edit"
                  data-variant={single.id}
                >
                  {t('settingsPanel.systemMonitor.editText')}
                </Button>
              ) : null}
              <Switch
                aria-label={label}
                data-testid="settings-system-monitor-event"
                data-variant={event.id}
                checked={on}
                disabled={locked || saving}
                onChange={toggle}
              />
            </div>
          </SettingRow>
        );
      })}
      <SaveError error={error} />
      {editor.dialog}
    </>
  );
}

/** Events the product acts on. */
export function SystemMonitorEvents(props: SettingsCustomItemProps) {
  return <EventList {...props} implemented />;
}

/** Events the listener detects but has no built-in behaviour for yet; off until turned on. */
export function SystemMonitorDevEvents(props: SettingsCustomItemProps) {
  return <EventList {...props} implemented={false} />;
}

/** Popups that belong to no single event (what the agent and hooks show), beside the listener switch. */
export function SystemMonitorStandaloneNotifications({ disabled }: SettingsCustomItemProps) {
  const monitor = useSystemMonitor();
  const editor = useTextEditor(monitor);
  return (
    <>
      {notificationsOf(monitor.catalog, null).map((notification) => (
        <NotificationRow
          key={notification.id}
          notification={notification}
          locked={disabled || !monitor.available}
          monitor={monitor}
          onEdit={editor.edit}
        />
      ))}
      <SaveError error={monitor.error} />
      {editor.dialog}
    </>
  );
}

function NotificationTextDialog({
  title,
  fields,
  initial,
  saving,
  onCancel,
  onSave,
}: {
  title: string;
  fields: SystemMonitorCatalog['notifications'][number]['fields'];
  initial: NotificationText;
  saving: boolean;
  onCancel: () => void;
  onSave: (text: NotificationText) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<NotificationText>(initial);
  const placeholders = [...new Set(fields.flatMap((field) => field.placeholders))];
  const update = (language: (typeof SYSTEM_MONITOR_LANGUAGES)[number], name: string, value: string) =>
    setDraft((current) => ({ ...current, [language]: { ...(current[language] ?? {}), [name]: value } }));
  return (
    <FormDialog
      open
      title={t('settingsPanel.systemMonitor.dialogTitle', { name: title })}
      description={t('settingsPanel.systemMonitor.dialogDescription')}
      submitting={saving}
      confirmLabel={t('common.save')}
      cancelLabel={t('common.cancel')}
      dialogClassName="settings-model-dialog"
      testIdPrefix="settings-system-monitor-text-dialog"
      secondaryAction={
        <Button size="sm" variant="quiet" disabled={saving} onClick={() => setDraft({})}>
          {t('settingsPanel.systemMonitor.resetDefault')}
        </Button>
      }
      onConfirm={() => void onSave(draft)}
      onCancel={onCancel}
    >
      <div className="settings-system-monitor__dialog">
        {SYSTEM_MONITOR_LANGUAGES.map((language) => (
          <section key={language} className="settings-system-monitor__language">
            <h3>{t(`settingsPanel.systemMonitor.languages.${language}`)}</h3>
            {fields.map((field) => {
              const label = t(`settingsPanel.systemMonitor.fields.${field.name}`, { defaultValue: field.name });
              const value = draft[language]?.[field.name] ?? '';
              const common = {
                value,
                placeholder: field.default[language],
                'aria-label': `${t(`settingsPanel.systemMonitor.languages.${language}`)} ${label}`,
                'data-testid': 'settings-system-monitor-text-field',
                'data-variant': `${language}-${field.name}`,
                onChange: (next: string) => update(language, field.name, next),
              };
              return (
                <label key={field.name} className="settings-system-monitor__field">
                  <span>{label}</span>
                  {field.name === 'body' ? <Textarea rows={3} maxLength={600} {...common} /> : <Input maxLength={120} {...common} />}
                </label>
              );
            })}
          </section>
        ))}
        <p className="settings-system-monitor__hint">
          {placeholders.length
            ? t('settingsPanel.systemMonitor.placeholdersHint', { names: placeholders.map((name) => `{${name}}`).join(' ') })
            : t('settingsPanel.systemMonitor.defaultHint')}
        </p>
      </div>
    </FormDialog>
  );
}
