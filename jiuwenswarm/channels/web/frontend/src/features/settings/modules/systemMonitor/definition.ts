// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { settingsNavigationIcons } from '../../../../assets/settings';
import type { SettingsModuleDefinition } from '../../registry/types';
import { SystemMonitorCustomEvents } from './CustomEventsSettings';
import { SystemMonitorDevEvents, SystemMonitorEvents, SystemMonitorStandaloneNotifications } from './SystemMonitorSettings';

/** 系统监控: the desktop-events listener, and which events it acts on with the popups each shows. */
export const systemMonitorModule: SettingsModuleDefinition = {
  id: 'systemMonitor',
  titleKey: 'settingsPanel.categories.systemMonitor',
  icon: settingsNavigationIcons.systemMonitor,
  source: 'config',
  sections: [
    {
      id: 'system-monitor-listener',
      items: [
        {
          id: 'system-control-enabled',
          component: 'switch',
          key: 'system_control_enabled',
          availableWhen: 'system_control_available',
          // The listener starts or stops before the save returns; show the real result.
          optimistic: false,
          errorDisplay: 'toast',
        },
        { id: 'system-monitor-agent-messages', component: 'custom', render: SystemMonitorStandaloneNotifications },
      ],
    },
    {
      id: 'system-monitor-events',
      titleKey: 'settingsPanel.systemMonitor.eventsTitle',
      descriptionKey: 'settingsPanel.systemMonitor.eventsDescription',
      items: [{ id: 'system-monitor-events', component: 'custom', render: SystemMonitorEvents }],
    },
    {
      id: 'system-monitor-custom-events',
      titleKey: 'settingsPanel.systemMonitor.custom.sectionTitle',
      descriptionKey: 'settingsPanel.systemMonitor.custom.sectionDescription',
      items: [{ id: 'system-monitor-custom-events', component: 'custom', render: SystemMonitorCustomEvents }],
    },
    {
      id: 'system-monitor-dev-events',
      titleKey: 'settingsPanel.systemMonitor.devEventsTitle',
      descriptionKey: 'settingsPanel.systemMonitor.devEventsDescription',
      items: [{ id: 'system-monitor-dev-events', component: 'custom', render: SystemMonitorDevEvents }],
    },
  ],
};
