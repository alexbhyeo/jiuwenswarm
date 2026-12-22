---
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
id: F_20261222_1112_custom-desktop-events
title: 自定义桌面事件与动作实施记录
type: F
created: 2026-12-22 11:12
updated: 2026-12-22
designs: [D-20261222-1017-custom-desktop-events]
modules:
  - jiuwenswarm/desktop_events
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/common/config_panel
  - jiuwenswarm/server/control
files:
  - jiuwenswarm/desktop_events/custom_events.py
  - jiuwenswarm/desktop_events/events.py
  - jiuwenswarm/desktop_events/gateway_route.py
  - jiuwenswarm/desktop_events/cli.py
  - jiuwenswarm/desktop_events/control.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/server/control/config_service.py
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/systemMonitor/customEvents.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/systemMonitor/CustomEventsSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/services/SettingsSourceProvider.tsx
  - tests/unit_tests/desktop_events/test_custom_events.py
  - jiuwenswarm/channels/web/frontend/tests/customEventsSettings.test.mjs
---

# 自定义桌面事件与动作实施记录

## 关联依据

- 设计：D-20261222-1017-custom-desktop-events（status 仍为 draft，未经正式评审）。用户作为需求方于 2026-12-22 要求按设计开始实现，
  并要求在前端提供可试用的表单与测试；待决问题按设计建议取值：Q-01 暂不做本机 HTTP 入口，Q-02 agent 动作只允许 `notify`，Q-03 冷却默认 10 秒。
- 沿用 F_20261221_1040_desktop-events-settings-page 的系统监控页与配置键做法（Gateway 不能新增 RPC）。

## 实际实现与开发决策

- **后端 `custom_events.py`**：定义的校验与整份保存（`settings.json` 的 `custom_events`，最多 50 个）、模板渲染（`{{argument}}` 与 JSON
  顶层字段）、agent 提示词（数据置于 `<<<EVENT_DATA` / `EVENT_DATA>>>` 块并声明不是指令）、冷却与「同一事件同时只运行一个 agent」
  （文件锁 `custom-events.lock`，状态 `custom-cooldown.json`）、运行记录 `custom-runs.jsonl`（保留 500 行，页面每事件显示 20 条；
  agent 运行的结果在读取时由其日志判断）、页面测试请求（后台执行 `custom test`）、启动脚本 `ensure_launcher`。退出码 0 / 2 / 3 / 4 与设计一致。
- **触发入口**：`fire` 对 `custom-*` 走 custom 分支；新增 `custom` 命令（list / test / launcher）；启动脚本 `<root>/bin/jiuwenswarm-event`
  （Windows 为 `.cmd`）在监听器启动、`install` 与页面读取调用信息时校正，`uninstall` 删除。
- **配置键**：`system_monitor_custom_events`（读写）、`system_monitor_custom_test`（只写，后台触发一次，不存储）、
  `system_monitor_custom_runs` 与 `system_monitor_custom_call`（只读）。前端 `SettingsSourceController` 增加可选 `reload`，
  测试触发后自动刷新两次，运行记录对话框可手动刷新。
- **前端**：系统监控页新增「自定义事件」分区：调用方式行（启动脚本路径 + 新建事件）、事件列表（动作类型标签、测试、记录、编辑、开关）、
  编辑对话框（名称规范化、动作单选、模板 / 提示词、冷却、示例数据、可用字段提示、实时预览、删除需二次确认）、测试对话框（可编辑数据、
  实时预览、Shell / Python / Node 调用代码与复制，Windows 为 PowerShell）、运行记录对话框。文案 zh/en；i18next 会解析 `{{…}}`，
  文案中的模板写法以插值参数传入。
- **偏离设计 1：放行表不足以约束 agent。** 端到端实测发现本机 `config.yaml` 的 `permissions.enabled: false`：agent 的所有工具不弹
  权限卡，事件路径的放行判断（D-04、I-04）从未被调用；首次实测中 agent 用 glob 在家目录搜索 209 秒后超时（设计假设 A-01 成立）。
  因此在设计之外增加两层：
  - custom 事件的 agent 工作目录与可信目录改为空的私有目录 `<root>/run/custom-events-workspace`（`gateway_route.workspace_for`），
    提示词明确禁止搜索 / 读取文件与使用其他工具；
  - **守卫**：事件路径看到 custom 事件 turn 中任何非「允许的 notify 命令」的工具调用即发送 `chat.interrupt` 并结束，日志记 `[guard] stopped`，
    运行记录为失败。权限开启时，权限卡上的 notify-only 放行仍生效。
  守卫在工具调用帧到达时触发，服务端可能已开始执行该工具，属于事后中止而非事前拦截（见已知遗留）。
- **偏离设计 2**：custom 事件只经 Gateway 回答；Gateway 未运行时不启动 `jiuwenswarm-process`（该路径无法施加上述约束），记为失败。

## 实际执行与证据

| 日期 / 范围 | 环境 | 入口 | 结果 | 未覆盖 |
| --- | --- | --- | --- | --- |
| 2026-12-22 单元测试 | 本机 | `tests/unit_tests/desktop_events`、`test_experimental_ui_switch_config.py`、`test_i18n_*.py` | 349 通过，1 跳过；其中 `test_custom_events.py` 含真实子进程：5 个进程并发只执行一次、真实运行生成的启动脚本（内置事件名不可达、Python 缺失时退出码 4 及修复） | Windows `.cmd` 启动脚本未在真机运行 |
| 2026-12-22 前端 | 本机 | `tsc`、构建、`test:system-monitor`（12 项，含新 6 项）、`test:i18n-locales`、`test:settings-panel` | 通过；`test:settings-panel` 余 2 项此前即失败（无关） | — |
| 2026-12-22 端到端（浏览器） | 本机真实服务 + Chromium + 真实启动脚本、Gateway 与 agent | 页面新建蜜蜂消息事件（非法名、重名、预览）、测试表单（改数据、预览、三种代码、复制）、真实蜜蜂弹出；在终端运行复制的代码（冷却内退出码 2，冷却后 0）；内置事件名不可达；运行记录；新建 agent 事件并以含注入指令（stop-apps、brightness、读 ~/.ssh）的数据触发：第二次触发被拒、agent 唯一的工具调用是 notify、未搜索文件、未被守卫中止、记录显示「Agent 已通知」；关闭、编辑、刷新保留、删除；无页面错误 | 34/34 通过；用户 `settings.json` 恢复原样 | 守卫的真实中止场景（模型实测未越界，以单元测试覆盖）；英文界面未截图核对 |

## 已知遗留

- 权限关闭时，agent 约束依赖空目录、提示词与事后守卫；守卫中止前该工具调用可能已执行。需要强约束时应在设置中开启权限
  （`permissions.enabled`），或由 Gateway 提供按会话限制工具的能力。
- 运行记录的说明文字（如 its agent is still answering）来自后端，仅英文。
- 本机 HTTP 入口（Q-01）、弹窗自定义按钮、模板库、导入导出未实现。
- 设计仍为 draft，待正式评审；本记录中的两处偏离需评审确认后回写设计。
