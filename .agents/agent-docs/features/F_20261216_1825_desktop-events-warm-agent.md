---
id: F_20261216_1825_desktop-events-warm-agent
title: 桌面事件常驻 Agent（预热 Runtime 应答事件提示词）
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
modules:
  - jiuwenswarm/desktop_events
  - jiuwenswarm/channels/process_cli
files:
  - jiuwenswarm/desktop_events/agent_service.py
  - jiuwenswarm/desktop_events/events.py
  - jiuwenswarm/desktop_events/macos.py
  - jiuwenswarm/desktop_events/cli.py
  - jiuwenswarm/desktop_events/ARCHITECTURE.md
  - jiuwenswarm/desktop_events/README.md
  - jiuwenswarm/desktop_events/desktop_events_protocol.pdf
  - jiuwenswarm/channels/process_cli/app.py
  - tests/unit_tests/desktop_events/test_agent_service.py
  - tests/unit_tests/desktop_events/test_cli.py
  - tests/unit_tests/desktop_events/test_macos.py
  - tests/unit_tests/process_cli/test_process_cli.py
designs: []
design_note: 用户在会话中确认方案 A（常驻桌面 Agent + 兜底新进程）后直接实施，无独立 D；设计与验证记录在本文与 desktop_events/ARCHITECTURE.md 第 6 节。
---

# 桌面事件常驻 Agent 实施与决策归档

## 关联依据

- 设计：无独立 D；方案在会话中由用户确认（方案 A），模块内设计见
  [desktop_events/ARCHITECTURE.md 第 6 节](../../../jiuwenswarm/desktop_events/ARCHITECTURE.md)。
- spec：无既有 spec；新增的进程间协议（Unix socket 上一行 JSON 请求/应答）记录在
  ARCHITECTURE.md 6.2 与 `agent_service.py` 模块说明。
- 日期：2026-12-16。
- 实际实施范围：macOS 上新增常驻桌面 Agent（LaunchAgent `com.jiuwenswarm.desktop-events.agent`），
  `events.run_agent` 优先交给它、无人监听时兜底新建 `jiuwenswarm-process`；`process_cli.app.run`
  可借用已启动的 Runtime。Windows 未接入常驻 Agent（`ask_agent` 不可用时照旧新建进程）。

## 决策归属与关系

新决定。此前每个带提示词的桌面事件都由 `events.run_agent` 新起一次 `jiuwenswarm-process`
（`process_cli.app.run` 的契约为"一次命令拥有一次 Runtime 生命周期"）；本次把该契约改为默认
不变、可选借用。旧的一次性路径继续作为兜底与非 macOS 平台的唯一路径。

## 上下文与跨边界影响

- 实测（已证实）：一次「停止」从触发到完成 21–28 s，其中启动 Python、建立 Runtime、构建 agent
  约 12–17 s（`agent_server.log` 时间线：17:46:03 触发 → 17:46:15 分配 Session → 17:46:20.6 agent
  就绪 → 17:46:31 完成）；磁盘缓存热时一次性路径约 12 s。
- `AgentRuntime` 文档明确支持长生命周期（"AgentServer owns one instance for its service lifetime"），
  只是 `process_cli` 选择一次性；常驻使用属于已支持的用法（已证实，见 `runtime/service.py`）。
- 跨边界：产生方 `events.run_agent`（`run-agent` 子进程）→ 载体 Unix socket
  `<root>/run/desktop-events-agent.sock`（0600）→ 消费者 `agent_service.serve` → `process_cli.app.run`
  （每个 prompt 新建并清理 Session）。权威状态：答案日志 `logs/desktop_events/<event>-*.log` 与
  `events.log`；Session 历史照常写入 `profile/agent/sessions/`。
- 失败/终态：无人监听 → 兜底新进程；已交付 prompt 后连接中断 → exit −1 且不重跑（避免重复副作用）；
  Runtime 启动失败 → `serve` 返回 1，launchd 按 `ThrottleInterval` 重试；崩溃 → launchd 重启。

## 实际实现与开发决策

- **复用 `process_cli.app.run` 而非另写请求路径**：新增仅关键字参数 `client`；传入时不新建也不关闭
  Runtime，其余（Session 创建/清理、超时、取消、Session 写入刷新）不变。why：事件提示词与一次性
  命令走完全相同、已有 1000+ 用例覆盖的路径；why-not 自写调用：会复制 `_build_request`/`_consume`
  等私有逻辑。
- **每个 prompt 一个新 Session**：避免事件之间串上下文；只共享 Runtime 与已构建的 agent。
- **串行执行**（`asyncio.Lock`）：工具会改系统状态（停止应用、调亮度），并发执行难以推理；排队等待
  计入调用方超时（`timeout * 2 + 30`）。
- **不重跑已交付的 prompt**：`AgentLost` 与"无人监听"区分，前者返回 −1 而非兜底。
- **单实例与陈旧 socket**：启动先 ping（放到线程，避免阻塞事件循环——开发中发现同循环内同步 ping
  会死锁，已修复并有回归用例）；无人应答才删除遗留 socket。
- **LaunchAgent**：`KeepAlive {Crashed, SuccessfulExit:false}` + `ThrottleInterval 60`；`install`
  立即加载（无 `--boot` 副作用）；`agent stop/start/restart` 经 launchctl。
- **模型/配置**：启动时预热凭据，之后不随配置变化；需 `agent restart`。

## 与设计的偏差

会话中预估"约 28 s → 约 10 s"；实测一次性路径热缓存时仅约 12 s，常驻后为 7–9 s（「停止」从点击到
完成 8 s，原 21–28 s）。收益取决于一次性路径当时的冷/热状态。其余无偏差。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-16 单元与系统测试 | 工作区未提交版本；macOS 15.6.1，Python 3.13.5 | `pytest tests/unit_tests/desktop_events tests/unit_tests/common/test_i18n_translate.py tests/unit_tests/process_cli tests/system_tests/test_desktop_events_macos.py --timeout=120` | 1188 通过，2 跳过 | Windows 专属用例在 macOS 跳过 |
| 2026-12-16 E2E-1 基线 | 真实默认模型，无桌面 Agent | `jiuwenswarm-events fire power-saving zh` | 12 s，`(new process)`，亮度 47%→22%，中文汇报 | 无 |
| 2026-12-16 E2E-2 安装 | 真实 launchd | `jiuwenswarm-events install` | 注册 3 个 LaunchAgent，桌面 Agent 1.8 s 就绪 | 无 |
| 2026-12-16 E2E-3 省电模式 ×2 | 桌面 Agent | 同 E2E-1 | 9 s / 7 s，`(desktop agent)`，各自独立 Session，正确调暗与汇报 | 亮度读数受系统自动亮度微调 |
| 2026-12-16 E2E-4 停止 | 经 `assets/mascot_popup.js` 提交 `action:0:<pid> <pid> 1` | 3 个 `CPU-Stress-Demo` | 点击到完成 8 s；选中 2 个停止，`launchd (PID 1)` 拒绝，未选 1 个仍运行，中文汇报 | 非真人点击（页面脚本模拟提交） |
| 2026-12-16 E2E-5 并发 | 两个事件同时触发 | `fire power-saving en & fire cpu-optimise "en <pid>"` | 排队，7 s + 7 s，均正确 | 无 |
| 2026-12-16 E2E-6 兜底 | `agent stop` 后 | `fire power-saving zh` | 11 s，`(new process)` | 无 |
| 2026-12-16 E2E-7 崩溃恢复 | `kill -9` 桌面 Agent | launchctl 观察 | 56 s 后新 pid 就绪（`ThrottleInterval`） | 期间事件走兜底 |
| 2026-12-16 E2E-8 监听器链路 | 重启监听器，真实 CPU 负载 | 8×`CPU-Stress-Demo` | `cpu-high 100` 触发并弹窗；「优化」经 `run:optimise:zh` 即时打开表单 | 非真人点击 |
| 2026-12-16 资源 | 桌面 Agent 进程 | `ps -o rss` | 常驻约 271 MB | 长时间运行的内存增长未观察 |

### 可见行为、副作用与证据有效范围

- 用户可见：事件弹窗不变；「省电模式」「停止」后的蜜蜂汇报出现得更快；`events.log` 与答案日志标注
  `(desktop agent)` / `(new process)`。
- 副作用：常驻进程约 271 MB；改模型/配置后需 `jiuwenswarm-events agent restart`。
- 证据对应默认模型与当日配置；更换模型提供方、Runtime 初始化流程或 `process_cli.app.run` 请求路径后需重验
  E2E-3/4/6。

## 验证结论

- 已证明范围：macOS 上常驻 Agent 正确应答两类按钮事件（省电模式、停止）、串行排队、失败兜底、崩溃恢复，
  安全复核（拒绝 PID 1、不碰未选进程）保持；耗时由 12–28 s 降至 7–9 s；`process_cli` 一次性行为不变（全量用例通过）。
- 未覆盖：Windows 常驻 Agent（未实现，仍走新进程）；长时间运行的内存与 Runtime 健康；真人点击（以页面脚本模拟）。
- 可支持的交付判断：满足"事件到来由常驻 Agent 应答、动作更快"的约定范围。
