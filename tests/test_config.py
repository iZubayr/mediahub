import os

import pytest
from pydantic import ValidationError

from app.config import Settings


def _base_env() -> dict[str, str]:
    return {
        "TELEGRAM_BOT_TOKEN": "test-token",
        "DATABASE_URL": "postgresql://user:pass@localhost/db",
        "PUBLIC_BASE_URL": "https://example.com",
        "TELEGRAM_WEBHOOK_SECRET": "0123456789abcdef",
    }


def test_admin_id_set_parses_comma_separated_ids(monkeypatch) -> None:
    for key, value in _base_env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ADMIN_IDS", "111, 222,333")
    settings = Settings()
    assert settings.admin_id_set == {111, 222, 333}


def test_admin_id_set_empty_by_default(monkeypatch) -> None:
    for key, value in _base_env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    settings = Settings()
    assert settings.admin_id_set == set()


def test_instagram_cookies_file_reads_from_environment(monkeypatch) -> None:
    for key, value in _base_env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("INSTAGRAM_COOKIES_FILE", "/srv/secrets/instagram-cookies.txt")

    settings = Settings()

    assert settings.instagram_cookies_file == "/srv/secrets/instagram-cookies.txt"


def test_story_cookie_auth_is_disabled_by_default(monkeypatch) -> None:
    monkeypatch.delenv("INSTAGRAM_STORY_COOKIES_ENABLED", raising=False)
    settings = Settings(_env_file=None, INSTAGRAM_COOKIES_FILE="unused-owner-session")
    assert settings.instagram_story_cookies_enabled is False


def test_story_cookie_auth_requires_explicit_opt_in(monkeypatch) -> None:
    monkeypatch.setenv("INSTAGRAM_STORY_COOKIES_ENABLED", "true")
    assert Settings(_env_file=None).instagram_story_cookies_enabled is True


def test_admin_id_set_ignores_malformed_and_out_of_range_ids():
    settings = Settings(ADMIN_IDS="111, --1, ², -222, 0, 9223372036854775808, ٣٣٣, 444")
    assert settings.admin_id_set == {111, 444}


@pytest.mark.parametrize("value", [0, -1, "nan", "inf", "-inf"])
def test_poll_interval_rejects_values_that_spin_or_disable_workers(value):
    with pytest.raises(ValidationError):
        Settings(POLL_INTERVAL_SECONDS=value)


@pytest.mark.parametrize("port", [0, -1, 65536])
def test_webhook_port_rejects_invalid_listener_configuration(port):
    with pytest.raises(ValidationError):
        Settings(WEBHOOK_PORT=port)
