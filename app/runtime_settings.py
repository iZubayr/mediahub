import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass, field

import asyncpg

from .config import Settings


@dataclass(slots=True)
class RateLimitDef:
    key: str
    label: str
    help: str
    min_value: int
    max_value: int


# Every admin-tunable rate limit lives here. `key` matches the corresponding
# Settings field name so get_int() can fall back to it as the default.
RATE_LIMIT_DEFS: list[RateLimitDef] = [
    RateLimitDef(
        key="requests_per_minute",
        label="Daqiqalik so‘rov limiti",
        help="Bir foydalanuvchi bir daqiqada nechta havolali xabar yubora oladi. Bir xabardagi havolalar bitta so‘rov hisoblanadi.",
        min_value=1,
        max_value=1000,
    ),
    RateLimitDef(
        key="music_requests_per_minute",
        label="Qo‘shiq qidirish limiti",
        help="Bir foydalanuvchi bir daqiqada Find music tugmasini necha marta ishlatishi mumkin. Topilgan qo‘shiqni yuborish shu urinishga kiradi.",
        min_value=1,
        max_value=10,
    ),
    RateLimitDef(
        key="music_downloads_per_minute", label="Audio yuklash limiti",
        help="Bir foydalanuvchi bir daqiqada qo‘shiq audiosi va Video audiosi tugmalarini jami necha marta ishlatishi mumkin. Qidirish limitidan alohida.",
        min_value=1, max_value=30,
    ),
    RateLimitDef(
        key="music_concurrency", label="Parallel audio foydalanuvchilari",
        help="Bir vaqtda nechta foydalanuvchining qidirish yoki audio so‘rovi bajariladi. Qolgan qabul qilingan so‘rovlar navbatda kutadi.",
        min_value=1, max_value=4,
    ),
    RateLimitDef(
        key="music_full_concurrency", label="Parallel YouTube tayyorlash",
        help="Bir vaqtda nechta turli qo‘shiq YouTube’dan olinib tekshiriladi. Qolgan qabul qilingan so‘rovlar navbatda kutadi.",
        min_value=1, max_value=4,
    ),
    RateLimitDef(
        key="audio_concurrency", label="Parallel audio ishlov berish",
        help="Ovoz ajratish, tanish va qo‘shiq tayyorlash uchun umumiy og‘ir ishlar soni. 256 MiB hosting uchun 1 tavsiya qilinadi.",
        min_value=1, max_value=4,
    ),
    RateLimitDef(
        key="music_queue_size", label="Audio navbati hajmi",
        help="Bajarilayotgan audio so‘rovlaridan tashqari nechta foydalanuvchi navbatda kutishi mumkin. 0 navbatni o‘chiradi.",
        min_value=0, max_value=100,
    ),
    RateLimitDef(
        key="daily_download_limit",
        label="Kunlik yuklash limiti",
        help="Bir foydalanuvchi bir kunda nechta media yuklay oladi.",
        min_value=1,
        max_value=10000,
    ),
    RateLimitDef(
        key="max_queue_size",
        label="Navbat hajmi limiti",
        help="Navbatda bir vaqtda nechta ish kutishi mumkin (undan ko‘pi rad etiladi).",
        min_value=1,
        max_value=100000,
    ),
]

RATE_LIMIT_DEFS_BY_KEY: dict[str, RateLimitDef] = {item.key: item for item in RATE_LIMIT_DEFS}

_CACHE_TTL_SECONDS = 60
_MAX_CACHED_POOLS = 8


@dataclass(slots=True)
class _CacheState:
    values: dict[str, int] = field(default_factory=dict)
    expires_at: float = 0.0
    generation: int = 0
    refresh_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# Pool instances cannot be weak-referenced. Bound retained states and key
# them by the pool itself so multiple bot instances cannot share values.
_cache_states: OrderedDict[asyncpg.Pool, _CacheState] = OrderedDict()


def _state_for(pool: asyncpg.Pool) -> _CacheState:
    state = _cache_states.get(pool)
    if state is None:
        state = _CacheState()
        _cache_states[pool] = state
        if len(_cache_states) > _MAX_CACHED_POOLS:
            _cache_states.popitem(last=False)
    else:
        _cache_states.move_to_end(pool)
    return state


def _invalidate_cache(pool: asyncpg.Pool) -> None:
    state = _state_for(pool)
    state.generation += 1
    state.expires_at = 0.0


async def _cached_values(pool: asyncpg.Pool) -> dict[str, int]:
    while True:
        state = _state_for(pool)
        if time.monotonic() < state.expires_at:
            return state.values
        async with state.refresh_lock:
            if _cache_states.get(pool) is not state:
                continue
            if time.monotonic() < state.expires_at:
                return state.values
            generation = state.generation
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT setting_key, setting_value FROM mediahub_runtime_settings"
                )
            # Discard a pre-edit snapshot if an admin write completed while
            # this read was waiting for the database.
            if generation != state.generation or _cache_states.get(pool) is not state:
                continue
            state.values = {row["setting_key"]: row["setting_value"] for row in rows}
            state.expires_at = time.monotonic() + _CACHE_TTL_SECONDS
            return state.values


async def get_int(pool: asyncpg.Pool, key: str, settings: Settings) -> int:
    """Returns the admin-customized value for `key` if one was saved,
    otherwise the .env default from Settings. Unknown keys fall back to 0
    rather than raising, since a rate limit read must never crash a
    download request over a typo'd key."""
    values = await _cached_values(pool)
    if key in values:
        return values[key]
    return getattr(settings, key, 0)


async def set_int(pool: asyncpg.Pool, key: str, value: int, updated_by: int) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO mediahub_runtime_settings (setting_key, setting_value, updated_by, updated_at)
            VALUES ($1, $2, $3, now())
            ON CONFLICT (setting_key)
            DO UPDATE SET setting_value = $2, updated_by = $3, updated_at = now()
            """,
            key,
            value,
            updated_by,
        )
    _invalidate_cache(pool)


async def reset_int(pool: asyncpg.Pool, key: str) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM mediahub_runtime_settings WHERE setting_key = $1", key)
    _invalidate_cache(pool)


async def get_customized_keys(pool: asyncpg.Pool) -> set[str]:
    return set(await _cached_values(pool))


async def get_bool(pool: asyncpg.Pool, key: str, default: bool) -> bool:
    """Boolean settings reuse the same integer-valued table (stored as 0/1)
    rather than adding a separate schema for a single flag."""
    values = await _cached_values(pool)
    if key in values:
        return bool(values[key])
    return default


async def set_bool(pool: asyncpg.Pool, key: str, value: bool, updated_by: int) -> None:
    await set_int(pool, key, 1 if value else 0, updated_by)
