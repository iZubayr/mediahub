import logging
from pathlib import Path
import sys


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
        "runtime_settings workers=%s video_threads=%s low_memory=%s max_resolution=%s crf=%s recovery_seconds=%s python_rss_mb=%s",
        settings.worker_concurrency, settings.video_threads, settings.video_low_memory,
        settings.video_max_resolution, settings.video_crf, settings.stuck_job_timeout_seconds, current_rss_mb(),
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
