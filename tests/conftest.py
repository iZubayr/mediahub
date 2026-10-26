import pytest
from unittest.mock import AsyncMock


@pytest.fixture(autouse=True)
def _isolate_audio_resource_admission(monkeypatch):
    # Business-flow tests must not depend on the pytest runner's ambient
    # RSS. Resource policy itself and low-memory rejection have explicit tests.
    for module in ("app.music", "app.full_music", "app.post_audio"):
        monkeypatch.setattr(module + ".audio_memory_available", lambda *args: True)
    monkeypatch.setattr("app.audio_resources.audio_memory_pressure", lambda: False)
    monkeypatch.setattr("app.full_music.audio_memory_pressure", lambda: False)
    monkeypatch.setattr("app.audio_resources.audio_reservation_available", lambda *args: True)


@pytest.fixture(autouse=True)
def _isolate_local_secrets(monkeypatch):
    from app.config import Settings

    # Tests must never read a developer's real bot/account credentials.
    monkeypatch.setitem(Settings.model_config, "env_file", None)


@pytest.fixture(autouse=True)
def _reset_force_sub_channel_cache():
    """Keep process-level, pool-scoped subscription caches isolated."""
    import app.force_sub as force_sub_module

    force_sub_module._cache_states.clear()
    yield
    force_sub_module._cache_states.clear()


@pytest.fixture(autouse=True)
def _reset_texts_cache():
    """Same reasoning as the force-sub cache above, applied to the
    editable-texts cache."""
    import app.texts as texts_module

    texts_module._cache_states.clear()
    yield
    texts_module._cache_states.clear()


@pytest.fixture(autouse=True)
def _reset_runtime_settings_cache():
    """Same reasoning as the force-sub cache above, applied to the
    editable rate-limits cache."""
    import app.runtime_settings as runtime_settings_module

    runtime_settings_module._cache_states.clear()
    yield
    runtime_settings_module._cache_states.clear()
