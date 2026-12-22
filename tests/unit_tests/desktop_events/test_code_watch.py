# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import shlex
import sys
from pathlib import Path

import pytest

from jiuwenswarm.desktop_events import cli, code_watch, events, gateway_route, macos, preferences, stock_ocr
from jiuwenswarm.desktop_events.tracker import EventTracker

CODE = [
    "def total(items):",
    "result = 0",
    "for item in itemz:",
    "result += item.price",
    "return result",
]


def window(code: list[str], *, start: int = 1, chat: list[str] = (), jitter: str = "") -> stock_ocr.WindowText:
    """A VS Code window as the OCR helper reads it: tabs, a file tree, the line-number gutter
    with the code beside it, a chat panel on the right and the status bar."""
    boxes = [("main.py", 0.30, 0.04), ("EXPLORER", 0.02, 0.04), ("src", 0.02, 0.08)]
    for row, line in enumerate(code):
        y = 0.10 + row * 0.015
        boxes += [(str(start + row), 0.26, y), (line, 0.30, y)]
    boxes += [(text + jitter, 0.72, 0.10 + row * 0.02) for row, text in enumerate(chat)]
    boxes += [("Ln 3, Col 1" + jitter, 0.63, 0.98), ("UTF-8", 0.70, 0.98)]
    return stock_ocr.WindowText(lines=[text for text, _x, _y in boxes], permission=True, boxes=boxes)


CHAT = ["Thinking...", "Bash Run the tests", "Done: 12 passed", "Read cart.py", "Edit cart.py"]


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    monkeypatch.setattr(events, "get_profile_data_dir", lambda: root / "profile")
    monkeypatch.setattr(events, "get_logs_dir", lambda: root / "logs")
    monkeypatch.setattr(events, "get_user_workspace_dir", lambda: root)
    return root


class Window:
    """Returns each reading in turn, then the last one again."""

    def __init__(self, *readings: stock_ocr.WindowText) -> None:
        self.readings = list(readings)

    def __call__(self, pid: int) -> stock_ocr.WindowText:
        return self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]


def _watcher(*readings: stock_ocr.WindowText, enabled=lambda: True,
             review_at_start: bool = False) -> tuple[code_watch.CodeWatcher, list]:
    """A watch already past its start (``review_at_start`` False), unless asked otherwise."""
    fired: list = []
    watcher = code_watch.CodeWatcher(
        1584, "zh", read_window=Window(*readings), fire=lambda e, a: fired.append((e, a)), enabled=enabled,
        review_at_start=review_at_start, digest=lambda boxes: "", model=lambda: None,  # the agent's text review
    )
    return watcher, fired


def test_the_first_code_after_vs_code_starts_is_reviewed_at_once(data_root: Path) -> None:
    # No editor yet while VS Code loads; then the first code is reviewed straight away.
    loading = stock_ocr.WindowText(lines=["Welcome"], permission=True, boxes=[("Welcome", 0.4, 0.3)])
    watcher, fired = _watcher(loading, window(CODE), window(CODE + ["print(total([]))"]), window(CODE + ["print(total([]))"]),
                              review_at_start=True)
    assert [watcher.check_once() for _ in range(4)] == ["no-editor", "reviewed", "changed", "reviewed"]
    assert len(fired) == 2
    # The listener's watch reviews at start by default.
    assert code_watch.CodeWatcher(1, "zh", read_window=Window(loading))._review_now is True


def test_vs_code_opening_and_closing_are_events_and_an_open_editor_counts_at_start() -> None:
    tracker = EventTracker()
    assert tracker.code_app(False, "zh") == []
    assert tracker.code_app(True, "zh") == [("code-app-opened", "zh")]
    assert tracker.code_app(True, "zh") == []
    assert tracker.code_app(False, "zh") == [("code-app-closed", "zh")]
    assert EventTracker().code_app(True, "en") == [("code-app-opened", "en")]
    # Separate from the stock watch's app.
    both = EventTracker()
    assert both.watched_app(True, "zh") == [("stock-app-opened", "zh")]
    assert both.code_app(True, "zh") == [("code-app-opened", "zh")]


def test_only_the_editor_is_read_with_its_line_numbers() -> None:
    lines = code_watch.editor_lines(window(CODE, start=40, chat=CHAT).boxes)
    assert lines == [f"{40 + row}: {line}" for row, line in enumerate(CODE)]
    # A diff view has two gutters: the right one numbers the code; a row whose number was not
    # read is numbered by its height.
    boxes = window(CODE, start=10).boxes + [(str(n), 0.24, 0.10 + i * 0.015) for i, n in enumerate(range(7, 12))]
    boxes.append(("continued", 0.30, 0.10 + 5 * 0.015))
    assert code_watch.editor_lines(boxes)[0] == "10: def total(items):" and code_watch.editor_lines(boxes)[-1] == "15: continued"
    # No line numbers on screen (a settings page): nothing to review.
    assert code_watch.editor_lines([("Settings", 0.3, 0.1), ("Font size", 0.3, 0.2)]) == []


def test_rows_are_numbered_by_height_and_keep_their_indentation() -> None:
    # As read from the real window: most line numbers dropped, the breadcrumb above, the
    # panel tabs below, indentation only in where each row starts.
    boxes = [
        ("test_script.py 6, U X", 0.513, 0.043), ("jiuwenswarm › desktop_events › test_script.py", 0.247, 0.067),
        ("X=1", 0.273, 0.088), ("y = 2", 0.273, 0.100), ("if (x+y = 3):", 0.273, 0.131),
        ('print("The sum of x and y is 3.")', 0.288, 0.145), ('z = "4"', 0.288, 0.160), ("+ У", 0.318, 0.162),
        ("if (z =", 0.288, 0.176), ("6)", 0.317, 0.176), ('print("The value of z is 6.")', 0.288, 0.185),
        ('print(int("one") + 1)', 0.288, 0.221), ("11", 0.253, 0.238), ('if z = "y":', 0.273, 0.252),
        ("12", 0.253, 0.255), ("13", 0.253, 0.269), ("print(z=y)", 0.273, 0.269),
        ("PROBLEMS", 0.247, 0.738), ("TERMINAL", 0.407, 0.738), ("$ python test_script.py", 0.25, 0.76),
    ]
    assert code_watch.editor_lines(boxes) == [
        "1: X=1", "2: y = 2", "4: if (x+y = 3):", '5:     print("The sum of x and y is 3.")',
        '6:     z = "4" + У', "7:     if (z = 6)", '8:     print("The value of z is 6.")',
        '10:     print(int("one") + 1)', '12: if z = "y":', "13: print(z=y)",
    ]
    # Look-alike letters and full-width punctuation reach the agent as plain ASCII.
    assert code_watch.review_argument("en", ['6:     z = "4" + У（']) == 'en 6:     z = "4" + Y('


def test_code_is_reviewed_once_it_stops_changing_and_only_once(data_root: Path) -> None:
    typing = window(CODE[:-1] + ["retu"], chat=CHAT)
    paused = window(CODE, chat=CHAT)
    # The chat and status bar keep changing, and OCR reads the code slightly differently: still paused.
    paused_again = window([line.replace("(", "（") for line in CODE], chat=["Contemplating...", *CHAT[1:]], jitter="!")
    watcher, fired = _watcher(typing, paused, paused_again, paused, window(CODE + ["print(total([]))"]))
    assert watcher.check_once() == "changed"  # first sight
    assert watcher.check_once() == "changed"  # still typing
    assert watcher.check_once() == "reviewed"  # about the same for one whole interval: paused
    assert watcher.check_once() == "same"  # never reviewed twice
    assert watcher.check_once() == "changed"  # a new line
    assert [event for event, _ in fired] == ["code-review"]
    language, text = fired[0][1].split(" ", 1)
    # The code as it read when it settled, with line numbers; no chat, file tree or status bar.
    assert language == "zh" and text.splitlines() == [f"{row + 1}: {line}" for row, line in enumerate(CODE)]
    prompt = events.prompt_path("code-review").read_text(encoding="utf-8")
    assert f"{sys.executable} -m jiuwenswarm.desktop_events code-alert" in prompt
    assert "code-alert --language <code> --none" in prompt and "OCR" in prompt


def test_little_text_permission_and_the_switch(data_root: Path) -> None:
    watcher, fired = _watcher(stock_ocr.WindowText(lines=["Welcome", "Open Folder"], permission=True,
                                                   boxes=[("Welcome", 0.4, 0.3), ("Open Folder", 0.4, 0.4)]))
    assert watcher.check_once() == "no-editor"
    watcher, _ = _watcher(window(CODE[:3]))
    assert watcher.check_once() == "little"
    watcher, _ = _watcher(stock_ocr.WindowText(error="screen recording not allowed"))
    assert watcher.check_once() == "no-permission"
    watcher, _ = _watcher(window(CODE), enabled=lambda: False)
    assert watcher.check_once() == "off" and watcher.check_once() == "off"
    assert fired == []


def test_secrets_are_masked_before_the_review(data_root: Path) -> None:
    secret = window(CODE + ['OPENAI_API_KEY = "sk-proj-abcdefghijklmnop1234"',
                            "password: hunter2222", "token = get_token(user)"])
    watcher, fired = _watcher(secret)
    watcher.check_once()
    assert watcher.check_once() == "reviewed"
    text = fired[0][1]
    assert "sk-proj" not in text and "hunter2222" not in text
    assert 'OPENAI_API_KEY = "***' in text and "password: ***" in text
    assert "token = get_token(user)" in text  # ordinary code is left alone
    assert code_watch.mask_secrets("ghp_abcdefghijklmnopqrst") == "***"


def test_code_alert_shows_the_errors_with_the_users_text(data_root: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    shown = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: shown.append((title, body, kw)) or True)
    assert cli.main(["code-alert", "--language", "zh", "--line", "total()：itemz 未定义，应为 items"]) == 0
    title, body, kw = shown[-1]
    assert title == "代码里好像有错误" and body.splitlines() == ["我在 VS Code 里看到：", "total()：itemz 未定义，应为 items"]
    assert kw["wrap"] is True and kw["spaced"] is True  # an empty line's gap between suggestions
    page = macos.mascot_page("t", "lead\n第 4 行：a\n第 7 行：b", wrap=True, spaced=True)
    assert page.count('class="row wrap spaced"') == 2 and '<div class="lead">lead</div>' in page
    preferences.apply({"notifications": {"code_error": {"enabled": True, "text": {"en": {"title": "Bug!"}}}}})
    code_watch.save_alert_state(file="other.py")  # another file: a first alert again
    cli.main(["code-alert", "--language", "en", "--line", "total(): itemz is undefined"])
    assert shown[-1][0] == "Bug!" and shown[-1][1].startswith("I spotted in VS Code:")
    preferences.apply({"notifications": {"code_error": {"enabled": False}}})
    assert cli.main(["code-alert", "--line", "x"]) == 0 and len(shown) == 2
    assert "turned off" in capsys.readouterr().out
    assert cli.main(["code-alert"]) == 1


def test_after_a_fix_the_remaining_errors_then_all_fixed(data_root: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    shown = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: shown.append((title, body)) or True)
    code_watch.save_alert_state(file="desktop_events › test_script.py", errors_in=None)
    # Nothing found and nothing reported before: no popup.
    assert cli.main(["code-alert", "--language", "zh", "--none"]) == 0 and shown == []
    cli.main(["code-alert", "--language", "zh", "--line", "第 4 行：应为 ==", "--line", "第 7 行：缺冒号"])
    assert shown[-1][1].splitlines()[0] == "我在 VS Code 里看到："
    # The user fixed line 4: the next review lists what is left.
    cli.main(["code-alert", "--language", "zh", "--line", "第 7 行：缺冒号"])
    assert shown[-1][1].splitlines() == ["还有这些错误：", "第 7 行：缺冒号"]
    # All fixed: said once, then quiet.
    cli.main(["code-alert", "--language", "zh", "--none"])
    assert shown[-1] == ("都改好了", "之前提醒的错误都修复了，我没有再发现问题。")
    count = len(shown)
    cli.main(["code-alert", "--language", "zh", "--none"])
    assert len(shown) == count
    # Errors in one file, then another file with none: not "fixed".
    cli.main(["code-alert", "--language", "zh", "--line", "第 1 行：x"])
    code_watch.save_alert_state(file="desktop_events › cart.py")
    cli.main(["code-alert", "--language", "zh", "--none"])
    assert len(shown) == count + 1


def test_any_change_is_reviewed_again_and_going_back_counts_too(data_root: Path) -> None:
    fixed = [line.replace("itemz", "items") for line in CODE]
    watcher, fired = _watcher(window(CODE), window(CODE), window(fixed), window(fixed), window(CODE), window(CODE),
                              window(CODE))
    assert [watcher.check_once() for _ in range(7)] == [
        "changed", "reviewed", "changed", "reviewed", "changed", "reviewed", "same"]
    # One character fixed is a new review; so is going back (the agent's answer is not kept).
    assert len(fired) == 3


def test_a_fix_hides_the_popup_and_is_reviewed_within_two_quick_checks(data_root: Path) -> None:
    fixed = [line.replace("itemz", "items") for line in CODE]
    calls, shown, dismissed = [], [], []
    current = [CODE]

    def review(image, language, model):
        calls.append(1)
        return ["第 3 行：itemz 未定义"] if current[0] == CODE else []

    watcher = code_watch.CodeWatcher(
        1584, "zh", read_window=lambda pid: window(current[0]), fire=lambda e, a: None,
        digest=lambda boxes: "", model=lambda: ("b", "k", "m"), review=review,
        capture=lambda pid, image, area: image.write_bytes(b"png") and None,
        show=lambda lines, language: shown.append(lines), dismiss=lambda: dismissed.append(1),
    )

    def check():
        outcome = watcher.check_once()
        if watcher.thread_review is not None:
            watcher.thread_review.join(5)
        return outcome

    assert check() == "reviewed" and shown == [["第 3 行：itemz 未定义"]]  # at once when VS Code starts
    assert check() == "same" and len(calls) == 1  # unchanged and not yet due: no new screenshot
    current[0] = fixed
    assert check() == "changed" and dismissed == [1]  # edited: the popup goes at once
    assert check() == "reviewed" and shown[-1] == []  # the same for one quick check: reviewed
    assert check() == "same"
    watcher._reviewed_at -= 1000  # interval_seconds later, unchanged code is reviewed again
    assert check() == "reviewed" and len(calls) == 3
    watcher.reviewing.set()
    watcher._reviewed_at -= 1000
    assert watcher.check_once() == "busy" and len(calls) == 3  # one review at a time


def test_an_answer_about_code_edited_meanwhile_is_dropped(data_root: Path) -> None:
    shown = []
    watcher = code_watch.CodeWatcher(
        1584, "zh", read_window=Window(window(CODE)), fire=lambda e, a: None, digest=lambda boxes: "",
        model=lambda: ("b", "k", "m"), capture=lambda pid, image, area: image.write_bytes(b"png") and None,
        review=lambda *args: ["第 3 行：itemz 未定义"], show=lambda lines, language: shown.append(lines),
    )
    watcher._seen = "the code as it is now"
    watcher._review_screenshot((0.2, 0.1, 0.5, 0.5), ("b", "k", "m"), ["1: x"], "older code")
    assert shown == [] and watcher._reviewed_code is None and watcher._reviewed_at == 0.0

def test_the_agent_may_run_code_alert_but_not_more() -> None:
    own = f"{shlex.quote(sys.executable)} -m jiuwenswarm.desktop_events"
    assert gateway_route.is_allowed_command(f'{own} code-alert --language zh --line "total()：itemz 未定义"')
    assert not gateway_route.is_allowed_command(f"{own} code-alert --line x; rm -rf ~")


def test_the_listener_starts_and_stops_the_code_watch(monkeypatch, data_root: Path) -> None:
    started, stopped = [], []

    class FakeWatcher:
        def __init__(self, pid, language, **kwargs):
            started.append((pid, kwargs["enabled"]()))

        def start(self):
            return self

        def stop(self):
            stopped.append(1)

    monkeypatch.setattr(code_watch, "CodeWatcher", FakeWatcher)
    listener = object.__new__(macos.Listener)
    spawned = []
    listener.spawn = lambda e, a: spawned.append(e)
    listener._code_pid, listener._code_watcher = 1584, None
    listener._stock_watcher, listener._stock_opened = None, False
    listener._emit([("code-app-opened", "zh")])
    assert started == [(1584, True)] and spawned == ["code-app-opened"]
    listener._emit([("code-app-closed", "zh")])
    assert stopped == [1] and listener._code_watcher is None and spawned[-1] == "code-app-closed"
    # Turned off on the settings page: no watch, no hooks.
    preferences.apply({"events": {"code-watch": False}})
    listener._emit([("code-app-opened", "zh")])
    assert len(started) == 1 and spawned == ["code-app-opened", "code-app-closed"]


def test_the_interval_is_a_setting(data_root: Path, capsys) -> None:
    assert code_watch.watch_settings()["interval_seconds"] == 30
    assert cli.main(["code", "interval", "10"]) == 0
    assert code_watch.watch_settings()["interval_seconds"] == 10
    assert "every 10 seconds" in capsys.readouterr().out
    assert cli.main(["code", "interval", "5"]) == 2 and cli.main(["code", "interval"]) == 2
    assert code_watch.watch_settings()["interval_seconds"] == 10


def test_the_screenshot_of_the_editor_goes_to_the_vision_model(data_root: Path) -> None:
    captured, shown = [], []

    def capture(pid, image, area):
        captured.append(area)
        image.write_bytes(b"png")
        return None

    def review(image, language, model):
        assert image.read_bytes() == b"png" and model == ("https://api.deepseek.com/v1", "key", "deepseek-v4-flash")
        return ["第 3 行：itemz 未定义，应为 items"]

    watcher = code_watch.CodeWatcher(
        1584, "zh", read_window=Window(window(CODE)), fire=lambda e, a: shown.append(("fired", e)),
        review_at_start=True, digest=lambda boxes: "", capture=capture, review=review,
        model=lambda: ("https://api.deepseek.com/v1", "key", "deepseek-v4-flash"),
        show=lambda lines, language: shown.append((lines, language)),
    )
    assert watcher.check_once() == "reviewed"
    watcher.reviewing.wait(0)  # the review runs in the background
    for _ in range(100):
        if shown:
            break
        import time; time.sleep(0.01)
    assert shown == [(["第 3 行：itemz 未定义，应为 items"], "zh")]
    left, top, width, height = captured[0]
    assert left < 0.26 < left + width and 0 < width < 1 and 0 < height < 1  # the gutter and the code only
    # An unreadable answer is asked once more; a failure skips the round (no text review:
    # the recognised text reads == as =), and the next check tries again.
    answers = iter([ValueError("no JSON"), ["第 1 行：x"]])

    def flaky(image, language, model):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    retried = code_watch.CodeWatcher(
        1584, "zh", read_window=Window(window(CODE)), fire=lambda e, a: shown.append(("fired", e)),
        digest=lambda boxes: "", capture=capture, model=lambda: ("b", "k", "m"), review=flaky,
        show=lambda lines, language: shown.append((lines, language)),
    )
    retried._review_screenshot((0.2, 0.1, 0.5, 0.5), ("b", "k", "m"), ["1: x"])
    assert shown[-1] == (["第 1 行：x"], "zh")
    failing = code_watch.CodeWatcher(
        1584, "zh", read_window=Window(window(CODE)), fire=lambda e, a: shown.append(("fired", e)),
        digest=lambda boxes: "", capture=capture, model=lambda: ("b", "k", "m"),
        review=lambda *args: (_ for _ in ()).throw(RuntimeError("no images")), show=lambda *args: None,
    )
    count = len(shown)
    failing._review_screenshot((0.2, 0.1, 0.5, 0.5), ("b", "k", "m"), ["1: x"])
    assert len(shown) == count and not failing.reviewing.is_set()


def test_a_saved_change_counts_even_when_the_screen_reads_the_same(data_root: Path) -> None:
    digests = iter(["a", "a", "b", "b"])
    watcher = code_watch.CodeWatcher(
        1584, "zh", read_window=Window(window(CODE)), fire=lambda e, a: None, review_at_start=False,
        digest=lambda boxes: next(digests), model=lambda: None,
    )
    assert [watcher.check_once() for _ in range(4)] == ["changed", "reviewed", "changed", "reviewed"]


def test_the_breadcrumb_names_the_file_in_vs_codes_folders(tmp_path: Path) -> None:
    root = tmp_path / "jiuwenswarm"
    (root / "jiuwenswarm" / "desktop_events").mkdir(parents=True)
    script = root / "jiuwenswarm" / "desktop_events" / "test_script.py"
    script.write_text("x = 1\n")
    found = code_watch.locate("jiuwenswarm › desktop_events › & test_script.py › ...", [tmp_path / "other", root])
    assert found == script
    assert code_watch.locate("desktop_events › test_script.py › total", [root / "jiuwenswarm"]) == script
    assert code_watch.locate("Settings", [root]) is None
    boxes = [("jiuwenswarm › desktop_events › test_script.py", 0.25, 0.07)]
    first = code_watch.saved_digest(boxes, [root])
    script.write_text("x == 1\n")
    assert first and code_watch.saved_digest(boxes, [root]) not in ("", first)


def test_the_vision_model_is_the_default_chat_model(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        "models:\n  defaults:\n"
        "    - model_client_config: {api_base: https://other/v1, api_key: x, model_name: other}\n"
        "    - model_client_config: {api_base: https://api.deepseek.com/v1, api_key: '${DS_KEY}', "
        "model_name: '${DS_MODEL:-deepseek-v4-flash}'}\n      is_default: true\n"
    )
    (tmp_path / ".env").write_text("DS_KEY=secret\n")
    monkeypatch.setattr(events, "get_config_file", lambda: config)
    monkeypatch.delenv("DS_MODEL", raising=False)
    assert code_watch.vision_model() == ("https://api.deepseek.com/v1", "secret", "deepseek-v4-flash")
    (tmp_path / ".env").write_text("")
    monkeypatch.delenv("DS_KEY", raising=False)
    assert code_watch.vision_model() is None  # no key: the text review


def test_the_vision_reply_becomes_popup_lines(tmp_path: Path, monkeypatch) -> None:
    import openai

    sent = []

    class Reply:
        def __init__(self, content):
            self.choices = [type("C", (), {"message": type("M", (), {"content": content})()})()]

    class Client:
        def __init__(self, **kwargs):
            sent.append(kwargs)
            self.chat = type("Chat", (), {"completions": self})()

        def create(self, model, messages, **kwargs):
            sent.append((model, messages))
            assert kwargs.get("response_format") == {"type": "json_object"}
            return Reply('```json\n{"errors": [{"line": 4, "message": "条件误用 =，应改为 =="}, '
                         '{"line": 13, "message": "print 缺少缩进"}]}\n```')

    monkeypatch.setattr(openai, "OpenAI", Client)
    image = tmp_path / "editor.png"
    image.write_bytes(b"\x89PNG")
    lines = code_watch.review_image(image, "zh", ("https://api.deepseek.com/v1", "k", "deepseek-v4-flash"))
    assert lines == ["第 4 行：条件误用 =，应改为 ==", "第 13 行：print 缺少缩进"]
    model, messages = sent[1]
    content = messages[0]["content"]
    assert model == "deepseek-v4-flash" and content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "Simplified Chinese" in content[0]["text"] and '{"errors": []}' in content[0]["text"]
    monkeypatch.setattr(Client, "create", lambda self, model, messages, **kwargs: Reply('{"errors": []}'))
    assert code_watch.review_image(image, "en", ("b", "k", "m")) == []
    monkeypatch.setattr(Client, "create", lambda self, model, messages, **kwargs: Reply("sorry"))
    with pytest.raises(ValueError):
        code_watch.review_image(image, "en", ("b", "k", "m"))


def test_errors_left_are_shown_again_at_every_check_until_fixed(data_root: Path) -> None:
    reminded = []
    watcher = code_watch.CodeWatcher(
        1584, "zh", read_window=Window(window(CODE, chat=CHAT)), fire=lambda e, a: None, review_at_start=False,
        digest=lambda boxes: "", model=lambda: None, reminder=lambda lines, language: reminded.append(lines),
    )
    assert watcher.check_once() == "changed"
    # A review found two errors in this file (as code-alert or the vision review records them).
    code_watch.save_alert_state(file=watcher._file)
    code_watch.record_alert(["第 3 行：itemz 未定义", "第 5 行：缺少 return"])
    assert watcher.remind_once() and watcher.remind_once()  # every check, no new review
    assert reminded == [["第 3 行：itemz 未定义", "第 5 行：缺少 return"]] * 2
    # Not while a review is out, and no longer once it finds nothing left.
    watcher.reviewing.set()
    assert not watcher.remind_once()
    watcher.reviewing.clear()
    code_watch.record_alert([])
    assert not watcher.remind_once() and len(reminded) == 2
    # Errors in another file are not reminded here.
    code_watch.save_alert_state(file="desktop_events › other.py")
    code_watch.record_alert(["第 1 行：x"])
    assert not watcher.remind_once()


def test_the_file_is_known_by_its_path_even_when_the_breadcrumb_reads_in_pieces(tmp_path: Path) -> None:
    root = tmp_path / "jiuwenswarm"
    (root / "jiuwenswarm" / "desktop_events").mkdir(parents=True)
    script = root / "jiuwenswarm" / "desktop_events" / "test_script.py"
    script.write_text("x = 1\n")
    whole = [("jiuwenswarm › desktop_events › & test_script.py › ...", 0.25, 0.070)]
    pieces = [("jiuwenswarm > desktop_events ›", 0.25, 0.071), ("@ test_script.py", 0.36, 0.070), ("x = 1", 0.3, 0.2)]
    assert code_watch.editor_file(pieces) == "jiuwenswarm › desktop_events › @ test_script.py"
    assert code_watch.file_key(whole, [root]) == code_watch.file_key(pieces, [root]) == str(script)


def test_the_fullest_breadcrumb_match_wins_across_folders(tmp_path: Path) -> None:
    demo = tmp_path / "demo_code"
    demo.mkdir()
    (demo / "test_script.py").write_text("x = 1\n")
    repo = tmp_path / "jiuwenswarm"
    (repo / "jiuwenswarm" / "desktop_events").mkdir(parents=True)
    deep = repo / "jiuwenswarm" / "desktop_events" / "test_script.py"
    deep.write_text("y = 2\n")
    crumb = "jiuwenswarm › desktop_events › test_script.py › ..."
    assert code_watch.locate(crumb, [demo, repo]) == deep
    assert code_watch.locate("test_script.py › ...", [demo, repo]) == demo / "test_script.py"


def test_after_the_first_review_the_watch_checks_quickly(data_root: Path, monkeypatch) -> None:
    waits = []
    watcher = code_watch.CodeWatcher(
        1584, "zh", read_window=Window(window(CODE)), fire=lambda e, a: None, digest=lambda boxes: "",
        model=lambda: ("b", "k", "m"), capture=lambda pid, image, area: image.write_bytes(b"png") and None,
        review=lambda *args: [], show=lambda *args: None, reminder=lambda *args: reminded.append(1),
    )
    reminded = []
    code_watch.save_alert_state(file="")
    code_watch.record_alert(["第 3 行：itemz 未定义"])  # errors left from an earlier review

    class Stop:
        def __init__(self):
            self.calls = 0

        def is_set(self):
            return self.calls >= 3

        def set(self):
            pass

        def wait(self, seconds):
            waits.append(seconds)
            self.calls += 1
            if watcher.thread_review is not None:
                watcher.thread_review.join(5)
            return self.calls >= 3

    watcher.stopped = Stop()
    code_watch.set_interval(20)
    watcher.run()
    assert reminded == []  # no reminders with the screenshot review: they could show fixed errors
    # Quick local checks every 5 s once the first review has run (the 3 s startup polling ends).
    assert waits == [code_watch.QUICK_CHECK_SECONDS] * 3
