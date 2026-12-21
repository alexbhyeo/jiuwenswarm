# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Watching the user's stocks while 同花顺 (or another trading app) is open. macOS.

When the listener sees the app start it starts a ``StockWatcher`` thread, which first waits
until the user has logged in (the window no longer shows the login screen), then has the
listener fire ``stock-app-opened``, and then:

1. finds the watchlist from a screenshot of the app's window (``stock_ocr``: captured and
   read on this Mac, then deleted). A code counts only when Tencent's quote for it carries a
   name that also appears in the window's text. Nothing found: the saved list; nothing
   saved either: a dialog asks the user to type it;
2. fetches quotes and headlines and fires ``stock-summary`` with them: the agent shows a bee
   popup, one line per stock (``stock-report``), whose 详情 asks for the latest summary again
   (``stock-details``);
3. every ``rescan_seconds`` (default 30) reads the window again (a stock added or removed in
   the app updates the list, see ``accept_rescan``); every ``interval_minutes`` (default 5)
   fetches quotes, with no model call, and, when a stock's change today reaches a new
   multiple of ``threshold_percent`` (default 3%, once per level per day; with
   ``alert_mode`` ``every``, whenever it went up or down since the last check), fires
   ``stock-price-up`` or ``stock-price-down`` and pops that event's alert. Each event has
   its own switch and popup on the settings page (``preferences``). 分析 runs
   ``stock-analyse``: fresh quotes and headlines for a deeper analysis by the agent
   (``stock-analysis``); 买卖 runs ``stock-trade``: brings the trading app to the front with
   the stock's code on the clipboard. Nothing ever places an order;
4. stops when the listener sees the app close (``stock-app-closed``).

Quotes: ``https://qt.gtimg.cn/q=<symbol,...>`` (GBK text, ``~``-separated fields) and name
search ``https://smartbox.gtimg.cn/s3/``. Symbols are Tencent's: ``sh600519``,
``sz300033``, ``bj830799``, ``hk00700``, ``usBABA``.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.desktop_events import events

DEFAULT_APP = "/Applications/同花顺.app"
DEFAULT_THRESHOLD_PERCENT = 3.0
DEFAULT_INTERVAL_MINUTES = 5
DEFAULT_RESCAN_SECONDS = 30
# ``levels``: a rise (fall) alerts when it reaches a new multiple of the threshold, once per
# level per day. ``every`` (for demos): any rise or fall of the change since the last check.
ALERT_MODES = ("levels", "every")
MIN_RESCAN_SECONDS = 10
QUOTE_URL = "https://qt.gtimg.cn/q="
SEARCH_URL = "https://smartbox.gtimg.cn/s3/?v=2&t=all&q="
NEWS_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/news/info/search?page=1&type=2&n={count}&symbol={symbol}"
NEWS_PER_STOCK = 5
HTTP_SECONDS = 8
# When a check finds rises and falls, the second popup waits for the first to close.
ALERT_GAP_SECONDS = 20
QUOTES_PER_REQUEST = 60
MAX_CANDIDATES = 240
WINDOW_WAIT_SECONDS = 30
WINDOW_SETTLE_SECONDS = 3
LOGIN_POLL_SECONDS = 5
# Words on 同花顺's login window; two or more of them mean the user has not logged in yet.
LOGIN_MARKERS = ("密码登录", "短信登录", "扫码登录", "验证码登录", "注册账号", "忘记密码", "记住密码", "自动登录")
SUMMARY_EVENT = "stock-summary"
PRICE_UP_EVENT = "stock-price-up"
PRICE_DOWN_EVENT = "stock-price-down"
PRICE_EVENTS = {"up": PRICE_UP_EVENT, "down": PRICE_DOWN_EVENT}
ANALYSIS_EVENT = "stock-analysis"
DETAILS_EVENT = "stock-details"
OPENED_EVENT = "stock-app-opened"
CLOSED_EVENT = "stock-app-closed"
# 同花顺 shows a few indices under its own codes.
THS_INDEX_CODES = {"1A0001": "sh000001", "1A0300": "sh000300", "1B0300": "sh000300", "1A0688": "sh000688"}


@dataclass(frozen=True)
class Stock:
    symbol: str
    name: str


@dataclass(frozen=True)
class Quote:
    symbol: str
    name: str
    price: float
    previous_close: float
    change_percent: float
    time: str

    @property
    def day(self) -> str:
        """The trading day the quote belongs to, ``YYYY-MM-DD``."""
        digits = re.sub(r"\D", "", self.time)[:8]
        if len(digits) == 8:
            return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
        return datetime.now().strftime("%Y-%m-%d")


# ── quotes ──────────────────────────────────────────────────────────────────────────────


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def parse_quotes(text: str) -> dict[str, Quote]:
    """Tencent's quote lines, ``v_<symbol>="<f0>~<name>~<code>~<price>~<prev>~...";``:
    field 30 is the quote time and 32 the change in percent, for every market."""
    quotes: dict[str, Quote] = {}
    for line in text.splitlines():
        match = re.match(r'\s*v_([a-zA-Z]+\w*)="(.*)";?\s*$', line)
        if not match:
            continue
        fields = match.group(2).split("~")
        if len(fields) < 33 or not fields[1]:
            continue
        price, previous, change = _number(fields[3]), _number(fields[4]), _number(fields[32])
        if price is None or previous is None or change is None:
            continue
        symbol = match.group(1)
        quotes[symbol] = Quote(symbol, fields[1], price, previous, change, fields[30])
    return quotes


def _get(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=HTTP_SECONDS) as response:  # noqa: S310 - fixed https hosts
        raw = response.read()
    # JSON answers are UTF-8, quote lines GBK; GBK would also "decode" UTF-8 bytes wrongly.
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def fetch_quotes(symbols: Iterable[str], get: Callable[[str], str] = _get) -> dict[str, Quote]:
    """Quotes for ``symbols``; a symbol Tencent does not know is simply missing."""
    unique = list(dict.fromkeys(symbols))
    quotes: dict[str, Quote] = {}
    for start in range(0, len(unique), QUOTES_PER_REQUEST):
        quotes.update(parse_quotes(get(QUOTE_URL + ",".join(unique[start:start + QUOTES_PER_REQUEST]))))
    return quotes


def search_symbols(query: str, get: Callable[[str], str] = _get) -> list[Stock]:
    """Tencent's name/code search: ``v_hint="hk~00700~腾讯控股~txkg~GP^..."``."""
    text = get(SEARCH_URL + urllib.parse.quote(query))
    match = re.search(r'v_hint="(.*)"', text)
    if not match or match.group(1) in ("", "N"):
        return []
    hint = match.group(1)
    if "\\u" in hint:
        hint = hint.encode("ascii", "backslashreplace").decode("unicode_escape")
    found: list[Stock] = []
    for item in hint.split("^"):
        parts = item.split("~")
        if len(parts) < 3 or parts[0] not in ("sh", "sz", "bj", "hk", "us"):
            continue
        code = parts[1].split(".")[0]
        found.append(Stock(parts[0] + (code.upper() if parts[0] == "us" else code), parts[2]))
    return found


def fetch_news(symbol: str, count: int = NEWS_PER_STOCK, get: Callable[[str], str] = _get) -> list[dict]:
    """The latest headlines for one stock, newest first: ``{title, time, source, url}``.
    Empty when the news service fails, so a summary still goes out."""
    try:
        data = json.loads(get(NEWS_URL.format(count=count, symbol=symbol)))
    except (OSError, ValueError):
        return []
    items = data.get("data") if isinstance(data, dict) else None
    items = items.get("data") if isinstance(items, dict) else items
    news = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and item.get("title"):
            news.append({
                "title": str(item["title"]), "time": str(item.get("time", "")),
                "source": str(item.get("src") or item.get("source") or ""), "url": str(item.get("url", "")),
            })
    return news[:count]


def news_for(symbols: Iterable[str], fetch: Callable[[str], list[dict]] = fetch_news) -> dict[str, list[dict]]:
    return {symbol: fetch(symbol) for symbol in dict.fromkeys(symbols)}


# ── finding stocks in text ──────────────────────────────────────────────────────────────


def _a_share_symbols(code: str) -> list[str]:
    if code.startswith(("6", "9", "5")):
        return [f"sh{code}"]
    if code.startswith(("4", "8")):
        return [f"bj{code}"]
    if code.startswith("000"):
        return [f"sz{code}", f"sh{code}"]  # 000001 is 平安银行 on Shenzhen and 上证指数 on Shanghai
    return [f"sz{code}"]


def code_candidates(text: str) -> list[str]:
    """Every symbol a token in ``text`` could be; most are numbers that are not codes, which
    the name check in ``stocks_from_text`` removes."""
    found: list[str] = []
    for code, symbol in THS_INDEX_CODES.items():
        if code in text:
            found.append(symbol)
    for code in re.findall(r"(?<![\d.])(\d{6})(?![\d.%])", text):
        found += _a_share_symbols(code)
    for code in re.findall(r"(?<![\d.])(?:HK)?(\d{5})(?![\d.%])", text):
        found.append(f"hk{code}")
    for code in re.findall(r"\bHK(\d{4})\b", text):
        found.append(f"hk0{code}")
    for ticker in re.findall(r"(?<![A-Za-z])([A-Z]{1,5})(?![A-Za-z])", text):
        found.append(f"us{ticker}")
    return list(dict.fromkeys(found))[:MAX_CANDIDATES]


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text).upper()


def stocks_from_text(lines: list[str], fetch: Callable[[Iterable[str]], dict[str, Quote]] = fetch_quotes) -> list[Stock]:
    """The stocks shown in a window's text: a code whose quote's name is also on screen."""
    text = "\n".join(lines)
    candidates = code_candidates(text)
    if not candidates:
        return []
    quotes = fetch(candidates)
    screen = _squash(text)
    stocks: list[Stock] = []
    names: set[str] = set()
    for symbol in candidates:
        quote = quotes.get(symbol)
        if quote is None or quote.name in names:
            continue
        name = _squash(quote.name)
        # US names on screen are usually Chinese; the ticker alone is not enough.
        if len(name) >= 2 and name in screen:
            stocks.append(Stock(symbol, quote.name))
            names.add(quote.name)
    # In the order the window lists them.
    return sorted(stocks, key=lambda stock: screen.find(_squash(stock.name)))


def resolve_entries(
    entries: list[str],
    fetch: Callable[[Iterable[str]], dict[str, Quote]] = fetch_quotes,
    search: Callable[[str], list[Stock]] = search_symbols,
) -> tuple[list[Stock], list[str]]:
    """What the user typed (codes or names) as stocks, and the entries that matched nothing."""
    stocks: list[Stock] = []
    unmatched: list[str] = []
    for entry in entries:
        entry = entry.strip()
        if not entry:
            continue
        candidates = code_candidates(entry.upper()) if re.fullmatch(r"[A-Za-z0-9.]+", entry) else []
        quotes = fetch(candidates) if candidates else {}
        hit = next((Stock(symbol, quotes[symbol].name) for symbol in candidates if symbol in quotes), None)
        if hit is None:
            try:
                hit = next(iter(search(entry)), None)
            except OSError:
                hit = None
        if hit is None:
            unmatched.append(entry)
        elif hit.symbol not in {stock.symbol for stock in stocks}:
            stocks.append(hit)
    return stocks, unmatched


def accept_rescan(saved: list[Stock], found: list[Stock]) -> bool:
    """Whether a list read from the window during the watch replaces the saved one: it must
    share at least half of the saved stocks, as an edited watchlist does. Another page of the
    app (one stock's details, the market overview) shows other stocks and is ignored."""
    if not found:
        return False
    if not saved:
        return True
    shared = {stock.symbol for stock in saved} & {stock.symbol for stock in found}
    return len(shared) * 2 >= len(saved)


def is_login_screen(lines: list[str]) -> bool:
    """Whether a window's text is the app's login screen (see ``LOGIN_MARKERS``)."""
    text = _squash("".join(lines))
    return sum(marker in text for marker in LOGIN_MARKERS) >= 2


def split_entries(text: str) -> list[str]:
    return [part for part in re.split(r"[\s,，、;；]+", text) if part]


# ── settings ────────────────────────────────────────────────────────────────────────────


def watch_settings() -> dict:
    """``stock_watch`` from settings.json, with the defaults filled in."""
    raw = events._read_settings().get("stock_watch")
    raw = raw if isinstance(raw, dict) else {}
    try:
        threshold = float(raw.get("threshold_percent", DEFAULT_THRESHOLD_PERCENT))
    except (TypeError, ValueError):
        threshold = DEFAULT_THRESHOLD_PERCENT
    try:
        interval = int(raw.get("interval_minutes", DEFAULT_INTERVAL_MINUTES))
    except (TypeError, ValueError):
        interval = DEFAULT_INTERVAL_MINUTES
    try:
        rescan = int(raw.get("rescan_seconds", DEFAULT_RESCAN_SECONDS))
    except (TypeError, ValueError):
        rescan = DEFAULT_RESCAN_SECONDS
    stocks = [
        Stock(str(item["symbol"]), str(item.get("name", "")))
        for item in raw.get("stocks", []) if isinstance(item, dict) and item.get("symbol")
    ]
    return {
        "app": str(raw.get("app") or DEFAULT_APP),
        "threshold_percent": threshold if threshold > 0 else DEFAULT_THRESHOLD_PERCENT,
        "interval_minutes": max(1, interval),
        "rescan_seconds": max(MIN_RESCAN_SECONDS, rescan),
        "alert_mode": raw.get("alert_mode") if raw.get("alert_mode") in ALERT_MODES else ALERT_MODES[0],
        "stocks": stocks,
        "source": raw.get("source"),
        "updated": raw.get("updated"),
    }


def _save(**changes) -> None:
    settings = events._read_settings()
    current = settings.get("stock_watch") if isinstance(settings.get("stock_watch"), dict) else {}
    current.update(changes)
    settings["stock_watch"] = current
    path = events.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def save_watchlist(stocks: list[Stock], source: str) -> None:
    _save(stocks=[asdict(stock) for stock in stocks], source=source,
          updated=datetime.now().astimezone().isoformat(timespec="seconds"))


def set_threshold(percent: float) -> float:
    if not percent > 0:
        raise ValueError("the threshold must be above 0")
    _save(threshold_percent=percent)
    return percent


def set_alert_mode(mode: str) -> str:
    """``levels`` (the default) or ``every``; see ``ALERT_MODES``."""
    if mode not in ALERT_MODES:
        raise ValueError(f"the alert mode is one of {', '.join(ALERT_MODES)}")
    _save(alert_mode=mode)
    return mode


def set_rescan(seconds: int) -> int:
    """How often the window is read again during the watch (``rescan_seconds``)."""
    if seconds < MIN_RESCAN_SECONDS:
        raise ValueError(f"the window can be read every {MIN_RESCAN_SECONDS} seconds at most")
    _save(rescan_seconds=seconds)
    return seconds


def set_interval(minutes: int) -> int:
    if minutes < 1:
        raise ValueError("the interval must be at least 1 minute")
    _save(interval_minutes=minutes)
    return minutes


# ── alerts ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Alert:
    quote: Quote
    direction: str  # "up" or "down"
    level: int  # multiples of the threshold reached; 0 in the ``every`` mode
    previous: float | None = None  # ``every`` mode: the change at the last check


def alert_state_path() -> Path:
    return get_user_workspace_dir() / "run" / "desktop-events-stock-alerts.json"


def check_alerts(quotes: Iterable[Quote], threshold: float, state: dict, mode: str = "levels") -> list[Alert]:
    """Alerts for the quotes, updating ``state`` (``{symbol: {"day", "threshold", "up", "down",
    "last"}}``).

    ``levels``: when today's change reaches a new multiple of ``threshold``, once per level per
    day; a new threshold starts the levels over. ``every``: whenever the change has gone up or
    down since the last check (``last``), whatever the threshold. Both keep ``last`` up to date,
    so switching modes starts from the latest change.
    """
    alerts: list[Alert] = []
    for quote in quotes:
        record = state.get(quote.symbol)
        same_day = isinstance(record, dict) and record.get("day") == quote.day
        if not same_day or record.get("threshold") != threshold:
            last = record.get("last") if same_day else None
            record = {"day": quote.day, "threshold": threshold, "up": 0, "down": 0}
            if last is not None:
                record["last"] = last
        if mode == "every":
            last = record.get("last")
            if isinstance(last, (int, float)) and quote.change_percent != last:
                direction = "up" if quote.change_percent > last else "down"
                alerts.append(Alert(quote, direction, 0, float(last)))
        else:
            direction = "up" if quote.change_percent > 0 else "down"
            level = int(abs(quote.change_percent) // threshold)
            if level >= 1 and level > int(record.get(direction, 0)):
                record[direction] = level
                alerts.append(Alert(quote, direction, level))
        record["last"] = quote.change_percent
        state[quote.symbol] = record
    return alerts


def _load_state() -> dict:
    try:
        state = json.loads(alert_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _store_state(state: dict) -> None:
    path = alert_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False) + "\n", encoding="utf-8")


def quotes_argument(language: str, quotes: Iterable[Quote], news: dict[str, list[dict]] | None = None) -> str:
    """``<language> <JSON>``: what the summary and alert prompts get as ``{{argument}}``,
    each stock with its latest headlines when ``news`` has them."""
    rows = []
    for q in quotes:
        row = {"name": q.name, "symbol": q.symbol, "price": q.price, "change_pct": q.change_percent, "time": q.time}
        if news is not None:
            row["news"] = [{key: item[key] for key in ("title", "time", "source") if item.get(key)}
                           for item in news.get(q.symbol, [])]
        rows.append(row)
    return f"{language} {json.dumps(rows, ensure_ascii=False, separators=(',', ':'))}"


# ── prompts ─────────────────────────────────────────────────────────────────────────────

SUMMARY_PROMPT = (
    "The user opened 同花顺, their stock trading app. These are the stocks they watch, with quotes and "
    "the latest headlines fetched just now: {{argument}}\n\n"
    "The first word is the popup language code (zh or en); the rest is JSON with name, symbol, price, "
    "change_pct (today against the previous close, in percent), time, and news (title, time, source).\n\n"
    "Base the summary only on these quotes and headlines: do not search the web, open a browser, start "
    "a browser agent or run any other command, because the user is waiting for the popup. For each "
    "stock pick what matters most today (an announcement, a move, money flow); a stock with nothing "
    "notable gets one plain line. Do not give buy or sell advice.\n\n"
    "Then show the result by running exactly this one command:\n"
    "{python} -m jiuwenswarm.desktop_events stock-report --language <code> --title \"<title>\" "
    "--line \"<line>\" --line \"<line>\" ...\n\n"
    "One --line per stock: <name> <price> <change_pct>% then a colon and the main point in at most 20 "
    "Chinese characters or 12 English words. If the language code is zh, write in Simplified Chinese "
    "(title like 你的自选股今日概览); otherwise in English (title like Your watchlist today). Use the real "
    "numbers from the JSON. Keep every argument free of double quotes, backticks and $( ."
)

ANALYSIS_PROMPT = (
    "The user clicked 分析 on a JiuwenSwarm price alert and wants a deeper analysis of these stocks they "
    "watch in 同花顺. Quotes and the latest headlines, fetched the moment they clicked: {{argument}}\n\n"
    "The first word is the popup language code (zh or en); the rest is JSON with name, symbol, price, "
    "change_pct (today against the previous close, in percent), time, and news (title, time, source).\n\n"
    "Go beyond these headlines: run a few quick web searches for each company's latest announcements and "
    "news and for today's sector and market moves; keep it brief, because the user is waiting for the "
    "popup. Do not open a browser or start a browser agent. For each stock cover why it moved today, how "
    "it has traded in recent days, the sector or market context, and the main risks or events to watch "
    "next. Say plainly when the reason is unclear. Do not tell the user to buy or sell.\n\n"
    "Then show it by running exactly this one command:\n"
    "{python} -m jiuwenswarm.desktop_events stock-report --kind details --language <code> "
    "--title \"<title>\" --line \"<line>\" --line \"<line>\" ...\n\n"
    "One --line per stock: <name> <price> <change_pct>% then a colon and the analysis in at most 120 "
    "Chinese characters or 70 English words. If the language code is zh, write in Simplified Chinese "
    "(title like 股价异动分析); otherwise in English (title like Why your stocks moved). Use the real numbers "
    "from the JSON. Keep every argument free of double quotes, backticks and $( ."
)

DETAILS_PROMPT = (
    "The user clicked 详情 on the JiuwenSwarm stock popup and wants the latest on the stocks they watch. "
    "Quotes and the latest headlines, fetched the moment they clicked: {{argument}}\n\n"
    "The first word is the popup language code (zh or en); the rest is JSON with name, symbol, price, "
    "change_pct (today against the previous close, in percent), time, and news (title, time, source).\n\n"
    "Base it only on these quotes and headlines: do not search the web, open a browser, start a browser "
    "agent or run any other command, because the user is waiting. For each stock write a short summary "
    "of one or two sentences, at most 60 Chinese characters or 35 English words: how it is trading now "
    "and the most important news. Do not give buy or sell advice.\n\n"
    "Then show it by running exactly this one command:\n"
    "{python} -m jiuwenswarm.desktop_events stock-report --kind details --language <code> "
    "--title \"<title>\" --line \"<line>\" --line \"<line>\" ...\n\n"
    "One --line per stock: <name> <price> <change_pct>% then a colon and the summary. If the language "
    "code is zh, write in Simplified Chinese (title like 自选股最新动态); otherwise in English (title like "
    "Latest on your watchlist). Use the real numbers from the JSON. Keep every argument free of double "
    "quotes, backticks and $( ."
)

PROMPTS = {SUMMARY_EVENT: SUMMARY_PROMPT, ANALYSIS_EVENT: ANALYSIS_PROMPT, DETAILS_EVENT: DETAILS_PROMPT}


def latest_argument(language: str, fetch: Callable[[Iterable[str]], dict[str, Quote]] = fetch_quotes,
                    news: Callable[[str], list[dict]] = fetch_news) -> str | None:
    """Fresh quotes and headlines for the saved watchlist as the ``stock-details`` argument;
    None when there is no list yet."""
    watched = watch_settings()["stocks"]
    if not watched:
        return None
    return argument_for(language, [stock.symbol for stock in watched], fetch, news)


def argument_for(language: str, symbols: Iterable[str],
                 fetch: Callable[[Iterable[str]], dict[str, Quote]] | None = None,
                 news: Callable[[str], list[dict]] | None = None) -> str:
    """Fresh quotes and headlines for ``symbols``, in their order, as a prompt argument."""
    wanted = list(symbols)
    quotes = (fetch or fetch_quotes)(wanted)
    ordered = [quotes[symbol] for symbol in wanted if symbol in quotes]
    return quotes_argument(language, ordered, news_for((quote.symbol for quote in ordered), news or fetch_news))


def trade_code(symbol: str) -> str:
    """The code a trading app takes: ``sh600519`` -> ``600519``, ``hk00700`` -> ``00700``,
    ``usBABA`` -> ``BABA``."""
    return symbol[2:] if len(symbol) > 2 and symbol[:2] in ("sh", "sz", "bj", "hk", "us") else symbol


def button_argument(language: str, symbols: Iterable[str]) -> str:
    """``<language> <symbol,symbol...>``: what an alert's 分析 and 买卖 buttons pass on."""
    return f"{language} {','.join(symbols)}"


def parse_button_argument(argument: str) -> tuple[str, list[str]]:
    """The language and symbols of :func:`button_argument`; symbols are checked so a button
    can only name quote symbols."""
    language, _, rest = argument.strip().partition(" ")
    symbols = [part for part in rest.replace(" ", "").split(",") if re.fullmatch(r"[A-Za-z]{2}[A-Za-z0-9.]{1,12}", part)]
    return language, symbols


def ensure_prompts() -> None:
    """Write the summary, analysis and details prompts on first use. A user who renamed one to
    ``<event>.md.disabled`` (or edited it) keeps theirs."""
    import sys

    for event, prompt in PROMPTS.items():
        path = events.prompt_path(event)
        if path.exists() or path.with_name(f"{event}.md.disabled").exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(prompt.replace("{python}", sys.executable) + "\n", encoding="utf-8")


# ── the app and the watcher ─────────────────────────────────────────────────────────────


def app_executable(app: str) -> str:
    """The process name of an ``.app`` bundle: its ``CFBundleExecutable``."""
    import plistlib

    try:
        with open(Path(app) / "Contents" / "Info.plist", "rb") as handle:
            return str(plistlib.load(handle).get("CFBundleExecutable") or Path(app).stem)
    except (OSError, ValueError):
        return Path(app).stem


def app_pid(app: str, executable: str | None = None) -> int | None:
    """The pid of ``app`` when it runs, matched by name and then by executable path."""
    import psutil

    name = executable or app_executable(app)
    prefix = str(Path(app) / "Contents" / "MacOS") + "/"
    for process in psutil.process_iter(["pid", "name"]):
        if process.info.get("name") != name:
            continue
        try:
            if (process.exe() or "").startswith(prefix):
                return process.pid
        except (psutil.Error, OSError):
            continue
    return None


class StockWatcher:
    """One watch, from the app opening to it closing; see the module docstring."""

    def __init__(
        self,
        pid: int,
        language: str,
        *,
        read_window: Callable[[int], object] | None = None,
        fetch: Callable[[Iterable[str]], dict[str, Quote]] = fetch_quotes,
        fire: Callable[[str, str], object] | None = None,
        ask: Callable[[str], str | None] | None = None,
        show_alerts: Callable[[list[Alert], str, float], object] | None = None,
        tell: Callable[[str, str], object] | None = None,
        news: Callable[[str], list[dict]] = fetch_news,
        changed: Callable[[str, list[Stock], list[Stock]], object] | None = None,
        logged_in: Callable[[], object] | None = None,
        no_permission: Callable[[str], object] | None = None,
    ) -> None:
        from jiuwenswarm.desktop_events import stock_ocr

        self.pid = pid
        self.language = language
        self.read_window = read_window or stock_ocr.read_window
        self.fetch = fetch
        self.fire = fire or events.fire
        self.ask = ask
        self.show_alerts = show_alerts
        self.tell = tell
        self.news = news
        self.changed = changed
        self.logged_in = logged_in
        self.no_permission = no_permission
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None
        self.stocks: list[Stock] = []

    def start(self) -> "StockWatcher":
        self.thread = threading.Thread(target=self._run_logged, name="stock-watch", daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        self.stopped.set()

    def _run_logged(self) -> None:
        try:
            self.run()
        except Exception as error:  # noqa: BLE001 - a watch failure must not end the listener
            events.log_line(f"stocks: the watch stopped after an error: {error}")

    def wait_for_login(self) -> bool:
        """Wait while the app shows no window or its login screen; True once the user is in.
        False when the watch stopped first (the app quit), or when screen recording is not
        allowed: then the user is asked for it (``no_permission``) and nothing else happens
        for this app until it is allowed."""
        waiting = False
        while not self.stopped.is_set():
            text = self.read_window(self.pid)
            error = getattr(text, "error", None)
            if error == "no window on screen":
                self.stopped.wait(WINDOW_SETTLE_SECONDS)
                continue
            if error == "screen recording not allowed":
                events.log_line("stocks: screen recording not allowed; asked for it, nothing else is done for the app")
                if self.no_permission is not None:
                    self.no_permission(self.language)
                return False
            if is_login_screen(list(getattr(text, "lines", []) or [])):
                if not waiting:
                    events.log_line("stocks: waiting for the login")
                    waiting = True
                self.stopped.wait(LOGIN_POLL_SECONDS)
                continue
            if waiting:
                events.log_line("stocks: logged in")
            return True
        return False

    def find_watchlist(self) -> list[Stock]:
        """From the window if it shows a list; else the saved one; else asked for."""
        deadline = time.monotonic() + WINDOW_WAIT_SECONDS
        text = None
        while not self.stopped.is_set():
            text = self.read_window(self.pid)
            if getattr(text, "error", None) != "no window on screen" or time.monotonic() >= deadline:
                break
            self.stopped.wait(WINDOW_SETTLE_SECONDS)
        if text is not None and getattr(text, "lines", None):
            # The window was up already; give its list a moment to fill in, then read again.
            self.stopped.wait(WINDOW_SETTLE_SECONDS)
            text = self.read_window(self.pid) or text
        lines = list(getattr(text, "lines", []) or [])
        found = stocks_from_text(lines, self.fetch) if lines else []
        if found:
            save_watchlist(found, "screenshot")
            events.log_line(f"stocks: found {len(found)} stock(s) in the window: "
                            + ", ".join(stock.name for stock in found))
            return found
        reason = getattr(text, "error", None) or "no stocks in the window's text"
        events.log_line(f"stocks: no list in the window ({reason})")
        saved = watch_settings()["stocks"]
        if saved:
            events.log_line(f"stocks: using the saved list ({len(saved)} stock(s))")
            return saved
        if self.ask is None:
            return []
        typed = self.ask(self.language)
        if not typed:
            events.log_line("stocks: no list typed; nothing to watch")
            return []
        stocks, unmatched = resolve_entries(split_entries(typed), self.fetch)
        if stocks:
            save_watchlist(stocks, "typed")
        if unmatched and self.tell is not None:
            self.tell(self.language, " ".join(unmatched))
        events.log_line(f"stocks: typed list: {len(stocks)} stock(s)"
                        + (f", not found: {' '.join(unmatched)}" if unmatched else ""))
        return stocks

    def rescan(self) -> bool:
        """Read the window again: a stock added or removed in the app replaces the list
        (see ``accept_rescan``). True when the list changed."""
        text = self.read_window(self.pid)
        lines = list(getattr(text, "lines", []) or [])
        found = stocks_from_text(lines, self.fetch) if lines else []
        if not found or [s.symbol for s in found] == [s.symbol for s in self.stocks]:
            return False
        if not accept_rescan(self.stocks, found):
            events.log_line("stocks: the window shows other stocks (another page?); the list is unchanged")
            return False
        before = {stock.symbol for stock in self.stocks}
        after = {stock.symbol for stock in found}
        added = [stock for stock in found if stock.symbol not in before]
        removed = [stock for stock in self.stocks if stock.symbol not in after]
        self.stocks = found
        save_watchlist(found, "screenshot")
        events.log_line("stocks: the list changed in the window"
                        + (f"; added {', '.join(s.name for s in added)}" if added else "")
                        + (f"; removed {', '.join(s.name for s in removed)}" if removed else ""))
        if (added or removed) and self.changed is not None:
            self.changed(self.language, added, removed)
        return True

    def _rescan_logged(self) -> None:
        try:
            self.rescan()
        except Exception as error:  # noqa: BLE001 - a failed read must not stop the watch
            events.log_line(f"stocks: could not read the window again: {error}")

    def check_once(self) -> list[Alert]:
        """Read the window again, then check prices (``check_prices``)."""
        self._rescan_logged()
        return self.check_prices()

    def check_prices(self) -> list[Alert]:
        settings = watch_settings()
        quotes = self.fetch(stock.symbol for stock in self.stocks)
        state = _load_state()
        alerts = check_alerts(
            [quotes[stock.symbol] for stock in self.stocks if stock.symbol in quotes],
            settings["threshold_percent"], state, settings["alert_mode"],
        )
        _store_state(state)
        from jiuwenswarm.desktop_events import preferences

        acted: list[Alert] = []
        shown = 0
        for direction, event in PRICE_EVENTS.items():
            group = [alert for alert in alerts if alert.direction == direction]
            if not group:
                continue
            moves = ", ".join(f"{alert.quote.name} {alert.quote.change_percent:+.2f}%" for alert in group)
            if not preferences.event_enabled(event):
                events.log_line(f"stocks: {event} is turned off in settings ({moves})")
                continue
            events.log_line(f"stocks: {event} {moves}")
            acted.extend(group)
            if self.show_alerts is not None:
                if shown and self.stopped.wait(ALERT_GAP_SECONDS):
                    break
                self.show_alerts(group, self.language, settings["threshold_percent"])
                shown += 1
            # Then the event's own hooks (and a prompt, if the user wrote one), with headlines.
            headlines = news_for((alert.quote.symbol for alert in group), self.news)
            self.fire(event, quotes_argument(self.language, [alert.quote for alert in group], headlines))
        return acted

    def run(self) -> None:
        if not self.wait_for_login():
            return
        if self.logged_in is not None:
            self.logged_in()  # the listener fires stock-app-opened now
        self.stocks = self.find_watchlist()
        if not self.stocks or self.stopped.is_set():
            return
        ensure_prompts()
        quotes = self.fetch(stock.symbol for stock in self.stocks)
        ordered = [quotes[stock.symbol] for stock in self.stocks if stock.symbol in quotes]
        if ordered:
            headlines = news_for((quote.symbol for quote in ordered), self.news)
            self.fire(SUMMARY_EVENT, quotes_argument(self.language, ordered, headlines))
        # The opening summary already covers today's moves; alerts start from here.
        state = _load_state()
        check_alerts(ordered, watch_settings()["threshold_percent"], state, watch_settings()["alert_mode"])
        _store_state(state)
        # Two clocks: the window is read every rescan_seconds (default 30), prices are
        # checked every interval_minutes (default 5).
        next_prices = time.monotonic() + watch_settings()["interval_minutes"] * 60
        while not self.stopped.wait(watch_settings()["rescan_seconds"]):
            self._rescan_logged()
            if time.monotonic() < next_prices:
                continue
            next_prices = time.monotonic() + watch_settings()["interval_minutes"] * 60
            try:
                self.check_prices()
            except OSError as error:
                events.log_line(f"stocks: quotes failed, retrying next time: {error}")
        events.log_line("stocks: watch stopped")
