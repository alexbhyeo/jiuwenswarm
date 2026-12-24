# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest

from jiuwenswarm.desktop_events import cli, events, gateway_route, macos, stock_ocr, stocks
from jiuwenswarm.desktop_events.tracker import EventTracker

# Real responses from qt.gtimg.cn (2026-12-17), trimmed to the fields that matter.
def _line(symbol: str, name: str, code: str, price: str, prev: str, time: str, pct: str) -> str:
    fields = ["1", name, code, price, prev] + ["0"] * 25 + [time, "0", pct] + ["0"] * 10
    return f'v_{symbol}="{"~".join(fields)}";'


QUOTES = {
    "sh600519": _line("sh600519", "贵州茅台", "600519", "1512.00", "1514.02", "20261217161455", "-0.13"),
    "hk00700": _line("hk00700", "腾讯控股", "00700", "342.000", "342.400", "2026/12/17 16:09:10", "-0.12"),
    "usBABA": _line("usBABA", "阿里巴巴", "BABA.N", "82.92", "82.90", "2026-12-16 16:04:26", "0.02"),
    "sh000001": _line("sh000001", "上证指数", "000001", "3616.04", "3622.14", "20261217161427", "-0.17"),
    "sz000001": _line("sz000001", "平安银行", "000001", "11.20", "11.10", "20261217161427", "0.90"),
}


def fake_get(url: str) -> str:
    if url.startswith(stocks.SEARCH_URL):
        query = url[len(stocks.SEARCH_URL):]
        if "%E8%85%BE" in query:  # 腾讯控股
            return 'v_hint="hk~00700~\\u817e\\u8baf\\u63a7\\u80a1~txkg~GP^us~tctzf.ps~\\u817e\\u8baf~txkg~GP"'
        return 'v_hint="N"'
    symbols = url[len(stocks.QUOTE_URL):].split(",")
    return "\n".join(QUOTES[s] for s in symbols if s in QUOTES) + "\n"


def fake_fetch(symbols):
    return stocks.fetch_quotes(symbols, get=fake_get)


NEWS = {"sh600519": [{"title": "i茅台：1月1日上线用户权益体系", "time": "2026-12-17 15:18:54",
                     "source": "今日酒价", "url": "https://gu.qq.com/x"}]}


def test_news_parses_the_service_answer_and_survives_failures() -> None:
    answer = json.dumps({"code": 0, "data": {"data": [
        {"title": "腾讯混元发布新一代图像模型", "time": "2026-12-17 10:39:18", "src": "界面", "url": "https://gu.qq.com/a"},
        {"title": ""},
    ]}}, ensure_ascii=False)
    news = stocks.fetch_news("hk00700", get=lambda url: answer)
    assert news == [{"title": "腾讯混元发布新一代图像模型", "time": "2026-12-17 10:39:18", "source": "界面",
                     "url": "https://gu.qq.com/a"}]

    def down(url):
        raise OSError("offline")

    assert stocks.fetch_news("hk00700", get=down) == []
    assert stocks.fetch_news("hk00700", get=lambda url: "<html>") == []


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    monkeypatch.setattr(events, "get_profile_data_dir", lambda: root / "profile")
    monkeypatch.setattr(events, "get_logs_dir", lambda: root / "logs")
    monkeypatch.setattr(events, "get_user_workspace_dir", lambda: root)
    monkeypatch.setattr(stocks, "get_user_workspace_dir", lambda: root)
    return root


# ── quotes and search ──────────────────────────────────────────────────────────────────


def test_quotes_parse_for_every_market() -> None:
    quotes = stocks.parse_quotes("\n".join(QUOTES.values()) + '\nv_pv_none_match="1";\n')
    assert set(quotes) == set(QUOTES)
    moutai = quotes["sh600519"]
    assert (moutai.name, moutai.price, moutai.previous_close, moutai.change_percent) == ("贵州茅台", 1512.0, 1514.02, -0.13)
    assert moutai.day == "2026-12-17"
    assert quotes["hk00700"].day == "2026-12-17" and quotes["usBABA"].day == "2026-12-16"


def test_search_resolves_names_with_unicode_escapes() -> None:
    hits = stocks.search_symbols("腾讯控股", get=fake_get)
    assert hits[0] == stocks.Stock("hk00700", "腾讯控股")
    assert hits[1].symbol == "usTCTZF"
    assert stocks.search_symbols("nothing", get=fake_get) == []


# ── finding the list in a window's text ────────────────────────────────────────────────


def test_stocks_in_window_text_need_a_matching_name_and_keep_screen_order() -> None:
    lines = [
        "自选股", "代码 名称 最新 涨幅",
        "600519 贵州茅台 1512.00 -0.13%",
        "00700 腾讯控股 342.000 -0.12%",
        "BABA 阿里巴巴 82.92 0.02%",
        "1A0001 上证指数 3616.04",
        "成交量 123456 990000 2026",
    ]
    found = stocks.stocks_from_text(lines, fake_fetch)
    assert [s.name for s in found] == ["贵州茅台", "腾讯控股", "阿里巴巴", "上证指数"]
    assert [s.symbol for s in found] == ["sh600519", "hk00700", "usBABA", "sh000001"]


def test_000001_is_whichever_name_is_on_screen() -> None:
    assert [s.symbol for s in stocks.stocks_from_text(["000001 平安银行 11.20"], fake_fetch)] == ["sz000001"]
    assert [s.symbol for s in stocks.stocks_from_text(["000001 上证指数"], fake_fetch)] == ["sh000001"]


def test_no_codes_or_no_matching_names_finds_nothing() -> None:
    assert stocks.stocks_from_text(["行情", "资讯"], fake_fetch) == []
    assert stocks.stocks_from_text(["600519 something else"], fake_fetch) == []


def test_typed_entries_resolve_codes_and_names() -> None:
    found, unmatched = stocks.resolve_entries(
        stocks.split_entries("600519，腾讯控股 BABA、不存在xyz 600519"), fake_fetch,
        search=lambda q: stocks.search_symbols(q, get=fake_get),
    )
    assert [s.symbol for s in found] == ["sh600519", "hk00700", "usBABA"]
    assert unmatched == ["不存在xyz"]


# ── alerts ─────────────────────────────────────────────────────────────────────────────


def _quote(pct: float, day: str = "20261217150000", symbol: str = "sh600519") -> stocks.Quote:
    return stocks.Quote(symbol, "贵州茅台", 1500.0, 1450.0, pct, day)


def test_alerts_fire_once_per_level_and_direction_per_day() -> None:
    state: dict = {}
    assert stocks.check_alerts([_quote(2.9)], 3, state) == []
    first = stocks.check_alerts([_quote(3.1)], 3, state)
    assert [(a.direction, a.level) for a in first] == [("up", 1)]
    assert stocks.check_alerts([_quote(4.0)], 3, state) == []  # same level again
    assert [(a.direction, a.level) for a in stocks.check_alerts([_quote(6.2)], 3, state)] == [("up", 2)]
    assert [(a.direction, a.level) for a in stocks.check_alerts([_quote(-3.5)], 3, state)] == [("down", 1)]
    # A new trading day starts over.
    assert [(a.direction, a.level) for a in stocks.check_alerts([_quote(3.2, "20261218100000")], 3, state)] == [("up", 1)]
    # A new threshold starts over too: levels at 0.5% must not hide a 6% move at 3%.
    state = {}
    assert [(a.level) for a in stocks.check_alerts([_quote(-1.02)], 0.5, state)] == [2]
    assert [(a.direction, a.level) for a in stocks.check_alerts([_quote(-6.1)], 3, state)] == [("down", 2)]


# ── settings and prompts ───────────────────────────────────────────────────────────────


def test_settings_default_to_3_percent_and_5_minutes_and_keep_other_settings(data_root: Path) -> None:
    settings = stocks.watch_settings()
    assert (settings["threshold_percent"], settings["interval_minutes"], settings["stocks"]) == (3.0, 5, [])
    assert settings["app"] == "/Applications/同花顺.app"
    events.set_notification_language("CN")
    stocks.save_watchlist([stocks.Stock("sh600519", "贵州茅台")], "typed")
    stocks.set_threshold(2.5)
    stocks.set_interval(10)
    settings = stocks.watch_settings()
    assert settings["stocks"] == [stocks.Stock("sh600519", "贵州茅台")] and settings["source"] == "typed"
    assert (settings["threshold_percent"], settings["interval_minutes"]) == (2.5, 10)
    assert events.notification_language() == "zh"
    with pytest.raises(ValueError):
        stocks.set_threshold(0)
    with pytest.raises(ValueError):
        stocks.set_interval(0)


def test_prompts_are_written_once_and_a_disabled_one_stays_off(data_root: Path) -> None:
    disabled = events.prompt_path(stocks.ANALYSIS_EVENT).with_name(f"{stocks.ANALYSIS_EVENT}.md.disabled")
    disabled.parent.mkdir(parents=True)
    disabled.write_text("off", encoding="utf-8")
    stocks.ensure_prompts()
    summary = events.prompt_path(stocks.SUMMARY_EVENT).read_text(encoding="utf-8")
    assert f"{sys.executable} -m jiuwenswarm.desktop_events stock-report" in summary
    assert not events.prompt_path(stocks.ANALYSIS_EVENT).exists()
    events.prompt_path(stocks.SUMMARY_EVENT).write_text("mine {{argument}}", encoding="utf-8")
    stocks.ensure_prompts()
    assert events.render_prompt(stocks.SUMMARY_EVENT, "zh []") == "mine zh []"


def test_the_agent_may_run_stock_report_but_not_more() -> None:
    own = f"{shlex.quote(sys.executable)} -m jiuwenswarm.desktop_events"
    assert gateway_route.is_allowed_command(
        f'{own} stock-report --language zh --title "你的自选股" --line "贵州茅台 1512.00 -0.13%：分红" '
        f'--details "## 贵州茅台 (sh600519)\\n- 公告 https://example.com"'
    )
    assert not gateway_route.is_allowed_command(f'{own} stock-report --title x; rm -rf ~')


# ── the watcher ────────────────────────────────────────────────────────────────────────


class Window:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0

    def __call__(self, pid):
        self.calls += 1
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


def _watcher(window, **kwargs) -> tuple[stocks.StockWatcher, list]:
    fired: list = []
    watcher = stocks.StockWatcher(
        4242, "zh", read_window=window, fetch=fake_fetch, fire=lambda e, a: fired.append((e, a)),
        news=lambda symbol: NEWS.get(symbol, []), **kwargs,
    )
    return watcher, fired


def test_the_window_list_is_found_and_saved(data_root: Path, monkeypatch) -> None:
    monkeypatch.setattr(stocks, "WINDOW_SETTLE_SECONDS", 0)
    seen = stock_ocr.WindowText(lines=["600519 贵州茅台 1512.00", "00700 腾讯控股 342.0"], permission=True)
    window = Window(stock_ocr.WindowText(error="no window on screen"), seen)
    watcher, _ = _watcher(window)
    stocks_found = watcher.find_watchlist()
    assert [s.symbol for s in stocks_found] == ["sh600519", "hk00700"]
    assert stocks.watch_settings()["source"] == "screenshot"
    assert window.calls == 3  # no window yet, the window, then once more after it settled


def test_run_fires_the_summary_and_then_watches(data_root: Path, monkeypatch) -> None:
    monkeypatch.setattr(stocks, "WINDOW_SETTLE_SECONDS", 0)
    seen = stock_ocr.WindowText(lines=["600519 贵州茅台", "BABA 阿里巴巴"], permission=True)
    watcher, fired = _watcher(Window(seen))
    waits = []

    def wait(seconds):
        waits.append(seconds)
        return len(waits) > 3  # interval wait #1 runs a check, then stop

    monkeypatch.setattr(watcher.stopped, "wait", wait)
    monkeypatch.setattr(watcher.stopped, "is_set", lambda: False)
    watcher.run()
    event, argument = fired[0]
    assert event == "stock-summary"
    language, payload = argument.split(" ", 1)
    rows = json.loads(payload)
    assert language == "zh" and [r["name"] for r in rows] == ["贵州茅台", "阿里巴巴"]
    assert rows[0]["change_pct"] == -0.13 and rows[0]["price"] == 1512.0
    assert rows[0]["news"] == [{"title": "i茅台：1月1日上线用户权益体系", "time": "2026-12-17 15:18:54", "source": "今日酒价"}]
    assert rows[1]["news"] == []
    assert 30 in waits  # the window is read every 30 seconds
    assert events.prompt_path("stock-summary").exists()


def test_alerts_after_opening_only_for_new_levels(data_root: Path, monkeypatch) -> None:
    shown = []
    watcher, fired = _watcher(Window(stock_ocr.WindowText()),
                              show_alerts=lambda alerts, language, threshold: shown.append((alerts, threshold)))
    watcher.stocks = [stocks.Stock("sz000001", "平安银行")]  # +0.90% in QUOTES
    stocks.set_threshold(0.5)
    first = watcher.check_once()
    assert [(a.quote.name, a.level) for a in first] == [("平安银行", 1)] and shown[0][1] == 0.5
    # A rise is the stock-price-up event: its hooks get the quotes and headlines.
    assert [event for event, _ in fired] == ["stock-price-up"]
    language, rows = fired[0][1].split(" ", 1)
    assert language == "zh" and json.loads(rows)[0]["symbol"] == "sz000001" and json.loads(rows)[0]["news"] == []
    assert watcher.check_once() == []
    assert json.loads(stocks.alert_state_path().read_text())["sz000001"]["up"] == 1


def test_no_list_on_screen_uses_the_saved_one_else_asks(data_root: Path, monkeypatch) -> None:
    monkeypatch.setattr(stocks, "WINDOW_SETTLE_SECONDS", 0)
    monkeypatch.setattr(stocks, "WINDOW_WAIT_SECONDS", 0)
    empty = stock_ocr.WindowText(error="screen recording not allowed")
    asked, told = [], []
    watcher, _ = _watcher(Window(empty), ask=lambda language: asked.append(language) or "600519 不存在xyz",
                          tell=lambda language, entries: told.append(entries))
    monkeypatch.setattr(stocks, "search_symbols", lambda q: [])
    assert [s.symbol for s in watcher.find_watchlist()] == ["sh600519"]
    assert asked == ["zh"] and told == ["不存在xyz"]
    assert stocks.watch_settings()["source"] == "typed"
    # Next time the saved list is used without asking.
    asked.clear()
    assert [s.symbol for s in watcher.find_watchlist()] == ["sh600519"] and asked == []


def test_nothing_typed_means_nothing_to_watch(data_root: Path, monkeypatch) -> None:
    monkeypatch.setattr(stocks, "WINDOW_WAIT_SECONDS", 0)
    watcher, fired = _watcher(Window(stock_ocr.WindowText(error="screen recording not allowed")), ask=lambda language: None)
    monkeypatch.setattr(watcher.stopped, "wait", lambda seconds: False)
    watcher.run()
    assert fired == []


# ── the listener's side ────────────────────────────────────────────────────────────────


def test_the_app_opening_and_closing_are_events_and_an_open_app_counts_at_start() -> None:
    tracker = EventTracker()
    assert tracker.watched_app(False, "zh") == []
    assert tracker.watched_app(True, "zh") == [("stock-app-opened", "zh")]
    assert tracker.watched_app(True, "zh") == []
    assert tracker.watched_app(False, "zh") == [("stock-app-closed", "zh")]
    assert EventTracker().watched_app(True, "en") == [("stock-app-opened", "en")]


def _two_way_fetch(symbols):
    quotes = fake_fetch(symbols)
    if "hk00700" in quotes:  # 腾讯 falls 4% instead
        quotes["hk00700"] = stocks.Quote(**{**quotes["hk00700"].__dict__, "change_percent": -4.0})
    return quotes


def test_rises_and_falls_are_separate_events_each_with_its_own_popup(data_root: Path, monkeypatch) -> None:
    monkeypatch.setattr(stocks, "ALERT_GAP_SECONDS", 0)
    shown = []
    watcher, fired = _watcher(Window(stock_ocr.WindowText()),
                              show_alerts=lambda alerts, language, threshold: shown.append([a.direction for a in alerts]))
    watcher.fetch = _two_way_fetch
    watcher.stocks = [stocks.Stock("sz000001", "平安银行"), stocks.Stock("hk00700", "腾讯控股")]
    stocks.set_threshold(0.5)
    watcher.check_prices()
    assert shown == [["up"], ["down"]]
    assert [event for event, _ in fired] == ["stock-price-up", "stock-price-down"]


def test_a_price_event_turned_off_shows_and_fires_nothing(data_root: Path, monkeypatch) -> None:
    from jiuwenswarm.desktop_events import preferences

    monkeypatch.setattr(stocks, "ALERT_GAP_SECONDS", 0)
    preferences.apply({"events": {"stock-price-up": False}})
    shown = []
    watcher, fired = _watcher(Window(stock_ocr.WindowText()),
                              show_alerts=lambda alerts, language, threshold: shown.append([a.direction for a in alerts]))
    watcher.fetch = _two_way_fetch
    watcher.stocks = [stocks.Stock("sz000001", "平安银行"), stocks.Stock("hk00700", "腾讯控股")]
    stocks.set_threshold(0.5)
    assert [a.direction for a in watcher.check_prices()] == ["down"]
    assert shown == [["down"]] and [event for event, _ in fired] == ["stock-price-down"]
    # The rise was still counted, so turning the event back on does not replay it.
    preferences.apply({"events": {"stock-price-up": True}})
    assert watcher.check_prices() == [] and len(shown) == 1


def test_a_price_popup_has_analyse_and_trade_buttons_and_its_own_text(data_root: Path, monkeypatch) -> None:
    from jiuwenswarm.desktop_events import preferences

    shown = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: shown.append((title, body, kw)) or True)
    up = [stocks.Alert(_quote(3.21), "up", 1), stocks.Alert(_quote(4.0, symbol="sz000001"), "up", 1)]
    assert macos.show_stock_alerts(up, "zh", 3.0)
    title, body, kw = shown[-1]
    assert title == "股价上涨" and body.splitlines()[0] == "你关注的股票今天涨幅超过了 3%："
    assert kw["actions"] == [
        ("分析", "run:stock-analyse:zh sh600519,sz000001"),
        ("买卖", "run:stock-trade:zh sh600519,sz000001"),
    ]
    assert macos.show_stock_alerts([stocks.Alert(_quote(-3.5), "down", 1)], "en", 3.0)
    title, body, kw = shown[-1]
    assert title == "Price down" and body.startswith("Stocks you watch fell more than 3% today:")
    assert [label for label, _ in kw["actions"]] == ["Analyse", "Buy/Sell"]
    # The user's own text for the falls popup, and turning that popup off.
    preferences.apply({"notifications": {"stock_price_down": {"enabled": True, "text": {"zh": {"title": "跌了！跌破 {threshold}%"}}}}})
    macos.show_stock_alerts([stocks.Alert(_quote(-3.5), "down", 1)], "zh", 3.0)
    assert shown[-1][0] == "跌了！跌破 {threshold}%"  # placeholders fill only in the body
    preferences.apply({"notifications": {"stock_price_down": {"enabled": False}}})
    count = len(shown)
    assert not macos.show_stock_alerts([stocks.Alert(_quote(-3.5), "down", 1)], "zh", 3.0)
    assert len(shown) == count
    assert "'stock-analyse', 'stock-trade'" in macos.MASCOT_SCRIPT_PATH.read_text(encoding="utf-8")


def test_button_arguments_carry_only_quote_symbols() -> None:
    assert stocks.parse_button_argument("zh sh600519,sz000001") == ("zh", ["sh600519", "sz000001"])
    assert stocks.parse_button_argument("en hk00700") == ("en", ["hk00700"])
    assert stocks.parse_button_argument("zh sh600519;rm -rf ~,usBABA") == ("zh", ["usBABA"])
    assert stocks.parse_button_argument("") == ("", [])
    assert [stocks.trade_code(s) for s in ("sh600519", "sz000001", "hk00700", "usBABA")] == ["600519", "000001", "00700", "BABA"]


def test_analyse_fetches_fresh_quotes_shows_a_wait_popup_and_fires(data_root: Path, monkeypatch, capsys) -> None:
    real = stocks.fetch_quotes
    monkeypatch.setattr(stocks, "fetch_quotes", lambda symbols: real(symbols, get=fake_get))
    monkeypatch.setattr(stocks, "fetch_news", lambda symbol: NEWS.get(symbol, []))
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    waits, fired = [], []
    monkeypatch.setattr(macos, "show_stock_analysis_wait", lambda language, names: waits.append((language, names)))
    monkeypatch.setattr(events, "fire", lambda event, argument: fired.append((event, argument)) or Path("x.log"))
    assert cli.main(["stock-analyse", "zh sh600519,sz000001"]) == 0
    assert waits == [("zh", ["贵州茅台", "平安银行"])]
    event, argument = fired[0]
    language, rows = argument.split(" ", 1)
    assert event == "stock-analysis" and language == "zh"
    assert [row["symbol"] for row in json.loads(rows)] == ["sh600519", "sz000001"]
    assert json.loads(rows)[0]["news"][0]["title"].startswith("i茅台")
    prompt = events.prompt_path("stock-analysis").read_text(encoding="utf-8")
    assert "web searches" in prompt and "Do not tell the user to buy or sell" in prompt
    assert f"{sys.executable} -m jiuwenswarm.desktop_events stock-report --kind details" in prompt
    assert cli.main(["stock-analyse", "zh"]) == 1 and len(fired) == 1


def test_trade_opens_the_app_with_the_code_on_the_clipboard_and_never_orders(data_root: Path, monkeypatch) -> None:
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    stocks.save_watchlist([stocks.Stock("sh600519", "贵州茅台")], "typed")
    calls, shown = [], []

    class Done:
        returncode = 0

    monkeypatch.setattr(macos.subprocess, "run", lambda args, **kw: calls.append((args, kw.get("input"))) or Done())
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: shown.append((title, body)) or True)
    assert cli.main(["stock-trade", "zh sh600519,sz000001"]) == 0
    assert calls == [(["pbcopy"], b"600519"), (["open", "-a", stocks.DEFAULT_APP], None)]
    assert shown == [("已打开同花顺", "贵州茅台 的代码 600519 已复制，在同花顺的交易界面粘贴即可买卖。我不会替你下单。")]
    assert cli.main(["stock-trade", "zh"]) == 1 and len(calls) == 2


def test_every_mode_alerts_on_any_rise_or_fall_since_the_last_check() -> None:
    state: dict = {}
    # The first check only records where each stock stands.
    assert stocks.check_alerts([_quote(1.20)], 3.0, state, "every") == []
    # No "new high" rule: up, down, and up again to a level seen before all alert.
    up = stocks.check_alerts([_quote(1.25)], 3.0, state, "every")
    assert [(a.direction, a.previous) for a in up] == [("up", 1.20)]
    down = stocks.check_alerts([_quote(1.10)], 3.0, state, "every")
    assert [(a.direction, a.previous) for a in down] == [("down", 1.25)]
    assert [a.direction for a in stocks.check_alerts([_quote(1.25)], 3.0, state, "every")] == ["up"]
    # A falling stock that is up on the day is a fall; no change, no alert.
    assert stocks.check_alerts([_quote(1.25)], 3.0, state, "every") == []
    # A new threshold does not forget the last change; switching back to levels works as before.
    assert [a.direction for a in stocks.check_alerts([_quote(1.30)], 0.5, state, "every")] == ["up"]
    assert [(a.direction, a.level) for a in stocks.check_alerts([_quote(1.30)], 0.5, state)] == [("up", 2)]


def test_every_mode_is_a_setting_and_shows_what_changed(data_root: Path, monkeypatch, capsys) -> None:
    assert stocks.watch_settings()["alert_mode"] == "levels"
    assert cli.main(["stocks", "mode", "every"]) == 0
    assert stocks.watch_settings()["alert_mode"] == "every"
    assert "every rise or fall since the last check" in capsys.readouterr().out
    assert cli.main(["stocks", "mode", "sometimes"]) != 0 and cli.main(["stocks", "mode"]) != 0
    assert stocks.watch_settings()["alert_mode"] == "every"
    shown = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: shown.append((title, body, kw)) or True)
    macos.show_stock_alerts([stocks.Alert(_quote(1.98), "up", 0, 1.9)], "zh", 0.001)
    title, body, kw = shown[-1]
    assert title == "股价上涨" and body.splitlines() == ["这些股票的涨幅比上次检查时上升了：", "贵州茅台 +1.90% → +1.98%（1500）"]
    assert [label for label, _ in kw["actions"]] == ["分析", "买卖"]
    macos.show_stock_alerts([stocks.Alert(_quote(-2.3), "down", 0, -2.28)], "en", 0.001)
    assert shown[-1][1].splitlines() == ["These stocks' change fell since the last check:", "贵州茅台 -2.28% → -2.30% (1500)"]


def test_the_watch_uses_the_every_mode(data_root: Path, monkeypatch) -> None:
    monkeypatch.setattr(stocks, "ALERT_GAP_SECONDS", 0)
    stocks.set_alert_mode("every")
    moves = iter([0.90, 0.95, 0.95, 0.80])
    shown = []
    watcher, fired = _watcher(Window(stock_ocr.WindowText()),
                              show_alerts=lambda alerts, language, threshold: shown.append([a.direction for a in alerts]))
    watcher.fetch = lambda symbols: {"sz000001": _quote(next(moves), symbol="sz000001")}
    watcher.stocks = [stocks.Stock("sz000001", "平安银行")]
    for _ in range(4):
        watcher.check_prices()
    assert shown == [["up"], ["down"]] and [event for event, _ in fired] == ["stock-price-up", "stock-price-down"]


def test_alert_lines_read_well(monkeypatch) -> None:
    alerts = [stocks.Alert(_quote(3.21), "up", 1), stocks.Alert(_quote(-6.5, symbol="hk00700"), "down", 2)]
    assert macos.stock_alert_lines(alerts, "zh") == ["贵州茅台 上涨 3.21%（1500）", "贵州茅台 下跌 6.50%（1500）"]
    assert macos.stock_alert_lines(alerts[:1], "en") == ["贵州茅台 up 3.21% (1500)"]


def test_cli_sets_shows_and_validates(data_root: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(stocks, "fetch_quotes", fake_fetch)
    monkeypatch.setattr(stocks, "search_symbols", lambda q: [])
    assert cli.main(["stocks", "set", "600519", "BABA"]) == 0
    out = capsys.readouterr().out
    assert "sh600519" in out and "usBABA" in out and "Alert at: 3%" in out and "every 5 minute(s)" in out
    assert cli.main(["stocks", "threshold", "4"]) == 0 and "Alert at: 4%" in capsys.readouterr().out
    assert cli.main(["stocks", "interval"]) == 2
    assert cli.main(["stocks", "set", "不存在xyz"]) == 1
    assert "Not found: 不存在xyz" in capsys.readouterr().err


# ── 详情: the latest summary on demand ────────────────────────────────────────────────


def test_details_argument_is_fetched_fresh_for_the_saved_list(data_root: Path) -> None:
    assert stocks.latest_argument("zh", fake_fetch, lambda symbol: []) is None  # no list yet
    stocks.save_watchlist([stocks.Stock("hk00700", "腾讯控股"), stocks.Stock("sh600519", "贵州茅台")], "screenshot")
    language, payload = stocks.latest_argument("en", fake_fetch, lambda symbol: NEWS.get(symbol, [])).split(" ", 1)
    rows = json.loads(payload)
    assert language == "en" and [r["symbol"] for r in rows] == ["hk00700", "sh600519"]
    assert rows[1]["news"][0]["title"].startswith("i茅台") and rows[0]["news"] == []


def test_summary_details_button_asks_again_and_the_answer_has_no_button_or_file(tmp_path: Path, monkeypatch) -> None:
    shown = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: shown.append((title, body, kw)) or True)
    monkeypatch.setattr(events, "get_logs_dir", lambda: tmp_path / "logs")
    assert macos.show_stock_report("你的自选股今日概览", ["贵州茅台 1512.00 -0.13%：分红"], "zh") is True
    assert shown[-1][2]["actions"] == [("详情", "run:stock-details:zh")]
    assert shown[-1][2]["items"] is True and shown[-1][2]["wrap"] is True  # equal, separated, in full
    assert macos.show_stock_report("自选股最新动态", ["贵州茅台 1512.00 -0.13%：一句很长的总结"], "zh", kind="details")
    assert "actions" not in shown[-1][2] and shown[-1][2]["wrap"] is True and shown[-1][2]["items"] is True
    assert not (tmp_path / "logs").exists()  # nothing saved


def test_stock_report_still_accepts_details_from_older_prompts(monkeypatch, capsys) -> None:
    calls = []
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(macos, "show_stock_report", lambda title, lines, language, kind="summary": calls.append((title, lines, kind)) or True)
    assert cli.main(["stock-report", "--language", "zh", "--title", "T", "--line", "a", "--details", "## x"]) == 0
    assert calls == [("T", ["a"], "summary")] and "Shown." in capsys.readouterr().out


def test_wrapped_rows_grow_the_card() -> None:
    long = "贵州茅台 1512.00 -0.13%：今日主力净流出1.63亿元，i茅台将于1月1日上线用户权益体系，消费板块反弹带动资金博弈。"
    assert macos._body_rows("标题\n" + long, wrap=False) == 2
    assert macos._body_rows("标题\n" + long, wrap=True) >= 4
    assert 'class="row wrap"' in macos.mascot_page("t", "lead\n" + long, wrap=True)
    # A stock list: no emphasized first line, every stock an equal entry.
    page = macos.mascot_page("t", long + "\n" + long, wrap=True, items=True)
    assert 'class="lead"' not in page and page.count('class="row wrap item"') == 2


def test_stock_details_command_shows_a_wait_popup_and_fires(data_root: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(stocks, "fetch_quotes", fake_fetch)
    monkeypatch.setattr(stocks, "fetch_news", lambda symbol: [])
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    popups, fired = [], []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: popups.append(body))
    monkeypatch.setattr(macos, "show_stock_details_wait", lambda language: popups.append("wait"))
    monkeypatch.setattr(events, "fire", lambda event, argument: fired.append((event, argument)) or Path("x.log"))
    assert cli.main(["stock-details", "zh"]) == 1  # no list yet
    assert "还没有自选股列表" in popups[-1] and fired == []
    stocks.save_watchlist([stocks.Stock("sh600519", "贵州茅台")], "typed")
    assert cli.main(["stock-details", "zh"]) == 0
    assert popups[-1] == "wait" and fired[0][0] == "stock-details" and fired[0][1].startswith("zh [")
    assert events.prompt_path("stock-details").exists()


def test_the_agent_may_run_the_details_report() -> None:
    own = f"{shlex.quote(sys.executable)} -m jiuwenswarm.desktop_events"
    assert gateway_route.is_allowed_command(
        f'{own} stock-report --kind details --language zh --title "自选股最新动态" --line "贵州茅台 1512.00 -0.13%：总结"'
    )


def test_closing_the_app_shows_the_latest_prices_or_a_note(data_root: Path, monkeypatch) -> None:
    shown = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: shown.append((title, body, kw)) or True)
    real_fetch = stocks.fetch_quotes
    monkeypatch.setattr(stocks, "fetch_quotes", lambda symbols: real_fetch(symbols, get=fake_get))
    assert macos.show_stock_closed("zh")
    assert shown[-1][0] == "同花顺已关闭，停止盯盘" and shown[-1][1] == "重新打开同花顺即可继续盯盘。"
    stocks.save_watchlist([stocks.Stock("sh600519", "贵州茅台"), stocks.Stock("usBABA", "阿里巴巴")], "screenshot")
    assert macos.show_stock_closed("zh")
    assert shown[-1][1] == "贵州茅台 1512 -0.13%\n阿里巴巴 82.92 +0.02%" and shown[-1][2]["items"] is True

    def down(symbols):
        raise OSError("offline")

    monkeypatch.setattr(stocks, "fetch_quotes", down)
    assert macos.show_stock_closed("en")
    assert shown[-1][0] == "同花顺 closed, stopped watching" and "resume" in shown[-1][1]


def test_a_rescan_needs_half_the_saved_stocks() -> None:
    a, b, c, d = (stocks.Stock(f"sh60000{i}", n) for i, n in enumerate("甲乙丙丁"))
    assert stocks.accept_rescan([a, b, c], [a, b, c, d])  # one added
    assert stocks.accept_rescan([a, b, c, d], [a, b])  # two removed: half remain
    assert not stocks.accept_rescan([a, b, c, d], [a])  # another page: one stock's details
    assert not stocks.accept_rescan([a, b], [])
    assert stocks.accept_rescan([], [a])


def test_each_check_rereads_the_window_and_reports_an_added_stock(data_root: Path) -> None:
    changes, shown = [], []
    window = Window(stock_ocr.WindowText(lines=["600519 贵州茅台", "BABA 阿里巴巴", "00700 腾讯控股"], permission=True))
    watcher, _ = _watcher(window, changed=lambda language, added, removed: changes.append((added, removed)),
                          show_alerts=lambda *args: shown.append(args))
    watcher.stocks = [stocks.Stock("sh600519", "贵州茅台"), stocks.Stock("usBABA", "阿里巴巴")]
    watcher.check_once()
    assert [s.symbol for s in watcher.stocks] == ["sh600519", "usBABA", "hk00700"]
    assert changes == [([stocks.Stock("hk00700", "腾讯控股")], [])]
    assert [s.symbol for s in stocks.watch_settings()["stocks"]] == ["sh600519", "usBABA", "hk00700"]
    # The same list again: no change, no popup.
    watcher.check_once()
    assert len(changes) == 1


def test_another_page_does_not_replace_the_list(data_root: Path) -> None:
    changes = []
    window = Window(stock_ocr.WindowText(lines=["00700 腾讯控股 详情页"], permission=True))
    watcher, _ = _watcher(window, changed=lambda *args: changes.append(args))
    watcher.stocks = [stocks.Stock("sh600519", "贵州茅台"), stocks.Stock("usBABA", "阿里巴巴"),
                      stocks.Stock("sz000001", "平安银行")]
    watcher.check_once()
    assert [s.symbol for s in watcher.stocks] == ["sh600519", "usBABA", "sz000001"] and changes == []


def test_the_change_popup_lists_added_and_removed(monkeypatch) -> None:
    shown = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: shown.append((title, body)) or True)
    assert macos.show_watchlist_changed("zh", [stocks.Stock("hk00700", "腾讯控股")], [stocks.Stock("usBABA", "阿里巴巴")])
    assert shown == [("自选股已更新", "新增：腾讯控股\n移除：阿里巴巴")]
    assert macos.show_watchlist_changed("zh", [], []) is False



LOGIN = ["mo_7cmcc6czz", "密码登录", "短信登录", "请输入密码", "记住密码", "自动登录", "登 录", "注册账号", "忘记密码?"]


def test_the_login_window_is_recognised() -> None:
    assert stocks.is_login_screen(LOGIN)
    assert stocks.is_login_screen(["密码 登录", "忘记密码"])  # OCR spacing does not matter
    assert not stocks.is_login_screen(["自选股", "600519 贵州茅台", "登录"])  # a main window with a 登录 button


def test_the_watch_waits_for_the_login_before_anything(data_root: Path, monkeypatch) -> None:
    monkeypatch.setattr(stocks, "WINDOW_SETTLE_SECONDS", 0)
    login = stock_ocr.WindowText(lines=LOGIN, permission=True)
    main = stock_ocr.WindowText(lines=["自选股", "600519 贵州茅台", "BABA 阿里巴巴"], permission=True)
    window = Window(stock_ocr.WindowText(error="no window on screen"), login, login, main)
    order = []
    watcher, fired = _watcher(window, logged_in=lambda: order.append(("logged in", window.calls)))
    waits = []
    monkeypatch.setattr(watcher.stopped, "wait", lambda seconds: waits.append(seconds) or len(waits) > 6)
    watcher.run()
    assert order == [("logged in", 4)]  # after no window, two login screens, then the main window
    assert stocks.LOGIN_POLL_SECONDS in waits
    assert fired and fired[0][0] == "stock-summary"


def test_quitting_at_the_login_screen_fires_nothing(data_root: Path) -> None:
    logged = []
    watcher, fired = _watcher(Window(stock_ocr.WindowText(lines=LOGIN, permission=True)), logged_in=lambda: logged.append(1))
    calls = []
    watcher.stopped.wait = lambda seconds: calls.append(seconds) or len(calls) >= 3  # quit after three checks
    watcher.stopped.is_set = lambda: len(calls) >= 3
    watcher.run()
    assert logged == [] and fired == []


def _bare_listener(monkeypatch):
    listener = object.__new__(macos.Listener)
    listener.spawn = lambda event, argument: spawned.append((event, argument))
    listener._stock_watcher = None
    listener._stock_opened = False
    listener._watched_pid = 4242
    listener._last_cpu_processes = []
    spawned: list = []
    started: list = []

    class FakeWatcher:
        def __init__(self, pid, language, **kwargs):
            started.append(kwargs)
            self.stopped = False

        def start(self):
            return self

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(stocks, "StockWatcher", FakeWatcher)
    monkeypatch.setattr(macos, "show_stock_closed", lambda language: spawned.append(("closed popup", language)))
    return listener, spawned, started


def test_the_listener_fires_opened_only_after_the_login(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(events, "get_logs_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(events, "notification_language", lambda: "zh")
    listener, spawned, started = _bare_listener(monkeypatch)
    listener._emit([("stock-app-opened", "zh")])
    assert spawned == [] and len(started) == 1  # watching, waiting for the login
    started[0]["logged_in"]()
    assert spawned == [("stock-app-opened", "zh")]
    listener._emit([("stock-app-closed", "zh")])
    import time
    time.sleep(0.2)  # the closing popup runs on its own thread
    assert ("stock-app-closed", "zh") in spawned and ("closed popup", "zh") in spawned


def test_switching_the_watch_on_while_the_app_is_open_starts_it(monkeypatch, data_root: Path) -> None:
    import threading

    from jiuwenswarm.desktop_events import preferences
    from jiuwenswarm.desktop_events.tracker import EventTracker

    monkeypatch.setattr(events, "notification_language", lambda: "zh")
    monkeypatch.setattr(stocks, "app_executable", lambda app: "THS")
    monkeypatch.setattr(stocks, "app_pid", lambda app, executable: 4242)
    listener, spawned, started = _bare_listener(monkeypatch)
    listener.tracker, listener._lock, listener._app_executables = EventTracker(), threading.Lock(), {}
    # Off when the listener saw the app open: no watch.
    preferences.apply({"events": {"stock-watch": False}})
    listener._check_watched_app()
    assert started == []
    listener._check_watched_app()
    assert started == []
    # Switched on: the next check starts it, once.
    preferences.apply({"events": {"stock-watch": True}})
    listener._check_watched_app()
    listener._check_watched_app()
    assert len(started) == 1 and spawned == []  # stock-app-opened still waits for the login


def test_quitting_before_the_login_fires_no_event_and_no_popup(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(events, "get_logs_dir", lambda: tmp_path / "logs")
    listener, spawned, started = _bare_listener(monkeypatch)
    listener._emit([("stock-app-opened", "zh")])
    listener._emit([("stock-app-closed", "zh")])
    assert spawned == []
    log = (tmp_path / "logs" / "desktop_events" / "events.log").read_text(encoding="utf-8")
    assert "waiting for the login" in log and "quit before the login" in log



def test_without_screen_recording_it_asks_and_does_nothing_else(data_root: Path) -> None:
    stocks.save_watchlist([stocks.Stock("sh600519", "贵州茅台")], "screenshot")  # a saved list is not used
    asked, logged = [], []
    watcher, fired = _watcher(Window(stock_ocr.WindowText(error="screen recording not allowed")),
                              logged_in=lambda: logged.append(1), no_permission=lambda language: asked.append(language))
    watcher.run()
    assert asked == ["zh"] and logged == [] and fired == []


def test_the_permission_popup_offers_settings_and_a_recheck(monkeypatch) -> None:
    shown = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: shown.append((title, body, kw)) or True)
    assert macos.show_screen_permission("zh")
    title, body, kw = shown[0]
    assert title == "需要录屏权限" and "录屏与系统录音" in body
    assert kw["actions"] == [("打开设置", macos.SCREEN_RECORDING_SETTINGS_URL), ("重新检查", "run:stock-recheck:zh")]


def test_recheck_restarts_the_listener(monkeypatch, capsys) -> None:
    calls = []
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(macos, "_launchctl", lambda *args: calls.append(args) or macos.subprocess.CompletedProcess(args, 0, "", ""))
    assert cli.main(["stock-recheck", "zh"]) == 0
    assert calls[0][:2] == ("kickstart", "-k") and calls[0][2].endswith(macos.task_names()["listener"])



def test_the_window_is_read_every_30_seconds_and_prices_every_5_minutes(data_root: Path, monkeypatch) -> None:
    assert stocks.watch_settings()["rescan_seconds"] == 30
    clock = [0.0]
    monkeypatch.setattr(stocks.time, "monotonic", lambda: clock[0])
    watcher, _ = _watcher(Window(stock_ocr.WindowText(lines=["600519 贵州茅台"], permission=True)))
    reads, prices = [], []
    monkeypatch.setattr(watcher, "find_watchlist", lambda: [stocks.Stock("sh600519", "贵州茅台")])
    monkeypatch.setattr(watcher, "rescan", lambda: reads.append(clock[0]))
    monkeypatch.setattr(watcher, "check_prices", lambda: prices.append(clock[0]))
    waits = []

    def wait(seconds):
        waits.append(seconds)
        clock[0] += seconds
        return clock[0] > 600  # ten minutes

    monkeypatch.setattr(watcher.stopped, "wait", wait)
    monkeypatch.setattr(watcher.stopped, "is_set", lambda: False)
    watcher.run()
    assert set(waits) == {30}
    assert len(reads) == 20  # every 30 s for ten minutes
    assert prices == [300.0, 600.0]  # every 5 minutes


def test_rescan_setting_and_command(data_root: Path, capsys) -> None:
    assert cli.main(["stocks", "rescan", "45"]) == 0
    assert "Window read again every 45 seconds" in capsys.readouterr().out
    assert cli.main(["stocks", "rescan", "5"]) == 2  # under the 10-second floor
    assert cli.main(["stocks", "rescan"]) == 2
