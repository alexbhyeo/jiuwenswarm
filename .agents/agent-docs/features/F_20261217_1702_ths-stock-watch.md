---
id: F_20261217_1702_ths-stock-watch
title: 同花顺自选股盯盘（截图识别自选股、开盘概览、异动提醒）
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
modules:
  - jiuwenswarm/desktop_events
files:
  - jiuwenswarm/desktop_events/stocks.py
  - jiuwenswarm/desktop_events/stock_ocr.py
  - jiuwenswarm/desktop_events/assets/stock_ocr.swift
  - jiuwenswarm/desktop_events/macos.py
  - jiuwenswarm/desktop_events/tracker.py
  - jiuwenswarm/desktop_events/events.py
  - jiuwenswarm/desktop_events/cli.py
  - jiuwenswarm/desktop_events/gateway_route.py
  - jiuwenswarm/common/i18n/catalog/zh.yaml
  - jiuwenswarm/common/i18n/catalog/en.yaml
  - jiuwenswarm/desktop_events/ARCHITECTURE.md
  - jiuwenswarm/desktop_events/README.md
  - jiuwenswarm/desktop_events/design.md
  - tests/unit_tests/desktop_events/test_stocks.py
designs:
  - D-20261217-1639-ths-stock-watch
design_note: 设计按用户要求放在模块目录 jiuwenswarm/desktop_events/design.md 附录 A（原 design-stock-watch.md，2026-12-18 并入），不在 designs/ 资产目录，索引无法定位该 D。
---

# 同花顺自选股盯盘实施与决策归档

## 关联依据

- 设计：[design.md 附录 A](../../../jiuwenswarm/desktop_events/design.md#appendix-a-同花顺-stock-watch)，2026-12-17 用户批准
  （截图找自选股、找不到则请用户输入；涨跌超过 X% 提醒；打开时一次、之后每 N 分钟；蜜蜂弹窗加「详情」），
  X = 3%，N = 5 分钟。
- 模块文档：[ARCHITECTURE.md 5.4](../../../jiuwenswarm/desktop_events/ARCHITECTURE.md)、README「自选股盯盘」。
- 范围：macOS。监听器检测同花顺进程启动/退出，`StockWatcher` 线程负责找列表、开盘概览与异动提醒；
  新增 `stocks` / `stock-report` 命令；`stock-report` 加入 Gateway 路径权限白名单。

## 实际实现与开发决策

- **检测应用**：复用 CPU 轮询线程（每 5 s）按 `CFBundleExecutable` 进程名 + 可执行文件路径找 pid，
  `tracker.watched_app` 产生打开/关闭事件；监听器启动时应用已打开也视为打开（打开系统监控开关即可开始盯盘）。
- **截图识别**：Swift 辅助程序（首次 `swiftc` 编译并按源码哈希缓存）只截取该进程最大窗口，Vision 文字识别，
  临时文件立即删除；未授权录屏时调用 `CGRequestScreenCaptureAccess` 让 macOS 询问一次。
  代码候选经腾讯行情批量核对，名称须出现在窗口文字中，排除价格、成交量等数字。
- **行情与资讯不经模型**：腾讯 `qt.gtimg.cn`（行情）、`smartbox.gtimg.cn`（名称搜索）、
  `proxy.finance.qq.com` 个股资讯；每 5 分钟检查只请求行情。
- **提醒规则**：当日涨跌幅每达到阈值的新整数倍提醒一次（涨跌分开），状态按交易日与阈值记录；
  开盘概览前已有的涨跌只记入状态。

## 与设计的偏差

1. **输入列表用原生对话框**（带蜜蜂图标的 `display dialog`），而不是蜜蜂弹窗中的文本框：蜜蜂面板是无边框
   非激活面板，不能获得键盘焦点。
2. **agent 不再自行上网**：本机未配置搜索工具（搜索 API 为空、free search 关闭），agent 只能用浏览器子代理，
   一次概览 185 s；提示词点名 `free_search` 后 agent 找不到工具，转而翻查配置、环境变量和其他会话（212 s）。
   改为由盯盘线程取每股最新 5 条资讯随行情一起传入，提示词禁止搜索/浏览/其他命令，概览降至 14–16 s，
   且只运行一条 `stock-report`。
3. **提醒状态记录阈值**：实测中把阈值从 0.5% 改回 3% 后，按 0.5% 记的档位会压住 3% 下同档位的提醒；
   已改为阈值变化即重新计算，并加回归测试。

## 实际执行与证据（2026-12-17，macOS 15.6.1，`make start-debug` 起的 Gateway，默认模型 deepseek-v4-flash）

| 验证 | 操作 | 结果 |
| --- | --- | --- |
| 单元/系统测试 | `pytest tests/unit_tests/desktop_events tests/unit_tests/common/test_i18n_translate.py tests/unit_tests/common/test_experimental_ui_switch_config.py tests/system_tests/test_desktop_events_macos.py` | 251 通过，1 跳过 |
| V-01 截图找列表 | 同花顺已打开，重启监听器 | 未授权时：`screen recording not allowed`，退回已保存列表；用户授权后：从真实窗口读出阿里巴巴-W、特斯拉、创业板指、同花顺并保存 |
| V-02 开盘概览 | 自动触发 `stock-summary` | 经 Gateway 14–16 s，仅一次 `stock-report`；报告页含每股资讯（来源、时间）与一句观点，无买卖建议 |
| V-04 异动提醒 | 阈值 0.5%、间隔 1 分钟 | 一分钟内提醒特斯拉 −0.72%、同花顺 −1.02%；之后两次检查未重复；「分析」经 Gateway 9 s |
| CLI | `stocks`、`stocks set/threshold/interval` | 默认 3% / 5 分钟；测试后恢复为 3% / 5 分钟 |

| 详情（用户要求，同日追加） | 运行按钮所执行的 `stock-details zh` | 点击到弹窗 16 s（agent 11 s，仅一次 `stock-report --kind details`）；每股一两句最新总结，弹窗自动换行完整显示（以同一页面在 Chrome 中渲染核对）；不写文件 |

**用户追加需求（2026-12-17）**：点击「详情」应获取所选股票的最新信息并给出简短总结。实现为按钮运行
`stock-details` 命令（即时弹「正在获取…」），重新取行情与资讯后由 agent 汇总；详情弹窗行可换行，
详情弹窗行可换行。用户随后要求去掉「完整报告」、不打开保存的文件：已不再写报告文件，提示词不再要求 Markdown 报告（点击到弹窗由 33 s 降为 16 s），测试中生成的 10 个报告文件已删除。

**用户追加（2026-12-17，续）**：退出同花顺时弹出蜜蜂（各股最新价，不调用模型）；盯盘期间每 5 分钟重读窗口，
新增的腾讯控股在重读后被识别（5 只）；事件在登录之后才触发：登录界面（密码登录/短信登录/注册账号/忘记密码等）时每 5 秒再看，
登录后才触发 `stock-app-opened`，登录前退出不触发关闭事件与弹窗。单元测试覆盖等待与触发顺序；真机登录流程待用户操作验证。

**用户追加（续）**：未授权录屏时不触发任何同花顺事件，改为弹窗请求授权（打开设置 / 重新检查 = 重启监听器）。

### 未覆盖与限制

- V-03 输入对话框、V-05 关闭同花顺、V-06 开关关闭时不盯盘、V-07 行情服务故障：仅单元测试覆盖。没有在真机上
  关闭用户正在使用的同花顺，也没有替用户在对话框中输入。
- 蜜蜂弹窗内容（概览、提醒）未截图核对：本会话进程无录屏权限；以日志与命令输出为证据。
- 腾讯行情/资讯接口为公开但未文档化的接口，格式变化需更新解析函数（均有单测）。
- 仅 macOS；Windows 需另行实现截图与文字识别。
