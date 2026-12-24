---
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
id: F_20261223_1322_vscode-run-errors
title: VS Code 代码检查改为终端运行出错提醒
type: F
created: 2026-12-23 13:22
updated: 2026-12-24
designs: []
design_note: 用户在会话中直接指定行为（运行代码后出错才提醒，不再分析代码；读屏幕上的终端，不做 OCR，直接把截图交给模型），无独立 D；本记录承载方案与取舍。
modules:
  - jiuwenswarm/desktop_events
  - jiuwenswarm/common/i18n
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/desktop_events/code_watch.py
  - jiuwenswarm/desktop_events/macos.py
  - jiuwenswarm/desktop_events/cli.py
  - jiuwenswarm/desktop_events/gateway_route.py
  - jiuwenswarm/desktop_events/events.py
  - jiuwenswarm/desktop_events/preferences.py
  - jiuwenswarm/common/i18n/catalog/zh.yaml
  - jiuwenswarm/common/i18n/catalog/en.yaml
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/desktop_events/assets/mascot_popup.js
  - jiuwenswarm/desktop_events/assets/mascot_popup.html
  - jiuwenswarm/desktop_events/assets/stock_ocr.swift
  - jiuwenswarm/desktop_events/stock_ocr.py
  - jiuwenswarm/desktop_events/README.md
  - jiuwenswarm/desktop_events/ARCHITECTURE.md
  - tests/unit_tests/desktop_events/test_code_watch.py
  - tests/unit_tests/desktop_events/test_stocks.py
---

# VS Code 代码检查改为终端运行出错提醒

## 背景与要求

原「VS Code 代码检查」截取编辑器交给模型找代码错误（无视觉模型时由 agent 审阅 OCR 文字并运行 `code-alert`）。
用户 2026-12-23 要求：不再分析代码错误，改为在**执行代码之后**出错时提醒；检测方式选「读屏幕上的终端」，并补充
「不做 OCR，直接把图片交给模型」。

## 方案

`code_watch.CodeWatcher` 重写，事件名 `code-app-opened` / `code-app-closed`、开关 `code-watch`、通知 `code_error` 不变：

1. 每 8 s（`QUICK_CHECK_SECONDS`；端到端测试时为 5 s，用户随后要求改为 15 s，再改为 8 s）用 `stock_ocr.capture_window` 截取最前面的 VS Code 窗口（整窗，不识别文字）。
2. **找终端**：整窗发给视觉模型（`config.yaml` 的 `models.vision`，未配置时用默认对话模型），得到终端大致位置；
   再把这一块单独发给模型，得到准确位置（`within` 换算回整窗）。没有终端时，每 `interval_seconds` 且整窗缩略图有变化时
   再找。找到时终端已有的输出只作起点（已失败的也只记下，不弹窗）。
3. **变化检测在本机**：终端这一块缩成 160 px 宽灰度图（`thumbnail`），平均差 `difference` 超过 `CHANGE_LEVEL`
   （0.002）算变化；变化后保持一次检查不变才把这一块 PNG 发给模型。提示符后打几个字、编辑器改代码均低于阈值或在框外。
4. **模型判断**（`TERMINAL_PROMPT`，JSON）：`terminal` 位置（为 null 表示终端已不在原处 → 重新找）与 `last_run`
   （最近一条已结束命令的 `command`、`failed`、原样的 `error`、`where`）。提示词明确不解释、不给修改建议。
5. **去重**：按 `(command, error)` 记住已提醒的失败。相同失败再次出现时，把上次弹窗时的终端截图作为第一张图一起发送，
   模型返回 `new_run` 为 true 才再提醒；某次运行成功即清除记录。
6. **弹窗** `macos.show_run_failed`：标题与开头一句取设置页可编辑的 `code_error` 文字，随后「命令 / 错误 / 位置」三行
   （新 catalog 键 `desktop_events.code.command|error|where`），显示 30 s。
7. 模型调用失败等待一个 `interval_seconds`；每次读终端在日志记录模型耗时。

删除：编辑器 OCR 定位与缩进还原、视觉审阅代码、`code-review` 事件与提示词、`code-alert` 命令（及 Gateway 白名单）、
错误记忆与「都改好了」提醒、相关 catalog 键（`remaining_lead`、`fixed_title`、`fixed_body`）。`code interval` 改为「没有终端时
重新寻找的间隔」。

## 取舍

- **用户选定读屏幕而非 VS Code 扩展或 zsh 钩子**：无需安装、改 dotfile，但只能看到屏幕上的终端，终端截图会发给模型。
  曾提出的 VS Code 扩展（`onDidEndTerminalShellExecution` 可得退出码与输出）更准确，未采用。
- **不做 OCR**（用户要求）：变化检测改用缩略图像素比较，判断交给模型。
- **两次定位**：实测仅凭整窗定位偶尔偏大（一次 y 0.45、高 0.52，框进了欢迎页；一次 x 0.148 偏左），框偏大会让编辑器改动
  触发模型调用。对这一块再问一次后 4 次中纠正了偏差、其余不变，因此找终端多一次调用（仅在找终端时）。
- **同一错误再次运行**：像素比较无法区分「新的一次运行」与「提示符后打字」，交给模型对照两张图判断。

## 验证（2026-12-23，macOS 15.6.1，VS Code 1.151.1，默认对话模型 deepseek-v4-flash）

| 验证 | 操作 | 结果 |
| --- | --- | --- |
| 单元测试 | `pytest tests/unit_tests/desktop_events` | 250 通过，1 跳过（`test_code_watch.py` 22 项，覆盖定位与二次定位、变化检测、起点不弹窗、新失败 / 相同失败 / 新的一次运行 / 成功清除、终端消失重找、调用失败等待、开关 / 无模型 / 无权限、回复解析、模型请求内容、模型选择、弹窗文字与用户自定义文字、`code-alert` 已移除） |
| i18n 与前端 | `pytest tests/unit_tests/common -k i18n`；`npm run test:i18n-locales`、`test:system-monitor` | 59 通过；8 / 14 通过 |
| 模型读图 | 当前 VS Code 窗口整窗发给 deepseek-v4-flash | 6.3 s 返回终端位置 (0.18, 0.69, 0.82, 0.29)，与窗口一致 |
| 端到端（真实监听器 + 真实 VS Code + 真实模型 + 蜜蜂） | 临时打开 `code-watch`，重启监听器；另开 VS Code 测试窗口（临时目录，含 `divide.py`、`names.py`、`fine.py`），用按键在其终端运行命令 | 见下 |
| 1 首次出错 | `python3 divide.py` | 约 9 s 后弹窗：命令 `python3 divide.py`、错误 `ZeroDivisionError: division by zero`、位置 `divide.py:3`（截图核对） |
| 2 提示符后打字 | 输入 `python3 fin` 不回车 | 不弹窗、不调用模型 |
| 3 同一错误再次运行 | 再运行 `python3 divide.py` | 模型判断为新的一次运行，约 13 s 后再次弹窗 |
| 4 运行成功 | `python3 fine.py` | 记为成功、清除记录，不弹窗（这次模型回复慢，52 s；单独测得单图 2.7–5.2 s、双图 4.9–9.3 s，故加了耗时日志） |
| 5 另一种错误 | `python3 names.py` | 约 8 s 后弹窗：`NameError: name 'cuont' is not defined. Did you mean: 'count'?`、`names.py:2`（模型 2.0 s） |
| 6 命令敲错 | `pyhton3 fine.py` | 约 16 s 后弹窗：`zsh: command not found: pyhton3` |
| 7 隐藏再显示终端 | Ctrl+` 两次 | 12 s 内发现终端不在原处并重新寻找；显示后 34 s 重新定位到同一位置，已有输出作起点不弹窗 |
| 收尾 | 关闭测试窗口，`code-watch` 恢复为关闭 | `settings.json` 的 events / notifications / code_watch 与测试前一致，自定义事件保留；监听器日志「turned off in settings」 |

二次定位上线后重启监听器，定位结果 (0.25, 0.65, 0.55, 0.31) 与终端吻合（这次两次调用共 57 s，模型接口当时较慢）。

## 用户反馈后的修正（2026-12-23）

用户在 `demo_code` 窗口运行 `python test_script_2.py` 出错（`ValueError`），蜜蜂没有出现。日志显示两处问题：

1. **开启后不生效**：13:50 重启监听器时开关是关的，`code-app-opened` 被跳过、没有启动检查线程；14:10 用户在设置页开启后，
   只有 VS Code 下次打开才会启动。修正：`macos.Listener._check_code_app` 每轮（约 5 s）发现 VS Code 在运行、检查已开启
   而没有线程时立即启动；同花顺盯盘（`_check_watched_app`）同样处理（上午也需重启监听器才生效），盯盘仍等登录后才触发
   `stock-app-opened`。真机复现：关掉开关、重启监听器、再开启，1 s 内日志「switched on while VS Code is open; starting it」
   并找到终端。
2. **多窗口**：检查只看最前面的 VS Code 窗口，用户与 Claude 对话的 `jiuwenswarm` 窗口在最前，终端位置是那个窗口的。
   修正：`stock_ocr.capture_window` 返回窗口号，`CodeWatcher` 按窗口号分别保存终端位置、缩略图与提醒记录
   （`TerminalView`），切换窗口后各自继续；窗口第一次出现在最前面时先找终端，已有输出只作起点。

单元测试新增「开启后立即启动」（代码检查、盯盘各一）与「每个窗口各自的终端」，共 253 通过、1 跳过。

## 再次运行同一错误不提醒（2026-12-23 用户反馈）

用户在 `demo_code` 中多次运行 `python test_script_2.py`（同一 `ValueError`），只有 14:30:50 一次提醒；14:29:59、14:33:50、
14:35:14 日志均为「the latest run is the failure already shown」：deepseek-v4-flash 对照两张截图时判断不是新的一次运行。
另外窗口首次被找到时终端里已有这个错误（起点），之后的再次运行也被当成同一错误。

修正：去掉双图对照（`new_run`、上次弹窗的截图），改为本机判断：记下弹窗（或起点）时终端的缩略图，同一错误再次出现时用
`rows_changed` 统计变化行的比例（每行平均差 > `ROW_LEVEL` 0.01），达到 `NEW_RUN_ROWS`（0.15）即为新的一次运行。阈值依据用户
截图中的真实终端测得：提示符后输入一条命令变化 0.06 的行；新的运行输出、滚动 2–6 行变化 0.42–0.64。每次只发一张图，调用更快。
`report` 记录弹窗是否显示（「the bee showed the failure」/「could not be shown」），便于排查。单元测试 255 通过、1 跳过。

## 从设置页开始的端到端测试与修正（2026-12-23 用户反馈「已开启、终端有错误但蜜蜂没出来」）

日志定位到四个问题，均已修正：

1. **终端框顶部偏低**：模型给出的终端框顶部比实际低 0.03–0.07（窗口高度的比例），短输出时裁掉命令行，只剩一个提示符时
   整块是空白，第二次（放大）询问因此回答「没有终端」，整个定位被丢弃。修正：`widen` 把框上移 `TOP_MARGIN`（0.08），
   底部在面板区（`BOTTOM_PANEL` 0.85 以下）时延伸到状态栏上方（`STATUS_BAR` 0.035）；第二次询问只用来收窄左右，
   不再改上下、也不再丢弃。
2. **静止窗口不再重找**：第一次没找到后，只有窗口变化才再找，终端获得焦点这种小变化不够，导致一直找不到。修正：窗口
   不变时每 `UNCHANGED_SEARCH_INTERVALS`（3）个间隔也再找一次，每次找不到都记日志。
3. **只看最前面的窗口**：用户有两块屏幕、多个 VS Code 窗口；在 `demo_code` 运行后切到 `jiuwenswarm` 窗口和 Claude 对话，
   检查就只截 `jiuwenswarm`，`demo_code` 的出错被漏掉。修正：辅助程序新增 `windows <pid>`（当前桌面上的主窗口，前后顺序），
   `stock_ocr.list_windows` / `capture_window_number`（`screencapture -l`），`CodeWatcher` 每次检查所有窗口，日志按窗口记录
   （`code: window <号>: …`），检查结果取最值得注意的一项（`_PRIORITY`）。
4. **同一错误再次运行**：见上一节（`rows_changed`）。

端到端（真实设置页 + 监听器 + VS Code + deepseek-v4-flash + 蜜蜂）：

| 步骤 | 操作 | 结果 |
| --- | --- | --- |
| 设置页开关 | Playwright 打开「设置 > 系统监控」，点「VS Code 运行出错提醒」开关：关 → 开 | 关：`settings.json` 为 false，监听器「turned off in settings」；开：为 true，检查继续；页面无报错 |
| 运行出错 | 测试窗口终端运行 `divide.py`（把真实输出写入该终端的 tty，不模拟按键） | 18 s 后蜜蜂：ZeroDivisionError、`divide.py:3` |
| 同一错误再运行 | 再运行一次 | 20 s 后再次弹出 |
| 另一种错误 | `names.py` | 23 s 后弹出 NameError、`names.py:2` |
| 用户的情形 | 测试窗口运行 `divide.py`，1 s 后切到 `jiuwenswarm` 窗口 | 23 s 后弹出（截图核对弹窗内容） |
| 后台窗口里新出现的输出 | 测试窗口在后台时写入运行与标记行 | 截图仍是旧画面：VS Code 后台窗口不重绘，回到前台后才出现；记为限制 |

测试中曾用按键向测试窗口输入命令：前两次正常，之后按键没有进入测试窗口的终端（另一块屏幕上的窗口成为输入窗口）。已检查：
用户的 `jiuwenswarm`、`demo_code` 窗口与文件均未被改动；之后改为写入 tty，不再模拟按键。单元测试 256 通过、1 跳过。

## 先问是否分析、可复制的修改、调整窗口大小（2026-12-24）

用户先要求改回「截图检查编辑器代码」（已按提交版本还原），随即又要求改回本记录的终端运行出错提醒，并在弹窗里问是否需要
帮忙分析错误；选「要」时给出原因和可以复制粘贴的修改代码；另要求调整窗口大小不影响检测。终端方案从 Claude Code 的文件
检查点（12-23 15:19 的版本）恢复，少量未在检查点中的改动（命令行、Gateway 白名单、事件说明、文案、弹窗）按原样重做。

- **先问**：`macos.show_run_failed` 在命令、错误、位置之后问「需要我帮你分析这个错误吗？」，按钮「要」→
  `run:code-analyse:<语言>`、「不用」→ `run:code-ignore:<语言>`（加入 `mascot_popup.js` 的 `RUNNABLE_COMMANDS`），显示 60 s。
  弹窗里的位置只写文件名与行号（`short_where`）；完整路径保留给分析。
- **暂存失败**：`report` 把这次失败（命令、错误、完整位置）与终端截图（权限 0600）存到 `<root>/run/`（`keep_failure`），
  新的失败覆盖旧的；分析后或「不用」后删除（`forget_failure`）。
- **分析**（`analyse_failure`）：视觉模型读暂存的终端截图，以及出错文件在本机时出错行前后 15 行（`source_around`），返回
  `{"cause", "fixes": [{"change", "code"}]}`，最多三条；`code` 是整行、保留缩进、可直接粘贴的代码（去掉 Markdown 围栏，
  至多 15 行，`_clean_code`）。结果存到 `desktop-events-code-analysis.json` 供复制。蜜蜂先显示「正在分析」，再显示「错误分析」：
  原因一行，每条修改一行说明加一个代码块（`mascot_page` 新增 `code`：等宽、保留空白、可选中），每条有代码的修改一个
  「复制修改 N」按钮（`run:code-copy:<N>:<语言>`）。`code-copy` 用 `pbcopy` 放入剪贴板，再显示分析并注明已复制（按钮会关闭
  弹窗，重新显示后可以接着复制另一条）。
- **终端顶部取面板自己的边**（`panel_edge`）：实测模型给的顶部可低到窗口高度的约 0.18（落在输出中间），8% 的上移不够，裁掉
  命令行后模型误判为「没有失败」。改为从模型的顶部向上（至多 0.25）找最近的一行：这一行与上一行都颜色一致（各自标准差 < 4）、
  两行平均灰度相差 > 3，即面板顶边或标签栏下沿；文字行下方的背景不算（文字行不一致）。找不到时仍用 8% 上移。实测：测试窗口
  0.637（命令行在约 0.66），`demo_code`（Retina）0.647。
- **调整窗口大小**：`TerminalView.size` 记下找到终端时的窗口像素尺寸；截图尺寸不同（调整大小、移到不同分辨率的屏幕）时立即
  重新找终端。重新找到（`found_before`）时已提醒过的错误不再提醒，不同的失败照常弹窗；只有某个窗口第一次找到终端时，已有
  输出才只作起点。终端从原处消失后重新找到也按此处理。

单元测试 264 通过、1 跳过（新增：先问的弹窗与按钮、暂存与 0600 权限、出错位置附近代码、分析返回可粘贴代码并去掉围栏、
分析弹窗的代码块与复制按钮、复制后再显示、要 / 不用两条命令、面板边定位、调整大小后重新定位且不重复提醒、调整大小时的新失败
照常弹窗）；`tests/unit_tests/common -k i18n` 59 通过。

端到端（真实监听器 + VS Code 测试窗口 + deepseek-v4-flash + 蜜蜂，点击都是在蜜蜂上的真实点击）：

| 步骤 | 操作 | 结果 |
| --- | --- | --- |
| 出错先问 | 测试终端写入 `python3 names.py` 的真实输出 | 约 14 s 后蜜蜂：命令、`NameError: name 'cuont' is not defined. Did you mean: 'count'?`、`names.py:2`、「需要我帮你分析这个错误吗？」与「要」「不用」（截图核对） |
| 要 | 点蜜蜂上的「要」 | 先「正在分析」，1.6 s 后「错误分析」：原因（第 2 行 count 误写成 cuont），修改 1 `print("count is", count)`、修改 2 f-string 写法，各有代码块与复制按钮；用到了出错行附近代码 |
| 复制 | 点「复制修改 1」 | 剪贴板为 `print("count is", count)`；分析重新显示，首行「已复制修改 1，粘贴到代码里替换原来的行即可。」 |
| 不用 | 运行 `divide.py` 出错后点「不用」 | 不再弹窗，日志「analysis declined」，暂存的失败与截图已删除 |
| 调整窗口大小 | 测试窗口 1600×975 → 1200×780 | 日志「changed size … finding the terminal again」，8 s 后重新定位 (0.27, 0.51, 0.47, 0.46)，截图核对恰好框住终端面板；已提醒的 ZeroDivisionError 不重复 |
| 调整后再出错 | 写入 `names.py` 输出 | 约 17 s 后蜜蜂照常先问 |
| 收尾 | 关闭测试窗口 | 事件与弹窗开关恢复为测试前（均为关闭），自定义事件保留 |

测试中发现：设置页里事件开关与弹窗开关是分开的；用户此前把两者都关了，所以第一次写入失败时只记日志、没有弹窗。



## 第一次看到的终端里已有的错误也弹窗（2026-12-24 用户反馈）

用户开启检查后，终端里已有 `python test_script_2.py` 的 ZeroDivisionError，但蜜蜂没有出现。日志：10:34:29 开启，10:35:11 第一次
找到 `demo_code` 的终端，按原规则「第一次看到时已有的输出只作起点」不弹窗，之后终端没有变化。用户常是先运行代码再开启检查
（或打开窗口），该规则会吞掉这次错误；而弹窗现在先问、点「不用」即可忽略，所以去掉该规则：找到终端时最近一条命令已经失败、
且不是已提醒过的错误，就弹窗（`_search`；`found_before` 删除）。代价是监听器或 VS Code 重启后，终端里留着的旧错误会问一次。
修改后重启监听器，第一次找到 `demo_code` 终端即弹出「运行出错了 / python test_script_2.py / ZeroDivisionError: division by zero /
test_script_2.py:3 / 需要我帮你分析这个错误吗？」（截图核对）。单元测试 264 通过、1 跳过。

## 复制后蜜蜂消失（2026-12-24 用户要求）

原先「复制修改 N」复制后会重新显示分析（注明已复制），用户要求复制后蜜蜂直接消失：`code-copy` 只用 `pbcopy` 放入剪贴板并记日志，
不再重新显示（蜜蜂的按钮点击后本就关闭）；`show_code_analysis` 去掉 `copied` 参数，删除文案 `desktop_events.code.copied`。
真机：显示 `demo_code` 那次分析，点蜜蜂上的「复制修改 2」，蜜蜂关闭且没有再出现，剪贴板为该条代码（含缩进的 if/else 四行），
日志「fix 2 copied to the clipboard」。单元测试 264 通过、1 跳过。

## 复制按钮放在各自代码下方（2026-12-24 用户反馈）

三条修改时，底部一行的三个「复制修改」按钮比卡片宽，超出卡片左边。改为每个按钮放在对应代码块正下方、卡片内右对齐：
`mascot_page` 的 `code` 项增加按钮序号 `(说明, 代码, 序号)`，对应按钮画在代码块下（`inline-actions`），不再出现在底部一行；
页面脚本改为绑定卡片内所有 `.action`，底部一行没有按钮时移除；高度为每个这样的按钮加 `INLINE_BUTTON_HEIGHT`。按钮仍按序号
对应目标，点击照常运行 `code-copy`。真机：三条修改的分析中三个按钮都在卡片内各自代码下方（截图核对），点「复制修改 3」后
剪贴板为该条四行代码、蜜蜂关闭。单元测试 264 通过、1 跳过。

## 遗留与限制

- VS Code 只在窗口处于前台时重绘：窗口在后台时才出现的输出（长时间运行后才报错）要等回到该窗口才会被看到。
- 模型偶尔读错（一次把最近的命令读成 `clear`，测试终端里有一行手写的标记行），这次会漏报，之后的运行不受影响。

- 同一错误：终端只滚动或调整大小（未重新运行）且最近一条已结束的命令仍是这个错误时，会被当作新的一次运行再提醒。


- 只看当前桌面上 VS Code 窗口里可见的终端；终端被折叠、最小化或输出滚出可见区域时看不到。
- 输出很少的运行（如一行）依靠像素变化触发，实测 `command not found` 一行能触发；更细微的变化可能低于阈值。
- 依赖模型能力与速度：模型接口变慢时提醒随之变慢；模型读错位置或误判时会漏报或误报。
- 测试中 VS Code 对临时测试目录记录了「信任此文件夹」。
