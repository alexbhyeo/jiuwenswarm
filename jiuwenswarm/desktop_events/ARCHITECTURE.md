# desktop_events 架构与事件流程

本文档只描述本目录（`jiuwenswarm/desktop_events/`）当前代码的真实行为：一个操作系统事件
如何被接收、去重、触发，直至交给 JiuwenSwarm 执行一次无头（headless）对话——优先交给
常驻的桌面 Agent（`agent_service.py`，保持一个已预热的 Runtime，见第 6 节），它不在时才
另起一个 `jiuwenswarm-process`。对应 Omarchy 的 `omarchy-hook` / `omarchy-agent-event`。

涉及文件：`cli.py`（入口）、`events.py`（触发核心）、`tracker.py`（去重决策）、
`agent_service.py`（常驻桌面 Agent）、`registry.py`（第三方事件源注册协议）、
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

    DeskAgent["常驻桌面 Agent (agent_service.py)<br/>LaunchAgent: ...desktop-events.agent<br/>一个预热的 Runtime，Unix socket 收 prompt<br/>逐个执行，每个 prompt 一个新 Session"]
    Agent["jiuwenswarm-process<br/>(兜底：桌面 Agent 不在时，每次新建 Runtime)"]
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
    RunAgent -- "1. 常规：ask_agent() 经 &lt;root&gt;/run/desktop-events-agent.sock<br/>交付 prompt 并等待答案（模型在这里跑）" --> DeskAgent
    RunAgent -. "2. 仅当桌面 Agent 无人监听：<br/>新建 jiuwenswarm-process（启动整个 Runtime）" .-> Agent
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
- **模型只在桌面 Agent（或兜底的 `jiuwenswarm-process`）里运行。** `start_agent` 与
  `run-agent` 助手都不加载 Runtime、不调用模型：前者决定要不要跑并立即返回，后者只把
  prompt 交给桌面 Agent、等答案、写日志，并在桌面 Agent 不在时负责兜底（见第 6 节）。

### 1.1 进程一览

| 进程 | 生命周期 | 由谁启动 | 做什么 | 调用模型 |
| --- | --- | --- | --- | --- |
| 监听器 `listen` | 常驻 | LaunchAgent `...listener`（登录时） | 把系统信号变成事件；弹出内置提示（蜜蜂弹窗）；插电恢复亮度 | 否 |
| 桌面 Agent `agent-serve` | 常驻（约 270 MB） | LaunchAgent `...agent`（登录时） | 持有一个预热的 Runtime，逐个回答 prompt，每个 prompt 一个新 Session | **是** |
| `fire` 进程 | 每个事件，几秒 | 监听器 / 弹窗按钮 / CLI | 记录事件、按序运行钩子、调用 `start_agent` | 否 |
| `run-agent` 助手 | 每个 prompt，等到答案为止 | `start_agent` | 交付 prompt 给桌面 Agent、等待、写答案日志；无人监听时兜底 | 否 |
| `jiuwenswarm-process` | 每个 prompt（仅兜底） | `run-agent` 助手 | 新建整个 Runtime 跑一次 prompt 后退出 | **是** |
| 蜜蜂弹窗 `mascot_popup.js` | 每个弹窗，最长 20/60 s | 监听器 / `notify` 命令 / 「优化」按钮 | 显示卡片或表单；按钮打开应用、触发事件或运行命令 | 否 |

### 1.2 一次按钮事件的时序（桌面 Agent 在线）

以「优化」表单里按「停止」为例（2026-12-16 实测：点击到完成 8 s，其中模型约 6.6 s）：

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户
    participant P as 蜜蜂弹窗<br/>mascot_popup.js
    participant F as fire 进程
    participant H as run-agent 助手
    participant A as 桌面 Agent<br/>（预热 Runtime）
    participant M as 模型

    U->>P: 勾选应用，点击「停止」
    P->>F: python -m ... fire cpu-optimise "zh 9023 9024"
    F->>F: 记录 events.log，运行 hooks/cpu-optimise.d/（若有）
    F->>H: start_agent()：spawn run-agent（F 随即退出）
    H->>A: socket：{"prompt": ..., "timeout": 240}
    Note over A: 排队（一次一个），新建 Session
    A->>M: prompt
    M-->>A: 调用工具：jiuwenswarm-events stop-apps 9023 9024
    A->>A: stop-apps 复核安全并停止应用
    M-->>A: 调用工具：jiuwenswarm-events notify ...（蜜蜂汇报弹窗）
    A-->>H: {"code": 0, "output": 答案}
    Note over A: 清理 Session，Runtime 保持预热
    H->>H: 写答案日志 "(desktop agent)"，events.log 记 finished
```

桌面 Agent 不在线时，第 5 步改为助手新建 `jiuwenswarm-process`（Runtime 冷启动，热缓存约
12 s、冷缓存可达 21–28 s），其余步骤相同。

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
    HasPrompt -- "是" --> FindAgent{"桌面 Agent 的 socket 存在<br/>或 find_agent() 找到<br/>jiuwenswarm-process?"}
    FindAgent -- "否" --> LogMissing(["log_line('prompt 已设置但桌面 Agent 与<br/>jiuwenswarm-process 都不在')，流程结束"])
    FindAgent -- "是" --> SpawnAgent["start_agent():<br/>准备日志文件路径，<br/>spawn_detached 启动子进程<br/>module_command('run-agent', event, argument, '--log', log)"]

    SpawnAgent --> RunAgentProc["子进程: cli._cmd_run_agent<br/>→ events.run_agent(event, argument, log)"]
    RunAgentProc --> WriteHeader["写入 log 头部:<br/>event / argument / started 时间 / prompt 原文"]
    WriteHeader --> AskAgent{"ask_agent(prompt, 240):<br/>桌面 Agent 应答?"}
    AskAgent -- "是(或已收下 prompt 但连接中断,<br/>记 exit -1，不再重跑)" --> AgentReply["写入桌面 Agent 返回的输出,<br/>'exit: &lt;code&gt; ... (desktop agent)'"]
    AgentReply --> FinalLog
    AskAgent -- "无人监听" --> CallAgent["兜底 subprocess.run(<br/>[jiuwenswarm-process, --timeout 240,<br/>--cwd ~, prompt],<br/>stdout/stderr 重定向到 log,<br/>kill 上限 300s)"]
    CallAgent --> AgentDone{"在 300s 内<br/>正常退出?"}
    AgentDone -- "否(超时)" --> KillWrite["写入 'killed after 300s'，<br/>exit code 记为 -1"]
    AgentDone -- "是" --> ExitWrite["写入实际 exit code<br/>与耗时"]
    KillWrite --> FinalLog
    ExitWrite --> FinalLog
    FinalLog["log_line('&lt;event&gt;: JiuwenSwarm finished<br/>with exit &lt;code&gt; (desktop agent | new process),<br/>answer in &lt;log&gt;')"] --> End(["结束：一次事件的完整生命周期落盘"])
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

## 4. 关键超时与路径常量

- `HOOK_TIMEOUT_SECONDS = 120`：单个钩子脚本的超时。
- `AGENT_TIMEOUT_SECONDS = 240`：每个 prompt 的预算，桌面 Agent 与兜底的
  `jiuwenswarm-process --timeout` 相同。
- `agent_service.agent_socket_path() = get_user_workspace_dir() / "run" /
  "desktop-events-agent.sock"`：桌面 Agent 的 Unix socket（权限 0600，系统数据）。
  `ask_agent` 连接超时 `CONNECT_TIMEOUT_SECONDS = 2`，等待应答上限为
  `timeout * 2 + REPLY_GRACE_SECONDS(30)`（可能排在另一个 prompt 之后）。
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
「优化」表单停止 Chrome。页面显示倒计时圆环与各核心实时负载，支持 `?seconds=<n>`（默认 180）、
`?lang=zh|en`（默认按浏览器语言）、`?autostart=0`；关闭标签页即停止。
`chrome-cpu-demo-zh.html` 为中文版，内容相同，但无论浏览器语言如何始终显示中文。

```bash
open -a "Google Chrome" "file://<仓库>/jiuwenswarm/desktop_events/chrome-cpu-demo.html"
```

## 6. 常驻桌面 Agent（`agent_service.py`）

### 6.1 为什么

不使用桌面 Agent 时，每个带提示词的事件都另起一个 `jiuwenswarm-process`：启动 Python、建立
Runtime、构建 agent（技能、工具、rails）、答完即整个丢弃。2026-12-16 在 macOS 上实测，
一次「停止」从触发到完成 21–28 s，其中启动与构建约占 12–17 s（磁盘缓存热时总耗时降到约 12 s）。
桌面 Agent 把这部分常驻：Runtime 只启动一次，之后每个 prompt 只剩模型思考与工具调用。

### 6.2 结构

- **进程**：`python -m jiuwenswarm.desktop_events agent-serve`，由 LaunchAgent
  `com.jiuwenswarm.desktop-events.agent`（`macos.agent_plist()`）在登录时启动；
  `KeepAlive = {Crashed: true, SuccessfulExit: false}` 加 `ThrottleInterval = 60`：崩溃或
  启动失败（返回 1）后由 launchd 重启，但 `agent stop` / 卸载后不会。`install` 会写入并
  立即加载它（不同于监听器，它没有 `--boot` 副作用）。
- **Runtime**：`_runtime_prompt_runner()` 先做与 `jiuwenswarm-process` 相同的凭据预热
  （`prewarm_from_config`），再启动一个 `InProcessRuntimeClient`。每个 prompt 都走
  `process_cli.app.run(args, ..., client=client)`——与一次性命令完全相同的请求路径与超时处理，
  但借用这个已启动的 Runtime：`run()` 仍为每个 prompt 新建并清理自己的 Session、刷新
  Session 写入，只是不关闭 Runtime（`AgentRuntime` 本就支持长生命周期，AgentServer 即如此）。
  默认模型与 `jiuwenswarm-process` 不带 `-m` 时相同；改了模型或配置需
  `jiuwenswarm-events agent restart`。
- **协议**：Unix socket `<root>/run/desktop-events-agent.sock`（0600），一行 JSON 请求、
  一行 JSON 应答后关闭连接：`{"prompt": ..., "timeout": 240}` →
  `{"code": 0, "output": ...}`；`{"ping": true}` → `{"ready": true, "pid", "busy", "jobs",
  "started"}`。请求上限 1 MiB；错误请求返回 `code 2`，不影响服务。
- **排队**：一个 `asyncio.Lock`，prompt 按到达顺序逐个执行；`serve()` 内所有阻塞调用
  （启动时对已有实例的 `ping_agent`）都放到线程里，不阻塞事件循环。
- **单实例**：启动时若已有实例应答 ping，新进程直接返回 0；否则删除崩溃遗留的 socket 文件。

### 6.3 调用方与兜底（`events.run_agent`）

1. `agent_service.ask_agent(prompt, AGENT_TIMEOUT_SECONDS)`：socket 不存在或连接被拒
   （无人监听）→ 返回 `None`；
2. 返回 `None` 时照旧运行 `jiuwenswarm-process`（日志标注 `(new process)`）；
3. 已把 prompt 交给桌面 Agent 之后若连接中断，返回 `(-1, "no answer from the desktop
   agent...")`，**不**再兜底重跑——prompt 可能已执行（例如已停止应用），重跑会重复副作用。

`events.log` 中 `JiuwenSwarm finished with exit N (desktop agent)` / `(new process)` 表明
本次走的哪条路径；桌面 Agent 自身记 `agent: ready / answered a prompt with exit N in Xs /
stopped after N prompt(s)`。

### 6.4 命令

- `jiuwenswarm-events agent [status]`：是否在运行、pid、空闲/忙碌、已答 prompt 数。
- `jiuwenswarm-events agent restart | start | stop`：经 launchctl 重启 / 加载 / 卸载
  （`stop` 后事件回到每次新建进程，直到下次登录或 `start`）。
- `jiuwenswarm-events status` 也会显示桌面 Agent 是否在运行。

### 6.5 端到端验证（2026-12-16，macOS 15.6.1，默认模型）

| 场景 | 预期 | 结果 |
| --- | --- | --- |
| 基线：无桌面 Agent，「省电模式」 | 新进程完成 | 12 s，`(new process)`，亮度 47%→22% |
| 安装后启动 | `install` 写入并加载 LaunchAgent | 1.8 s 就绪 |
| 「省电模式」经桌面 Agent ×2 | 调暗并弹出中文汇报 | 9 s / 7 s，`(desktop agent)`，各自独立 Session |
| 「停止」（经 `mascot_popup.js` 提交 2 个 PID + PID 1） | 停止所选，拒绝 launchd，不碰未选 | 点击到完成 8 s；2 个停止，`launchd (PID 1)` 拒绝，第 3 个仍在运行 |
| 两个事件同时到达 | 排队逐个完成 | 7 s + 7 s，均正确 |
| `agent stop` 后触发 | 兜底新进程 | 11 s，`(new process)` |
| `kill -9` 桌面 Agent | launchd 自动重启 | 56 s 后新 pid 就绪（受 `ThrottleInterval` 限制；期间事件走兜底） |
| 真实 CPU 负载经监听器 | 弹出「CPU 占用过高」，「优化」即时打开表单 | 均正常 |
| 常驻内存 | — | 约 271 MB |

自动化测试：`tests/unit_tests/desktop_events/test_agent_service.py`（真实 socket、排队、
失败与兜底，使用替身 Runtime）与 `tests/unit_tests/process_cli/test_process_cli.py::
test_a_borrowed_runtime_runs_commands_back_to_back_and_stays_open`。
