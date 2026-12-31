"""Every setting the Web panel can save must also be sent back to it.

``config.set`` and ``config.get`` keep separate key maps because the Front
process must not import the handler module. A key missing from the read map
is saved correctly but shown as switched off and empty.
"""

import pytest

from jiuwenswarm.common.config_panel.config_set_handlers import CONFIG_SET_ENV_MAP
from jiuwenswarm.server.control import config_service

# Upstream does not return these model-dialog values yet.
_NOT_RETURNED_YET = {
    "audio_context_window_tokens",
    "video_context_window_tokens",
    "video_gen_context_window_tokens",
    "vision_context_window_tokens",
    "visual_gen_context_window_tokens",
}


def test_every_saved_setting_is_returned_to_the_panel() -> None:
    read_map = config_service._CONFIG_SET_ENV_MAP
    missing = set(CONFIG_SET_ENV_MAP) - set(read_map) - _NOT_RETURNED_YET
    assert missing == set()
    mismatched = {key for key, env in read_map.items() if CONFIG_SET_ENV_MAP.get(key, env) != env}
    assert mismatched == set()


@pytest.mark.parametrize("slot", ["tripo", "meshy"])
def test_panel_shows_saved_director_and_game_slots(monkeypatch: pytest.MonkeyPatch, slot: str) -> None:
    prefix = slot.upper()
    monkeypatch.setattr(
        config_service,
        "_browser_credential_environment",
        lambda: {f"{prefix}_API_KEY": "test-key", f"{prefix}_ENABLED": "true"},
    )
    panel = config_service.get_panel()
    assert panel[f"{slot}_api_key"] == "test-key"
    assert panel[f"{slot}_enabled"] == "true"
