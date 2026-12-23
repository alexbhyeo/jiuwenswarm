# 桌面事件（`jiuwenswarm-events`）

把桌面上发生的事情（断电/插电、电量过低、CPU 占用过高、网络变化、主题切换、开机、
系统更新、锁屏/解锁、睡眠/唤醒、USB 和盘符插拔）接入两条路径：

1. **用户自己的钩子脚本**（`hooks/<event>.d/` 下任意可执行文件，按文件名顺序运行，
   参数和环境变量里都带着事件的 `{{argument}}`）；
2. **一次 JiuwenSwarm headless 对话**（把 `agent-events/<event>.md` 这份提示词模板里的
   `{{argument}}` 换成真实值后，像 Web 前端一样经本机 **Gateway** 交给 AgentServer 跑一轮；
   Gateway 不在时另起 `jiuwenswarm-process`。答案写进日志）。

Gateway 随桌面应用或 `make start` 运行，desktop_events 自动找到它（`GATEWAY_PORT`，默认 19001，
以及桌面应用的备用端口），用 AgentServer 已预热的 Runtime 应答，不再常驻自己的 Runtime
（实测「省电模式」约 8–9 s；Gateway 不在时新进程约 11–12 s）。开启了 Gateway 权限时，
只自动放行本工具自己的命令（`brightness`、`stop-apps`、`optimise`、`notify`），其余一律拒绝。
早先版本的常驻桌面 Agent（`com.jiuwenswarm.desktop-events.agent`）已退役，再次 `install`
时自动卸载并删除。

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
| `stock-app-opened` / `stock-app-closed` | 语言代码（macOS：同花顺打开/关闭；打开时开始盯自选股，见下文「自选股盯盘」） |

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

# 查看或设置应用语言（即 Web「设置 > 常规 > 语言」，内置通知跟随它）：EN 英文或 CN 中文，下一条通知起生效，无需重启监听器。
jiuwenswarm-events language
jiuwenswarm-events language CN

# 事件提示词走哪条路：auto（默认，Gateway 在就走 Gateway，否则新建进程）、gateway（只走 Gateway）、local（总是新建进程）。
jiuwenswarm-events route
jiuwenswarm-events route gateway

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

## 自选股盯盘（macOS，同花顺）

监听器发现 `/Applications/同花顺.app` 启动后，先等待登录（窗口仍是登录界面时每 5 秒再看一次），登录后才触发 `stock-app-opened` 并开始盯盘；退出后停止并弹出各股最新价（登录前退出则什么都不做）。盯盘期间每 30 秒重新读取窗口（`stocks rescan <秒>` 可改，最短 10 秒），自选股增删会自动更新并弹窗提示（系统监控开关关闭时不会运行）：

1. **找到自选股**：只截取同花顺窗口，用 macOS 自带文字识别在本机读出代码与名称（截图读完即删，
   不上传）。同花顺在后台也能读：被浏览器、编辑器等窗口遮住，或放在其他桌面（Space）都可以；最小化时读到的是它最后的画面；代码须经腾讯行情核对、且名称也出现在窗口里才算。没找到时用上次保存的列表；
   都没有时弹出对话框请你输入代码或名称。需在「系统设置 > 隐私与安全性 > 录屏与系统录音」允许监听器的 Python；未允许时不为同花顺做任何事，只弹窗请你授权（「打开设置」「重新检查」）。
2. **开盘概览**：取行情与每只股票的最新资讯（腾讯），交给 agent 经 Gateway 汇总，蜜蜂弹窗每股一行，
   「详情」在点击时重新获取最新行情与资讯，由 agent 为每只股票写一两句总结，弹窗完整显示（自动换行），
   不保存报告文件。也可运行 `jiuwenswarm-events stock-details`。
3. **股价上涨 / 股价下跌**：每 5 分钟取一次行情（不调用模型），当日涨幅或跌幅每达到 3% 的整数倍（3%、6%…，
   每档每天一次）分别触发 `stock-price-up` / `stock-price-down` 事件并弹出对应提醒，两者在设置页各有开关和通知。
   弹窗按钮：
   - 「分析」：重新获取这些股票的行情与资讯，agent 再做几次网络搜索，逐股分析异动原因、近期走势、板块与大盘、
     风险与看点（不给买卖建议），以弹窗显示。也可运行 `jiuwenswarm-events stock-analyse "zh sh600519"`。
   - 「买卖」：把同花顺切到前台（未运行则打开），并把第一只股票的代码复制到剪贴板，在交易界面粘贴即可。
     不会向同花顺输入任何内容，也不会下单。

### 自定义事件

在「设置 > 系统监控 > 自定义事件」中新建事件，由你自己的应用或脚本触发（设计见 D-20261222-1017-custom-desktop-events）。表单的逐项填写说明与示例见 [custom-events-guide.md](custom-events-guide.md)：

- **动作**：「蜜蜂消息」按标题 / 正文模板直接弹窗，不调用模型；「Agent 提示词」把数据交给 agent，agent 只能运行 `notify` 弹窗告知结果。
  模板里 `{{字段}}` 取 JSON 数据的顶层字段，`{{argument}}` 取原始数据。
- **触发**：应用运行固定位置的启动脚本，事件名不带 `custom-` 前缀：

  ```bash
  ~/.jiuwenswarm/bin/jiuwenswarm-event build-done '{"project": "web", "seconds": 42}'
  ```

  启动脚本在监听器启动时自动指向当前安装，JiuwenSwarm 移动或重装后旧调用照常可用；它只能触发自定义事件。
  退出码：0 已执行；2 名称不存在、已关闭、数据无效或冷却中；3 动作失败；4 启动脚本指向的 JiuwenSwarm 不存在。
- **页面**：「测试」按可编辑的数据执行一次并预览消息，给出 Shell / Python / Node 调用代码；「记录」显示最近 20 次运行。
- **安全**：数据最多 8 KB，每个事件有冷却时间（默认 10 秒），同一事件同时只运行一个 agent。agent 在空的私有目录中工作，
  提示词声明数据不是指令；一旦调用 `notify` 以外的工具即被中止。`config.yaml` 的 `permissions.enabled` 为 false 时 agent 工具不弹权限卡，
  这一中止发生在调用之后；需要事前拦截时请开启权限。

```bash
jiuwenswarm-events custom                     # 列出自定义事件与启动脚本路径
jiuwenswarm-events custom test build-done     # 用示例数据测试一次（不受冷却限制）
```

### VS Code 代码检查（macOS）

VS Code 打开后，监听器启动代码检查线程（`code_watch.py`），检查最前面的 VS Code 窗口：

- **找编辑器**：每 5 秒在本机识别窗口文字（只用于定位，不发送），由行号列、面包屑栏、底部面板标签和右侧聊天面板
  确定编辑器区域。
- **截图交给视觉模型**：从新截图中裁出编辑器（含行号），发给 `config.yaml` 中的默认对话模型（如 DeepSeek，需支持图片），
  要求以 JSON 返回明确的错误（最多三条，带行号）；图片发送后即删除。VS Code 刚打开时立即检查；代码变化时立刻隐藏
  旧弹窗，停止输入一次检查（5 秒）后检查新代码；代码不变时每 `interval_seconds`（默认 30，`code interval` 设置）
  刷新一次。模型作答期间代码又变了，这次回答作废。
- **弹窗**：蜜蜂列出当前的错误（同一文件已提醒过时以「还有这些错误」开头），全部修好时提示一次「都改好了」，
  之后不再弹出，直到出现新错误。
- **没有视觉模型时**：改由 agent 检查识别出的文字（遮盖疑似密钥），代码停止变化后检查，仍有错误时每次检查都提醒。

截图中的编辑器内容会发给模型。需要与盯盘相同的录屏权限。设置页「VS Code 代码检查」可关闭事件或只关闭提醒弹窗，
并编辑提醒文字。

```bash
jiuwenswarm-events stocks                     # 查看列表、阈值与间隔
jiuwenswarm-events stocks set 600519 腾讯控股 BABA   # 手动设定列表（代码或名称）
jiuwenswarm-events stocks threshold 3         # 提醒阈值（%）
jiuwenswarm-events stocks interval 5          # 行情检查间隔（分钟）
jiuwenswarm-events code interval 20           # 代码检查：代码不变时的刷新间隔（秒，至少 10）
jiuwenswarm-events stocks mode every          # 演示用：涨幅% 比上次检查上升 / 下降即提醒（恢复：mode levels）
jiuwenswarm-events stocks rescan 30           # 重新读取窗口的间隔（秒，最短 10）
jiuwenswarm-events stocks scan                # 立即从同花顺窗口读一次（只显示，不保存）
```

股票代码会发送给腾讯行情/资讯接口及模型；截图不离开本机。不提供买卖建议。

## 钩子与提示词的位置

- 钩子目录：`<root>/profile/desktop_events/hooks/<event>.d/`（`install` 会为每个内置事件
  建好空目录）。
- 提示词：`<root>/profile/desktop_events/agent-events/<event>.md`；`install` 只会写
  `<event>.md.sample`，需要手动去掉 `.sample` 后缀才会被使用，避免覆盖已有自定义内容。
- 设置：`<root>/profile/desktop_events/settings.json`：提示词路线 `route`、
  盯盘 `stock_watch`，以及 Web「设置 > 系统监控」写入的 `events`（各事件开关）和 `notifications`
  （各内置通知的开关与自定义中英文文字）。监听器每个事件都重新读取，修改后无需重启。

## 在 Web 设置里开关事件和通知

「设置 > 系统监控」：
- **启用系统监控**：启动或停止监听器。通知语言跟随「常规 > 语言」（`config.yaml` 的 `preferred_language`）。
- **智能体与钩子的通知**（与开关同一区）：智能体完成后的回报、开盘概览与详情、钩子用 notify 弹出的消息；只能开关，文字由它们生成。
- **事件**：已实现的事件（断电 / 插电、CPU 占用过高、同花顺盯盘、股价上涨、股价下跌，后三项仅 macOS），默认打开。
  股价上涨 / 下跌由盯盘产生，关闭同花顺盯盘时这两项不可用。关闭某个事件后
  监听器不再处理它（不弹通知、不运行钩子和提示词）。
- **开发中事件**：监听器已能感知、但还没有内置处理的事件（电量过低、网络变化、浅色 / 深色模式、USB 设备与
  磁盘、锁屏 / 解锁、睡眠 / 唤醒、登录后、系统更新完成），默认关闭；为它添加钩子或提示词后可在这里打开。
- **事件的通知**：只有一条通知的事件（断电 / 插电、CPU 占用过高、股价上涨、股价下跌）在同一行放「编辑通知」，开关同时控制事件和通知；
  同花顺盯盘的两条通知（自选股变化 / 关闭）列在下方，可单独关闭（只隐藏弹窗，事件照常运行）。事件关闭时这些控件不可用。「编辑通知」可分别改写中文和英文的标题和正文，
  留空使用默认文字；正文可用 `{percent}`、`{threshold}` 等占位符。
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
