---
id: F_20261217_1432_desktop-events-via-gateway
title: 桌面事件经 Gateway 应答并退役常驻桌面 Agent
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
modules:
  - jiuwenswarm/desktop_events
files:
  - jiuwenswarm/desktop_events/gateway_route.py
  - jiuwenswarm/desktop_events/events.py
  - jiuwenswarm/desktop_events/macos.py
  - jiuwenswarm/desktop_events/cli.py
  - jiuwenswarm/desktop_events/agent_service.py
  - jiuwenswarm/desktop_events/ARCHITECTURE.md
  - jiuwenswarm/desktop_events/README.md
  - jiuwenswarm/desktop_events/desktop_events_protocol.pdf
  - scripts/build_desktop_events_protocol_pdf.py
  - tests/unit_tests/desktop_events/test_gateway_route.py
  - tests/unit_tests/desktop_events/test_events.py
  - tests/unit_tests/desktop_events/test_cli.py
  - tests/unit_tests/desktop_events/test_macos.py
  - tests/unit_tests/desktop_events/test_agent_service.py
designs:
  - D-20261217-1328-desktop-events-via-gateway
design_note: 设计按用户要求（2026-12-17）移到模块目录 jiuwenswarm/desktop_events/design.md，不在 designs/ 资产目录，因此索引无法定位该 D。
---

# 桌面事件经 Gateway 应答并退役常驻桌面 Agent

## 关联依据

- 设计：[D-20261217-1328-desktop-events-via-gateway](../../../jiuwenswarm/desktop_events/design.md)
  （2026-12-17 用户批准 D-01～D-07；Q-01 退役桌面 Agent、Q-02 事件会话不必在 Web 侧栏可见、
  Q-03 不由 desktop_events 拉起 Gateway）。
- 模块文档：[desktop_events/ARCHITECTURE.md 第 6 节](../../../jiuwenswarm/desktop_events/ARCHITECTURE.md)。
- 日期：2026-12-17。
- 实际实施范围：`events.run_agent` 先经本机 Gateway `/tui` 发送 `chat.send`（新增
  `gateway_route.py`），Gateway 不在时新建 `jiuwenswarm-process`；新增 `route` 设置与命令；
  删除 `agent_service.py`、桌面 Agent 的 LaunchAgent 与 `agent` / `agent-serve` 命令，`install`
  / `uninstall` 清理旧安装遗留。Gateway、AgentServer、Web 前端与 `process_cli` 未改动。

## 决策归属与关系

替代 [F_20261216_1825_desktop-events-warm-agent](F_20261216_1825_desktop-events-warm-agent.md)
中的常驻桌面 Agent（该特性的 Runtime 改为由 Gateway 背后的 AgentServer 提供）。其"已交付 prompt
后连接中断不重跑"与"每个 prompt 一个新 Session"两条决定继续有效，换到 Gateway 路径上沿用。
`process_cli.app.run` 的可选 `client=` 参数保留（设计 D-07），目前无调用方借用 Runtime。

## 上下文与跨边界影响

- 已证实（I-01，2026-12-17 实测）：
  - 本机 `/tui` 回环连接无需登录（A-01 成立）。
  - 终态为 `chat.processing_status` 的 `is_processing=false` 且 `is_complete=true`；许多
    `chat.llm_call_*`、`chat.output_phase` 帧也以 `event: chat.final` 传输，只有 `event_type`
    为 `chat.final` 的帧是答案（A-03 成立，需按 `event_type` 区分）。
  - AgentServer 的 bash 工具能读写屏幕亮度、弹出蜜蜂弹窗、停止当前用户进程——设计 9.1 的
    沙箱风险在本机配置下未出现。
  - 用户 `config.yaml` 中 `permissions.enabled: false`：默认不下发权限卡片，Gateway 直接执行
    Agent 的命令。此时安全边界与经 Gateway 的其他客户端一致，`stop-apps` 自身的复核仍生效。
- 跨边界：产生方 `events.run_agent`（`run-agent` 子进程）→ 载体 Gateway `/tui` WebSocket
  （`GatewayClient`）→ 消费者 AgentServer（`code.normal`，Session `desktop-events-<event>-…`）。
  权威状态：答案日志 `logs/desktop_events/<event>-*.log` 与 `events.log`；Session 历史在
  `profile/agent/sessions/`。
- 失败/终态：找不到 Gateway → `None`，按 route 兜底或不跑；已发 `chat.send` 后断开 →
  `GatewayLost`，exit −1，不重跑；`chat.error` / 被拒的 `res` → exit 1；超时 → 尽力
  `chat.interrupt`，exit −1。

## 实际实现与开发决策

- **复用 `channels/cli/gateway_client.GatewayClient`**：只用其连接、发帧、收帧；请求构造与事件消费
  在 `gateway_route.py` 内按 desktop_events 需要实现（不依赖 CLI 的交互式渲染）。
- **端口发现直接用 WebSocket，不做裸 TCP 探测**：开发中发现 TCP 探测连上即断会让服务端记录
  "opening handshake failed" 错误（单测里可见），改为直接发起 WebSocket 连接——回环上关闭的端口
  立即拒绝，挂起的端口由 3 s 握手上限兜住。
- **权限卡片判定（`permission_decision`）**：命令取自卡片 `tool_payload.command` 与先到的
  `chat.tool_call`（按 `card_id` 或事件 `request_id` 关联），两者都在时必须一致；工具必须是
  `bash`（来自已记录的工具调用，或卡片问题文本前缀 `bash:`，或旧式标题后缀）；命令必须是本安装
  解释器的 `-m jiuwenswarm.desktop_events [--data-dir D] {brightness|stop-apps|optimise|notify}`，
  且不含串联/管道/重定向/命令替换/换行。只回答 `allow_once` 或 `reject`。
- **`route` 设置**：与 `language` 同在 `settings.json`，每次读取，无需重启监听器。
- **退役**：`macos.retire_desktop_agent()` 在 `register_tasks`（`install`、`post-update`）与
  `delete_tasks`（`uninstall`）中执行 `bootout gui/<uid>/<label>`，删除 plist 与
  `desktop-events-agent.sock`。
- **`status`**：新增 `Gateway: <url> | not running (route …)` 一行，替代原桌面 Agent 一行。

## 与设计的偏差

- **权限卡片格式（A-02 部分不成立）**：设计按服务端代码假定卡片带 `card_id`、标题含工具名。
  开启权限的真实联调显示个人版卡片**没有** `card_id`（工具调用 id 在事件 `request_id`），标题是
  通用中文句子，工具名只在问题文本前缀 `bash: <命令>`，且卡片先于 `chat.tool_call` 到达。首版实现
  因此把白名单命令也拒绝了（失败关闭，未执行任何命令）。已按真实格式修正，并以捕获的真实卡片补
  回归用例（`test_the_real_gateway_card_shape_is_decided_from_its_own_text`、
  `test_a_real_shape_card_before_its_tool_call_is_allowed_once`）。
- **端口发现**：设计 D-06 写"先 TCP 连接（0.3 s）"，实现去掉了 TCP 预探测（原因见上）。候选顺序与
  `connection.ack` 判定不变。
- 其余按设计实施。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-17 单元与系统测试 | 工作区未提交版本；macOS 15.6.1，Python 3.13 | `pytest tests/unit_tests/desktop_events tests/unit_tests/process_cli tests/unit_tests/common/test_i18n_translate.py tests/system_tests/test_desktop_events_macos.py --no-cov` | 1214 通过，2 跳过 | Windows 专属用例在 macOS 跳过 |
| 2026-12-17 I-01 协议核实 | `make start-debug` 起的 Gateway（19001） | 探针经 `/tui` 发 `chat.send` 执行 `echo` 与 `brightness` | 4–6 s 完成；无需登录；记录真实帧序列 | — |
| 2026-12-17 V-10 退役 | 已有安装（桌面 Agent 运行中，pid 549） | `jiuwenswarm-events install --battery-threshold 10 --cpu-threshold 60 --no-start` | plist、socket 删除；数秒后 launchd 无此任务、进程退出；listener / post-update 照常 | — |
| 2026-12-17 V-01 省电模式 | Gateway 在线，权限关闭 | `fire power-saving zh` | 9 s，`(gateway)`，亮度 48%→23%，中文弹窗，Session 目录存在 | — |
| 2026-12-17 V-02 CPU 过高完整流程 | 8×`CPU-Stress-Demo` 跑满 | 监听器 → 弹窗（`run:optimise:zh`）→ `optimise zh` 打开表单 → `fire cpu-optimise "zh <8 个 PID> 1"` | 监听器 `cpu-high 100` 并弹窗；表单候选为 8 个演示进程；12 s 内 8 个停止、`launchd (PID 1)` 拒绝、中文汇报 | 非真人点击：按钮目标以等价命令执行 |
| 2026-12-17 V-08 并发 | Gateway 在线 | 同时 `fire power-saving en` 与 `fire cpu-optimise "en <pid>"` | 两个独立 Session，9 s / 6 s，均正确 | — |
| 2026-12-17 V-09 耗时 | 同上 | `fire power-saving en` ×3（每次恢复亮度） | Gateway 8 / 8 / 9 s（含 V-01、V-08 共 5 次 8–9 s） | 默认模型；随模型与负载变化 |
| 2026-12-17 V-05 Gateway 不在 | `make stop` 后 | `fire power-saving en` ×3 | 12 / 11 / 11 s，`(new process)`，均调暗 | — |
| 2026-12-17 V-07 route gateway | Gateway 不在 | `route gateway` 后 `fire power-saving en` | `nothing run`，亮度不变；之后恢复 `route auto` | — |
| 2026-12-17 权限开启（A-02） | 临时把 `config.yaml` 的 `permissions.enabled` 改为 true（先备份），重启服务 | `fire power-saving en`；`fire cpu-optimise "en <pid> 1"`；`ask_gateway("…touch <文件>")` | 修正后：白名单命令卡片 `allow_once`，结果正确（10 s / 9 s）；`touch` 卡片 `reject`，文件未创建 | 首次运行发现上节偏差；测试后已还原配置（sha1 与原文件一致）并停止服务 |

### 可见行为、副作用与证据有效范围

- 用户可见：弹窗与汇报不变；Gateway 在线时与原桌面 Agent 同样快（8–9 s），不在时 11–12 s；
  答案日志与 `events.log` 标注 `(gateway)` / `(new process)`；`jiuwenswarm-events route`、
  `status` 的 Gateway 行。
- 副作用：不再常驻约 271 MB 的桌面 Agent；事件会话以 `desktop-events-` 前缀写入 AgentServer 会话目录。
- 证据对应默认模型、个人版 Gateway 与当日配置；Gateway 卡片格式或 `/tui` 协议变化后需重验
  权限开启场景与 V-01/V-02。

## 验证结论

- 已证明范围：macOS 上事件提示词经 Gateway 正确应答（省电模式、CPU 过高→优化→停止全链路、并发）；
  Gateway 不在时兜底；`route gateway` 不兜底；开启 Gateway 权限时只放行本工具命令、拒绝其余；旧桌面
  Agent 在已有安装上被卸载清理；`stop-apps` 的安全复核保持。
- 未覆盖：Windows 上的 Gateway 路径（代码跨平台，未真实联调）；真人点击（以等价命令执行）；桌面应用
  启用备用端口组时的真实发现（以假 Gateway 单测覆盖）；长时间运行。
- 可支持的交付判断：满足设计约定的范围；待用户确认后提交。
