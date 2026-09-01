import logging
from unittest.mock import MagicMock

from yt_dlp.version import __version__ as yt_dlp_version

from app.logging_config import log_runtime_settings


def test_runtime_settings_log_includes_yt_dlp_version(caplog) -> None:
    settings = MagicMock(
        worker_concurrency=1,
        webhook_update_workers=4,
        effective_database_pool_min_size=2,
        effective_database_pool_max_size=17,
        database_slow_query_ms=250.0,
        database_query_log_all=False,
        stuck_job_timeout_seconds=120,
    )

    with caplog.at_level(logging.INFO, logger="app.logging_config"):
        log_runtime_settings(settings)

    assert f"yt_dlp={yt_dlp_version}" in caplog.text
