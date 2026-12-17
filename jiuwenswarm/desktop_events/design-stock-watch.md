---
type: D
id: D-20261217-1639-ths-stock-watch
title: Watch the user's 同花顺 stocks while the app is open
slug: ths-stock-watch
status: in-development
stage: active
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
reviewers: [alexbhyeo]
approved-date: 2026-12-17
created: 2026-12-17
updated: 2026-12-17
domain: core
modules:
  - jiuwenswarm/desktop_events
tags: [desktop-events, stocks, ocr, macos]
scope: A new desktop event that starts when 同花顺 opens, finds the user's watchlist from a screenshot (or asks for it), shows a summary per stock, and alerts on large moves until the app closes. macOS only.
related: [D-20261217-1328-desktop-events-via-gateway]
---

# Watch the user's 同花顺 stocks while the app is open

## 1. What the user asked for

Decisions from the user on 2026-12-17:

| # | Question | Decision |
| --- | --- | --- |
| 1 | Where the watchlist comes from | **Take a screenshot** of 同花顺 to find the list. If no list is found, **ask the user to type it in**. |
| 2 | What information | A summary per stock, and an **alert when a stock moves more than X%**. |
| 3 | How long to monitor | **Once when 同花顺 opens, then every N minutes while it stays open.** |
| 4 | How to show it | The **bee popup** with a short summary of each stock, plus a **"details" button**. |

## 2. Facts this design rests on (checked on this Mac, 2026-12-17)

- **The app:** `/Applications/同花顺.app`, bundle `cn.com.10jqka.macstock`, version 5.5.0, process name `同花顺`.
- **Its own data is not a reliable watchlist source.** It's in an undocumented format. The closest list (`HXCPQuoteForMultiStocksParamsKey` in its preferences) looks like the app's default list. This is why the user chose the screenshot.
- **The model can't read images.** Image input is off (`VISION_ENABLED=false`) and the default model, `deepseek-v4-flash`, is text-only. **macOS's built-in text recognition (Vision framework OCR) reads Chinese well.** A test image with "贵州茅台 600519 1512.00 -0.13%" was read exactly, in 0.9 s, after a one-time 17 s compile of a small Swift helper.
- **Quotes without the model:** Tencent's public quote service (`https://qt.gtimg.cn/q=sh600519,hk00700,usBABA`) returns name, price, previous close and change for A-shares, Hong Kong and US stocks in one request. So the every-N-minutes check costs no model calls.
- **App detection without new native hooks:** the listener already polls every 5 s for CPU use. The same poll can see whether the `同花顺` process is running, and the existing `EventTracker` turns running/not-running into opened/closed transitions.

## 3. Overview

```mermaid
sequenceDiagram
    autonumber
    participant L as Listener (5 s poll)
    participant W as Stock watcher (thread in the listener)
    participant O as OCR helper (Swift, local)
    participant Q as Tencent quotes
    participant A as Agent via Gateway
    participant P as Bee popup
    L->>L: 同花顺 process appears → fire stock-app-opened
    L->>W: start watching
    W->>W: wait for the 同花顺 window (≤ 30 s), then 3 s to settle
    W->>O: capture that window only → recognise text
    O-->>W: text lines (the screenshot is deleted at once)
    W->>Q: check candidate codes; keep those whose name appears in the text
    alt list found
        W->>W: save it as the watchlist (source: screenshot)
    else no list found and none saved
        W->>P: form "输入你的自选股" with a text box → stock-list-set
    end
    W->>A: fire stock-summary with the quotes (JSON)
    A->>A: web search for news per stock
    A->>P: stock-report: one line per stock + 详情 button (HTML report)
    loop every N minutes while 同花顺 is open
        W->>Q: quotes for the watchlist
        W->>P: alert when |change| ≥ X% (once per level per day) + 分析 button
    end
    L->>W: 同花顺 process gone → fire stock-app-closed, stop watching
```

## 4. Detailed design

### 4.1 Events

| Event | Fired by | Argument | Does |
| --- | --- | --- | --- |
| `stock-app-opened` | listener, on the not-running → running transition | language code | Starts the watcher thread. Hooks run as for any event. |
| `stock-app-closed` | listener, on running → not-running | language code | Stops the watcher. |
| `stock-summary` | the watcher, after it has the list | `<lang> <quotes JSON>` | Agent prompt: news and a short view per stock, then `stock-report`. |
| `stock-alert` | the 分析 button on an alert popup | `<lang> <code> <change%>` | Agent prompt: why it moved (news), answered with `notify`. |
| `stock-list-set` | the key-in form's submit | `<lang> <typed text>` | No agent. Parses codes, saves the list, then runs the summary. |

The app to watch is a setting (default `/Applications/同花顺.app`, matched by its executable path), so another trading app could be added later without code changes.

### 4.2 Finding the watchlist from a screenshot

1. **Find the window:** the helper lists windows with `CGWindowListCopyWindowInfo` and picks the largest on-screen window owned by the 同花顺 process. If there's none within 30 s, it gives up (no list).
2. **Capture that window only:** `screencapture -x -o -l <windowID> <tmpfile>`. The image goes to a private temp file and is deleted right after OCR. Nothing else on screen is captured, and the image is never sent anywhere.
3. **OCR:** `VNRecognizeTextRequest`, languages `zh-Hans` and `en-US`, accurate level. The output is text lines with positions.
4. **Pick stocks:** candidates are 6-digit A-share codes, 5-digit or `HKxxxx` Hong Kong codes, and US tickers on a row with a price. Each candidate is checked against the quote service. It's kept only if the quote's name also appears in the recognised text, which removes prices, volumes and dates that look like codes.
5. **Result:** a list of `{market, code, name}`, saved to `settings.json` under `stock_watch.stocks` with `source: screenshot` and a time.

If the screenshot finds nothing (wrong page, window hidden, or screen-recording permission refused), the last saved list is used. If there is none, the user is asked.

**Helper build:** `assets/stock_ocr.swift` is compiled once with `swiftc` into `<root>/run/bin/desktop-events-ocr` and rebuilt when the source changes. Without `swiftc`, it falls back to `swift assets/stock_ocr.swift` (slower). The helper also reports whether screen recording is allowed (`CGPreflightScreenCaptureAccess`), so the log can say why no list was found.

### 4.3 Asking the user to type the list

A bee form: "没有找到你的自选股，请输入股票代码或名称（用空格或逗号分隔）", with a text box and a 保存 button. This needs one addition to the popup: a **text input field** in `mascot_page` / `mascot_popup.html`, whose value is appended to the submit target like the existing checkbox values. Submit fires `stock-list-set` with the text. Each entry is resolved by code, or by name through Tencent's search (`smartbox.gtimg.cn`), and only matches are saved. Anything that didn't match is shown back in the next popup.

The same can be done from a terminal: `jiuwenswarm-events stocks set 600519 腾讯控股 BABA`.

### 4.4 Summary and the details button

- **The watcher** fetches quotes first, so the agent gets real numbers instead of guessing, then fires `stock-summary` through the Gateway (or a new process when the Gateway is off, as for every event).
- **The prompt** asks the agent to look up today's news and announcements per stock with web search. It then runs one command:
  `python -m jiuwenswarm.desktop_events stock-report --title "…" --line "贵州茅台 1512.00 -0.13%：…" … --details "<markdown>"`.
- **`stock-report`:**
  - writes the details as an HTML page under `<root>/logs/desktop_events/stock-report-<time>.html`;
  - shows the bee popup with one short line per stock and a **详情** button that opens that page in the browser.
- **Allow-list:** `stock-report` joins the Gateway route's allow-list (`brightness`, `stop-apps`, `optimise`, `notify`, and now `stock-report`). Nothing else changes in the permission rules.

### 4.5 Monitoring and alerts

- **Interval:** every `interval_minutes` (default **5**) while 同花顺 runs, the watcher fetches quotes. This is one HTTP request for the whole list and no model call.
- **Alert rule:** alert when today's change from the previous close reaches **±X%** (default **3**). Each stock alerts once per day per level: 3%, then 6%, then 9%, and so on, separately for up and down. That way a stock hovering around 3% doesn't alert every 5 minutes. The alert state lives in `<root>/run/desktop-events-stock-alerts.json` and resets each trading day.
- **Alert popup:** "贵州茅台 上涨 3.2%（1561.40）", with an **分析** button that fires `stock-alert` for the agent's explanation.
- **Quiet periods:** if the quote time hasn't changed (market closed), no alerts. If the quote service fails, it's logged and retried at the next interval, with no popup.

### 4.6 Settings and commands

`settings.json`:

```json
"stock_watch": {
  "app": "/Applications/同花顺.app",
  "threshold_percent": 3,
  "interval_minutes": 5,
  "stocks": [{"market": "sh", "code": "600519", "name": "贵州茅台"}],
  "source": "screenshot",
  "updated": "2026-12-17T16:39:00+08:00"
}
```

Commands:

- `jiuwenswarm-events stocks` — show the list, threshold and interval.
- `stocks set <codes or names…>` — replace the list.
- `stocks threshold 3` and `stocks interval 5` — change the threshold and interval.
- `stocks scan` — take the screenshot now and show what was found, without saving.

The watcher only runs while the listener runs, so the 系统监控 switch turns it off too.

### 4.7 Text and languages

The popups (summary title, alert line, key-in form, 详情 / 分析 buttons) use the `desktop_events.stocks.*` catalog keys in `zh.yaml` and `en.yaml`, and follow the existing notification-language setting.

## 5. Privacy and permissions

- **Screenshot:** only the 同花顺 window is captured. It stays on this Mac and is deleted immediately after OCR; only the recognised stock list is kept.
- **Screen recording permission:** macOS asks once to allow the listener's Python to record the screen. If the user refuses, no list is found and the key-in form appears instead.
- **Sent outside this Mac:** the stock codes go to Tencent's quote service, and to the model and web search for the summary and the 分析 explanations. Nothing else from the screenshot leaves the machine.

## 6. Implementation steps

| Step | Change |
| --- | --- |
| I-01 | `assets/stock_ocr.swift` (find the window, check permission, capture, OCR) and `stock_ocr.py` (build or cache, run, parse). |
| I-02 | `stocks.py`: quote client (Tencent), name search, watchlist resolution, alert rule and state, the watcher thread. |
| I-03 | `macos.py`: detect the app in the 5 s poll (tracker transitions), start and stop the watcher; popup text input; `show_stock_report`, `show_stock_alert`. |
| I-04 | `events.py`: add the new events; `cli.py`: `stocks` and `stock-report` commands, sample prompts `stock-summary.md` and `stock-alert.md`; `gateway_route.ALLOWED_SUBCOMMANDS` gains `stock-report`. |
| I-05 | i18n catalog keys (zh, en). |
| I-06 | Tests: code parsing from OCR text, quote parsing, alert levels and daily reset, watcher start/stop, form input, CLI, allow-list. |
| I-07 | Docs: ARCHITECTURE.md, README.md, the protocol PDF, feature record. |

## 7. Verification

| ID | Scenario | Pass condition |
| --- | --- | --- |
| V-01 | Open 同花顺 on the 自选 page | `stock-app-opened` logged; the list is found from the screenshot and saved with `source: screenshot`. |
| V-02 | Summary | Bee popup with one line per stock with real numbers (matching Tencent quotes at that time); 详情 opens the HTML report. Through the Gateway, in under about 30 s. |
| V-03 | No list on screen, nothing saved (or permission refused) | The key-in form appears; typing `600519 腾讯控股` saves both and the summary follows. |
| V-04 | Alerts | With a low threshold (e.g. 0.1%) and a 1-minute interval, an alert popup appears once per level, not again at the same level; 分析 answers through the Gateway. |
| V-05 | Close 同花顺 | `stock-app-closed` logged; no more quote requests. |
| V-06 | 系统监控 off | Opening 同花顺 does nothing. |
| V-07 | Market closed / quote service down | No alerts, one log line per failure, no crash. |
| V-08 | Unit and system tests | New and existing desktop_events tests pass. |

## 8. Risks and limits

- **The 自选 page must be visible.** If 同花顺 opens on another page, the screenshot won't show the list; the saved list or the key-in form covers this. A later improvement could ask the user to switch to 自选 and retry.
- **OCR quality on a dense trading table** hasn't been tested on a real 同花顺 window yet (only on a rendered test image). Checking candidates against the quote service limits false matches.
- **Tencent's quote service** is public but undocumented, so its format could change. Parsing is isolated in one function with tests.
- **Screen recording for a background Python** shows up in System Settings as "python3.13", which may look unfamiliar to the user.
- **macOS only.** On Windows, app detection would be easy, but capture and OCR would need a different implementation (future work).

## 9. Review log

| Date | Reviewer | Topic | Outcome |
| --- | --- | --- | --- |
| 2026-12-17 | — | First draft from the user's four decisions | Awaiting review |
| 2026-12-17 | alexbhyeo (user) | Whole design, with 3% and 5 minutes | Approved ("built it with 3% and 5 minutes") |
| 2026-12-17 | alexbhyeo (user) | 详情 should get the latest information and summarise it | Added: 详情 runs `stock-details`, which fetches fresh quotes and headlines and asks the agent for one or two sentences per stock; that popup wraps its rows and offers 完整报告 (the full page). |
| 2026-12-17 | alexbhyeo (user) | Remove 完整报告; don't open saved files | Removed: no report file is written any more and the details popup has no button; the prompts no longer ask for a Markdown report (详情 now about 16 s). |
| 2026-12-17 | alexbhyeo (user) | Bee on quit; pick up an added stock; fire only after login | Added: a closing popup with each stock's latest price; the window is read again at every 5-minute check (a new list replaces the saved one when it shares at least half of it); `stock-app-opened` fires only once the window is past 同花顺's login screen, and quitting before the login fires nothing. |
| 2026-12-17 | alexbhyeo (user) | Without screen recording, ask for it; otherwise do nothing for the app | Changed: no screen recording means no events and no saved-list fallback for 同花顺; a bee popup asks for the permission with 打开设置 (Screen Recording settings) and 重新检查 (restarts the listener, which macOS needs before a grant applies). |
| 2026-12-17 | alexbhyeo (user) | Re-read the window every 30 seconds (for a recording) | Changed: the window is read every `rescan_seconds` (default 30, at least 10; `stocks rescan`), separately from the 5-minute price check. |
| 2026-12-17 | — | Changes found while building (implementation) | (1) The key-in step is a native dialog with a text field and the bee icon, not a text box in the bee popup: the popup panel never takes keyboard focus. (2) The agent gets each stock's latest headlines (Tencent per-stock news) with the quotes and must not search the web: no search tool is configured here, and letting the agent browse took 185 s and once led it to explore the system; with headlines it takes 14–16 s. (3) Alert levels are stored with their threshold and start over when it changes. |
