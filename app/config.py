from functools import lru_cache
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


STREAM_CHUNK_SIZE = 64 * 1024


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")

    # Standard PostgreSQL connection for the durable queues and application
    # data. Supports AlwaysData PostgreSQL, Docker, and compatible providers.
    database_url: str = Field(default="", alias="DATABASE_URL")

    public_base_url: str = Field(default="", alias="PUBLIC_BASE_URL")
    webhook_path: str = Field(default="/telegram/webhook", alias="WEBHOOK_PATH")
    telegram_webhook_secret: str = Field(default="", alias="TELEGRAM_WEBHOOK_SECRET")
    webhook_host: str = Field(default="0.0.0.0", alias="WEBHOOK_HOST")
    webhook_port: int = Field(default=8080, ge=1, le=65535, alias="WEBHOOK_PORT")
    webhook_max_connections: int = Field(default=2, ge=1, le=20, alias="WEBHOOK_MAX_CONNECTIONS")
    webhook_update_workers: int = Field(default=4, ge=1, le=8, alias="WEBHOOK_UPDATE_WORKERS")
    webhook_max_pending_updates: int = Field(default=500, ge=1, le=5000, alias="WEBHOOK_MAX_PENDING_UPDATES")
    webhook_max_body_bytes: int = Field(default=262144, ge=4096, le=1048576, alias="WEBHOOK_MAX_BODY_BYTES")

    max_queue_size: int = Field(default=500, alias="MAX_QUEUE_SIZE")
    worker_concurrency: int = Field(default=10, ge=1, le=16, alias="WORKER_CONCURRENCY")
    audio_concurrency: int = Field(default=1, ge=1, le=4, alias="AUDIO_CONCURRENCY")
    music_enabled: bool = Field(default=True, alias="MUSIC_ENABLED")
    music_concurrency: int = Field(default=1, ge=1, le=4, alias="MUSIC_CONCURRENCY")
    music_timeout_seconds: int = Field(default=60, ge=5, le=180, alias="MUSIC_TIMEOUT_SECONDS")
    music_requests_per_minute: int = Field(default=3, ge=1, le=10, alias="MUSIC_REQUESTS_PER_MINUTE")
    music_downloads_per_minute: int = Field(default=3, ge=1, le=30, alias="MUSIC_DOWNLOADS_PER_MINUTE")
    music_queue_size: int = Field(default=10, ge=0, le=100, alias="MUSIC_QUEUE_SIZE")
    music_cache_ttl_seconds: int = Field(default=86400, ge=0, le=604800, alias="MUSIC_CACHE_TTL_SECONDS")
    music_max_cache_entries: int = Field(default=128, ge=1, le=512, alias="MUSIC_MAX_CACHE_ENTRIES")
    music_full_enabled: bool = Field(default=True, alias="MUSIC_FULL_ENABLED")
    music_full_verify_identity: bool = Field(default=False, alias="MUSIC_FULL_VERIFY_IDENTITY")
    music_full_concurrency: int = Field(default=1, ge=1, le=4, alias="MUSIC_FULL_CONCURRENCY")
    music_full_timeout_seconds: int = Field(default=180, ge=30, le=300, alias="MUSIC_FULL_TIMEOUT_SECONDS")
    music_full_max_duration_seconds: int = Field(default=600, ge=60, le=1200, alias="MUSIC_FULL_MAX_DURATION_SECONDS")
    music_full_max_size_mb: int = Field(default=24, ge=1, le=48, alias="MUSIC_FULL_MAX_SIZE_MB")
    music_full_cache_ttl_seconds: int = Field(default=86400, ge=0, le=604800, alias="MUSIC_FULL_CACHE_TTL_SECONDS")
    error_notify_chat_id: int | None = Field(default=None, alias="ERROR_NOTIFY_CHAT_ID")
    # Zero derives the pool ceiling from every source of concurrent database
    # work. Set a positive value only when the database plan imposes a lower
    # hard client limit; too small a value moves the queue inside asyncpg.
    database_pool_max_size: int = Field(default=0, ge=0, le=100, alias="DATABASE_POOL_MAX_SIZE")
    database_pool_min_size: int = Field(default=2, ge=1, le=20, alias="DATABASE_POOL_MIN_SIZE")
    database_pool_wait_log_ms: float = Field(default=25, ge=0, alias="DATABASE_POOL_WAIT_LOG_MS")
    database_slow_query_ms: float = Field(default=250, ge=0, alias="DATABASE_SLOW_QUERY_MS")
    # Full query timing is useful during a short profiling window, but idle
    # polling alone can otherwise produce hundreds of thousands of INFO lines
    # per day. Slow and failed queries are always logged regardless.
    database_query_log_all: bool = Field(default=False, alias="DATABASE_QUERY_LOG_ALL")
    # How long a worker sleeps between polls when the queue is empty. Since
    # Postgres has no native BRPOPLPUSH-style blocking pop, workers poll on
    # an interval instead of blocking on Redis.
    poll_interval_seconds: float = Field(default=1.5, gt=0, allow_inf_nan=False, alias="POLL_INTERVAL_SECONDS")
    # Missing heartbeats mark a job interrupted. The next worker reports
    # failure rather than repeating an uncertain Telegram upload.
    stuck_job_timeout_seconds: int = Field(default=120, ge=60, alias="STUCK_JOB_TIMEOUT_SECONDS")

    requests_per_minute: int = Field(default=10, alias="REQUESTS_PER_MINUTE")
    # Compatibility for legacy admission clients; the production scheduler
    # uses global slots and overflow capacity, with no per-user task cap.
    max_active_jobs_per_user: int = Field(default=2, alias="MAX_ACTIVE_JOBS_PER_USER")
    daily_download_limit: int = Field(default=100, alias="DAILY_DOWNLOAD_LIMIT")

    max_media_size_mb: int = Field(default=50, ge=1, le=50, alias="MAX_MEDIA_SIZE_MB")
    download_timeout_seconds: int = Field(default=120, ge=1, alias="DOWNLOAD_TIMEOUT_SECONDS")
    upload_timeout_seconds: int = Field(default=180, ge=1, alias="UPLOAD_TIMEOUT_SECONDS")
    retry_attempts: int = Field(default=2, ge=0, le=5, alias="RETRY_ATTEMPTS")
    # Per-post audio copies compatible M4A packets or extracts MP3, then
    # removes both files. Ordinary video/photo requests still relay bytes.
    temp_dir: str = Field(default="/tmp/mediahub", alias="TEMP_DIR")
    # ``bundled`` uses the small project-local binary shipped by
    # imageio-ffmpeg.  An explicit executable path remains available for an
    # administrator who deliberately wants to use the host's FFmpeg.
    ffmpeg_binary: str = Field(default="bundled", alias="FFMPEG_BINARY")
    ffprobe_binary: str = Field(default="ffprobe", alias="FFPROBE_BINARY")
    video_processing_timeout_seconds: int = Field(default=180, ge=1, alias="VIDEO_PROCESSING_TIMEOUT_SECONDS")
    video_max_resolution: int = Field(default=1080, ge=480, le=1080, alias="VIDEO_MAX_RESOLUTION")
    video_crf: int = Field(default=18, ge=14, le=28, alias="VIDEO_CRF")
    video_preset: Literal["veryfast", "faster", "fast", "medium"] = Field(default="fast", alias="VIDEO_PRESET")
    video_threads: int = Field(default=1, ge=1, le=4, alias="VIDEO_THREADS")
    video_low_memory: bool = Field(default=True, alias="VIDEO_LOW_MEMORY")

    # Opt-in for validated, public, single MP4 relays only.
    stream_first: bool = Field(default=False, alias="INSTAGRAM_STREAM_FIRST")
    # Legacy admin story access is disabled by default. Public media never
    # receives owner cookies, even when story access is explicitly enabled.
    instagram_cookies_file: str = Field(default="", alias="INSTAGRAM_COOKIES_FILE")
    instagram_story_cookies_enabled: bool = Field(default=False, alias="INSTAGRAM_STORY_COOKIES_ENABLED")
    # Opt-in independent recovery only after public extraction confirms that
    # every available rendition is muted. The public shortcode is shared.
    instagram_audio_recovery_provider: Literal["disabled", "instagramfix"] = Field(
        default="disabled", alias="INSTAGRAM_AUDIO_RECOVERY_PROVIDER",
    )
    # Opt-in public story lookup through a third-party service, without IG
    # credentials. Keep disabled until its network path has been verified.
    anonymous_story_provider: Literal["disabled", "storysaver"] = Field(
        default="disabled", alias="STORY_ANONYMOUS_PROVIDER",
    )

    @property
    def public_stories_enabled(self) -> bool:
        return self.anonymous_story_provider == "storysaver"
    # Resolved Instagram CDN URLs are signed, so keep this deliberately
    # short. Zero disables the process-local resolve cache/single-flight
    # result reuse (single-flight itself remains unnecessary in that mode).
    instagram_resolve_cache_ttl_seconds: float = Field(
        default=30.0,
        ge=0,
        le=300,
        alias="INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS",
    )
    # Telegram file_ids are durable, but the source post may later disappear
    # or become private. Revalidate through Instagram after this age instead
    # of serving a cached Telegram copy indefinitely. Zero disables it.
    telegram_file_cache_ttl_seconds: int = Field(
        default=86400,
        ge=0,
        le=604800,
        alias="TELEGRAM_FILE_CACHE_TTL_SECONDS",
    )
    # Stories change frequently. Revalidate metadata/file_ids after this age;
    # known 24-hour story expiry always takes precedence. Zero disables reuse.
    story_cache_ttl_seconds: int = Field(
        default=30, ge=0, le=300, alias="STORY_CACHE_TTL_SECONDS",
    )

    # Admin panel: comma-separated Telegram numeric user IDs, e.g. "111,222".
    # These are the only accounts allowed to use /admin, /broadcast, /stats,
    # and to add/remove force-subscribe channels.
    admin_ids: str = Field(default="", alias="ADMIN_IDS")

    @property
    def admin_id_set(self) -> set[int]:
        return {
            int(part.strip())
            for part in self.admin_ids.split(",")
            if re.fullmatch(r"[0-9]{1,19}", part.strip()) and 0 < int(part.strip()) < 2**63
        }

    @property
    def error_notification_recipient(self) -> int | None:
        if self.error_notify_chat_id is not None:
            return self.error_notify_chat_id
        admins = self.admin_id_set
        return next(iter(admins)) if len(admins) == 1 else None

    @property
    def max_media_size_bytes(self) -> int:
        return self.max_media_size_mb * 1024 * 1024

    @property
    def effective_database_pool_max_size(self) -> int:
        """Bound short DB operations without one connection per transfer.

        A media worker can briefly finalize three independent DB operations
        in parallel. An update worker runs two rate-limit operations in
        parallel on the legacy/admin paths. Webhook ingress has its own
        Telegram connections, while three maintenance loops plus /health
        account for the final four slots. Automatic sizing is capped at 20:
        media streaming holds no connection and must not create 44 sessions.
        """
        if self.database_pool_max_size:
            return self.database_pool_max_size
        return min(20, max(
            8,
            self.worker_concurrency * 3
            + self.webhook_update_workers * 2
            + self.webhook_max_connections
            + 4,
        ))

    @property
    def effective_database_pool_min_size(self) -> int:
        return min(self.database_pool_min_size, self.effective_database_pool_max_size)

    @property
    def webhook_url(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/{self.webhook_path.lstrip('/')}"

    def webhook_configuration_errors(self) -> list[str]:
        errors = []
        try:
            url = urlsplit(self.public_base_url)
            valid_url = (url.scheme == "https" and url.hostname and not url.username and not url.password
                         and url.path in {"", "/"} and not url.query and not url.fragment
                         and url.port in {None, 443, 80, 88, 8443})
        except ValueError:
            valid_url = False
        if not valid_url:
            errors.append("PUBLIC_BASE_URL must be a public HTTPS origin without a path, query or credentials.")
        if not re.fullmatch(r"/[A-Za-z0-9_/-]+", self.webhook_path) or self.webhook_path in {"/health", "/live"}:
            errors.append("WEBHOOK_PATH must be an absolute path such as /telegram/webhook, distinct from /health and /live.")
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", self.telegram_webhook_secret):
            errors.append("TELEGRAM_WEBHOOK_SECRET must contain 16-256 ASCII letters, digits, underscores or hyphens.")
        return errors


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
