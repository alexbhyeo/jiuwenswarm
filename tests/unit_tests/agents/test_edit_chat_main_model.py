"""The Director and Game Lab chats run on the main chat model only."""

from typing import Any

import httpx
import pytest

from jiuwenswarm.agents.harness.common.tools import edit_chat_tools as ect


def _entry(model: str, **overrides: Any) -> dict[str, Any]:
    client = {
        "api_key": f"{model}-key",
        "api_base": f"https://{model}.test/v1",
        "model_name": model,
        "client_provider": "OpenAI",
        "custom_headers": {"X-Team": "swarm"},
    }
    client.update(overrides)
    return {"model_client_config": client}


def _use_models(monkeypatch: pytest.MonkeyPatch, *entries: dict[str, Any]) -> None:
    monkeypatch.setattr(ect, "get_default_models", lambda: list(entries))


def _capture_requests(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def _reply(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        ect.httpx, "AsyncClient", lambda **_kwargs: real_client(transport=httpx.MockTransport(_reply))
    )
    return seen


@pytest.mark.asyncio
async def test_chat_uses_the_default_model_and_ignores_the_old_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDIT_CHAT_API_KEY", "old-key")
    monkeypatch.setenv("EDIT_CHAT_API_BASE", "https://old.test/v1")
    monkeypatch.setenv("EDIT_CHAT_MODEL_NAME", "old-model")
    _use_models(monkeypatch, _entry("first"), {**_entry("main"), "is_default": True})
    seen = _capture_requests(monkeypatch)

    message = await ect.call_edit_chat_completion([{"role": "user", "content": "hi"}])

    assert message["content"] == "ok"
    assert str(seen[0].url) == "https://main.test/v1/chat/completions"
    assert seen[0].headers["Authorization"] == "Bearer main-key"
    assert seen[0].headers["X-Team"] == "swarm"
    assert b'"main"' in seen[0].content


def test_first_model_is_used_when_none_is_marked_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_models(monkeypatch, _entry("first"), _entry("second"))
    assert ect._resolve_main_model_connection().model == "first"


@pytest.mark.parametrize(
    "entries",
    [
        [],
        [_entry("main", api_key="")],
        [_entry("main", client_provider="Anthropic")],
        [_entry("main", api_base="https://example.com/compatible-mode/v1")],
    ],
)
@pytest.mark.asyncio
async def test_unusable_main_model_is_reported(
    monkeypatch: pytest.MonkeyPatch, entries: list[dict[str, Any]]
) -> None:
    _use_models(monkeypatch, *entries)
    seen = _capture_requests(monkeypatch)

    assert ect.edit_chat_configured() is False
    message = await ect.call_edit_chat_completion([{"role": "user", "content": "hi"}])
    assert message["content"].startswith("[ERROR]:")
    assert seen == []
