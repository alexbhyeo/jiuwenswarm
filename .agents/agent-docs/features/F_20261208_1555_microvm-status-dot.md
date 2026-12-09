---
title: 会话侧栏 MicroVM 状态指示点
author: alexbhyeo
id: F_20261208_1555_microvm-status-dot
type: F
modules:
- jiuwenswarm/server/runtime/agent_adapter
- jiuwenswarm/server/runtime/gateway_adapter
- jiuwenswarm/common/schema
- jiuwenswarm/channels/web/frontend/src/multi-session/sidebar
files:
- jiuwenswarm/server/runtime/agent_adapter/sandbox_status.py
- jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py
- jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
- jiuwenswarm/server/runtime/gateway_adapter/project_adapter.py
- jiuwenswarm/server/dispatch.py
- jiuwenswarm/common/schema/message.py
- jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/useMicrovmStatus.ts
- jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.tsx
- jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.css
- jiuwenswarm/channels/web/frontend/src/features/workspace/projectRegistryClient.ts
- jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
- jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
- tests/unit_tests/server/runtime/test_sandbox_status.py
- tests/unit_tests/server/runtime/test_sysop_builder_sandbox_status_hook.py
designs: []
design_note: 直接在本次实施前于对话中与用户确认范围（哪些会话、三色含义），未形成独立 D 文档。
author_email: yeo.boon.hong@huawei.com
---

# 会话侧栏 MicroVM 状态指示点

> **后续更新**：本文档"过度着色修复二"里引入的 `_is_recently_active`（15 分钟活跃窗口）已在
> `F_20261209_1041_sandbox-idle-lifecycle.md` 中被移除——该窗口此后变成了真实的服务端空闲暂停阈值
> （`_IDLE_PAUSE_AFTER_SECONDS`），陈旧会话不再被隐藏，而是如实显示沙箱的真实状态（蓝/灰）。三色体系
> 本身也扩展为四色（新增灰色"已释放"）。详见该文档。

## 元信息

| 项 | 值 |
|---|---|
| 范围 | web 前端会话侧栏（任务列表）为每个会话显示一个 Firecracker microVM 沙箱状态点（绿/橙/蓝）；新增只读聚合接口 `project.get_microvm_status`；`openjiuwen` 侧新增一个只读 passthrough 方法 |
| 参照 | agent-core 自带的 Firecracker playground（`deploy/firecracker/playground/frontend`）同款状态点交互，但数据来源改为生产路径的 `SandboxGateway`，而非 playground 专用的 FcSessionManager |
| 测试基线 | `tests/unit_tests/server/runtime/test_sandbox_status.py`（23 个用例，含两次过度着色修复的追加用例）+ `tests/unit_tests/server/runtime/test_sysop_builder_sandbox_status_hook.py`（4 个用例）全部通过；前端 `tsc --noEmit` 通过；手动 Playwright 端到端验证——绿/蓝两色及"无点"均在真实浏览器里验证通过，orange 因 jiuwenbox 创建接口同步阻塞的架构限制无法在真实环境里观察到（见"验证"与"已知限制"） |
| 范围约束 | 按用户确认：所有侧栏会话都参与（不止当前打开的会话）；仅 Firecracker microVM 显示点，其余（无沙箱、process/bwrap 沙箱、不可达）不显示点；轮询而非实时推送 |

## 架构图与请求流程

下面两张图分别覆盖"写入"（沙箱真正被创建、登记表被写入）与"读取"（侧栏轮询、圆点取色）两条路径——这两条路径发生在不同的 OS 进程里，彼此只通过磁盘上的登记表文件通信，是本功能最核心、也最容易被误解的地方，见下方架构图里的进程边界。

### 架构图（组件与进程边界）

```mermaid
flowchart TB
    subgraph Browser["浏览器"]
        Sidebar["ConversationSidebar.tsx"]
        Hook["useMicrovmStatus.ts\n(每 7s 批量轮询)"]
        Sidebar --> Hook
    end

    subgraph Gateway["agent-gateway（独立进程/仓）"]
        GW["WS 路由\nprotocol_methods._ensure_req_method"]
    end

    subgraph Front["Front 进程（AgentWebSocketServer）"]
        Adapter["ProjectAdapter.handle\n(project.get_microvm_status)"]
        Status["sandbox_status.get_microvm_status()"]
        Adapter --> Status
    end

    subgraph Worker["Worker 子进程（按 session 派生，与 Front 是不同 OS 进程）"]
        Harness["Agent Harness 执行工具调用"]
        Provider["_JiuwenBoxProviderMixin\n._get_sandbox_id()"]
        Hook2["lifecycle_hook(after_create)\n(sysop_builder.attach_sandbox_status_lifecycle_hook)"]
        Harness --> Provider --> Hook2
    end

    Registry[("磁盘登记表\n&lt;agent_root&gt;/agent/sandbox_status/\n&lt;isolation_key&gt;.json")]

    JiuwenBox["jiuwenbox HTTP 服务\nGET/POST /api/v1/sandboxes/{id}"]
    VM["Firecracker microVM"]

    Hook -- "WS: project.get_microvm_status(session_ids)" --> GW
    GW --> Adapter
    Status -- "读 isolation_key -> (base_url, sandbox_id)" --> Registry
    Status -- "GET /api/v1/sandboxes/{id}\n(每个命中会话一次，1.5s 超时)" --> JiuwenBox
    JiuwenBox --> VM
    Status -- "{session_id: color}" --> Adapter
    Adapter --> GW
    GW --> Hook
    Hook --> Sidebar

    Hook2 -- "record_sandbox_created(isolation_key, base_url, sandbox_id)\n(写文件)" --> Registry
    Provider -- "POST /api/v1/sandboxes\n(同步阻塞至 ready，~10-27s)" --> JiuwenBox

    style Registry fill:#fff3cd,stroke:#b38600
    style Front fill:#e8f0fe,stroke:#4472c4
    style Worker fill:#fde8e8,stroke:#c0392b
    style Browser fill:#eafaf1,stroke:#2e8b57
```

### 流程图一：读取路径（侧栏圆点如何取色）

```mermaid
sequenceDiagram
    autonumber
    participant FE as 浏览器<br/>useMicrovmStatus
    participant GW as agent-gateway
    participant Front as Front 进程<br/>ProjectAdapter
    participant SS as sandbox_status.py
    participant Reg as 磁盘登记表
    participant JB as jiuwenbox HTTP 服务

    loop 每 7s，批量轮询当前侧栏可见的 session_ids
        FE->>GW: project.get_microvm_status(session_ids)
        GW->>Front: 转发（已在三处登记表中注册，不再被判定为未知方法）
        Front->>SS: get_microvm_status(session_ids)
        SS->>Reg: 读取全部 {isolation_key: (base_url, sandbox_id)}
        loop 对每个请求中的 session_id
            SS->>SS: _session_metadata(session_id) 读 metadata.json
            SS->>SS: _isolation_key_from_metadata(meta)<br/>与登记表的 key 比对
            SS->>SS: _is_recently_active(meta)<br/>(last_message_at 在 15 分钟内？)
            SS->>SS: _session_has_tool_call(session_id)<br/>(历史里有 chat.tool_call？)
            Note over SS: 三者都满足才继续；<br/>否则该 session 不产出颜色（无点）
        end
        par 对每个命中的 (base_url, sandbox_id) 并发查询
            SS->>JB: GET /api/v1/sandboxes/{sandbox_id}
            JB-->>SS: {"phase": ..., "runtime": ...}
        end
        SS->>SS: runtime != "firecracker" → 丢弃<br/>否则 phase 映射：ready→green / provisioning→orange / paused→blue
        SS-->>Front: {session_id: color, ...}
        Front-->>GW: 响应
        GW-->>FE: 响应
        FE->>FE: 渲染 .conversation-list-item__microvm-status-dot<br/>(data-variant=color)
    end
```

### 流程图二：写入路径（沙箱创建如何让登记表知道）

```mermaid
sequenceDiagram
    autonumber
    participant User as 用户（浏览器发消息）
    participant Front as Front 进程
    participant Worker as Worker 子进程（该 session 专属）
    participant Builder as sysop_builder.py
    participant Provider as jiuwenbox Provider<br/>(_JiuwenBoxProviderMixin)
    participant JB as jiuwenbox HTTP 服务
    participant Reg as 磁盘登记表

    User->>Front: 发送消息（如"执行 shell 命令…"）
    Front->>Worker: 派发任务（经 named-pipe IPC）
    Note over Builder: 会话构建阶段（interface_deep.py）：<br/>create_sandbox_sysop_card() 之后<br/>显式调用 attach_sandbox_status_lifecycle_hook(card)，<br/>把闭包塞进 extra_params["lifecycle_hook"]
    Worker->>Worker: Agent Harness 决定调用工具（如 bash）
    Worker->>Provider: _get_sandbox_id()（惰性，首次调用才创建）
    alt 本进程内存里尚无缓存（_shared_sandbox_ids 未命中）
        Provider->>JB: POST /api/v1/sandboxes<br/>(sandbox_runtime=jiuwenbox-firecracker)
        Note over JB: 同步阻塞，内部走完<br/>provisioning → ready 才返回<br/>（实测约 10~27 秒）
        JB-->>Provider: {"id": sandbox_id, "phase": "ready", ...}
        Provider->>Provider: lifecycle_hook("after_create",<br/>{"sandbox_id": sandbox_id})
        Provider->>Builder: 触发 attach 时注册的闭包
        Builder->>Reg: record_sandbox_created(isolation_key, base_url, sandbox_id)<br/>写 &lt;isolation_key&gt;.json
    else 本进程内存已缓存
        Provider-->>Worker: 直接返回缓存的 sandbox_id（不再触发 hook，不重写登记表）
    end
    Provider-->>Worker: sandbox_id
    Worker->>JB: 实际执行工具调用（exec 等）
    JB-->>Worker: 命令输出
    Worker-->>Front: 结果流式返回
    Front-->>User: 展示结果
```

**读这两张图时要注意的两个反直觉点：**

1. 写入路径里 `POST /api/v1/sandboxes` 是**同步阻塞**的——jiuwenswarm 这一侧永远拿不到一个仍处于 `provisioning` 的 `sandbox_id`，这正是 orange 无法在真实环境里被观察到的根因（见"已知限制"）。
2. 读取路径里的三个过滤条件（isolation_key 匹配、15 分钟活跃、真实工具调用历史）**都是必要而非充分**条件，且分别对应三次不同的问题发现：第一版实现只有条件一，之后依次补上条件三、条件二，才解决了"所有会话都变绿"的两次误报（见"实施要点"与"验证"）。

## 实施要点

实施过程中否定了两版中间设计（均记录在下方"验证"的诊断链路里），最终落地的是第三版：

| 主题 | 实际做法 |
|---|---|
| 状态来源（最终版） | jiuwenbox（`jiuwenbox-firecracker`）沙箱的创建完全不经过 `openjiuwen` 的 `SandboxGateway`/`SandboxRecord` 存储——真正的创建点是 `openjiuwen/extensions/sys_operation/sandbox/providers/jiuwenbox.py::_JiuwenBoxProviderMixin._get_sandbox_id()`，它在首次真正调用工具时惰性创建沙箱，并只把 `isolation_key -> sandbox_id` 映射写进**本进程内存**的类级字典 `_shared_sandbox_ids`。而 `project.get_microvm_status` 由 Front 进程（处理 WS 请求的那个进程）提供服务，真正执行 agent 任务、惰性创建沙箱的是**另一个**按 session 派生的 Worker 子进程（`jiuwenswarm.server.worker.main`）——两者是不同的 OS 进程，类级内存字典天然不跨进程可见。联调中用 PID 打点直接证实了这一点：`get_microvm_status` 稳定跑在一个 PID 里，而创建点在该 PID 里从未出现过一次日志，即使 jiuwenbox 一侧确认了新沙箱真的在同一时间窗口内创建成功 |
| 跨进程落地方式 | 不再依赖 `SandboxGateway` 的任何存储；改为 jiuwenswarm 自己维护一个按 `isolation_key` 分片的文件登记表（`get_agent_root_dir() / "sandbox_status" / "<isolation_key>.json"`，内容仅 `{"base_url", "sandbox_id"}`）：`sandbox_status.py::record_sandbox_created()` 在 Worker 进程里写入，`sandbox_status.py::_cached_sandboxes()` 在任意进程（含 Front）里读回。读写双方不共享内存，只共享磁盘路径，天然跨进程 |
| 写入时机：jiuwenbox 自带的 `lifecycle_hook` | `_JiuwenBoxProviderMixin._get_sandbox_id()` 在创建完成后会调用 `extra_params["lifecycle_hook"]("after_create", {"sandbox_id": ...})`（openjiuwen 已有机制，jiuwenswarm 之前从未使用）。`sysop_builder.py` 新增 `attach_sandbox_status_lifecycle_hook(card)`：读出 `card.gateway_config.isolation.custom_id`（即 isolation_key）与 `launcher_config.base_url`，构造一个闭包塞进 `extra_params["lifecycle_hook"]`，`after_create` 时调用 `record_sandbox_created(isolation_key, base_url, sandbox_id)` |
| 为什么不直接在 `create_sandbox_sysop_card()` 里塞这个 hook | 踩坑：`create_sandbox_sysop_card()` 是 `assembly.py`/`remote_member_bootstrap.py` 团队成员沙箱规格构建也复用的同一个函数，其产出的 `SysOperationCard` 需要能 `model_dump(mode="json")` 序列化用于团队成员分发（`tests/agents/swarm/test_team_sandbox_injection.py::test_injected_specs_survive_serialization_roundtrip` 就是回归用例）。往 `extra_params`（`dict[str, Any]` 字段）里塞一个原始 Python 闭包会让这个序列化直接抛 `PydanticSerializationError: Unable to serialize unknown type: <class 'function'>`，首次实现时确实把这条已有测试跑崩了。改为只在单会话调用点——`interface_deep.py::_create_sandbox_sys_operation()`（同进程构建、同进程消费，不会被序列化分发）——显式调用 `attach_sandbox_status_lifecycle_hook(card)`，不碰共享 builder 本身，团队成员路径完全不受影响 |
| jiuwenswarm 新模块 | `server/runtime/agent_adapter/sandbox_status.py::get_microvm_status(session_ids)`：读 `_cached_sandboxes()` 登记表，按每个会话重新算出的 `isolation_key` 命中；对命中的每个 `(base_url, sandbox_id)` 发一次短超时（1.5s）、best-effort 的 `GET {base_url}/api/v1/sandboxes/{sandbox_id}`（复用 openjiuwen 公开的 `build_jiuwenbox_http_client`，带 UDS/Bearer token 处理，而非裸 `httpx`），读取 jiuwenbox 实时返回的 `{"phase":..., "runtime":...}`；`runtime != "firecracker"` 或请求失败 → 该会话不产出状态；否则按 `phase` 映射：`ready`→green，`provisioning`→orange，`paused`→blue |
| 已废弃但未清理的早期尝试 | 第二版设计曾给本机 `.venv` 里的 `openjiuwen` 安装包本地打过两处 patch：`SandboxGateway.list_records()`（`gateway.py`）与 `InMemorySandboxStore.list_records()`（`sandbox_store.py`）。最终版完全不依赖 `SandboxGateway` 的存储，这两处 patch 已是死代码，但因为只是本机 site-packages 的本地补丁（不随仓库提交、`uv sync` 会清掉），未在本次改动里特意撤销；同样给 `jiuwenbox.py` 的 `_JiuwenBoxProviderMixin` 加过一个 `all_cached_sandboxes()` classmethod（同样本地 patch），最终版也没有用它（`_cached_sandboxes()` 改读文件登记表而非这个 in-process 缓存）——如果要把这版设计提交回 `agent-core` 上游，这两处都不需要带上 |
| 协议方法注册 | 走 `jiuwenswarm/common/schema/message.py` 里已有的 `_ensure_req_method` 补位机制（`PROJECT_GET_MICROVM_STATUS` / `project.get_microvm_status`），因为该方法尚未进入上游已发布的协议包；在 `project_adapter.py::handle()` 新增分支直接 `await get_microvm_status(...)`（不走 `_run_threaded`，因为本身就是原生 async I/O）；在 `server/dispatch.py` 登记到 `handle_gateway_adapter`；**没有**加入 `server/control/methods.py` 的 `CONTROL_PROJECT_METHODS`——那条轻量只读路径（`project_repository.py`）跑在不持有完整 Agent 运行时内存状态的 Front Control 进程里，够不到 in-process 的 `SandboxGateway` 单例，加进去会在该路径下永远拿到空结果 |
| 新方法需要三处独立登记（联调中发现，已全部补齐） | 实测发现一个新 WS 方法除了 `message.py` 的 `_ensure_req_method` 外，还有两处必须同步登记，否则请求会被更早的一层拦截、悄悄降级成"当聊天处理"（表现为耗时 ~20s 才返回、`AgentObservability` 打出 `mode=agent`，而不是报错）：(1) **`agent-gateway` 仓**（`agent_gateway/common/protocol_methods.py`，独立 git 仓 `gitcode.com/openJiuwen/agent-gateway`，锁定 commit，本机未克隆、只有 `.venv/Lib/site-packages` 里的安装产物）维护了自己的一份 `_ensure_req_method` 镜像列表，`parse_request_method` 靠它判断方法是否存在；不存在时网关直接短路成 `METHOD_NOT_FOUND`，请求根本不会转发到 AgentServer。(2) jiuwenswarm 自身的 `project_adapter.py::ProjectAdapter.methods`（`AdapterRegistry` 的注册表，`jiuwenswarm/server/runtime/gateway_adapter/base.py`）必须把新方法的 value 加进这个 `frozenset`，否则 `_adapter_registry.get(method)` 返回 `None`，请求会穿过 if/elif 链一路掉到底部的默认聊天处理。本次已把 `PROJECT_GET_MICROVM_STATUS` 补进 `ProjectAdapter.methods`（jiuwenswarm 仓内，已提交）；agent-gateway 一侧目前只在本机 `.venv` 里做了对应的本地 patch（纯新增一行，镜像仓内其它条目的写法），**未推到 `agent-gateway` 仓**——下次 `uv sync` 若重新拉取/重装该依赖会被覆盖掉，需要另开 PR 到 `gitcode.com/openJiuwen/agent-gateway` 才能让这条链路对其他开发者/CI 也生效 |
| 前端轮询 | 新增 `useMicrovmStatus(sessionIds)` hook（`multi-session/sidebar/useMicrovmStatus.ts`），每 7s 批量调用一次 `project.get_microvm_status`，返回 `{session_id: color}`；在 `ConversationSidebar.tsx` 里用已经存在的 `observedSidebarSessions`（侧栏当前可见会话的去重并集）喂给这个 hook，避免另起一套可见性计算 |
| 前端渲染 | 复用既有的 `.conversation-list-item__status-dot` 圆点视觉范式，新增 `.conversation-list-item__microvm-status-dot`，颜色完全走仓库既有的语义主题变量 `--color-feedback-success` / `-warning` / `-info`（`styles/themes/default/light.css` 里已经存在，未新增变量），不写死十六进制，符合 `channels/web/frontend/AGENTS.md` 的颜色规则 |
| data-testid | 按 `channels/web/AGENTS.md` 的生成规则，在既有 `multi-session` 前缀下新增 `multi-session-conversation-list-item-microvm-status`，颜色态用 `data-variant="green"\|"blue"\|"orange"` 区分（互斥态，同一元素） |
| 过度着色修复一：要求真实工具调用 | 首次真实联调后用户反馈"侧栏里所有会话都是绿点"：按 isolation_key 匹配本身只能证明"这个会话的工具调用*会*路由到这个沙箱"，不能证明它*真的*调用过。`project_dir` 为空字符串的回退 isolation_key 尤其会把本次会话中调试用的空内容探针会话（`debug_ws.py` 留下的、`message_count=0`、从未触发任何工具调用）也牵连进来。修复：`sandbox_status._session_has_tool_call(session_id)` 读该会话 `load_history_records()`，要求历史里至少出现过一条 `event_type == "chat.tool_call"`，否则不产出颜色 |
| 过度着色修复二：要求会话近期活跃 | 修复一之后用户进一步反馈：即使排除了零工具调用的探针会话，仍有大量"几十分钟到一小时前"的历史会话（本次会话早期 E2E 调试遗留、确实真实执行过 shell 命令）继续显示绿点——这些会话虽然"用过"沙箱，但早已不是"正在使用"：沙箱是按项目共享的，只要同一 isolation_key 下任意时刻有新会话在用，所有历史会话都会被动跟着亮。修复：新增 `sandbox_status._is_recently_active(meta)`，取会话 metadata 的 `last_message_at`（取不到则依次回退 `last_user_message_at`、`created_at`），要求距今不超过 `_RECENT_ACTIVITY_WINDOW_SECONDS`（15 分钟，模块内命名常量）才继续参与着色；超出窗口的会话视为"已沉淀的历史"，不再显示点，即使 isolation_key 匹配且确实调用过工具。`get_microvm_status()` 现在对每个候选会话只读一次 metadata（`_session_metadata`），再从同一份 dict 派生 isolation_key（`_isolation_key_from_metadata`）与活跃性（`_is_recently_active`），避免重复 IO |
| “orange”（provisioning）为什么架构上摸不到活的 | 端到端验证阶段专门定位过一次：直接绕开 jiuwenswarm，用 `curl -X POST http://127.0.0.1:18321/api/v1/sandboxes` 直建一个探针沙箱并计时，HTTP 调用本身阻塞了约 27 秒才返回，返回时 `phase` 已经是 `"ready"`（`created_at` 与 `started_at` 相差同样是十几到二十余秒）。也就是说 jiuwenbox 的创建接口本身是**同步**的——`_JiuwenBoxProviderMixin._get_sandbox_id()`（进而 `attach_sandbox_status_lifecycle_hook` 挂的 `after_create` 回调）只有在沙箱已经跑到 `ready` 之后才能拿到 `sandbox_id` 并写登记表；在那之前，jiuwenswarm 这一侧完全没有任何已知的 `sandbox_id` 可供 `get_microvm_status` 去问"你现在是不是 provisioning"。两次尝试过用更密的轮询间隔（1.5s/0.3s）去抓这个窗口，均只观察到"无点 → 绿点"或"短暂无点 → 绿点"，从未观察到 orange，与这个发现一致——**不是** `_fetch_one()`/`_PHASE_TO_COLOR` 的映射逻辑有问题（该映射本身有单测覆盖，`"provisioning"` 字面值也和 jiuwenbox OpenAPI 的 `SandboxPhase` 枚举完全一致），而是当前这条同步创建路径根本不会把处于 provisioning 阶段的沙箱暴露给 jiuwenswarm。真要让 orange 在真实场景里出现，需要 jiuwenbox 一侧提供异步创建语义（创建调用立即返回一个 provisioning 态的 `sandbox_id`），这超出本次改动范围，记在下面"已知限制" |

## 已知限制（有意，非缺陷）

| 限制 | 说明 |
|---|---|
| 按项目而非按会话 | 沙箱本身是按 `project_dir` 哈希（或无项目目录时固定的 `"project_default"`）共享的，不是按单个会话；同一 isolation_key 下的多个会话会显示同一个点颜色——这是对真实架构的如实反映，不是 bug。本机联调时所有"新建任务"会话都落在 `project_default` 上，因此侧栏里全部会话一起变绿，符合预期 |
| 登记表只增不减 | `record_sandbox_created()` 只在沙箱创建成功时写入，没有对应的删除/过期清理；沙箱被 `release_sandbox`/`delete_sandbox` 之后，对应的 `<isolation_key>.json` 文件仍留在磁盘上，下次 `_cached_sandboxes()` 读到的 `(base_url, sandbox_id)` 会对一个已不存在的沙箱发状态请求——`_fetch_one()` 对 404/连接失败统一返回 `None`（不产出颜色），所以表现上无害，只是文件会随时间缓慢累积，留作后续增强（例如在 `release_sandbox` 路径或 TTL 清理里一并删除对应文件） |
| 轮询而非推送 | 每 7s 轮询，不是状态变化的实时推送；推送需要在 jiuwenbox 侧或登记表写入点接入事件通知，留作后续增强 |
| cron 触发产生的子会话未纳入 | `ConversationSidebar.tsx` 里 cron 任务展开后显示的 `triggerSessions` 列表项未接入状态点（这些会话不在 `observedSidebarSessions` 的轮询批次里），按用户给出的截图范围（普通任务列表）判断不在本次范围内 |
| 团队成员会话暂不支持 | `attach_sandbox_status_lifecycle_hook` 只接在单会话构建路径（`interface_deep.py`），团队成员沙箱规格（`assembly.py`/`remote_member_bootstrap.py`）出于序列化安全考虑未接入；团队成员会话目前不会产生状态点登记，侧栏对应项不显示点（而不是显示错误颜色） |
| “provisioning”（橙色）在当前 jiuwenbox 版本下不可能被真实观察到 | 见上方实施要点"‘orange’为什么架构上摸不到活的"：jiuwenbox 的沙箱创建 HTTP 调用是同步阻塞的，返回时沙箱已经是 `ready`，jiuwenswarm 侧永远拿不到一个仍处于 `provisioning` 的 `sandbox_id` 可供轮询。颜色映射逻辑本身（`_fetch_one`/`_PHASE_TO_COLOR`）对 `"provisioning"` 的支持有单元测试覆盖，三色渲染的前端逻辑和 data-testid 对三种 `data-variant` 一视同仁；只是 orange 这一支路径在端到端里无法用真实沙箱触发，需要 jiuwenbox 提供异步创建语义才能解除 |
| 15 分钟活跃窗口是经验值 | `_RECENT_ACTIVITY_WINDOW_SECONDS = 15 * 60` 没有对应产品侧的权威依据，是按本次用户反馈（"几十分钟前的会话不该还亮着"）直接选定的一个足够宽松、又能把本次调试里观察到的陈旧会话（23 分钟起)过滤掉的数值；如果后续出现"活跃会话被过早熄灭"的反馈，这是第一个该检查的参数 |

## 验证

- 单元测试：
  - `tests/unit_tests/server/runtime/test_sandbox_status.py`（23 个用例）：覆盖 ready/provisioning/paused 三种着色、非 firecracker runtime 不着色、沙箱不可达不着色、请求批次外的会话被忽略、空批次短路、登记表本身的读写往返、脏文件容错、目录不存在容错，以及两次过度着色修复各自的直接单测（`_session_has_tool_call`、`_is_recently_active` 的边界/回退取值、`_session_metadata` 的正常与异常路径）。
  - `tests/unit_tests/server/runtime/test_sysop_builder_sandbox_status_hook.py`（4 个用例）：验证 `attach_sandbox_status_lifecycle_hook` 只对 `after_create` 事件起效、对 `None`/非 jiuwenbox 卡片是 no-op，以及**不显式调用它时**（即团队成员路径的默认行为）`extra_params` 里绝不会出现 `lifecycle_hook` 键。
  - 回归：`tests/unit_tests/server/runtime/test_sysop_builder_team_mounts.py`、`tests/agents/swarm/test_team_sandbox_injection.py`（含曾被改动打崩又修复的 `test_injected_specs_survive_serialization_roundtrip`）、`tests/unit_tests/server/test_execution_environment_sandbox.py`、`tests/unit_tests/agentserver/test_remote_member_sandbox_rebuild.py`，`uv run pytest` 共 59 passed, 1 skipped（首轮）；本次两处过度着色修复追加的 23 + 4 个用例单独 `uv run pytest tests/unit_tests/server/runtime/test_sandbox_status.py` 全部通过。
  - 前端类型检查：`npx tsc --noEmit -p tsconfig.json` 通过，无新增类型错误。
- 手动端到端（真实浏览器 + Playwright，本次会话完整走通）：
  1. 协议方法注册的三处登记缺口（`agent-gateway` 的 `_ensure_req_method` 镜像列表、`ProjectAdapter.methods` frozenset、`server/dispatch.py` 的 `HANDLERS`）逐一补齐，确认 `project.get_microvm_status` 请求不再被判定为未知方法或悄悄降级成聊天请求。
  2. 第一版（`SandboxGateway.list_records()` + `metadata["session_id"]` 匹配）与第二版（改用 isolation_key 匹配 `SandboxRecord`）均在真实环境里验证**圆点仍不渲染**：用 PID 打点日志确认 `get_microvm_status` 稳定跑在 Front 进程的某个 PID 里，而 `SandboxGateway._create_new_sandbox()` 在该 PID、乃至 `.jiuwenswarm` 下所有日志文件里从未出现过一次调用记录——即使 jiuwenbox 自己的 `/api/v1/sandboxes` 接口在同一测试窗口内确认创建了新沙箱。据此定位到真正的创建点在 `_JiuwenBoxProviderMixin._get_sandbox_id()`（完全绕过 `SandboxGateway` 的存储），且该创建点和请求 `get_microvm_status` 的 Front 进程是两个不同的 OS 进程（`[Worker] ipc ready` 日志可见 Worker 子进程的派生/连接），内存态缓存天然不可共享。
  3. 第三版（当前实现：jiuwenbox `lifecycle_hook` + 跨进程文件登记表）第一次联调时让既有的 `test_injected_specs_survive_serialization_roundtrip` 回归失败（`PydanticSerializationError: Unable to serialize unknown type: <class 'function'>`），确认了"不能在共享 builder 里塞闭包"的教训，改为只在单会话调用点显式 attach 后，该回归用例恢复通过。
  4. 重启 jiuwenswarm 后用 Playwright 脚本发起"新建任务 + 执行 shell 命令触发 Firecracker"，首次因为前一个会话仍处于"处理中"排队状态导致新 prompt 被静默加入队列、未创建新会话/新沙箱（`no-dot-count=0` 全程，但原因是列表里根本没有新会话，不是圆点逻辑的问题）；在确认页面回到空闲态后重新发起，**圆点在约 21 秒后出现并保持为绿色，侧栏当前全部 10 个会话项都带绿点**（因为它们共享同一个 `project_default` isolation_key），与真实截图比对确认视觉渲染正确。这是本次会话里圆点第一次在真实浏览器里被观察到。
  5. 用户反馈"侧栏里全部会话都是绿点，有些明明该是无颜色"，附带截图。核实其中 `message_count=0` 的会话是本次调试过程中 `debug_ws.py` 留下的空内容探针会话，从未触发过工具调用，却因共享回退 isolation_key 被误着色。加上"过度着色修复一"（`_session_has_tool_call`）后重启验证：零工具调用的探针会话正确不再显示点；有真实工具调用的会话仍正确显示绿点。
  6. 用真实 jiuwenbox API 直接对已跟踪的沙箱发 `POST /api/v1/sandboxes/{id}/pause`，确认沙箱服务端状态变为 `phase: "paused"` 后，Playwright 读到的侧栏圆点在下一次轮询周期内全部变为 `data-variant="blue"`；随后 `POST .../resume` 把沙箱 server 端状态恢复为 `phase: "ready"`，圆点随之恢复为绿色——蓝色（paused）路径在真实服务上端到端验证通过。
  7. 用户在验证蓝色的过程中再次反馈："不是所有会话都该是绿色，有些老会话很久没打开了，应该已经沉淀、不该还显示颜色"——核实后发现是同一项目下、数十分钟甚至一小时前的历史 E2E 调试会话，虽然真实调用过工具，但早已不是"正在使用"，只是和当前活跃会话共享同一个 isolation_key 而被动一起着色。加上"过度着色修复二"（`_is_recently_active`，15 分钟活跃窗口）后重启验证：10 个历史会话（最新 4 分钟前到最老约 1 小时前）里，只有重启后新提交、真正触发了新沙箱创建与工具调用的那一个显示绿点，其余 9 个全部正确不显示点；截图留存于本地 Playwright 调试产物（未入库）。
  8. 定位 orange（provisioning）为何始终无法在真实环境里观察到：直接绕开 jiuwenswarm，用 `curl` 对 jiuwenbox 发起一次独立的沙箱创建请求并计时，确认该 HTTP 调用本身同步阻塞约 27 秒，返回时沙箱已经是 `"ready"`。据此确认这是 jiuwenbox 创建接口的同步语义导致的架构性限制（见"已知限制"），不是本功能颜色映射逻辑的缺陷；验证用的探针沙箱已用 `DELETE /api/v1/sandboxes/{id}` 清理，不留痕迹。
