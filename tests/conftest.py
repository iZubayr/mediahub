import pytest
from unittest.mock import AsyncMock


@pytest.fixture(autouse=True)
def _default_dispatcher_audio_mode(monkeypatch):
    # Existing dispatcher tests use DB-free pools. Audio-specific tests
    # override this import; database session helpers are tested separately.
    monkeypatch.setattr("app.bot.get_audio_session", AsyncMock(return_value=None))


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
