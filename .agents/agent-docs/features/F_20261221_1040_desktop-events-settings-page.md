---
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
id: F_20261221_1040_desktop-events-settings-page
title: 系统监控设置页：开关桌面事件与通知，自定义通知文字
type: F
created: 2026-12-21 10:40
updated: 2026-12-21
designs: []
design_note: 用户直接提出的需求，放置位置与多语言方式由用户在实施前选定，无独立设计文档。
modules:
  - jiuwenswarm/desktop_events
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/desktop_events/preferences.py
  - jiuwenswarm/desktop_events/events.py
  - jiuwenswarm/desktop_events/macos.py
  - jiuwenswarm/desktop_events/stocks.py
  - jiuwenswarm/desktop_events/code_watch.py
  - jiuwenswarm/desktop_events/stock_ocr.py
  - jiuwenswarm/desktop_events/tracker.py
  - jiuwenswarm/desktop_events/gateway_route.py
  - jiuwenswarm/desktop_events/assets/stock_ocr.swift
  - jiuwenswarm/desktop_events/assets/mascot_popup.html
  - jiuwenswarm/desktop_events/assets/mascot_popup.js
  - jiuwenswarm/common/i18n/catalog/zh.yaml
  - jiuwenswarm/common/i18n/catalog/en.yaml
  - jiuwenswarm/desktop_events/windows.py
  - jiuwenswarm/desktop_events/cli.py
  - jiuwenswarm/desktop_events/control.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/server/control/config_service.py
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/systemMonitor/
  - jiuwenswarm/channels/web/frontend/src/features/settings/components/SettingsSection.css
  - tests/unit_tests/desktop_events/test_preferences.py
  - tests/unit_tests/desktop_events/test_stocks.py
  - tests/unit_tests/desktop_events/test_code_watch.py
---

# 系统监控设置页实施记录

## 关联依据

- 用户需求（2026-12-21）：在 JiuwenSwarm 前端开关想要的桌面事件和通知消息，消息带默认内容并可修改。
- 用户决定：新建「设置 > 系统监控」页（原「实验功能」里的开关移到这里）；自定义文字中英文分别设置；不单设通知语言，跟随「常规 > 语言」。

## 实际实现与开发决策

- **已实现与开发中**（用户要求）：只有断电 / 插电、CPU 占用过高、同花顺盯盘有内置处理，列在「事件」并默认打开；其余 8 个只能被感知、没有内置处理，列在「开发中事件」并默认关闭（代码默认值，`EventToggle.implemented`），用户添加钩子或提示词后可打开。用户本机的 `settings.json` 曾因页面保存而记下全部为开，已按要求把这 8 个改为关闭。
- **一个事件开关 = 整个事件关闭**：监听器 `_emit` 跳过该事件，不弹通知、不运行钩子和提示词；盯盘关闭时不启动，已在运行的盯盘仍在同花顺关闭时结束。
- **一个通知开关 = 只隐藏弹窗**：事件照常运行钩子和提示词。交互式弹窗（优化表单、自选股输入、录屏授权）不列出，关闭它们只会让对应步骤失效。
- **文字**：每条内置通知的标题和正文可分别设置中英文，留空用 i18n 目录里的默认文字；占位符 `{percent}`、`{threshold}` 照常替换，未知占位符和多余花括号原样显示。Windows 的 CPU 气泡默认文字保持不变，只有用户写了文字才替换。
- **语言**：通知语言读取 `config.yaml` 的 `preferred_language`（即「常规 > 语言」），每次通知时重新读取；`settings.json` 里旧的 `language` 不再使用。CLI `language` 命令查看或设置这同一个语言。测试由 conftest 把该文件指向临时目录，不改动真实配置。
- **存储**：沿用 `settings.json`，新增 `events`、`notifications` 两个键，写入先落临时文件再替换。监听器每个事件重新读取，无需重启。
- **传输**：Gateway 是外部包，只转发已注册的方法，因此不新增 RPC，沿用 `config.get` / `config.save_all`：`system_monitor_preferences`（用户选择，整份保存）、`system_monitor_catalog`（只读：列表、可用平台、默认文字、占位符）。
- **股价上涨 / 股价下跌事件**（用户要求）：原「异动提醒」一条通知拆成 `stock-price-up`、`stock-price-down` 两个事件，各有开关与单行通知（标题、带 `{threshold}` 的正文），沿用阈值整数倍、每档每天一次的规则，不在每次小幅变化时弹窗以免刷屏。事件在盯盘线程的价格检查中按方向判断开关，先弹窗再运行钩子；关闭时仍记入状态，重新打开不补发。目录项新增 `requires: "stock-watch"`，页面在同花顺盯盘关闭时锁定这两行并提示「需先开启「同花顺盯盘」」。同一次检查既有涨又有跌时，两个弹窗间隔 20 s，避免后者顶掉前者。
- **「分析」「买卖」按钮**（用户要求）：两者均为弹窗 `run:` 目标，参数只含语言和经格式校验的行情代码。「分析」先弹「正在分析」，点击时重新获取行情与资讯，触发新事件 `stock-analysis`；与旧 `stock-alert`（只依据给定标题、9 s）不同，提示词允许 agent 做少量网络搜索，逐股覆盖异动原因、近期走势、板块与大盘、风险与看点，仍不给买卖建议，用 `stock-report --kind details` 显示。新事件名使已有用户的 `stock-alert.md` 不会把旧的浅层提示词带过来。「买卖」只把第一只股票的代码复制到剪贴板并把同花顺切到前台：向交易应用模拟键入存在误填委托框的风险，因此不输入、不下单。
- **VS Code 代码检查**（用户要求，「Visual Studio」按本机安装的 VS Code 实现，应用路径可配置）：新开关 `code-watch`（`code-app-opened` / `code-app-closed`）与单行通知 `code_error`。`CodeWatcher` 每 30 s 用本机 Vision 识别窗口文字，复用盯盘的 OCR 助手并新增可选识别语言参数（代码用 `en-US`：中文优先时 `+=` 常被读成 `+a`、`100` 读成 `188`）。只保留编辑器：识别出的行号会大量漏掉（短数字尤其），因此以读到的行号定出行高网格，按高度给每行编号；上界为面包屑栏，下界为面板标签（PROBLEMS / TERMINAL），右界为整窗内同一 x 起始至少 4 行的侧栏（聊天面板），并以超过两行空行的断开去掉标签栏等杂项；缩进由行首 x 还原。实测同一屏英文读数连续 5 次完全一致，故任何改动都重新检查（`=` 改 `==` 也算），并记住最近 8 个已检查版本以免来回抖动重复检查。代码稳定一次检查后才送检，发送前遮盖疑似密钥（字面量或 .env 式赋值，不误遮 `token = get_token(user)`）。提示词说明 OCR 常见误读（符号、数字、下划线、x/X 等大小写）且只按可见定义判断调用；多轮实测据此修订：曾把 `+a`、`188` 报为错误，过度修正后又把 `itemz` 当误读，最后明确「名称中的字母可信」。用户要求修复后显示剩余错误：agent 总是运行 `code-alert`（无错误加 `--none`），`record_alert` 按面包屑记录的文件判断首次 / 剩余 / 已全部修好 / 无需提示。
- **代码检查改为截图交给视觉模型**（用户要求，2026-12-21 实测后）：本机 OCR 会把 `==` 读成 `=`（整窗与多种裁剪都不稳定），修复后 agent 仍按旧文字报错，弹窗不更新。改为：OCR 只用于定位编辑器（行号网格、面包屑、面板标签、侧栏）与发现改动；从新截图裁出编辑器（含行号）交给 `config.yaml` 默认对话模型（DeepSeek `deepseek-v4-flash`，用户确认支持图片；`${...}` 由 `.env` 解析，密钥不落盘不记日志），`response_format` 要求 JSON，答不出合法 JSON 重试一次，失败则本轮跳过、不退回 OCR 文字。OCR 助手新增 `capture` 模式（裁剪写 PNG，临时目录、发送后即删）与每段文字的宽度（行内大间隙后的文字属于其他面板），窗口改取最前面、至少为最大窗口一半面积的窗口（两个 VS Code 窗口时取正在用的那个，盯盘不会选中小对话框）。节奏按用户反馈多次调整：先每 20 s 必检；后因「修好的错误仍被提示」改为每 5 s 本机识别一次，改动即隐藏旧弹窗，稳定一次检查后立刻截图送检，不变时每 `interval_seconds` 刷新；送检期间代码变化则丢弃该回答；视觉模式不再重复提醒旧错误（会把已修好的错误带回来），弹窗时长 30 s 改 20 s。面包屑定位文件时优先完整路径匹配（`jiuwenswarm/desktop_events/test_script.py` 优先于 `demo_code/test_script.py`），错误状态按文件路径记录。新增命令 `code interval`。
- **演示模式 `alert_mode: every`**（用户要求，用于录制演示）：默认 `levels` 只在当日涨跌达到阈值新整数倍（相当于创当日新高 / 新低）时提醒；行情涨幅% 只有两位小数，阈值再小也无法更灵敏。`every` 模式下每次检查只要涨幅% 比上次检查上升即为股价上涨、下降即为股价下跌，不受阈值与当日新高限制；弹窗首行改为「这些股票的涨幅比上次检查时上升了」，每行显示「名称 前值% → 现值%（价格）」。状态中 `last` 两种模式都更新，切换模式或改阈值后从最新值算起。命令：`stocks mode every|levels`。
- **长内容弹窗可滚动**（用户要求）：卡片最高与弹窗窗口同高（窗口仍不超过 720 px），超出的正文在卡片内滚动，标题与按钮固定可见，未滚到底时正文底部渐隐提示；指针停在卡片上时暂停自动关闭，移开后重新计时；脚本的强制关闭由显示时长 + 10 s 改为 + 300 s，留出阅读时间。短弹窗外观不变。
- **每个事件区一个框**（用户要求）：「事件」「开发中事件」用分组样式（不再逐行分卡），行直接渲染在分区条目内，由共享样式画分隔线。
- **分区说明全宽显示**（用户要求）：去掉共享 `SettingsSection.css` 中分区说明的 `max-width: 70ch`，说明与下方卡片同宽。其余页面只有「语音」有分区说明，长度不足 70ch，显示不变。
- **单条通知的事件合为一行**（用户要求）：断电 / 插电、CPU 占用过高只有一条通知，「编辑通知」与事件开关同一行，开关同时写入事件与通知的开关，避免留下页面上无法再打开的「通知关闭」状态；同花顺盯盘的三条通知仍为子行。
- **布局**（用户要求合并）：不单设「通知」区，每条通知作为子行放在弹出它的事件下（沿用 `SettingRow` 的 `subSettings` 缩进样式），事件关闭时子行控件不可用；「智能体与钩子的通知」不属于单个事件，放在监听器开关同一区。目录里每条通知带 `event` 字段指明所属事件。
- **前端**：新模块 `systemMonitor`，监听器开关为声明式设置项，事件列表和通知列表为 `custom` 项（列表 + 编辑对话框），字段归入新的 `systemMonitor` 分类。

## 实际执行与证据

| 日期 / 范围 | 环境 | 入口 | 结果 | 未覆盖 |
| --- | --- | --- | --- | --- |
| 2026-12-21 单元测试 | 本机 | `tests/unit_tests/desktop_events`、`test_experimental_ui_switch_config.py` | 241 通过，1 跳过（Windows 专属） | Windows 真机 |
| 2026-12-21 前端 | 本机 | `tsc`、构建、`test:system-monitor`、`test:i18n-locales`、`test:a4p-settings`、`test:settings-panel` | 通过；`test:settings-panel` 余 2 项本分支修改前即失败（无关） | — |
| 2026-12-21 股价上涨 / 下跌与「分析」「买卖」 | 本机 | 单元测试（desktop_events、配置、i18n）；前端 `tsc`、构建、`test:system-monitor`、`test:i18n-locales`、`test:settings-panel` | 307 通过，1 跳过；前端通过，`test:settings-panel` 仍余 2 项既有失败 | Windows（功能仅 macOS） |
| 2026-12-21 端到端（股价事件） | 本机真实服务 + Chromium + 真实弹窗 | 页面套件新增：两行单行事件、默认弹窗文字与「分析」「买卖」按钮、盯盘关闭时锁定与提示、逐个关闭、中英文自定义与 `{threshold}`；另在屏幕实际弹出上涨提醒；实际运行「分析」（西部矿业、小米集团-W） | 68/68 通过；弹窗显示正确；「分析」29 s 后弹出逐股分析，含资讯以外的检索事实，无买卖建议；文件恢复原样，监听器保持运行 | 「买卖」未实际运行（会改动剪贴板并切换应用），以单元测试核对命令参数 |
| 2026-12-21 代码检查（截图交给 DeepSeek） | 本机真实 VS Code + DeepSeek | 固定裁剪图两次：均只报第 10、12、13 行真实错误，不报已修好的第 4、6、7 行，3.7–4.6 s；监听器重启后实时观察：首检立即执行，用户边改边检查时依次「首次 1 处 → 剩余 → 都改好了 → 无弹窗」，不变时约 20 s 一次（21/20/21/21 s）；改为 5 s 本机检查后无旧错误重复提醒；`tests/unit_tests/desktop_events` 235 通过 | 通过；模型作答时间有波动（多数 4–9 s，偶见 26 s） | 「修复后旧弹窗 5 s 内消失」未能实测（用户编辑中的缓冲区未保存，磁盘改动不显示），以单元测试核对；完整端到端套件两次被会话中断，未完整跑完 |
| 2026-12-21 演示模式 | 本机 | `tests/unit_tests/desktop_events` 与 i18n 测试 270 通过，1 跳过；新增 every 模式规则、设置与命令、弹窗文字、盯盘线程按模式触发的用例 | 通过 | 真实盯盘待同花顺重新打开后观察（15:06 同花顺已关闭） |
| 2026-12-21 长弹窗滚动 | 本机，Chromium 无头按弹窗实际尺寸渲染页面 | 9 只股票的长分析：正文在卡片内滚动、按钮固定、滚到底渐隐消失；悬停 4 s 不关闭、移开后关闭；短弹窗不滚动；`tests/unit_tests/desktop_events` 208 通过 | 通过 | 未在真实屏幕面板上验证滚轮与悬停（用户录制演示中） |
| 2026-12-21 端到端（分组为单框后） | 本机真实服务 + Chromium | 同上，并核对两个事件区各为一个框（3 行、8 行） | 54/54 通过；文件恢复原样，监听器保持运行 | 同上 |
| 2026-12-21 端到端（单条通知合为一行后） | 本机真实服务 + Chromium | 同上，并核对合并行（编辑通知在事件行、无单独通知开关、关闭事件即关闭其通知） | 53/53 通过；文件恢复原样，监听器保持运行 | 同上 |
| 2026-12-21 端到端（开发中事件拆分后） | 本机真实服务 + Chromium | 同上，并核对两个区的归属与顺序、默认值、开发中事件逐个打开后运行 | 49/49 通过；文件恢复原样，监听器保持运行 | 同上 |
| 2026-12-21 端到端（合并布局后） | 本机真实服务 + Chromium | 全部经页面操作：布局、11 个事件开关逐个关闭、6 个通知开关、5 条通知的中英文文字与占位符、「常规 > 语言」切换、刷新保留、恢复默认、监听器开关真实停止与重启；每步以真实监听器与弹窗代码核对效果 | 44/44 通过；用户的 `settings.json`、`config.yaml` 恢复原样，监听器保持运行 | 屏幕上实际弹出的蜜蜂（以记录参数代替）、深色外观、Windows 真机 |
| 2026-12-21 端到端 | 本机真实服务 + Chromium | 在页面关闭「锁屏/解锁」和 CPU 通知，编辑断电提醒中英文与 CPU 正文（含 `{percent}`），刷新后核对；另在「常规 > 语言」切换中英文，核对通知随之切换；再以真实监听器 `_emit` 与弹窗代码读取保存的设置 | 刷新后状态保留，盯盘列表未受影响；锁屏/解锁不再处理，CPU 照常运行但不弹窗，断电弹窗显示自定义中英文文字；随后在页面恢复默认 | 屏幕上实际弹出的蜜蜂（以记录参数代替）、英文界面与深色外观 |

## 已知遗留

- 盯盘进行中关闭「同花顺盯盘」不会立即停止，到同花顺关闭时结束；期间的提醒可由对应通知开关控制。
- 智能体与钩子发出的通知只能整体开关，文字由提示词或钩子决定。
- 涨跌阈值（默认 3%）与检查间隔仍只能用 `jiuwenswarm-events stocks threshold|interval` 设置，页面未提供。
- 「买卖」在一个弹窗含多只股票时只复制第一只的代码。
- 已写出的 `stock-alert.md` 提示词不再使用，未自动删除。
