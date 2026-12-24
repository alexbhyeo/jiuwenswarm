# desktop_events 架构与事件流程

本文档只描述本目录（`jiuwenswarm/desktop_events/`）当前代码的真实行为：一个操作系统事件
如何被接收、去重、触发，直至交给 JiuwenSwarm 执行一次无头（headless）对话——像 Web 前端
一样经本机 Gateway 交给 AgentServer（`gateway_route.py`，见第 6 节），Gateway 不在时才另起
一个 `jiuwenswarm-process`。对应 Omarchy 的 `omarchy-hook` / `omarchy-agent-event`。
方案见设计 `D-20261217-1328-desktop-events-via-gateway`（原常驻桌面 Agent 已退役）。

涉及文件：`cli.py`（入口）、`events.py`（触发核心）、`tracker.py`（去重决策）、
`gateway_route.py`（经 Gateway 应答）、`registry.py`（第三方事件源注册协议）、
`windows.py` / `macos.py`（各平台监听与系统注册）、`__main__.py`（`python -m` 入口）。

开发者接入事件的完整步骤见同目录的 `desktop_events_protocol.pdf`。该 PDF 由 `scripts/build_desktop_events_protocol_pdf.py` 生成，修改文字后重新生成，不直接编辑 PDF。

## 1. 系统架构图

```mermaid
flowchart TB
    subgraph OS["操作系统事件源"]
        direction LR
        subgraph WinSrc["Windows"]
            W1["WM_POWERBROADCAST<br/>(suspend/resume/电源/电量)"]
            W2["WM_SETTINGCHANGE<br/>(ImmersiveColorSet 主题)"]
            W3["WM_DEVICECHANGE<br/>(USB/卷 插拔)"]
            W4["WM_WTSSESSION_CHANGE<br/>(锁屏/解锁)"]
            W5["NotifyNetworkConnectivityHintChange<br/>(网络)"]
            W6["Task Scheduler<br/>登录触发 / WindowsUpdateClient EventID 19"]
        end
        subgraph MacSrc["macOS"]
            M1["IOKit 电源/电量通知"]
            M2["NSDistributedNotificationCenter<br/>主题变化"]
            M3["DiskArbitration<br/>卷挂载/卸载"]
            M4["NSWorkspace 通知<br/>睡眠/唤醒/锁屏/解锁"]
            M5["SCNetworkReachability<br/>网络"]
            M6["LaunchAgents<br/>登录 / 软件更新历史轮询"]
        end
    end

    subgraph Listener["平台监听进程（每数据根一份，互斥锁保证单实例）"]
        direction TB
        WL["windows.Listener<br/>隐藏顶层窗口 + 消息循环<br/>(windows.py)"]
        ML["macos.Listener<br/>CFRunLoop<br/>(macos.py)"]
    end

    Tracker["tracker.EventTracker<br/>记录上一次状态，只在真正变化时产出事件<br/>(电量阈值/主题翻转/网络级别/设备 2 秒内去重)"]

    FireBg["events.fire_in_background(event, argument)<br/>spawn_detached 启动子进程，不阻塞消息循环"]

    subgraph Core["desktop_events 触发核心 (events.py)"]
        Fire["fire(event, argument)"]
        Hooks["run_hooks()<br/>按文件名顺序执行<br/><profile>/desktop_events/hooks/&lt;event&gt;.d/*"]
        Prompt["render_prompt()<br/><profile>/desktop_events/agent-events/&lt;event&gt;.md"]
        StartAgent["start_agent()<br/>决定是否跑 prompt、准备答案日志<br/>spawn_detached 启动 run-agent 助手后立即返回"]
        RunAgent["run_agent()：run-agent 助手进程（轻量，约 0.05 s 启动）<br/>不跑模型，只负责交付、等待、写答案日志"]
    end

    GW["本机 Gateway（桌面应用 / make start）<br/>ws://127.0.0.1:&lt;GATEWAY_PORT&gt;/tui<br/>每个 prompt 一个新 Session：desktop-events-&lt;event&gt;-…"]
    AS["AgentServer<br/>共用、已预热的 Runtime"]
    Agent["jiuwenswarm-process<br/>(兜底：Gateway 不在时，每次新建 Runtime)"]
    Log["<root>/logs/desktop_events/events.log<br/>与 &lt;event&gt;-&lt;时间戳&gt;-&lt;pid&gt;.log"]
    CLIFire["jiuwenswarm-events fire &lt;event&gt; [argument]<br/>(cli.py，例如字体/更新命令自行调用)"]

    W1 & W2 & W3 & W4 & W5 --> WL
    M1 & M2 & M3 & M4 & M5 --> ML
    W6 -- "schtasks 直接调用 module_command" --> Fire
    M6 -- "launchctl 直接调用 module_command" --> Fire

    WL --> Tracker
    ML --> Tracker
    Tracker -- "Fired: list[(event, argument)]" --> FireBg
    CLIFire --> Fire
    FireBg -- "子进程: python -m jiuwenswarm.desktop_events fire" --> Fire

    Fire --> Hooks
    Fire --> Prompt
    Prompt -- "存在非空 prompt 且找到 agent" --> StartAgent
    StartAgent -- "子进程: ... run-agent &lt;event&gt; &lt;argument&gt; --log ..." --> RunAgent
    RunAgent -- "1. 常规：ask_gateway() 发 chat.send，读事件帧，<br/>按白名单代答权限卡片" --> GW
    GW --> AS
    RunAgent -. "2. 仅当 Gateway 不在（route auto）：<br/>新建 jiuwenswarm-process（启动整个 Runtime）" .-> Agent
    Hooks --> Log
    RunAgent --> Log
```

**要点**

- Windows 与 macOS 各自只负责"把原始系统通知变成候选事件"，真正判断"是否算一次事件"
  （去重、阈值、翻转检测）统一交给平台无关的 `tracker.EventTracker`，所以这部分逻辑可以
  脱离真实操作系统单独测试。
- 登录（`post-boot`）与系统更新（`post-update`）不经过监听器和 tracker：
  Windows 用 Task Scheduler 的 `LogonTrigger` / 更新事件日志订阅直接调用
  `module_command("fire", ...)`；macOS 对应用两个 LaunchAgent。监听器自身的登录触发是
  `listen --boot`，启动后立即 `_emit([("post-boot", "")])`，与 Task Scheduler 的登录任务
  是同一次登录下的两件事（监听器负责常驻监听，不负责这一次 `post-boot`）。
- 监听器调用 `self.spawn`（默认 `events.fire_in_background`），即"再 fork 一个子进程去跑
  `fire`"，不是在消息循环线程里直接跑钩子——这样一个很慢的钩子脚本不会卡住窗口消息泵，
  也不会卡住电源广播等系统期望快速返回的回调。
- **模型只在 AgentServer（经 Gateway）或兜底的 `jiuwenswarm-process` 里运行。** `start_agent`
  与 `run-agent` 助手都不加载 Runtime、不调用模型：前者决定要不要跑并立即返回，后者只把
  prompt 交给 Gateway、等答案、写日志，并在 Gateway 不在时负责兜底（见第 6 节）。

### 1.1 进程一览

| 进程 | 生命周期 | 由谁启动 | 做什么 | 调用模型 |
| --- | --- | --- | --- | --- |
| 监听器 `listen` | 常驻 | LaunchAgent `...listener`（登录时） | 把系统信号变成事件；弹出内置提示（蜜蜂弹窗）；插电恢复亮度 | 否 |
| `fire` 进程 | 每个事件，几秒 | 监听器 / 弹窗按钮 / CLI | 记录事件、按序运行钩子、调用 `start_agent` | 否 |
| `run-agent` 助手 | 每个 prompt，等到答案为止 | `start_agent` | 经 Gateway `/tui` 交付 prompt、代答权限卡片、写答案日志；Gateway 不在时兜底 | 否 |
| Gateway + AgentServer | 随桌面应用 / `make start` | 用户 | 与 Web 前端、CLI 共用；每个 prompt 一个新 Session | **是**（AgentServer） |
| `jiuwenswarm-process` | 每个 prompt（仅兜底） | `run-agent` 助手 | 新建整个 Runtime 跑一次 prompt 后退出 | **是** |
| 蜜蜂弹窗 `mascot_popup.js` | 每个弹窗，最长 20/60 s | 监听器 / `notify` 命令 / 「优化」按钮 | 显示卡片或表单；按钮打开应用、触发事件或运行命令 | 否 |

### 1.2 一次按钮事件的时序（Gateway 在线）

以「优化」表单里按「停止」为例（2026-12-17 实测：触发到完成 12 s，含两次模型调用）：

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户
    participant P as 蜜蜂弹窗<br/>mascot_popup.js
    participant F as fire 进程
    participant H as run-agent 助手
    participant G as Gateway /tui
    participant A as AgentServer

    U->>P: 勾选应用，点击「停止」
    P->>F: python -m ... fire cpu-optimise "zh 9023 9024"
    F->>F: 记录 events.log，运行 hooks/cpu-optimise.d/（若有）
    F->>H: start_agent()：spawn run-agent（F 随即退出）
    H->>G: WebSocket 连接，等 connection.ack
    H->>G: chat.send（新 Session desktop-events-cpu-optimise-…）
    G->>A: 转发
    A-->>G: 权限卡片（仅当用户开启了 Gateway 权限）
    G-->>H: chat.ask_user_question
    H->>G: allow_once（白名单命令）/ reject（其余）
    A->>A: bash：jiuwenswarm-events stop-apps 9023 9024（复核安全后停止）
    A->>A: bash：jiuwenswarm-events notify ...（蜜蜂汇报弹窗）
    A-->>G: chat.final，processing_status(完成)
    G-->>H: 事件帧
    H->>H: 写答案日志 "(gateway)"，events.log 记 finished，断开连接
```

Gateway 不在线时，第 5 步起改为助手新建 `jiuwenswarm-process`（Runtime 冷启动，实测 11–12 s，
冷缓存可达 21–28 s），其余步骤相同。

## 2. 单次事件从触发到抵达 JiuwenSwarm 的流程

```mermaid
flowchart TD
    Start(["系统发出原始通知<br/>或用户/命令调用 jiuwenswarm-events fire"]) --> Direct{"是直接调用<br/>(fire 命令 / Task Scheduler /<br/>LaunchAgent) 还是监听器消息?"}

    Direct -- "直接调用" --> IsValid{"is_event_name(event)?<br/>只允许 [a-z0-9-]+"}
    Direct -- "监听器消息" --> Decode["windows.Listener._handle /<br/>macos.Listener 对应回调<br/>解析消息参数(电量%/设备名/主题...)"]

    Decode --> TrackCall["调用 tracker 对应方法:<br/>power_source / battery / theme /<br/>network / device"]
    TrackCall --> Changed{"与上次记录的状态<br/>相比，是否构成<br/>一次真正变化?<br/>(首次读数只建立基线,<br/>不触发)"}
    Changed -- "否 / 重复" --> Drop(["丢弃，不触发任何事件"])
    Changed -- "是" --> Emit["_emit(fired)<br/>对每个 (event, argument)<br/>先写 events.log，再调用 spawn"]
    Emit --> SpawnBg["fire_in_background():<br/>spawn_detached 启动独立子进程<br/>python -m jiuwenswarm.desktop_events fire &lt;event&gt; &lt;arg&gt;"]
    SpawnBg --> IsValid

    IsValid -- "非法名字" --> Err(["打印错误 / 抛 ValueError<br/>(CLI 返回码 2)"])
    IsValid -- "合法" --> LogFired["log_line('&lt;event&gt;: fired ...')"]

    LogFired --> RunHooks["run_hooks(event, argument):<br/>list_hooks() 按文件名排序,<br/>跳过 .sample 文件"]
    RunHooks --> HookLoop{"还有未执行的<br/>钩子脚本?"}
    HookLoop -- "是" --> HookExec["hook_command() 按后缀选解释器<br/>(.py/.ps1/.cmd/.bat/.exe/可执行文件)<br/>设置 JIUWENSWARM_EVENT(_ARGUMENT) 环境变量<br/>120s 超时运行, 捕获输出"]
    HookExec --> HookLog["记录成功/失败/超时到 events.log<br/>(一个钩子失败不影响其余钩子继续执行)"]
    HookLog --> HookLoop
    HookLoop -- "否(钩子跑完或目录为空)" --> RenderPrompt

    RenderPrompt["render_prompt(event, argument):<br/>读取 agent-events/&lt;event&gt;.md,<br/>替换 {{argument}}"]
    RenderPrompt --> HasPrompt{"文件存在<br/>且替换后非空?"}
    HasPrompt -- "否" --> NoAgent(["start_agent 返回 None<br/>本次只跑了钩子，流程结束"])
    HasPrompt -- "是" --> FindAgent{"route 不是 local<br/>或 find_agent() 找到<br/>jiuwenswarm-process?"}
    FindAgent -- "否" --> LogMissing(["log_line('prompt 已设置但<br/>jiuwenswarm-process 不在（route local）')，流程结束"])
    FindAgent -- "是" --> SpawnAgent["start_agent():<br/>准备日志文件路径，<br/>spawn_detached 启动子进程<br/>module_command('run-agent', event, argument, '--log', log)"]

    SpawnAgent --> RunAgentProc["子进程: cli._cmd_run_agent<br/>→ events.run_agent(event, argument, log)"]
    RunAgentProc --> WriteHeader["写入 log 头部:<br/>event / argument / route / started 时间 / prompt 原文"]
    WriteHeader --> AskAgent{"route 不是 local 时 ask_gateway(prompt, event, 240):<br/>Gateway 收下请求?"}
    AskAgent -- "是(或已发出 chat.send 但连接中断,<br/>记 exit -1，不再重跑)" --> AgentReply["写入工具调用、权限决定与答案,<br/>'exit: &lt;code&gt; ... (gateway)'"]
    AgentReply --> FinalLog
    AskAgent -- "Gateway 不在且 route gateway" --> NoRun(["写入 'nothing run'，不兜底"])
    AskAgent -- "Gateway 不在（route auto）或 route local" --> CallAgent["兜底 subprocess.run(<br/>[jiuwenswarm-process, --timeout 240,<br/>--cwd ~, prompt],<br/>stdout/stderr 重定向到 log,<br/>kill 上限 300s)"]
    CallAgent --> AgentDone{"在 300s 内<br/>正常退出?"}
    AgentDone -- "否(超时)" --> KillWrite["写入 'killed after 300s'，<br/>exit code 记为 -1"]
    AgentDone -- "是" --> ExitWrite["写入实际 exit code<br/>与耗时"]
    KillWrite --> FinalLog
    ExitWrite --> FinalLog
    FinalLog["log_line('&lt;event&gt;: JiuwenSwarm finished<br/>with exit &lt;code&gt; (gateway | new process),<br/>answer in &lt;log&gt;')"] --> End(["结束：一次事件的完整生命周期落盘"])
```

**要点**

- 全流程有两次"后台脱离"：监听器发现事件后 `fire_in_background` 脱离一次（避免卡住
  监听进程），`fire()` 内部决定要跑 agent 时 `start_agent` 再脱离一次（避免卡住
  `fire` 命令本身，让 `jiuwenswarm-events fire` 能立即返回）。两次都用
  `spawn_detached`：Windows 下尝试脱离 Job（`CREATE_BREAKAWAY_FROM_JOB`），这样由
  Task Scheduler 启动的进程树结束时，正在运行的 agent 子进程不会被一起杀掉；macOS/Linux
  用 `start_new_session=True`。
- 钩子（hooks）与 agent 提示词（prompt）是两条独立、互不阻塞的路径：钩子永远先跑且是
  同步的（在 `fire` 这次调用里跑完），agent 永远是另起的子进程、异步跑；钩子里一个
  脚本失败不影响后续钩本，也不影响 agent 是否启动。
- `EventTracker` 的"首次读数不触发"规则（`power_source`/`theme`/`network` 的
  `previous is None` 分支）是为了防止监听器刚启动时，把"读到当前状态"误判为
  "状态刚刚发生变化"。

## 3. 事件一览（`events.EVENTS`，`{{argument}}` 的含义）

| 事件 | argument 含义 | 触发来源 |
| --- | --- | --- |
| `post-boot` | 空 | Task Scheduler/LaunchAgent 登录触发，或监听器 `--boot` |
| `post-update` | 更新标题 | Task Scheduler 订阅 WindowsUpdateClient EventID 19；macOS 更新历史轮询 |
| `pre-update` | 空 | 用户自己的更新命令调用 `jiuwenswarm-events fire` |
| `theme-set` | `light`/`dark` | 监听器检测到主题设置变化 |
| `font-set` | 字体名 | 用户自己的字体命令调用 `fire` |
| `battery-low` | 电量百分比 | tracker 电量阈值判定（默认 ≤10%，且未重复告警） |
| `power-changed` | `battery`/`ac` | tracker 检测到交直流电源切换；`argument == "battery"` 时额外自动弹出系统通知（见 5.2） |
| `cpu-high` | CPU 百分比 | tracker CPU 阈值判定（默认 ≥60%，且未重复告警）；额外自动弹出含 PID/进程名/CPU 占比的系统通知（见 5.3） |
| `suspend` / `resume` | 空 | 系统睡眠/唤醒广播 |
| `lock` / `unlock` | 空 | 会话锁屏/解锁通知 |
| `network-changed` | `internet`/`constrained`/`local`/`none` | tracker 检测到连通性级别变化 |
| `device-added` / `device-removed` | 设备路径或盘符 | 设备插拔通知，2 秒内重复的同一设备会被去重 |
| `stock-app-opened` / `stock-app-closed` | 语言代码 | macOS：CPU 轮询线程每 5 s 顺带检查同花顺进程（`tracker.watched_app`，监听器启动时已在运行也算打开）；打开时启动 `stocks.StockWatcher`（见 5.4） |
| `stock-summary` | 语言代码 + 行情与资讯 JSON | 盯盘线程找到自选股后触发；agent 只依据给定资讯汇总并运行 `stock-report` |
| `code-app-opened` / `code-app-closed` | 语言代码 | macOS：CPU 轮询线程每 5 s 顺带检查 VS Code 进程（`tracker.code_app`）；打开时启动 `code_watch.CodeWatcher`：每 8 s 截取当前桌面上每个 VS Code 主窗口（不做文字识别，各窗口状态分开保存），由视觉模型（`vision`，未配置时用默认对话模型）定位终端；之后只在终端这一块变化并稳定一次检查后把它发给模型，最近一条已结束的命令出错时弹窗显示命令、错误与位置并问是否需要分析（`macos.show_run_failed`）：「要」运行 `code-analyse`（模型读终端截图与出错位置附近代码，给出原因和可复制粘贴的修改，「复制修改 N」运行 `code-copy` 放入剪贴板，蜜蜂关闭），「不用」运行 `code-ignore`；窗口大小改变时重新定位终端（顶部取面板自身的边，`panel_edge`）；同一错误只在终端自上次弹窗后至少 15% 的行变化（新的一次运行，`rows_changed`）时再提醒 |
| `stock-price-up` / `stock-price-down` | 语言代码 + 上涨（下跌）股票的行情与资讯 JSON | 盯盘线程价格检查时，当日涨幅（跌幅）达到阈值新整数倍；先弹出提醒再运行钩子 |
| `stock-analysis` | 语言代码 + 点击时重新获取的行情与资讯 JSON | 涨跌提醒弹窗的「分析」按钮（`stock-analyse` 命令）触发；agent 可做网络搜索 |
| `stock-details` | 语言代码 + 点击时重新获取的行情与资讯 JSON | 开盘概览弹窗的「详情」按钮（`stock-details` 命令）触发 |

## 4. 关键超时与路径常量

- `HOOK_TIMEOUT_SECONDS = 120`：单个钩子脚本的超时。
- `AGENT_TIMEOUT_SECONDS = 240`：每个 prompt 的预算；经 Gateway 时超时后发送
  `chat.interrupt` 并记 exit -1，兜底的 `jiuwenswarm-process --timeout` 相同。
- `gateway_route.HANDSHAKE_SECONDS = 3`：每个候选端口等待 `connection.ack` 的上限。
- `gateway_route.cache_path() = get_user_workspace_dir() / "run" /
  "desktop-events-gateway.json"`：上次应答的 Gateway 端口（系统数据，仅作下次优先尝试的提示）。
- `settings.json` 的 `route`：`auto`（默认）/ `gateway` / `local`，与 `language` 同文件。
- `AGENT_KILL_SECONDS = 300`：`run_agent` 用 `subprocess.run(timeout=...)` 强制终止的上限
  （对应 Omarchy 的 `--timeout 240` 置于 `RuntimeMaxSec=300` 之内）。
- `events_root() = get_profile_data_dir() / "desktop_events"`：钩子与提示词属于用户业务数据。
- `log_dir() = get_logs_dir() / "desktop_events"`：日志属于系统数据，不随 profile 迁移。
- `listener_state_path() = get_user_workspace_dir() / "run" / "desktop-events-listener.json"`：
  监听器自身的运行态（pid/窗口句柄），同样是系统数据。

## 5. 注册自定义事件源（`registry.py`）

`fire()` 本身早已不限制事件名（`is_event_name()` 只检查 `[a-z0-9-]+`），钩子和提示词
按名字解析，不依赖 `EVENTS` 这个固定字典——这部分"随便起什么事件名都能跑"今天已经成立。

真正缺的是原生信号层：把一次系统/第三方信号变成一次 `fire()` 调用，过去只能直接改
`windows.py`/`macos.py`。`registry.py` 新增一个轻量协议，把这一层也开放给开发者：

```python
from jiuwenswarm.desktop_events.registry import EventSource, register_source

class MySource:
    name = "my-source"                 # 仅用于注册冲突检测和日志
    platforms = frozenset({"win32"})   # 或 {"darwin"}，或两者都写

    def start(self, emit) -> None:
        ...  # 自己的线程/定时器/回调；判定为真事件时调用 emit(event, argument)

    def stop(self) -> None:
        ...  # 释放 start() 申请的资源

register_source(MySource())
```

这是"轮询/回调"协议，不是原生消息钩子：`start()` 里拥有自己的线程或定时器，自行判断
"是否构成一次真事件"（与内置事件的 `EventTracker` 做的事一样），而不能订阅一个全新的
原生 Windows 消息或 macOS 通知种类——那仍然要直接改 `windows.py`/`macos.py`。
`windows.Listener._register()` 与 `macos.Listener.create()` 在完成内置注册后，分别遍历
`sources_for("win32")`/`sources_for("darwin")`，对每个来源调用一次 `start(emit)`；监听器
关闭时（Windows 的 `_unregister()`、macOS 的 `close()`）按注册的反序调用 `stop()`。单个
来源启动/停止失败只记日志，不影响其余来源或监听器本身。

### 5.1 让用户当场看到：`events.notify()`

`emit()` 触发的钩子和 JiuwenSwarm 回答都写到日志/文件里，不会自己弹出来。如果希望
来源判定发生的那一刻就有原生系统通知弹出，调用 `events.notify(title, body)`，与是否
调用 `emit()` 无关（两者可以一起用，也可以只用其中一个）：

```python
from jiuwenswarm.desktop_events import events

def start(self, emit) -> None:
    ...
    events.notify("标题", "发生了什么")   # 立刻弹一条系统通知
    emit("my-event", "argument")          # 另外触发钩子 + 提示词流程
```

- Windows：`windows.show_notification()` 创建一个仅为这一次调用存在的隐藏窗口（窗口过程
  直接用 `DefWindowProcW`，不注册 Python 回调，因此不存在回调生命周期问题），通过
  `Shell_NotifyIconW` 弹出通知区域气泡，展示后删除图标。
- macOS：`macos.show_notification()` 以独立会话后台启动 `osascript -e 'display dialog ...'`
  弹出对话框（带 `assets/bee-flying.png` 蜜蜂图标、单个 OK 按钮、`NOTIFICATION_DIALOG_SECONDS`
  即 30 秒后自动关闭），不等待对话框关闭即返回；字符串按 AppleScript 字面量规则转义。
  不用 `display notification` 横幅：它以 Script Editor 身份发送，用户未授予 Script Editor
  通知权限时（未请求过权限的 Script Editor 甚至不会出现在"系统设置 → 通知"列表里）
  系统静默丢弃横幅，`osascript` 却仍返回 0；对话框无需任何权限。
- 两者都是尽力而为：失败只记日志、返回 `False`，不抛异常。

开发者接入的完整步骤（何时调用 `register_source`、如何让监听器真正加载到这段代码、
如何验证）见同目录 `desktop_events_protocol.pdf`。

### 5.2 内置事件自动接入通知：拔掉电源时弹出提醒

`power-changed` 是第一个默认接入 `events.notify()` 的内置事件：`events.py` 的
`notify_power_changed(argument)` 在 `argument == "battery"`（刚拔掉电源）时调用
`notify(*unplug_notification())`；插回电源（`argument == "ac"`）保持静默，不弹通知。

断电提醒的文案按语言取自 i18n 词表（`jiuwenswarm/common/i18n/catalog/{en,zh}.yaml` 的
`desktop_events.unplugged.title` / `.body` / `.battery_settings`），语言由
`events.notification_language()` 决定：每次弹通知时读取
`<root>/profile/desktop_events/settings.json` 的 `language`（经
`try_normalize_preferred_language` 归一为 `zh`/`en`），未设置或无法读取时为英文
（`DEFAULT_NOTIFICATION_LANGUAGE`），因此修改后从下一条通知起生效、无需重启监听器。
`jiuwenswarm-events language [EN|CN]` 查看或写入该设置（`set_notification_language`，
不支持的语言抛 `ValueError`，CLI 返回 2）。`UNPLUG_NOTIFICATION_TITLE`/`BODY` 保留为英文文案。

`windows.Listener._emit()` 与 `macos.Listener._emit()` 在写日志、调用 `self.spawn`
之外，命中 `event == "power-changed"` 时额外调用一次 `notify_power_changed`——但不是
直接同步调用：`show_notification()` 会 `time.sleep(display_seconds)`（Windows 默认
5 秒）才返回，而 `_emit()` 跑在 Windows 隐藏窗口的消息泵线程 / macOS 的 CFRunLoop
线程上，同步调用会把整个监听器的消息循环卡住 5 秒。两个平台都改为

```python
threading.Thread(target=events.notify_power_changed, args=(argument,), daemon=True).start()
```

（macOS 的目标函数是 `macos.show_power_changed`：断电时弹出 5.3 节末尾的蜜蜂吉祥物弹窗，
带 "Battery Settings" 按钮打开"系统设置 → 电池"，以及 "Power saving"（省电模式）按钮，
弹窗无法启动时退回普通对话框；插电不弹窗，但会恢复省电模式调暗前的亮度。）

#### macOS：「优化」表单与停止应用

- `cpu-high` 弹窗的「优化」按钮目标为 `run:optimise:<语言>`：`mascot_popup.js` 只对
  `RUNNABLE_COMMANDS`（目前仅 `optimise`）执行 `<python> -m jiuwenswarm.desktop_events
  optimise <语言>`，立即打开表单，不经 agent。
- `macos.show_optimise_form()` 用 `stoppable_apps()` 采样 `OPTIMISE_SAMPLE_SECONDS`（1 秒）
  的各进程 CPU，先列出占用不低于 `OPTIMISE_MIN_CPU`（1%）的可安全停止的繁忙应用，再补上至多
  `OPTIMISE_OPEN_APPS`（4）个桌面上已打开（有 Dock 图标，`open_app_pids()` 经 NSWorkspace 读取
  `activationPolicy == regular`，无需权限）且可安全退出的应用，按内存从大到小；总数不超过
  `OPTIMISE_MAX_APPS`（8）。每个一行复选框，右侧显示 CPU 与内存（如 `84% · 2.0 GB`）；表单
  停留 `OPTIMISE_FORM_SECONDS`（60 秒）。没有可停止的应用时改为一条说明。
- 可安全停止 = 当前用户的进程，且不属于 `_is_protected`：可执行文件在
  `SYSTEM_PATH_PREFIXES`（`/System/`、`/usr/`、`/bin/`、`/sbin/`、`/private/`、
  `/Library/Apple/`、`/Library/Developer/`）下（但 `APPLE_APPS_PREFIX` 即
  `/System/Applications/` 下的 Apple 自带应用如备忘录、终端、活动监视器除外：退出它们与选择
  "退出"一样安全）、名字在 `PROTECTED_NAMES`（Finder、Dock 等）中、
  是本进程或其祖先，或是命令行含 `jiuwenswarm` 的解释器（JiuwenSwarm 自身的服务、监听器与
  agent）。同一 `.app` 包的进程合并为一项，CPU 相加，通过包内 `Contents/MacOS/` 下的主进程
  停止；找不到主进程的包不列出。
- 表单的「停止」是 `submit` 按钮：勾选后才可点；点击时页面把 `document.title` 设为
  `action:<n>:<pid> <pid>...`，脚本把勾选值追加到 `event:cpu-optimise:<语言>` 的参数后，
  触发 `cpu-optimise` 事件，参数形如 `zh 2328 1954`，由 `agent-events/cpu-optimise.md`
  提示词交给 agent。
- agent 只应调用 `jiuwenswarm-events stop-apps <PID...>`：`macos.stop_apps()` 重新计算可停止
  列表（PID 可能已被复用，agent 也可能传入任意值），不在列表中的拒绝（`refused`），已结束
  的为 `gone`；其余对整组进程先 SIGTERM，`STOP_GRACE_SECONDS`（3 秒）后仍在的 SIGKILL。
  CLI 逐行输出结果，有拒绝时返回 1。
- 弹窗替换规则：通知只替换通知（临时页面前缀 `MASCOT_NOTE_PREFIX`），不关闭用户正在填写的
  表单（`MASCOT_FORM_PREFIX`）；新的表单会替换所有弹窗。
- `install` 写出的提示词样例包含 `power-saving` 与 `cpu-optimise`（`{python}` 替换为当前
  解释器），供按钮触发的这两个事件使用。

#### macOS：省电模式与亮度恢复

- "Power saving" 按钮的目标是 `macos.agent_action("power-saving", <语言>)`，即
  `event:power-saving:<zh|en>`。点击后 `mascot_popup.js` 用传入的 Python 解释器执行
  `-m jiuwenswarm.desktop_events fire power-saving <语言>`，与其他事件一样运行
  `hooks/power-saving.d/` 与 `agent-events/power-saving.md` 提示词；由用户的提示词决定 agent
  做什么（例如执行 `jiuwenswarm-events brightness --dim 25` 后用 `notify` 汇报）。
- 亮度通过私有框架 DisplayServices 读写主显示器（无需任何权限）：`get_brightness()`、
  `set_brightness()`；`dim_screen(points)` 调低亮度（不低于 `MIN_DIM_BRIGHTNESS` 即 10%，
  也不会调亮），并把调暗前的亮度记在 `<root>/run/desktop-events-brightness.json`（本机系统
  状态，非用户数据）；已有记录时不覆盖，连续调暗仍恢复最初亮度。
- 插电（`power-changed ac`）时 `show_power_changed` 调用 `restore_brightness()`：有记录则
  恢复并删除记录、记日志 "brightness restored to N%"；没有调暗过则什么也不做。
- "电池上略微调暗显示屏"与"电池供电时优化视频流"两项系统设置无法由本模块直接修改：前者
  需管理员权限（`pmset -b lessbright 1`），后者只能由带 Apple 私有授权的系统设置修改。

把这次通知丢到独立的守护线程上执行，消息泵本身立即继续处理下一条消息，与"一个很慢
的钩子不应卡住消息循环"是同一条设计原则（见第 1 节要点）。

这条路径已有真实系统测试覆盖：`tests/system_tests/test_desktop_events_windows.py::
test_unplugging_raises_a_real_notification_end_to_end` 在独立子进程里跑一个真实
`windows.Listener`，伪造一次 `WM_POWERBROADCAST` 电源切换消息，断言 `windows.
show_notification` 真的被调用且参数与 `UNPLUG_NOTIFICATION_TITLE`/`BODY` 一致
（balloon 展示时长缩短为 0.1 秒以保持测试快速，但走的是完全真实的原生通知调用）。

### 5.3 CPU 占用过高：唯一的轮询事件，通知里带 PID/进程名/占比

CPU 负载没有系统通知可订阅（不同于电量、网络、主题等），`cpu-high` 因此是本模块
唯一真正"轮询"的内置事件：两个平台的 `Listener` 各自在 `create()`/`_register()`
里额外起一个后台线程 `_poll_cpu`，每隔 `events.CPU_POLL_INTERVAL_SECONDS`（默认 5
秒）调用一次 `events.sample_cpu()`：

```python
def sample_cpu() -> tuple[float, list[tuple[int, str, float]]]:
    percent = psutil.cpu_percent(interval=CPU_POLL_INTERVAL_SECONDS)   # 本身就阻塞这段时间
    return percent, top_cpu_processes()
```

`psutil.cpu_percent(interval=...)` 阻塞着采样这段时间内的整体占用，返回时恰好也是
给 `top_cpu_processes()`（`psutil.process_iter(...)` 按 `cpu_percent()` 排序取前
`TOP_CPU_PROCESS_COUNT`，默认 3 个）取一次"同一窗口"的各进程占比的好时机——
`Process.cpu_percent()` 不带 `interval` 时量的是"距上次调用的增量"，两个线程生命周
期里第一次调用永远是没有意义的 0，所以 `_poll_cpu` 在进入循环前先丢弃调用一次
`top_cpu_processes()` 热身，之后每轮都在同一时刻刷新，供 `tracker.cpu()` 判定阈值
的同时，把这一轮的 `(pid, name, percent)` 列表缓存在 `self._last_cpu_processes`。

阈值可配置：`tracker.DEFAULT_CPU_THRESHOLD = 60`，`EventTracker(..., cpu_threshold=N)`；
`jiuwenswarm-events listen/install --cpu-threshold N` 一路透传到
`windows.listener_task_xml`/`macos.listener_plist` 写入 Task Scheduler/launchd 的启动
参数里，和 `--battery-threshold` 是完全对称的写法。判定逻辑（`EventTracker.cpu()`）
与 `_check_battery()` 同构：达到阈值且本轮未告警过才 fire 一次，回落到阈值以下才
重新允许下一次告警。

`windows.Listener._emit()` 与 `macos.Listener._emit()` 命中 `event == "cpu-high"` 时，
和 `power-changed` 一样另起一个守护线程调用（macOS 为 `macos.show_cpu_high`，见下文）

```python
events.notify_cpu_high(argument, self._last_cpu_processes)
```

而不是让 `top_cpu_processes()` 在通知那一刻重新采样——此时距离上一次调用只过了几
毫秒，量出来的增量必然接近 0%，是没有意义的数字，所以总是使用本轮 `_poll_cpu` 已
经量好的缓存。`notify_cpu_high` 只是把百分比和每个进程各自一行拼起来（
`format_cpu_notification`）：

```
CPU at 75%
hog.exe (PID 4321): 55%
other.exe (PID 8765): 20%
```

Windows 的通知气泡（`NIF_INFO`/`szInfo`）与 macOS 的 `display dialog` 都按字面
换行符分行显示，不需要像外部 `notify.ps1`（见该脚本自身注释）那样另用分隔符拼接。

Windows 侧有真实系统测试覆盖：`test_cpu_high_raises_a_real_notification_end_to_end`
把 `events.sample_cpu`换成一个返回固定百分比和固定进程列表的假函数（真实触发 60%+
CPU 并不可靠、也拖慢测试），但 `Listener._poll_cpu` → `tracker.cpu()` → `_emit()` →
`notify_cpu_high` → `notify()` → `windows.show_notification` 这条链路本身完全真实，
断言气泡标题、正文（每个进程各占一行）及钩子都收到了 `cpu-high|75`。

#### macOS：蜜蜂吉祥物弹窗

macOS 的 `cpu-high` 与断电提醒（5.2 节 `macos.show_power_changed`）都不走 `events.notify()`。
`cpu-high` 调用 `macos.show_cpu_high(percent, processes)`：
正文由 `macos.cpu_high_message(percent, processes, language)` 以吉祥物第一人称的口吻生成
（英文如 "Phew! I'm running out of CPU." + "These apps are pushing my
limits:"，随后各进程一行；未测到进程时省略引导句），文案取自 i18n 词表
`desktop_events.cpu_high.*`，语言同 5.2 节的 `events.notification_language()`；交给
`macos.show_mascot_notification` 弹出蜜蜂吉祥物弹窗——吉祥物从屏幕右下角飞入，随后在它
旁边弹出一张卡片（标题、上述正文、右上角关闭按钮、打开活动监视器的按钮），
`MASCOT_POPUP_SECONDS`（20 秒）后吉祥物带着卡片飞回右下角消失。

- `assets/mascot_popup.html` 是页面模板；`macos.mascot_page()` 填入 HTML 转义后的标题、
  正文和按钮文字，并把 `assets/bee-flying.webp`（由前端 `src/assets/bee-flying.webp`
  缩到 240×240 的动画 WebP）以 data URI 内联，页面因此不依赖其他文件。页面写入系统临时目录。
- `assets/mascot_popup.js` 由 `osascript -l JavaScript` 运行（JXA，系统自带，无新依赖）：
  在主屏幕可见区域右下角创建无边框、透明、不抢焦点的 `NSPanel`（`NSStatusWindowLevel`，
  在所有桌面空间与全屏应用上显示），内含透明背景的 `WKWebView`。页面通过
  `document.title` 回传：`action` 时打开按钮目标（应用路径用 `fileURLWithPath`，
  其余如 `x-apple.systempreferences:` 按 URL 打开），`done` 时关闭面板；另有
  `MASCOT_POPUP_SECONDS + 10` 秒的兜底超时。页面加载完成即删除临时页面文件。
- 同一时刻只保留一个弹窗：`show_mascot_notification` 启动前先调用
  `dismiss_mascot_popups()`（`pkill -f <mascot_popup.js 路径>`）关闭仍在屏幕上的旧弹窗，
  新弹窗取而代之，不在同一角落叠放。
- 弹窗可有多个按钮：`show_mascot_notification(..., actions=[(文字, 目标), ...])` 追加在
  `action_label` 之后；目标为应用路径、URL，或 `event:<事件>[:<参数>]`（由 `agent_action`
  生成，按钮高亮显示）。页面点击第 n 个按钮时把 `document.title` 设为 `action:<n>`，脚本执行
  对应目标；脚本参数为页面、宽、高、兜底秒数、Python 解释器（`sys.executable`）及各按钮目标。
- `show_mascot_notification` 在独立会话后台启动脚本，只等待 `MASCOT_STARTUP_SECONDS`
  （3 秒）捕获启动失败：仍在运行或正常退出视为成功；非零退出时删除临时页面、记日志并
  返回 `False`，`show_cpu_high` 随即退回 5.1 节的普通对话框。

macOS 侧的真实系统测试 `tests/system_tests/test_desktop_events_macos.py::
test_cpu_high_raises_a_real_notification_end_to_end` 同样伪造 `events.sample_cpu`，经真实
监听器链路 `_poll_cpu` → `tracker.cpu()` → `_emit()` → `show_cpu_high` →
`show_mascot_notification` 弹出真实弹窗，断言标题、正文且弹窗成功显示。

钩子或提示词也可以弹出同样的弹窗：`jiuwenswarm-events notify --title <标题>
[--action-label <按钮文字> --action-target <应用路径或 URL>] <行> [<行> ...]`，
每个位置参数为正文一行；macOS 上走 `show_mascot_notification`（失败时退回对话框），
其他平台走 `events.notify()`；成功显示返回 0，否则返回 1。

#### 演示页面：`chrome-cpu-demo.html`

同目录的 `chrome-cpu-demo.html` 是供演示用的独立页面（不打包进 wheel）：在 Chrome 中每个 CPU
核心起一个 Web Worker 持续计算，让 `cpu-high` 以 Google Chrome 为繁忙应用触发，进而演示
「优化」表单停止 Chrome。页面显示各核心实时负载与时长选择（到时自动停止），支持 `?seconds=<n>`（默认 180）、
`?lang=zh|en`（默认按浏览器语言）、`?autostart=0`；关闭标签页即停止。
`chrome-cpu-demo-zh.html` 为中文版，内容相同，但无论浏览器语言如何始终显示中文。

```bash
open -a "Google Chrome" "file://<仓库>/jiuwenswarm/desktop_events/chrome-cpu-demo.html"
```

### 5.4 自选股盯盘（`stocks.py`、`stock_ocr.py`，macOS）

设计见同目录 `design.md` 附录 A（D-20261217-1639-ths-stock-watch）。

- **触发**：`Listener._poll_cpu` 每轮之后调用 `_check_watched_app`：按 `stock_watch.app`（默认
  `/Applications/同花顺.app`）的 `CFBundleExecutable` 进程名找 pid，再核对可执行文件路径；
  `tracker.watched_app` 产出打开/关闭；打开时 `_emit` 不立即触发事件，而是启动
  `StockWatcher` 线程。
- **等待登录**：`StockWatcher.wait_for_login` 每 5 s 读取窗口，`is_login_screen`（密码登录、短信登录、注册账号、忘记密码等至少两个）为真时继续等待，直到登录后才回调 `_stock_logged_in` 触发 `stock-app-opened`；登录前退出不触发 `stock-app-closed`、也不弹窗。未授权录屏时不做任何事（不触发事件、不用已保存列表）：弹窗请用户授权，「打开设置」打开「录屏与系统录音」，「重新检查」运行 `stock-recheck` 重启监听器（新授权需进程重启后生效）。关闭时弹出各股最新价（只取行情）；盯盘期间每 `rescan_seconds`（默认 30 s，最短 10 s）重新读取窗口，行情仍每 `interval_minutes` 检查一次，新列表与已保存列表至少一半相同才替换（`accept_rescan`），并弹「自选股已更新」。
- **找自选股**：`stock_ocr.read_window(pid)` 运行 `assets/stock_ocr.swift`（首次用 `swiftc` 编译到
  `<root>/run/bin/`）：取该进程当前桌面上最靠前的主窗口（被其他窗口遮住也算）；当前桌面没有时取其他桌面（Space）或已最小化的主窗口（宽≥600、高≥400 中最大的一个，过滤同花顺登录后仍保留的隐藏登录窗口与占位窗口，免得误判为未登录），`screencapture -l` 按窗口自身缓冲截取（不受遮挡影响，最小化窗口为其最后画面）到私有临时文件，Vision 文字识别后
  立即删除。`stocks.stocks_from_text` 从文字中取候选代码（A 股 6 位、港股 5 位/HKxxxx、美股字母、
  同花顺指数代码如 1A0001），一次请求腾讯行情，只保留行情名称也出现在窗口文字中的代码，按窗口顺序保存
  为 `settings.json` 的 `stock_watch.stocks`（`source: screenshot`）。没有结果时用已保存列表，
  再没有则弹原生对话框（带蜜蜂图标的 `display dialog`，因为蜜蜂面板不能获得键盘焦点）请用户输入，
  `resolve_entries` 按代码或腾讯名称搜索解析后保存（`source: typed`）。
- **开盘概览**：取行情与每股最新 5 条资讯（`proxy.finance.qq.com` 个股资讯），`stock-summary` 的参数
  即这份 JSON；提示词要求 agent 只依据这些资讯、不上网不开浏览器，最后运行一条
  `stock-report --title … --line …`：弹出每股一行的蜜蜂弹窗（不写文件；旧提示词传的 `--details` 被忽略）。
- **详情**：开盘概览弹窗的「详情」按钮目标为 `run:stock-details:<语言>`（`mascot_popup.js` 的
  `RUNNABLE_COMMANDS`），点击即运行 `stock-details`：先弹「正在获取…」，再为已保存列表重新取行情与资讯，
  触发 `stock-details` 事件；agent 每股写一两句总结并运行 `stock-report --kind details`，该弹窗各行自动换行、
  按换行后的行数增高，无按钮、不写文件。实测点击到弹窗约 16 s（去掉 Markdown 报告前为 33 s）。
  `stock-report` 已加入 Gateway 路径的权限白名单。
- **异动提醒**：每 `interval_minutes`（默认 5）取一次行情，不调用模型；`check_alerts` 在当日涨跌幅达到
  `threshold_percent`（默认 3）的新整数倍时提醒，涨跌分开、每档每天一次，状态在
  `<root>/run/desktop-events-stock-alerts.json`（记录阈值，阈值改变即重新计算）。开盘概览之前的涨跌只记入状态、
  不提醒。同一次检查中的上涨和下跌分成 `stock-price-up` 与 `stock-price-down` 两个事件，各自受设置页开关控制
  （关闭时仍记入状态，重新打开不补发）；两个弹窗相隔 `ALERT_GAP_SECONDS`（20 s），以免后者顶掉前者。
  弹窗按钮都是 `run:` 目标（`mascot_popup.js` 的 `RUNNABLE_COMMANDS`），参数为 `<语言> <代码,代码…>`，
  `parse_button_argument` 只接受行情代码格式：「分析」运行 `stock-analyse`，先弹「正在分析」，重新取行情与资讯后
  触发 `stock-analysis`，agent 可做少量网络搜索，结果用 `stock-report --kind details` 显示；「买卖」运行
  `stock-trade`，用 `pbcopy` 复制第一只股票的代码（去掉 `sh`/`sz`/`hk` 等前缀）并 `open -a` 盯盘应用，
  不向应用输入、不下单。原 `stock-alert` 事件不再触发，已写出的 `stock-alert.md` 不再使用。
- **实测（2026-12-17，macOS 15.6.1，Gateway 在线）**：未授权录屏时退回已保存列表；授权后从真实同花顺窗口读出
  阿里巴巴-W、特斯拉、创业板指、同花顺；开盘概览 14–16 s（只依据给定资讯；改用此方式前，agent 自行用浏览器
  检索需 185 s）；阈值 0.5%、间隔 1 分钟时一分钟内对特斯拉 −0.72%、同花顺 −1.02% 提醒，其后两次检查不重复；
  「分析」9 s。2026-12-21 改为深入分析后：西部矿业、小米集团-W 点击到结果弹窗 29 s，结果含资讯以外的检索事实。

## 6. 经 Gateway 应答（`gateway_route.py`）

### 6.1 为什么

此前事件提示词在本机自建 Runtime 应答：常驻桌面 Agent（约 271 MB，2026-12-16 引入）或每次
新建 `jiuwenswarm-process`。两者都绕开 Gateway，和桌面应用的 AgentServer 形成两份 Runtime，
会话也不经 Gateway 的路由与审计。现在 `run-agent` 助手像 Web 前端、CLI 一样作为 Gateway
的客户端发送 `chat.send`，由 AgentServer 的已预热 Runtime 应答；常驻桌面 Agent 已退役。
设计与取舍见 `D-20261217-1328-desktop-events-via-gateway`。

### 6.2 结构

- **通道**：Gateway 的 `/tui` WebSocket 路由（`channels/cli/gateway_client.GatewayClient`，
  握手只等 `connection.ack`）。不用浏览器的 `/ws`：它绑定浏览器客户端能力与登录约定；
  个人版也没有挂载 HTTP+SSE 的 `/api/v1/chat/send`。只连 `127.0.0.1`。
- **找到 Gateway**：依次尝试缓存端口、`GATEWAY_PORT`（环境变量，再到数据根
  `config/.env`，默认 19001）、桌面应用的备用端口组（`+1000`、`+2000`、`+3000`）；收到
  `connection.ack` 才算找到，并写入缓存。直接发起 WebSocket 连接，不做裸 TCP 探测
  （那会在 Gateway 日志里留下握手失败错误）。
- **请求**：每个 prompt 一个新 Session `desktop-events-<event>-<YYYYMMDD-HHMMSS>-<8 位随机>`，
  `mode = code.normal`，`cwd`/`project_dir` 为家目录，`supports_user_interaction = true`。
- **事件帧**：`chat.tool_call` / `chat.tool_result` 记一行摘要；`event_type` 为 `chat.final`
  的帧是答案（许多 `chat.llm_call_*` 帧也以 `event: chat.final` 传输，不算答案）；
  `chat.processing_status` 的 `is_processing = false` 且 `is_complete = true` 为结束；
  `chat.error` 或被拒的 `res` 记 exit 1。
- **权限卡片**：仅当用户开启了 Gateway 权限（`config.yaml` 的 `permissions.enabled`）才会出现。
  个人版卡片没有 `card_id`，工具调用 id 在事件的 `request_id`，工具名在问题文本前缀
  （`bash: <命令>`），命令在 `tool_payload.command`，且卡片先于对应的 `chat.tool_call` 到达。
  `permission_decision` 只对 shell 工具运行本安装的 Python
  `-m jiuwenswarm.desktop_events [--data-dir D] {brightness|stop-apps|optimise|notify} ...`
  且不含命令串联、管道、重定向、命令替换（`;` `&` `|` `>` `<` `$(`、反引号）或换行的命令回答 `allow_once`，其余一律 `reject`；从不选
  「会话内记住」/「永久记住」。给用户的提问（`ask_user`）同样回答拒绝，Agent 继续。

### 6.3 调用方与兜底（`events.run_agent`）

1. `route` 不是 `local` 时 `gateway_route.ask_gateway(prompt, event, 240)`：找不到 Gateway
   （或在发出 `chat.send` 之前失败）→ 返回 `None`；
2. 返回 `None` 时：`route auto` 照旧运行 `jiuwenswarm-process`（日志标注 `(new process)`），
   `route gateway` 什么也不跑并记录原因；
3. 已发出 `chat.send` 之后若连接中断，抛 `GatewayLost`，记 exit -1，**不**再兜底重跑——
   prompt 可能已执行（例如已停止应用），重跑会重复副作用。

`events.log` 中 `JiuwenSwarm finished with exit N (gateway)` / `(new process)` 表明本次走的
哪条路径；答案日志首行之后有 `gateway: <url> session <id>`。

### 6.4 命令

- `jiuwenswarm-events route [auto|gateway|local]`：查看或设置路径，从下一个事件起生效。
- `jiuwenswarm-events status`：显示 `Gateway: ws://127.0.0.1:19001/tui (route auto)` 或
  `Gateway: not running`。
- 退役：`install`（含 `post-update`）注册任务时会 `bootout` 旧的
  `com.jiuwenswarm.desktop-events.agent`、删除其 plist 与 `desktop-events-agent.sock`；
  `uninstall` 同样清理。`agent` / `agent-serve` 命令已移除。

### 6.5 端到端验证（2026-12-17，macOS 15.6.1，默认模型，`make start-debug` 起的 Gateway）

| 场景 | 预期 | 结果 |
| --- | --- | --- |
| 已有安装上重新 `install`（V-10） | 旧桌面 Agent 卸载、plist 与 socket 删除，监听器与 post-update 照常 | 通过：数秒后 launchd 中不再有该任务，进程退出 |
| 「省电模式」经 Gateway（V-01） | 调暗 25 点并弹出中文汇报，日志 `(gateway)`，会话目录存在 | 通过：48%→23%，9 s |
| CPU 过高完整流程（V-02）：8 个 `CPU-Stress-Demo` 跑满 → 监听器 → 弹窗 →「优化」表单 →「停止」（8 个 PID + PID 1） | 停止所选，拒绝 launchd，汇报弹窗 | 通过：监听器 `cpu-high 100`，表单列出 8 个；12 s 内 8 个停止、`launchd (PID 1)` 拒绝 |
| 两个事件同时（V-08） | 各自独立 Session，均正确 | 通过：9 s / 6 s |
| 耗时（V-09） | Gateway 不慢于原桌面 Agent（7–9 s） | Gateway 8–9 s（×5）；新进程 11–12 s（×3） |
| Gateway 不在（V-05） | 兜底新进程，结果相同 | 通过：3 次均调暗，`(new process)` |
| `route gateway` 且 Gateway 不在（V-07） | 不兜底、不改动系统 | 通过：`nothing run`，亮度不变 |
| 开启 Gateway 权限后「省电模式」与「停止」 | 白名单命令 `allow_once` | 通过：每次 2 张卡片均放行，结果正确（10 s / 9 s） |
| 开启权限后要求执行 `touch <文件>` | `reject`，命令不执行 | 通过：卡片被拒，文件未创建 |

首次开启权限的真实联调发现卡片格式与预期不同（无 `card_id`、标题不含工具名），白名单命令
被拒绝（失败关闭）；已按真实格式修正并补充回归测试。

自动化测试：`tests/unit_tests/desktop_events/test_gateway_route.py`（假 Gateway：权限决定、
端口发现、真实卡片格式、连接中断不重跑、错误、超时中断），`test_events.py`（路径与兜底），
`test_cli.py`（`route`、`status`），`test_macos.py`（退役旧 LaunchAgent）。
