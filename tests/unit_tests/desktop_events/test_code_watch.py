# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from jiuwenswarm.desktop_events import cli, code_watch, events, gateway_route, macos, preferences
from jiuwenswarm.desktop_events.tracker import EventTracker

MODEL = ("https://api.deepseek.com/v1", "k", "deepseek-v4-flash")
TERMINAL = (0.2, 0.7, 0.8, 0.28)  # where the fake window's terminal is, fractions


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    monkeypatch.setattr(events, "get_profile_data_dir", lambda: root / "profile")
    monkeypatch.setattr(events, "get_logs_dir", lambda: root / "logs")
    monkeypatch.setattr(events, "get_user_workspace_dir", lambda: root)
    return root


def window(terminal_lines: int = 0, *, editor: int = 0, size: tuple[int, int] = (800, 500)) -> Image.Image:
    """A fake VS Code window: ``editor`` bars in the editor, ``terminal_lines`` bars of output
    in the terminal at ``TERMINAL``."""
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    width, height = size
    for row in range(editor):
        draw.rectangle((200, 20 + row * 12, 200 + 40 * (row % 7 + 1), 26 + row * 12), fill="black")
    top = int(TERMINAL[1] * height)
    for row in range(terminal_lines):
        draw.rectangle((int(0.21 * width), top + 6 + row * 10, int(0.21 * width) + 30 * (row % 9 + 2), top + 11 + row * 10), fill="black")
    return image


class Screen:
    """VS Code's windows, one frame per check, then the last frame again. A frame is an image
    (window 7 alone), ``{number: image}`` for several windows, or an error string from listing
    them."""

    def __init__(self, *frames) -> None:
        self.frames = list(frames)
        self.frame: dict = {}
        self.captured: list[int] = []

    def windows(self, pid: int) -> tuple[list[int], str | None]:
        current = self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]
        if isinstance(current, str):
            return [], current
        self.frame = current if isinstance(current, dict) else {7: current}
        return list(self.frame), None

    def capture(self, window: int, out: Path) -> str | None:
        self.captured.append(window)
        self.frame[window].save(out)
        return None


class Model:
    """The vision model: answers in turn, recording what it was asked."""

    def __init__(self, *answers: code_watch.Answer | Exception) -> None:
        self.answers = list(answers)
        self.asked: list[dict] = []

    def __call__(self, picture: bytes, model, *, whole: bool) -> code_watch.Answer:
        self.asked.append({"whole": whole, "size": Image.open(__import__("io").BytesIO(picture)).size})
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def failed(command: str = "python app.py", error: str = "ZeroDivisionError: division by zero",
           where: str = "app.py:3", terminal=(0.0, 0.0, 1.0, 1.0)) -> code_watch.Answer:
    return code_watch.Answer(terminal, code_watch.Run(command, True, error, where))


def ok(command: str = "python app.py", terminal=(0.0, 0.0, 1.0, 1.0)) -> code_watch.Answer:
    return code_watch.Answer(terminal, code_watch.Run(command, False))


FOUND = code_watch.Answer(TERMINAL, None)  # the whole window: the terminal's rough place


def _watcher(screen: Screen, model: Model, *, clock=None, enabled=lambda: True) -> tuple[code_watch.CodeWatcher, list]:
    shown: list = []
    watcher = code_watch.CodeWatcher(
        1584, "zh", enabled=enabled, model=lambda: MODEL, windows=screen.windows, capture=screen.capture, ask=model,
        show=lambda run, language, picture=b"": shown.append((run, language)), clock=clock or (lambda: 0.0),
    )
    return watcher, shown


def test_vs_code_opening_and_closing_are_events_and_an_open_editor_counts_at_start() -> None:
    tracker = EventTracker()
    assert tracker.code_app(False, "zh") == []
    assert tracker.code_app(True, "zh") == [("code-app-opened", "zh")]
    assert tracker.code_app(True, "zh") == []
    assert tracker.code_app(False, "zh") == [("code-app-closed", "zh")]
    assert EventTracker().code_app(True, "en") == [("code-app-opened", "en")]
    both = EventTracker()
    assert both.watched_app(True, "zh") == [("stock-app-opened", "zh")]
    assert both.code_app(True, "zh") == [("code-app-opened", "zh")]


def test_the_terminal_is_found_in_the_whole_window_and_a_failure_on_it_pops_up(data_root: Path) -> None:
    screen = Screen(window(4))
    # The rough place is widened (raised, and down to the status bar); asked about that part
    # alone, the model narrows its sides, while its top and bottom stay.
    model = Model(FOUND, failed(terminal=(0.1, 0.5, 0.8, 0.5)))
    watcher, shown = _watcher(screen, model)
    # The terminal already shows a failure (run just before the check looked): it pops up.
    assert watcher.check_once() == "failed"
    assert watcher.box == pytest.approx((0.28, 0.62, 0.64, 0.36)) and len(shown) == 1
    # The whole window went to the model, then the widened part of it; the capture asks for
    # the whole window.
    assert model.asked == [{"whole": True, "size": (800, 500)}, {"whole": False, "size": (640, 180)}]
    assert screen.captured == [7]
    # Nothing changed since: no more model calls, no second popup.
    assert watcher.check_once() == "same" and len(model.asked) == 2 and len(shown) == 1


def test_a_failed_run_pops_up_once_the_terminal_stops_changing(data_root: Path) -> None:
    screen = Screen(window(2), window(5), window(7), window(7), window(7))
    model = Model(FOUND, ok(), failed())
    watcher, shown = _watcher(screen, model)
    assert watcher.check_once() == "start"
    assert watcher.check_once() == "changed"  # output arriving
    assert watcher.check_once() == "changed"
    assert watcher.check_once() == "failed"  # the same for one check: the run ended
    run, language = shown[0]
    assert (run.command, run.error, run.where, language) == ("python app.py", "ZeroDivisionError: division by zero", "app.py:3", "zh")
    # Only the terminal's part went to the model.
    assert model.asked[2] == {"whole": False, "size": (640, 180)}  # the terminal, widened
    assert watcher.check_once() == "same" and len(shown) == 1


def test_typing_in_the_editor_outside_the_terminal_is_not_a_change(data_root: Path) -> None:
    screen = Screen(window(3), window(3, editor=4), window(3, editor=9))
    model = Model(FOUND, ok())
    watcher, _shown = _watcher(screen, model)
    assert [watcher.check_once() for _ in range(3)] == ["start", "same", "same"]
    assert len(model.asked) == 2


def test_the_same_failure_pops_up_again_only_for_a_new_run(data_root: Path) -> None:
    # One line more (typing at the prompt, 1 of 14 lines) is not a new run; three more are.
    screen = Screen(window(2), window(6), window(6), window(7), window(7), window(10), window(10))
    model = Model(FOUND, ok(), failed())
    watcher, shown = _watcher(screen, model)
    assert [watcher.check_once() for _ in range(3)] == ["start", "changed", "failed"]
    assert [watcher.check_once() for _ in range(2)] == ["changed", "same-failure"]
    assert [watcher.check_once() for _ in range(2)] == ["changed", "failed"]
    assert len(shown) == 2


def test_a_failure_already_on_screen_pops_up_and_again_when_run_again(data_root: Path) -> None:
    # The terminal already shows the failure when found: shown. Running the script again adds
    # its output (four lines), a new run of it: shown again.
    screen = Screen(window(4), window(8), window(8))
    model = Model(FOUND, failed(), failed())
    watcher, shown = _watcher(screen, model)
    assert [watcher.check_once() for _ in range(3)] == ["failed", "changed", "failed"]
    assert len(shown) == 2


def test_rows_changed_counts_the_rows_that_differ() -> None:
    def thumb(lines: int):
        return code_watch.thumbnail(code_watch.crop(window(lines), TERMINAL))

    assert code_watch.rows_changed(thumb(6), thumb(6)) == 0
    assert 0 < code_watch.rows_changed(thumb(6), thumb(7)) < code_watch.NEW_RUN_ROWS
    assert code_watch.rows_changed(thumb(6), thumb(9)) >= code_watch.NEW_RUN_ROWS
    assert code_watch.rows_changed(None, thumb(6)) == 1.0


def test_a_run_that_ends_well_clears_the_failure(data_root: Path) -> None:
    screen = Screen(window(2), window(6), window(6), window(8), window(8), window(10), window(10))
    model = Model(FOUND, ok(), failed(), ok(), failed())
    watcher, shown = _watcher(screen, model)
    outcomes = [watcher.check_once() for _ in range(7)]
    assert outcomes == ["start", "changed", "failed", "changed", "ok", "changed", "failed"]
    assert len(shown) == 2


def test_a_different_failure_pops_up_even_with_little_change(data_root: Path) -> None:
    screen = Screen(window(2), window(6), window(6), window(8), window(8))
    model = Model(FOUND, ok(), failed(), failed(error="NameError: name 'x' is not defined"))
    watcher, shown = _watcher(screen, model)
    assert [watcher.check_once() for _ in range(5)] == ["start", "changed", "failed", "changed", "failed"]
    assert [run.error for run, _ in shown][-1] == "NameError: name 'x' is not defined"


def test_no_terminal_is_searched_for_again_every_interval_while_the_window_changes(data_root: Path) -> None:
    now = [0.0]
    screen = Screen(window(0, editor=2), window(0, editor=2), window(0, editor=5), window(0, editor=5), window(0, editor=5))
    model = Model(code_watch.Answer(None, None))
    watcher, _shown = _watcher(screen, model, clock=lambda: now[0])
    assert watcher.check_once() == "no-terminal" and len(model.asked) == 1
    now[0] = 40.0  # past the 30 s interval, but the window has not changed
    assert watcher.check_once() == "no-terminal" and len(model.asked) == 1
    now[0] = 50.0  # changed, and 50 s after the last search: looked at again
    assert watcher.check_once() == "no-terminal" and len(model.asked) == 2
    now[0] = 60.0  # unchanged, and only 10 s after that search
    assert watcher.check_once() == "no-terminal" and len(model.asked) == 2
    # Unchanged since, but the model may have missed it: looked at again after three intervals.
    now[0] = 130.0
    assert watcher.check_once() == "no-terminal" and len(model.asked) == 2
    now[0] = 141.0
    assert watcher.check_once() == "no-terminal" and len(model.asked) == 3
    log = (data_root / "logs" / "desktop_events" / "events.log").read_text(encoding="utf-8")
    assert log.count("looked for the terminal in the window; none found") == 3


def test_a_terminal_that_moved_away_is_searched_for_again(data_root: Path) -> None:
    screen = Screen(window(2), window(6), window(6), window(6))
    model = Model(FOUND, ok(), code_watch.Answer(None, None), FOUND, failed())
    watcher, shown = _watcher(screen, model)
    assert [watcher.check_once() for _ in range(3)] == ["start", "changed", "no-terminal"]
    assert watcher.box is None
    # Found again: a failure there not shown before pops up (only a window's first sight is old output).
    assert watcher.check_once() == "failed"
    assert [asked["whole"] for asked in model.asked[-2:]] == [True, False] and len(shown) == 1


def test_a_failed_model_call_waits_an_interval(data_root: Path) -> None:
    now = [0.0]
    screen = Screen(window(2), window(6), window(6), window(6), window(6))
    model = Model(FOUND, ok(), RuntimeError("timeout"), failed())
    watcher, shown = _watcher(screen, model, clock=lambda: now[0])
    assert [watcher.check_once() for _ in range(3)] == ["start", "changed", "waiting"]
    now[0] = 10.0
    assert watcher.check_once() == "waiting" and len(model.asked) == 3
    now[0] = 31.0
    assert watcher.check_once() == "failed" and len(shown) == 1


def test_every_window_is_checked_each_time_with_its_own_terminal(data_root: Path) -> None:
    # Window 1 (terminal at TERMINAL) and window 2 (terminal at the top, the one the user moved
    # to): a run in window 1 is still seen.
    def top(lines: int) -> Image.Image:
        image = Image.new("RGB", (800, 500), "white")
        draw = ImageDraw.Draw(image)
        for row in range(lines):
            draw.rectangle((20, 10 + row * 10, 60 + 30 * row, 15 + row * 10), fill="black")
        return image

    screen = Screen({2: top(3), 1: window(2)}, {2: top(3), 1: window(6)}, {2: top(3), 1: window(6)})
    model = Model(code_watch.Answer((0.0, 0.0, 1.0, 0.2), None), ok(), FOUND, ok(), failed())
    watcher, shown = _watcher(screen, model)
    assert watcher.check_once() == "start" and len(model.asked) == 4
    assert watcher._views[2].box == pytest.approx(code_watch.widen((0.0, 0.0, 1.0, 0.2)))
    assert watcher._views[1].box == pytest.approx(code_watch.widen(TERMINAL))
    assert watcher.check_once() == "changed"  # window 1's output arriving; window 2 the same
    assert watcher.check_once() == "failed" and len(shown) == 1 and len(model.asked) == 5
    assert screen.captured == [2, 1, 2, 1, 2, 1]
    assert watcher.check_once() == "same" and len(model.asked) == 5
    log = (data_root / "logs" / "desktop_events" / "events.log").read_text(encoding="utf-8")
    assert "code: window 1: the terminal is changing" in log and "code: window 2: the terminal has not changed" in log


def test_a_resized_window_has_its_terminal_found_again_without_repeating_the_failure(data_root: Path) -> None:
    big = (1000, 625)
    screen = Screen(window(2), window(6), window(6), window(6, size=big), window(6, size=big),
                    window(9, size=big), window(9, size=big))
    model = Model(FOUND, ok(), failed(), FOUND, failed(), failed(error="NameError: name 'x' is not defined"))
    watcher, shown = _watcher(screen, model)
    assert [watcher.check_once() for _ in range(3)] == ["start", "changed", "failed"] and len(shown) == 1
    # Resized: searched again at once (whole window, then the part); the failure shown stays shown.
    assert watcher.check_once() == "start" and len(shown) == 1
    assert [asked["whole"] for asked in model.asked[-2:]] == [True, False]
    assert watcher.view.size == big
    assert watcher.check_once() == "same"
    log = (data_root / "logs" / "desktop_events" / "events.log").read_text(encoding="utf-8")
    assert "the window changed size ((800, 500) to (1000, 625)); finding the terminal again" in log
    # A run that failed differently: shown as usual at the new size.
    assert [watcher.check_once() for _ in range(2)] == ["changed", "failed"] and len(shown) == 2


def test_a_different_failure_found_again_after_a_resize_pops_up(data_root: Path) -> None:
    big = (1000, 625)
    screen = Screen(window(2), window(6), window(6), window(8, size=big))
    model = Model(FOUND, ok(), failed(), FOUND, failed(error="KeyError: 'id'"))
    watcher, shown = _watcher(screen, model)
    assert [watcher.check_once() for _ in range(3)] == ["start", "changed", "failed"]
    # Resized while a new run failed: the search itself finds a failure not shown yet.
    assert watcher.check_once() == "failed" and [run.error for run, _ in shown][-1] == "KeyError: 'id'"


def test_the_switch_the_model_and_permission(data_root: Path) -> None:
    watcher, _ = _watcher(Screen(window(2)), Model(ok()), enabled=lambda: False)
    assert watcher.check_once() == "off"
    watcher, _ = _watcher(Screen("screen recording not allowed"), Model(ok()))
    assert watcher.check_once() == "no-permission"
    watcher, _ = _watcher(Screen({}), Model(ok()))
    assert watcher.check_once() == "no window on screen"
    watcher, _ = _watcher(Screen("OCR helper failed: timeout"), Model(ok()))
    assert watcher.check_once() == "OCR helper failed: timeout"
    screen = Screen(window(2))
    no_model = code_watch.CodeWatcher(1, "zh", model=lambda: None, windows=screen.windows, capture=screen.capture,
                                      ask=Model(ok()))
    assert no_model.check_once() == "no-model"


def test_the_terminal_is_raised_by_the_margin_within_the_window() -> None:
    # A bottom panel: raised, and taken down to just above the status bar.
    assert code_watch.widen((0.2, 0.69, 0.56, 0.26)) == pytest.approx((0.2, 0.61, 0.56, 0.355))
    assert code_watch.widen((0.2, 0.73, 0.56, 0.25)) == pytest.approx((0.2, 0.65, 0.56, 0.33))
    # Not a bottom panel (a terminal in the editor area): only raised, never above the window.
    assert code_watch.widen((0.0, 0.02, 1.0, 0.5)) == pytest.approx((0.0, 0.0, 1.0, 0.52))


def test_the_top_is_the_panels_own_edge_above_the_models_guess() -> None:
    # A dark window: the editor (grey 19), a 1 px panel border, the tab row (32), then the
    # terminal (26) with lines of text in it.
    image = Image.new("L", (400, 400), 19)
    draw = ImageDraw.Draw(image)
    draw.line((0, 240, 399, 240), fill=37)
    draw.rectangle((0, 241, 399, 255), fill=32)
    draw.rectangle((0, 256, 399, 399), fill=26)
    for row in range(5):
        draw.rectangle((100, 262 + row * 16, 100 + 40 * (row + 1), 270 + row * 16), fill=200)
    window = image.convert("RGB")
    box = (0.2, 0.6, 0.6, 0.4)
    # The model put the top at 0.8, among the text: the nearest edge above is the terminal's own top.
    assert code_watch.panel_edge(window, box, 0.8) == pytest.approx(256 / 400)
    # The background under a line of text is no edge; nor is anything farther than the search.
    assert code_watch.panel_edge(window, box, 0.95) is None
    assert code_watch.panel_edge(Image.new("RGB", (400, 400), "white"), box, 0.8) is None


def test_a_place_within_a_part_is_a_place_in_the_window() -> None:
    assert code_watch.within((0.2, 0.6, 0.8, 0.4), (0.0, 0.5, 1.0, 0.5)) == pytest.approx((0.2, 0.8, 0.8, 0.2))
    assert code_watch.within((0.2, 0.6, 0.8, 0.4), None) is None


def test_the_rough_place_is_kept_when_the_closer_look_sees_no_terminal(data_root: Path) -> None:
    # Seen alone, a terminal showing only a prompt can look like empty space to the model.
    model = Model(failed(terminal=TERMINAL), code_watch.Answer(None, None))
    watcher, shown = _watcher(Screen(window(2)), model)
    assert watcher.check_once() == "failed" and watcher.box == pytest.approx(code_watch.widen(TERMINAL))
    # The whole window's answer is used then: its failure is shown.
    assert watcher.view.shown == ("python app.py", "ZeroDivisionError: division by zero") and len(shown) == 1


def test_the_reply_is_read_strictly() -> None:
    answer = code_watch.parse_answer(
        '```json\n{"terminal": [0.2, 0.7, 0.9, 0.5], "last_run": {"command": " python  app.py ", '
        '"failed": true, "error": "ZeroDivisionError: division by zero", "where": "app.py:3"}}\n```'
    )
    # Clamped to the picture.
    assert answer.terminal == (0.2, 0.7, pytest.approx(0.8), pytest.approx(0.3))
    assert answer.run == code_watch.Run("python app.py", True, "ZeroDivisionError: division by zero", "app.py:3")
    # Only a literal true is a failure; a box too small, or no command, is nothing.
    vague = code_watch.parse_answer('{"terminal": [0.1, 0.1, 0.01, 0.5], "last_run": {"command": "ls", "failed": "yes"}}')
    assert vague.terminal is None and vague.run.failed is False
    assert code_watch.parse_answer('{"terminal": null, "last_run": {"command": ""}}') == code_watch.Answer(None, None)
    with pytest.raises(ValueError):
        code_watch.parse_answer("sorry, I cannot see a terminal")


def test_the_model_gets_one_picture_and_the_right_words(monkeypatch) -> None:
    import openai

    sent = []

    class Reply:
        def __init__(self, content):
            self.choices = [type("C", (), {"message": type("M", (), {"content": content})()})()]

    class Client:
        def __init__(self, **kwargs):
            self.chat = type("Chat", (), {"completions": self})()

        def create(self, model, messages, **kwargs):
            sent.append((model, messages, kwargs))
            return Reply('{"terminal": [0, 0, 1, 1], "last_run": null}')

    monkeypatch.setattr(openai, "OpenAI", Client)
    assert code_watch.ask_model(b"now", MODEL, whole=True) == code_watch.Answer((0.0, 0.0, 1.0, 1.0), None)
    model, messages, kwargs = sent[0]
    content = messages[0]["content"]
    assert model == "deepseek-v4-flash" and kwargs["response_format"] == {"type": "json_object"}
    assert len(content) == 2 and "screenshot of a Visual Studio Code window" in content[0]["text"]
    assert "Do not explain the error or suggest a fix" in content[0]["text"]
    assert content[1]["image_url"]["url"] == "data:image/png;base64,bm93"
    code_watch.ask_model(b"now", MODEL, whole=False)
    content = sent[1][1][0]["content"]
    assert len(content) == 2 and "cut where its terminal panel was" in content[0]["text"]


def test_the_vision_model_comes_first_then_the_default_chat_model(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        "models:\n"
        "  vision:\n    model_client_config: {api_base: '${VISION_API_BASE}', api_key: '${VISION_API_KEY}', "
        "model_name: '${VISION_MODEL_NAME}'}\n"
        "  defaults:\n"
        "    - model_client_config: {api_base: https://other/v1, api_key: x, model_name: other}\n"
        "    - model_client_config: {api_base: https://api.deepseek.com/v1, api_key: '${DS_KEY}', "
        "model_name: '${DS_MODEL:-deepseek-v4-flash}'}\n      is_default: true\n"
    )
    (tmp_path / ".env").write_text("DS_KEY=secret\nVISION_API_BASE=''\n")
    monkeypatch.setattr(events, "get_config_file", lambda: config)
    for name in ("DS_MODEL", "DS_KEY", "VISION_API_BASE", "VISION_API_KEY", "VISION_MODEL_NAME"):
        monkeypatch.delenv(name, raising=False)
    assert code_watch.vision_model() == ("https://api.deepseek.com/v1", "secret", "deepseek-v4-flash")
    (tmp_path / ".env").write_text("DS_KEY=secret\nVISION_API_BASE=https://v/v1\nVISION_API_KEY=vk\nVISION_MODEL_NAME=eyes\n")
    assert code_watch.vision_model() == ("https://v/v1", "vk", "eyes")
    (tmp_path / ".env").write_text("")
    assert code_watch.vision_model() is None


def test_the_popup_shows_the_command_the_error_and_where(data_root: Path, monkeypatch) -> None:
    popups = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kwargs: popups.append((title, body, kwargs)) or True)
    assert macos.show_run_failed("python app.py", "ZeroDivisionError: division by zero", "app.py:3", "zh") is True
    title, body, kwargs = popups[0]
    assert title == "运行出错了"
    assert body.split("\n") == [
        "刚才在 VS Code 终端里运行的命令出错：", "命令：python app.py",
        "错误：ZeroDivisionError: division by zero", "位置：app.py:3", "需要我帮你分析这个错误吗？",
    ]
    # 要 analyses, 不用 ignores.
    assert kwargs["actions"] == [("要", "run:code-analyse:zh"), ("不用", "run:code-ignore:zh")]
    assert kwargs["seconds"] == macos.CODE_ALERT_SECONDS
    macos.show_run_failed("npm test", "", "", "en")
    assert popups[1][0] == "Your run failed"
    assert popups[1][1].split("\n")[1:] == ["Command: npm test", "Want me to help analyse this error?"]
    assert popups[1][2]["actions"] == [("Yes", "run:code-analyse:en"), ("No thanks", "run:code-ignore:en")]
    # The user's own words from the settings page lead the popup.
    preferences.apply({"notifications": {"code_error": {"text": {"zh": {"title": "跑挂了", "body": "看看终端："}}}}})
    macos.show_run_failed("python app.py", "E", "", "zh")
    assert popups[2][0] == "跑挂了" and popups[2][1].startswith("看看终端：\n")
    # Turned off: no popup.
    preferences.apply({"notifications": {"code_error": {"enabled": False}}})
    assert macos.show_run_failed("python app.py", "E", "", "zh") is False and len(popups) == 3


def test_report_logs_the_failure_shows_the_bee_and_keeps_it_for_the_analysis(data_root: Path, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(macos, "show_run_failed", lambda *args: calls.append(args) or True)
    monkeypatch.setattr(sys, "platform", "darwin")
    run = code_watch.Run("python app.py", True, "KeyError: 'id'", "/Users/me/proj/app.py:9")
    assert code_watch.report(run, "en", b"PNG") is True
    # The popup names the file only; the full path is kept for the analysis.
    assert calls == [("python app.py", "KeyError: 'id'", "app.py:9", "en")]
    details, image = code_watch.failure_paths()
    assert json.loads(details.read_text(encoding="utf-8"))["where"] == "/Users/me/proj/app.py:9"
    assert image.read_bytes() == b"PNG" and oct(image.stat().st_mode & 0o777) == "0o600"
    log = (data_root / "logs" / "desktop_events" / "events.log").read_text(encoding="utf-8")
    assert "code: run failed: python app.py | KeyError: 'id' | /Users/me/proj/app.py:9" in log
    assert "code: the bee showed the failure" in log


def test_the_code_around_the_error_is_read_from_its_file(tmp_path: Path) -> None:
    source = tmp_path / "divide.py"
    source.write_text("\n".join(f"line {n}" for n in range(1, 41)), encoding="utf-8")
    around = code_watch.source_around(f"{source}:20").splitlines()
    assert around[0] == "5: line 5" and around[-1] == "35: line 35" and "20: line 20" in around
    assert code_watch.source_around(f"{source}:2:7").splitlines()[0] == "1: line 1"  # with a column
    # Not a full path, no such file, or no line: nothing.
    assert code_watch.source_around("divide.py:3") == ""
    assert code_watch.source_around(f"{tmp_path}/none.py:3") == ""
    assert code_watch.source_around(str(source)) == ""
    assert code_watch.short_where("/Users/me/proj/app.py:9") == "app.py:9" and code_watch.short_where("app.py:9") == "app.py:9"


def test_yes_analyses_the_kept_failure_with_code_to_paste(data_root: Path, tmp_path: Path, monkeypatch) -> None:
    import openai

    sent = []

    class Reply:
        def __init__(self, content):
            self.choices = [type("C", (), {"message": type("M", (), {"content": content})()})()]

    reply = json.dumps({"cause": "values 为空列表，len 为 0", "fixes": [
        {"change": "divide.py 第 3 行：空列表时返回 0", "code": "```python\n    if not values:\n        return 0\n    return total / len(values)\n```"},
        {"change": "调用处传入非空列表", "code": ""},
    ]}, ensure_ascii=False)

    class Client:
        def __init__(self, **kwargs):
            self.chat = type("Chat", (), {"completions": self})()

        def create(self, model, messages, **kwargs):
            sent.append((model, messages, kwargs))
            return Reply(reply)

    monkeypatch.setattr(openai, "OpenAI", Client)
    source = tmp_path / "divide.py"
    source.write_text("def average(values):\n    total = sum(values)\n    return total / len(values)\n", encoding="utf-8")
    code_watch.keep_failure(code_watch.Run("python3 divide.py", True, "ZeroDivisionError: division by zero",
                                           f"{source}:3"), b"PNG")
    analysis = code_watch.analyse_failure("zh", MODEL)
    # The code is kept as written, its indentation too, without the Markdown fence.
    assert analysis == {"cause": "values 为空列表，len 为 0", "where": f"{source}:3", "fixes": [
        {"change": "divide.py 第 3 行：空列表时返回 0", "code": "    if not values:\n        return 0\n    return total / len(values)"},
        {"change": "调用处传入非空列表", "code": ""},
    ]}
    assert code_watch.saved_analysis() == analysis  # for 复制
    model, messages, kwargs = sent[0]
    text, picture = messages[0]["content"]
    assert model == "deepseek-v4-flash" and kwargs["response_format"] == {"type": "json_object"}
    assert "ZeroDivisionError: division by zero" in text["text"] and "3:     return total / len(values)" in text["text"]
    assert "copy and paste" in text["text"] and "Simplified Chinese" in text["text"]
    assert picture["image_url"]["url"] == "data:image/png;base64,UE5H"
    # Used once: the kept failure is deleted, so a second 要 has nothing to analyse.
    assert not any(path.exists() for path in code_watch.failure_paths())
    assert code_watch.analyse_failure("zh", MODEL) is None and len(sent) == 1
    # A failed call: nothing to show (the popup says so), and nothing kept.
    code_watch.keep_failure(code_watch.Run("npm test", True, "Error: x", ""), b"")
    monkeypatch.setattr(Client, "create", lambda self, model, messages, **kwargs: Reply("sorry"))
    assert code_watch.analyse_failure("en", MODEL) is None
    assert not any(path.exists() for path in code_watch.failure_paths())


ANALYSIS = {"cause": "values 为空", "where": "/p/divide.py:3", "fixes": [
    {"change": "第 3 行：空列表时返回 0", "code": "    if not values:\n        return 0"},
    {"change": "调用处传入非空列表", "code": ""},
    {"change": "第 3 行：用 max", "code": "    return total / max(len(values), 1)"},
]}


def test_the_analysis_bee_shows_each_fix_with_its_code_and_a_copy_button(data_root: Path, monkeypatch) -> None:
    popups = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: popups.append((title, body, kw)) or True)
    assert macos.show_code_analysis(ANALYSIS, "zh") is True
    title, body, kw = popups[0]
    assert title == "错误分析" and body == "原因：values 为空"
    # A copy button for each fix that has code, placed under that fix's code (its index).
    assert kw["actions"] == [("复制修改 1", "run:code-copy:1:zh"), ("复制修改 3", "run:code-copy:3:zh")]
    assert kw["code"] == [("修改 1：第 3 行：空列表时返回 0", "    if not values:\n        return 0", 0),
                          ("修改 2：调用处传入非空列表", "", None),
                          ("修改 3：第 3 行：用 max", "    return total / max(len(values), 1)", 1)]
    # The page keeps the code as written, lets it be selected, and puts each button under its
    # code, inside the card, not in the row at the foot.
    page = macos.mascot_page("t", "原因：x", actions=[("复制修改 1", "run:code-copy:1:zh")],
                             code=[("修改 1：y", "    if a < b:\n        return 0", 0)], wrap=True, items=True)
    assert '<pre class="code">    if a &lt; b:\n        return 0</pre>' in page
    assert '<div class="inline-actions"><button class="action agent" data-index="0">复制修改 1</button></div>' in page
    assert page.count('data-index="0"') == 1
    template = (Path(macos.__file__).parent / "assets" / "mascot_popup.html").read_text(encoding="utf-8")
    assert "white-space: pre" in template and "user-select: text" in template
    # Nothing found: says so.
    macos.show_code_analysis(None, "en")
    assert popups[-1][1] == "I couldn't analyse it this time. Please try again later."


def test_copy_puts_the_fix_on_the_clipboard_and_the_bee_stays_closed(data_root: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    popups, copied = [], []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: popups.append((title, body, kw)) or True)
    monkeypatch.setattr(macos, "copy_text", lambda text: copied.append(text) or True)
    path = code_watch.analysis_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ANALYSIS, ensure_ascii=False), encoding="utf-8")
    assert cli.main(["code-copy", "3:zh"]) == 0
    assert copied == ["    return total / max(len(values), 1)"]
    # The button closed the bee; nothing shows it again.
    assert popups == []
    log = (data_root / "logs" / "desktop_events" / "events.log").read_text(encoding="utf-8")
    assert "code: fix 3 copied to the clipboard" in log
    # Another fix from the same analysis can still be copied later.
    assert cli.main(["code-copy", "1"]) == 0 and copied[-1] == "    if not values:\n        return 0"
    # A fix without code, or no such fix: nothing copied.
    assert cli.main(["code-copy", "2:zh"]) == 1 and cli.main(["code-copy", "9"]) == 1 and len(copied) == 2


def test_the_bee_buttons_run_analyse_or_ignore(data_root: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    popups = []
    monkeypatch.setattr(macos, "show_mascot_notification", lambda title, body, **kw: popups.append((title, body, kw)) or True)
    monkeypatch.setattr(code_watch, "analyse_failure", lambda language: ANALYSIS)
    assert cli.main(["code-analyse", "zh"]) == 0
    # First "analysing", then the result.
    assert popups[0][0] == "正在分析" and popups[1][0] == "错误分析"
    assert popups[1][1] == "原因：values 为空" and len(popups[1][2]["code"]) == 3
    monkeypatch.setattr(code_watch, "analyse_failure", lambda language: None)
    cli.main(["code-analyse", "en"])
    assert popups[-1][1] == "I couldn't analyse it this time. Please try again later."
    # 不用: nothing shown, the kept failure deleted.
    code_watch.keep_failure(code_watch.Run("python app.py", True, "E", ""), b"PNG")
    count = len(popups)
    assert cli.main(["code-ignore", "zh"]) == 0 and len(popups) == count
    assert not any(path.exists() for path in code_watch.failure_paths())
    log = (data_root / "logs" / "desktop_events" / "events.log").read_text(encoding="utf-8")
    assert "code: analysis declined" in log
    script = (Path(macos.__file__).parent / "assets" / "mascot_popup.js").read_text(encoding="utf-8")
    assert "'code-analyse'" in script and "'code-ignore'" in script and "'code-copy'" in script


def test_the_agent_can_no_longer_run_code_alert(capsys) -> None:
    own = f"{shlex.quote(sys.executable)} -m jiuwenswarm.desktop_events"
    assert not gateway_route.is_allowed_command(f'{own} code-alert --language zh --line "x"')
    with pytest.raises(SystemExit):
        cli.main(["code-alert", "--line", "x"])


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
    preferences.apply({"events": {"code-watch": False}})
    listener._emit([("code-app-opened", "zh")])
    assert len(started) == 1 and spawned == ["code-app-opened", "code-app-closed"]


def test_switching_the_check_on_while_vs_code_is_open_starts_it(monkeypatch, data_root: Path) -> None:
    import threading

    started = []

    class FakeWatcher:
        def __init__(self, pid, language, **kwargs):
            started.append(pid)

        def start(self):
            return self

        def stop(self):
            pass

    monkeypatch.setattr(code_watch, "CodeWatcher", FakeWatcher)
    monkeypatch.setattr(events, "notification_language", lambda: "zh")
    from jiuwenswarm.desktop_events import stocks

    monkeypatch.setattr(stocks, "app_executable", lambda app: "Electron")
    monkeypatch.setattr(stocks, "app_pid", lambda app, executable: 1584)
    listener = object.__new__(macos.Listener)
    listener.spawn = lambda e, a: None
    listener.tracker, listener._lock, listener._app_executables = EventTracker(), threading.Lock(), {}
    listener._code_pid, listener._code_watcher = None, None
    listener._stock_watcher, listener._stock_opened = None, False
    # Off when the listener saw VS Code open (as after a restart): no watch.
    preferences.apply({"events": {"code-watch": False}})
    listener._check_code_app()
    listener._check_code_app()
    assert started == []
    # Switched on on the settings page: the next check starts it, once.
    preferences.apply({"events": {"code-watch": True}})
    listener._check_code_app()
    listener._check_code_app()
    assert started == [1584]
    log = (data_root / "logs" / "desktop_events" / "events.log").read_text(encoding="utf-8")
    assert "the code check was switched on while VS Code is open" in log


def test_the_interval_is_a_setting(data_root: Path, capsys) -> None:
    assert code_watch.watch_settings()["interval_seconds"] == 30
    assert cli.main(["code", "interval", "10"]) == 0
    assert code_watch.watch_settings()["interval_seconds"] == 10
    assert "every 10 seconds" in capsys.readouterr().out
    assert cli.main(["code", "interval", "5"]) == 2 and cli.main(["code", "interval"]) == 2
    assert code_watch.watch_settings()["interval_seconds"] == 10


def test_the_watch_checks_every_few_seconds_and_asks_for_permission_once(data_root: Path, monkeypatch) -> None:
    waits, asked = [], []
    watcher = code_watch.CodeWatcher(
        1, "zh", model=lambda: MODEL, windows=Screen("screen recording not allowed").windows, ask=Model(ok()),
        no_permission=lambda language: asked.append(language),
    )

    def wait(seconds):
        waits.append(seconds)
        return len(waits) >= 3

    monkeypatch.setattr(watcher.stopped, "wait", wait)
    watcher.run()
    assert waits == [code_watch.QUICK_CHECK_SECONDS] * 3 and asked == ["zh"]
