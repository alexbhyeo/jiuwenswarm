# 桌面事件（`jiuwenswarm-events`）

把桌面上发生的事情（断电/插电、电量过低、CPU 占用过高、网络变化、主题切换、开机、
系统更新、锁屏/解锁、睡眠/唤醒、USB 和盘符插拔）接入两条路径：

1. **用户自己的钩子脚本**（`hooks/<event>.d/` 下任意可执行文件，按文件名顺序运行，
   参数和环境变量里都带着事件的 `{{argument}}`）；
2. **一次 JiuwenSwarm headless 对话**（把 `agent-events/<event>.md` 这份提示词模板里的
   `{{argument}}` 换成真实值后交给常驻的**桌面 Agent** 跑一轮；它不在时另起
   `jiuwenswarm-process`。答案写进日志）。

macOS 上 `install` 会同时注册桌面 Agent（LaunchAgent `com.jiuwenswarm.desktop-events.agent`）：
它在登录时启动一个预热好的 JiuwenSwarm Runtime 常驻等待，事件到来时省去每次启动 Runtime 与
构建 agent 的时间（实测「省电模式」「停止」约 7–9 s，原先 12–28 s），常驻内存约 270 MB。

两条路径互不依赖，事件触发时都会尝试，各自失败不影响另一条，也不影响监听器本身。

支持 Windows（Task Scheduler + 隐藏窗口消息循环）和 macOS（launchd + CoreFoundation
run loop）；某些内置事件（目前是 `power-changed` 断电、`cpu-high` CPU 过高）还会额外
立即弹出一条通知（Windows 为通知区域气泡；macOS 为从右下角飞入的蜜蜂吉祥物弹窗，带
「省电模式」「优化」等按钮，无需通知权限），不等钩子或 JiuwenSwarm 跑完。

完整架构、每个事件的触发来源、关键超时常量、通知实现细节见同目录
[`ARCHITECTURE.md`](ARCHITECTURE.md)；给第三方接入自定义事件源（`registry.py`）的
开发者分步指南见同目录 `desktop_events_protocol.pdf`。

## 内置事件一览

运行 `jiuwenswarm-events events` 可随时列出当前版本支持的全部事件及其 `{{argument}}`
含义，这里只列部分示例：

| 事件 | `{{argument}}` |
| --- | --- |
| `post-boot` | 空（登录触发，或 `listen --boot`） |
| `battery-low` | 电量百分比（默认 ≤10% 触发一次） |
| `power-changed` | `battery`（断电，额外弹通知；macOS 上为蜜蜂吉祥物弹窗，带「省电模式」按钮）/ `ac`（插电；macOS 上恢复省电模式调暗前的亮度） |
| `cpu-high` | CPU 百分比（默认 ≥60% 触发一次，额外弹出带 PID/进程名/占比的通知；macOS 上为从右下角飞入的蜜蜂吉祥物弹窗，带「优化」按钮） |
| `network-changed` | `internet`/`constrained`/`local`/`none` |
| `theme-set` | `light`/`dark` |
| `device-added` / `device-removed` | 设备路径或盘符 |

## 启动与停止监听器

监听器是一个常驻进程：Windows 下是一个隐藏窗口接收系统消息，macOS 下是一个
CoreFoundation run loop；电量、CPU 等没有系统通知可订阅的信号由监听器自己定时轮询。

```bash
# 安装：写入示例提示词、注册 Task Scheduler 任务 / LaunchAgent，并立即启动监听器。
# 幂等，可重复运行；也是 stop 之后重新启动监听器的方式（已注册的任务不会重复创建）。
jiuwenswarm-events install

# 只停止当前运行的监听器进程，保留已注册的任务/LaunchAgent（下次登录仍会自动启动）。
jiuwenswarm-events stop

# 停止监听器并移除已注册的任务/LaunchAgent；钩子和提示词文件原样保留。
jiuwenswarm-events uninstall

# 查看监听器是否在运行、任务是否已注册、各事件的钩子数量与提示词是否启用。
jiuwenswarm-events status
```

`install` 默认会立即启动监听器；只想注册任务、让它在下次登录时才启动，加
`--no-start`。

### 阈值参数

`battery-low` 和 `cpu-high` 的触发阈值可在 `listen`/`install` 时覆盖，并会写进注册的
任务/LaunchAgent，登录自启时同样生效：

```bash
jiuwenswarm-events install --battery-threshold 15 --cpu-threshold 50
```

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--battery-threshold` | `10` | 电量百分比，放电中降到此值以下触发一次 `battery-low` |
| `--cpu-threshold` | `60` | CPU 百分比，升到此值以上触发一次 `cpu-high` |

### 在前台调试

```bash
# 前台运行监听器（不经 Task Scheduler/launchd），Ctrl+C 或另一个终端的 stop 结束。
jiuwenswarm-events listen --boot --battery-threshold 10 --cpu-threshold 60

# 不启动监听器，直接手动触发一次事件（走钩子 + 提示词，用于单独测试某个事件）。
jiuwenswarm-events fire power-changed battery

# 查看或设置内置通知（断电提醒，以及 macOS 上的 CPU 过高弹窗）的语言：EN 英文（默认）或 CN 中文，下一条通知起生效，无需重启监听器。
jiuwenswarm-events language
jiuwenswarm-events language CN

# 桌面 Agent（macOS）：查看状态；改了模型或配置后重启；停止后事件回到每次新建进程。
jiuwenswarm-events agent
jiuwenswarm-events agent restart
jiuwenswarm-events agent stop

# 查看、调暗或恢复屏幕亮度（macOS）。--dim 会记住原亮度，插上电源时监听器自动恢复。
jiuwenswarm-events brightness
jiuwenswarm-events brightness --dim 25
jiuwenswarm-events brightness --restore

# macOS：打开「优化」表单（列出可安全停止的繁忙应用）；按「停止」后由 agent 调用 stop-apps。
jiuwenswarm-events optimise zh
# 按主进程 PID 停止应用，并再次检查是否可安全停止（系统进程、JiuwenSwarm 自身一律拒绝）。
jiuwenswarm-events stop-apps 2328 1954

# 立即弹出一条通知（macOS 上为蜜蜂吉祥物弹窗），每个位置参数为一行；钩子和提示词也可调用。
# --extra-action LABEL TARGET 再加一个按钮；TARGET 为 event:<事件>[:<参数>] 时点击即触发该事件。
jiuwenswarm-events notify --title "On battery" "Battery: 80%" "Top CPU:" "python3 (PID 4821) 21%"
```

## 钩子与提示词的位置

- 钩子目录：`<root>/profile/desktop_events/hooks/<event>.d/`（`install` 会为每个内置事件
  建好空目录）。
- 提示词：`<root>/profile/desktop_events/agent-events/<event>.md`；`install` 只会写
  `<event>.md.sample`，需要手动去掉 `.sample` 后缀才会被使用，避免覆盖已有自定义内容。
- 设置：`<root>/profile/desktop_events/settings.json`（目前只有 `language`，由
  `jiuwenswarm-events language EN|CN` 写入）。
- 日志：`<root>/logs/desktop_events/events.log`。

`<root>` 即 `JIUWENSWARM_DATA_DIR`，未设置时为 `~/.jiuwenswarm`。

## 测试

```bash
uv run pytest tests/unit_tests/desktop_events
# Windows 专属的真实系统测试（真的注册任务、真的弹通知）：
uv run pytest tests/system_tests/test_desktop_events_windows.py --no-cov
# macOS 专属，需在真机上跑：
uv run pytest tests/system_tests/test_desktop_events_macos.py --no-cov
```
