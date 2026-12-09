---
title: Firecracker microVM 分级空闲生命周期（暂停/释放）与状态点扩展
author: alexbhyeo
id: F_20261209_1041_sandbox-idle-lifecycle
type: F
modules:
- jiuwenbox/src/jiuwenbox/models
- jiuwenbox/src/jiuwenbox/server
- jiuwenbox/src/jiuwenbox/configs
- jiuwenswarm/server/runtime/agent_adapter
- jiuwenswarm/channels/web/frontend/src/multi-session/sidebar
- jiuwenswarm/channels/web/frontend/src/i18n/locales
files:
- jiuwenbox/src/jiuwenbox/models/policy.py
- jiuwenbox/src/jiuwenbox/server/routes/policy.py
- jiuwenbox/src/jiuwenbox/server/sandbox_manager.py
- jiuwenbox/src/jiuwenbox/configs/default-policy.yaml
- jiuwenswarm/server/runtime/agent_adapter/sandbox_status.py
- jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py
- jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/useMicrovmStatus.ts
- jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.css
- jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
- jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
- tests/unit_tests/server/runtime/test_sandbox_status.py
designs:
- D-20261123-1054-firecracker-microvm-per-session
author_email: yeo.boon.hong@huawei.com
---

# Firecracker microVM 分级空闲生命周期（暂停/释放）与状态点扩展

## 元信息

| 项 | 值 |
|---|---|
| 范围 | 在已有的会话侧栏状态点（`F_20261208_1555_microvm-status-dot.md`，绿/橙/蓝只读展示）之上，给 `jiuwenbox-firecracker` 沙箱接入**真实**的两级空闲生命周期：空闲 15 分钟后暂停（释放 vCPU，保留内存），空闲达到 45 分钟（同一条 last-activity 时间线，不是暂停后重新计时）后彻底删除（释放 vCPU + 内存）；状态点新增灰色表示"已释放"。同时为暂停态补上安全网——`openjiuwen` 外部依赖里的沙箱 exec 重试逻辑原本只认"404 已删除"，不认"409 已暂停"，这次本地补丁让空闲会话返回时能自动恢复/重试而不是直接报错 |
| 参照 | `D-20261123-1054-firecracker-microvm-per-session` §9 "会话结束/闲置即销毁或挂起"——本次是该设计条目的落地实现 |
| 测试基线 | jiuwenbox 侧（`TimeoutPolicy` 校验器）用独立 Python import 方式验证，无法在本机 Windows 上跑 `jiuwenbox` 自己的 pytest（见"已知限制"）；jiuwenswarm 侧 `tests/unit_tests/server/runtime/test_sandbox_status.py` 见下方"验证" |
| 范围约束 | 按用户确认：暂停态复用既有蓝色；新增灰色表示"已释放"；必须同时实现安全的 resume/recreate，不能"暂停但不管恢复" |

## 背景

已有的状态点（见关联设计 `F_20261208_1555_microvm-status-dot.md`）是纯只读展示：会话空闲超过 15 分钟后圆点只是消失，底下真实的 Firecracker microVM 并不会被回收——因为当时没有任何空闲淘汰策略真正作用在 `jiuwenbox-firecracker` 沙箱上。用户这次明确要求把这个 15 分钟信号接上真实动作，并加一级：

- **空闲 15 分钟 → 暂停**：释放 vCPU，保留内存/状态，圆点变蓝。
- **空闲 45 分钟（15 + 再 30 分钟）→ 彻底释放**：停止/删除，释放 vCPU 和内存，圆点变灰（新色）。

## 实施

### 1. jiuwenbox（本仓，`jiuwenbox/src/jiuwenbox/`）

| 文件 | 改动 |
|---|---|
| `models/policy.py` | `TimeoutPolicy` 新增 `idle_pause_timeout: float \| None`（与既有 `idle_timeout` 相同的 None/≤0 禁用归一化规则，`field_validator` 复用）；新增 `model_validator`：设置了 `idle_pause_timeout` 但未设置 `idle_timeout` 时报错（暂停级不能脱离删除级单独生效），`idle_pause_timeout >= idle_timeout` 时报错 |
| `server/routes/policy.py` | `UpdateTimeoutRequest` 新增同名可选字段；`update_timeout()` 已有的 `exclude_unset=True` 合并逻辑直接覆盖新字段，无需额外分支；更新了返回日志行 |
| `server/sandbox_manager.py` | `_idle_reaper_loop` 从单一"淘汰 READY"重写为两级：`READY` 沙箱且其 runtime 支持 `pause`（目前仅 Firecracker）且空闲超过 `idle_pause_timeout` → 调 `pause_sandbox`（审计原因 `idle_pause_timeout`）；`READY` 沙箱不支持 pause 或未配置 `idle_pause_timeout` → 保持原行为，空闲超过 `idle_timeout` 直接删除（向后兼容非 Firecracker runtime）；`PAUSED` 沙箱（新增的 phase 过滤分支，原来只看 `READY`）空闲超过 `idle_timeout` → 删除。两级共享同一条 `last_active_at` 时间线：确认过 `pause_sandbox` 不会刷新 `last_active_at`，所以"暂停后继续计时到删除"不需要额外的时间戳字段 |
| `configs/default-policy.yaml` | 扩充 `timeout: {}` 配置项周围的中文注释，说明 `idle_pause_timeout` 语义、共享时间线的原因，给出一组 900s/2700s 的示例配置并注明"15 分钟无活动先暂停"/"累计 45 分钟无活动彻底淘汰" |

全局策略而非按沙箱配置（`PUT /api/v1/timeout` 作用于整个 `SandboxManager.policy.timeout`，这是沿用已有的架构约束，本次未改变）。

### 2. jiuwenswarm（本仓，`jiuwenswarm/`）

| 文件 | 改动 |
|---|---|
| `server/runtime/agent_adapter/sandbox_status.py` | `MicrovmColor` 新增 `"gray"`；新增具名常量 `_IDLE_PAUSE_AFTER_SECONDS = 900`、`_IDLE_RELEASE_AFTER_SECONDS = 2700`（取代原来只服务于"隐藏陈旧会话"的 `_RECENT_ACTIVITY_WINDOW_SECONDS`）；`_PHASE_TO_COLOR` 新增 `"stopped"`/`"deleting"` → gray（防御性映射，jiuwenbox 删除后状态即清空，实际很少真的观察到这两个 phase）；`_fetch_one` 新增对 `httpx.HTTPStatusError` 的显式捕获：确认的 404（沙箱已被淘汰）→ 返回 `"gray"`，其余异常（超时/网络/5xx）→ 仍返回 `None`（不产出颜色，避免瞬时故障被误报成"已释放"）；**移除了 `_is_recently_active` 这个硬性门槛**（及其调用、对应单测）——真实分级状态落地后，一个空闲 20 分钟的会话应该如实显示蓝色（沙箱真的被暂停了），而不是被隐藏；隐藏反而会复现这个过滤器最初要修的那个 bug（"老会话显示错误颜色"）。`_session_has_tool_call` 这道门槛保留，它仍然正确排除了从未真正用过沙箱的会话 |
| `server/runtime/agent_adapter/sysop_builder.py` | `create_sandbox_sysop_card` 的 `jiuwenbox-firecracker` 分支内新增：从 `sandbox_status` 导入 `_IDLE_PAUSE_AFTER_SECONDS`/`_IDLE_RELEASE_AFTER_SECONDS`，把 `idle_ttl_seconds`（函数参数）强制覆盖为 `_IDLE_RELEASE_AFTER_SECONDS`，并把 `extra_params["idle_pause_timeout"] = _IDLE_PAUSE_AFTER_SECONDS`。这是产品行为（15/45 分钟），不是调用方可配置项，因此直接覆盖调用方传入的 `idle_ttl_seconds`，而不是作为可选透传参数——这样状态点的阈值假设和服务端实际配置的策略永远不会漂移 |
| `channels/web/frontend/src/multi-session/sidebar/useMicrovmStatus.ts` | `MicrovmColor` 类型新增 `'gray'` |
| `channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.css` | 新增 `[data-variant="gray"]` 规则，复用既有语义变量 `--color-text-tertiary`（未新增变量，未写死十六进制，符合 `channels/web/frontend/AGENTS.md` 的颜色规则） |
| `channels/web/frontend/src/i18n/locales/en.json` / `zh.json` | `multiSession.microvmStatus` 新增 `gray` 文案（"MicroVM released (idle)" / "MicroVM 已释放（空闲）"），并把既有 `blue` 文案补充"(idle)"/"（空闲）"后缀，避免用户误以为蓝色是用户手动暂停 |
| `tests/unit_tests/server/runtime/test_sandbox_status.py` | 移除 `_is_recently_active` 相关的全部单测与 fixture；新增：`test_long_idle_session_reports_real_paused_state_instead_of_no_dot`（替换原来的"陈旧会话应隐藏"用例，断言陈旧会话现在应如实显示蓝色）、`test_fetch_one_stopped_or_deleting_firecracker_maps_to_gray`、`test_fetch_one_confirmed_404_maps_to_gray`、`test_fetch_one_other_http_error_has_no_color`（区分确诊 404 与其它瞬时错误） |

### 3. openjiuwen 外部依赖本地补丁（尚未提交上游 openjiuwen 仓库）

> **这是本次改动里唯一不随本仓提交持久化的部分**：补丁直接改在 `.venv/Lib/site-packages/openjiuwen/extensions/sys_operation/sandbox/providers/jiuwenbox.py`，下次 `uv sync`/重装依赖会被覆盖掉。写这一节是为了让用户把改动转给 Openjiuwen 团队跟进一个真正的上游 PR。

**背景/问题**：jiuwenbox 的 `exec_in_sandbox` 要求沙箱处于 `READY` 态，否则抛 `SandboxStateError` → HTTP 409（`server/app.py`，`{"error": "Cannot exec in sandbox '<id>': state is <phase>"}`）。`openjiuwen` 的 `_JiuwenBoxProviderMixin` 已经有一条针对 404（沙箱已删除）的自动重建重试路径（`_execute_with_sandbox_retry` / `_recreate_sandbox_after_loss` / `_is_sandbox_not_found_error`），但完全没有处理 409（沙箱只是被暂停）的分支——如果不补这个口子，一旦真正开启 15 分钟自动暂停，任何在暂停期间恢复活动的会话都会直接收到一个 409 报错，而不是透明地继续工作，这正是用户要求"实现 resume/recreate"的原因。

**改动内容**（文件：`openjiuwen/extensions/sys_operation/sandbox/providers/jiuwenbox.py`）：

1. 新增 `_SANDBOX_WRONG_STATE_RE` 与 `_is_sandbox_paused_state_error(exc)`：匹配 jiuwenbox 409 响应体里 `"Cannot exec in sandbox ...: state is paused"` 这个具体消息模式（镶在 `error`/`detail`/`message` 任一 key 下，或裸文本），与既有的 `_is_sandbox_not_found_error` 写法完全对称。
2. `_JiuwenBoxClient` 新增 `resume_sandbox(sandbox_id)` 方法（`POST /api/v1/sandboxes/{id}/resume`），与 `delete_sandbox` 同样的简单模式；`set_idle_timeout` 新增 `idle_pause_timeout` 具名参数，纳入 `PUT /api/v1/timeout` 的部分更新 body。
3. 新增 `_run_op_with_resume_retry(op, sandbox_id)`：先跑一次 `op`；若命中 `_is_sandbox_paused_state_error`，调用 `resume_sandbox` 后再跑一次 `op`；除此之外的任何错误（包括恢复后第二次仍失败，例如恢复和删除之间的竞态）原样向上抛，交给外层既有的 404/重建循环在下一轮处理。`_execute_with_sandbox_retry`（9 个真实工具操作调用点共用的中心包装器)把原来裸的 `asyncio.to_thread(op, sandbox_id)` 换成走这个新 helper。另外发现 `_run_exec_pipeline`（`execute_cmd` 这个最常用的 shell 执行工具走的是这条独立的 a→b→c→d 管线，**不经过** `_execute_with_sandbox_retry`）里有一处结构相同的裸调用，同样换成了 `_run_op_with_resume_retry`——否则日常 shell 命令执行这条最主要的路径不会受益于这次恢复逻辑，`resume/recreate` 的安全网会名存实亡。
4. `_idle_timeout_from_launcher()` 返回值从 `(idle_timeout, idle_check_interval)` 扩成 `(idle_timeout, idle_pause_timeout, idle_check_interval)`，新增读取 `extra_params["idle_pause_timeout"]`（与已有的 `idle_check_interval` 读取方式一致）；`_configure_server_idle_timeout()` 相应把这个新值穿透进 `set_idle_timeout(...)` 调用与缓存 key。

**给 Openjiuwen 团队的建议**：这组改动目前只验证了语法（`py_compile`）与 jiuwenswarm 侧的调用点衔接，未在 openjiuwen 自己的测试套件下跑过（本机没有该仓库的源码/测试环境）。建议走一个独立 PR，并在评审里重点确认：(a) 409 消息模式匹配是否该做得更宽松/更严格（当前只认 `state is paused`，不认其它非 ready 态）；(b) `_run_op_with_resume_retry` 的"只重试一次"边界是否符合 openjiuwen 自己的重试预算约定；(c) `_run_exec_pipeline` 和 `_execute_with_sandbox_retry` 两条独立重试路径是否应该在上游合并为一条，避免未来再出现"只改了一处漏了另一处"的情况。

## 已知限制 / 遗留问题

| 项 | 说明 |
|---|---|
| openjiuwen 补丁未持久化 | 见上方"第 3 节"，本地 `.venv` 补丁会在下次 `uv sync` 时丢失，需要走独立 PR 到 openjiuwen 上游仓库才能让其他开发者/CI 持续受益 |
| 无法在本机 Windows 跑 jiuwenbox 自己的测试 | `jiuwenbox/src/jiuwenbox/server/workspace.py` 导入 POSIX-only 的 `pwd` 模块，`pytest` 收集阶段即报 `ModuleNotFoundError: No module named 'pwd'`，与 `PYTHONPATH` 设置无关——这是 jiuwenbox 本身只能跑在 Linux（需要 bwrap/Firecracker/KVM）的架构约束，不是本次改动引入的问题。`TimeoutPolicy` 新校验器改为用独立的纯 Python import 脚本验证（通过：合法配置接受、`idle_pause_timeout >= idle_timeout` 拒绝、缺 `idle_timeout` 时拒绝） |
| 本机真实运行的 jiuwenbox 服务未重新验证 | 真实服务跑在 Docker 容器 `jiuwenbox-fc-manage3`（镜像 `jiuwenbox-firecracker:manage-firecracker`）里，源码未挂载进容器、容器内也没有装 pytest——本次改动要在真实环境里生效，需要重建该镜像并重启容器，这个操作本次会话里未执行（遵循"用户自己启停服务"的约定），需要用户确认后再做一次真实的分级暂停/释放端到端验证 |
| 45 分钟删除阈值是从 15 分钟暂停阈值顺延 | `_IDLE_RELEASE_AFTER_SECONDS = 2700`（45 分钟）是按用户原话"15 分钟暂停，再 30 分钟释放"直接换算的产品行为常量，不是任何已有权威依据；如果后续反馈"释放得太快/太慢"，这是第一个该检查的参数（与状态点原有的"15 分钟活跃窗口是经验值"同类备注，见关联设计） |

## 验证

- jiuwenbox `TimeoutPolicy` 校验器：独立 Python import 脚本验证（非 pytest，原因见上表），覆盖合法配置、`idle_pause_timeout >= idle_timeout` 拒绝、缺 `idle_timeout` 时 `idle_pause_timeout` 单独设置被拒绝三种情形，均通过。
- jiuwenswarm `tests/unit_tests/server/runtime/test_sandbox_status.py`：`uv run pytest` 验证中（见本文档提交时的最新状态；若需要确认结果，重新执行该命令）。
- 前端类型检查：待执行 `npx tsc --noEmit -p tsconfig.json`。
- 手动端到端（真实 Firecracker 沙箱 + 真实 15/45 分钟或缩短的测试窗口）：未执行，取决于上表"本机真实运行的 jiuwenbox 服务未重新验证"的镜像重建决策。
