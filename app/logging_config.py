import logging
from pathlib import Path
import sys

from yt_dlp.version import __version__ as yt_dlp_version

from .config import STREAM_CHUNK_SIZE

def current_rss_mb() -> float | None:
    """Linux resident memory of this Python process, not the hosting quota."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    except (OSError, ValueError):
        pass
    return None


def log_runtime_settings(settings) -> None:
    logging.getLogger(__name__).info(
        "runtime_settings delivery=stream disk_cache=False transcode=False yt_dlp=%s media_workers=%s update_workers=%s db_pool_min=%s db_pool_max=%s db_slow_query_ms=%s db_query_log_all=%s chunk_kib=%s recovery_seconds=%s python_rss_mb=%s",
        yt_dlp_version,
        settings.worker_concurrency, settings.webhook_update_workers,
        settings.effective_database_pool_min_size, settings.effective_database_pool_max_size,
        settings.database_slow_query_ms, settings.database_query_log_all,
        STREAM_CHUNK_SIZE // 1024,
        settings.stuck_job_timeout_seconds, current_rss_mb(),
    )


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
        force=True,
    )
    # INFO request logs contain signed Instagram media URLs. Keep errors,
    # but do not write private, temporary CDN access links into service logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
