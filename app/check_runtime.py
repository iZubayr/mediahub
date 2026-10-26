"""Offline stream configuration check; no media, subprocesses or network."""

from .config import STREAM_CHUNK_SIZE, Settings


def check_runtime(settings: Settings) -> bool:
    print("Updates: webhook; HTTP + inbox + media workers in one Python process")
    print("Delivery: stream (Instagram -> Telegram)")
    print("Ordinary media: disk cache disabled; transcoding disabled; system FFmpeg/ffprobe not required")
    print("Video audio: per-post button; no persistent audio mode; bounded temporary files removed after delivery")
    print("Audio optimization: compatible M4A packet copy, MP3 fallback; verified results/file_ids persist in PostgreSQL")
    print("Recognition: bounded prefix sample for large fast-start videos; complete-download fallback")
    print(f"Relay chunk: {STREAM_CHUNK_SIZE // 1024} KiB (not the total process RAM)")
    print(f"Media slots: {settings.worker_concurrency}; immediate execution, overflow queued; no idle queue polling")
    print(f"Shared heavy-audio slots: {settings.audio_concurrency}; accepted requests wait within bounded deadlines")
    print(f"Audio users: {settings.music_concurrency} running + {settings.music_queue_size} waiting; "
          f"audio download limit: {settings.music_downloads_per_minute}/minute/user; admin-editable without restart")
    print(f"Find music: {'enabled' if settings.music_enabled else 'disabled'}; free unofficial ShazamIO; "
          f"{settings.music_concurrency} slots; {settings.music_requests_per_minute}/minute/user; no API key")
    verification = "two Shazam identity checks" if settings.music_full_verify_identity else "metadata matching; no repeated Shazam checks"
    print(f"Full music: {'enabled' if settings.music_full_enabled else 'disabled'}; public YouTube; "
          f"{settings.music_full_concurrency} slots; {settings.music_full_max_duration_seconds}s / "
          f"{settings.music_full_max_size_mb} MiB; {verification}")
    print(f"Owner error notifications: {'enabled' if settings.error_notification_recipient is not None else 'disabled'}")
    story_auth = "admin-only" if settings.instagram_story_cookies_enabled else "disabled"
    print(f"Public story provider: {settings.anonymous_story_provider}; Instagram story cookie session: {story_auth}; Reel/post: anonymous")
    print(f"Webhook update workers: {settings.webhook_update_workers}")
    print(
        "Database pool: "
        f"min={settings.effective_database_pool_min_size}, "
        f"max={settings.effective_database_pool_max_size}"
    )
    print(f"Upload deadline including retries: {settings.upload_timeout_seconds}s per media")
    print(f"Interrupted-job detection: {settings.stuck_job_timeout_seconds}s without heartbeat; checks every 30s")
    if settings.stuck_job_timeout_seconds > 120:
        print("WARNING: set STUCK_JOB_TIMEOUT_SECONDS=120 to report interrupted jobs sooner.")
    available = True
    for error in settings.webhook_configuration_errors():
        print(f"FAIL: {error}")
        available = False
    for name, value in (("TELEGRAM_BOT_TOKEN", settings.telegram_bot_token), ("DATABASE_URL", settings.database_url)):
        if not value.strip():
            print(f"FAIL: {name} is not configured in .env.")
            available = False
    if available:
        print("OK: webhook + stream configuration. Network, credentials and phone playback were not tested.")
    return available


def main() -> None:
    try:
        settings = Settings()
    except ValueError:
        print("FAIL: settings could not be loaded. Check .env; no credentials were printed.")
        raise SystemExit(1)
    raise SystemExit(0 if check_runtime(settings) else 1)


if __name__ == "__main__":
    main()
