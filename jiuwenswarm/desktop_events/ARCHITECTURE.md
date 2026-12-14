# desktop_events 架构与事件流程

本文档只描述本目录（`jiuwenswarm/desktop_events/`）当前代码的真实行为：一个操作系统事件
如何被接收、去重、触发，直至交给 JiuwenSwarm（`jiuwenswarm-process`）执行一次无头
（headless）对话。对应 Omarchy 的 `omarchy-hook` / `omarchy-agent-event`。

涉及文件：`cli.py`（入口）、`events.py`（触发核心）、`tracker.py`（去重决策）、
`windows.py` / `macos.py`（各平台监听与系统注册）、`__main__.py`（`python -m` 入口）。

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
        StartAgent["start_agent()<br/>spawn_detached 再次后台启动"]
        RunAgent["run_agent()<br/>一次有头预算的无头对话"]
    end

    Agent["jiuwenswarm-process<br/>(同一安装目录内，或 PATH 中)"]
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
    RunAgent --> Agent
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
    HasPrompt -- "是" --> FindAgent{"find_agent():<br/>同目录或 PATH 中<br/>是否有 jiuwenswarm-process?"}
    FindAgent -- "否" --> LogMissing(["log_line('prompt 已设置但未找到<br/>jiuwenswarm-process')，流程结束"])
    FindAgent -- "是" --> SpawnAgent["start_agent():<br/>准备日志文件路径，<br/>spawn_detached 启动子进程<br/>module_command('run-agent', event, argument, '--log', log)"]

    SpawnAgent --> RunAgentProc["子进程: cli._cmd_run_agent<br/>→ events.run_agent(event, argument, log)"]
    RunAgentProc --> WriteHeader["写入 log 头部:<br/>event / argument / started 时间 / prompt 原文"]
    WriteHeader --> CallAgent["subprocess.run(<br/>[jiuwenswarm-process, --timeout 240,<br/>--cwd ~, prompt],<br/>stdout/stderr 重定向到 log,<br/>kill 上限 300s)"]
    CallAgent --> AgentDone{"在 300s 内<br/>正常退出?"}
    AgentDone -- "否(超时)" --> KillWrite["写入 'killed after 300s'，<br/>exit code 记为 -1"]
    AgentDone -- "是" --> ExitWrite["写入实际 exit code<br/>与耗时"]
    KillWrite --> FinalLog
    ExitWrite --> FinalLog
    FinalLog["log_line('&lt;event&gt;: JiuwenSwarm finished<br/>with exit &lt;code&gt;, answer in &lt;log&gt;')"] --> End(["结束：一次事件的完整生命周期落盘"])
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
| `power-changed` | `battery`/`ac` | tracker 检测到交直流电源切换 |
| `suspend` / `resume` | 空 | 系统睡眠/唤醒广播 |
| `lock` / `unlock` | 空 | 会话锁屏/解锁通知 |
| `network-changed` | `internet`/`constrained`/`local`/`none` | tracker 检测到连通性级别变化 |
| `device-added` / `device-removed` | 设备路径或盘符 | 设备插拔通知，2 秒内重复的同一设备会被去重 |

## 4. 关键超时与路径常量

- `HOOK_TIMEOUT_SECONDS = 120`：单个钩子脚本的超时。
- `AGENT_TIMEOUT_SECONDS = 240`：传给 `jiuwenswarm-process --timeout` 的预算。
- `AGENT_KILL_SECONDS = 300`：`run_agent` 用 `subprocess.run(timeout=...)` 强制终止的上限
  （对应 Omarchy 的 `--timeout 240` 置于 `RuntimeMaxSec=300` 之内）。
- `events_root() = get_profile_data_dir() / "desktop_events"`：钩子与提示词属于用户业务数据。
- `log_dir() = get_logs_dir() / "desktop_events"`：日志属于系统数据，不随 profile 迁移。
- `listener_state_path() = get_user_workspace_dir() / "run" / "desktop-events-listener.json"`：
  监听器自身的运行态（pid/窗口句柄），同样是系统数据。
