import asyncio
import time
from html import escape
from string import Formatter
from collections import OrderedDict
from dataclasses import dataclass, field

import asyncpg


@dataclass(slots=True)
class TextDef:
    key: str
    label: str
    default: str
    help: str
    """Shown to the admin in the editor so they know what placeholders (if
    any) this text supports and where it appears."""


# Admin-editable user messages live here. Keys are stable across
# deploys; editing a DEFAULT here only changes what's shown to admins who
# have never customized that key — anyone who already edited it via the
# panel keeps their own text (see get_text: DB row always wins over default).
PUBLIC_STORY_HELP_DEFAULT = "Public akkauntning story havolasini ham yuborishingiz mumkin. Instagram akkauntingizni ulash shart emas."
HELP_TEMPLATE_VERSION_KEY = "_help_template_v2"


TEXT_DEFS: list[TextDef] = [
    TextDef(
        key="start",
        label="Salomlashuv (/start)",
        default=(
            "Salom! Instagram’dan Reel, video, rasm va carousel yuklash uchun "
            "havolani yuboring.\n\n"
            "Private akkauntlar va login talab qiladigan kontent qo‘llab-quvvatlanmaydi.\n"
            "Yordam: /help"
        ),
        help="Foydalanuvchi /start yuborganda ko‘radigan birinchi xabar.",
    ),
    TextDef(
        key="help",
        label="Yordam (/help)",
        default=(
            "Instagram media havolasini yuboring. Bot public Reel, video, rasm va "
            "carousel’larni qaytaradi.\n\n"
            "Bir daqiqalik limit: {requests_per_minute} ta so‘rov.\n"
            "Bir xabardagi havolalar bitta so‘rov hisoblanadi.\n"
            "Kunlik limit: {daily_download_limit} ta yuklash.\n\n"
            "🎧 Video audiosi — video ostidagi tugma shu videoning ovozini audio qilib yuboradi.\n\n"
            "🎵 Find music — shaxsiy chatdagi video ostidagi tugma qo‘shiqni aniqlab, to‘liq audiosini yuboradi.\n\n"
            "Inline: boshqa chatda bot username’i va Instagram havolasini yozib, chiqqan mediani tanlang.\n\n"
            "Private, o‘chirilgan yoki mavjud bo‘lmagan kontent yuklanmaydi."
        ),
        help="/help buyrug‘iga javob. {requests_per_minute} va {daily_download_limit} avtomatik almashtiriladi.",
    ),
    TextDef(
        key="inline_help",
        label="Inline rejim yordami",
        default="Boshqa chatda @{bot_username} va Instagram havolasini yozing. Natijani bossangiz media o‘sha chatga yuboriladi.",
        help="Inline oynasidan botga o‘tilganda ko‘rinadi. {bot_username} avtomatik almashtiriladi.",
    ),
    TextDef(
        key="invalid_link",
        label="Havola noto‘g‘ri",
        default="Instagram havolasini yuboring.",
        help="Xabarda hech qanday URL topilmaganda ko‘rsatiladi.",
    ),
    TextDef(
        key="invalid_instagram_url",
        label="Instagram havolasi emas",
        default="Havola noto‘g‘ri. Instagram post yoki Reel havolasini yuboring.",
        help="URL topildi, lekin Instagram media havolasi formatiga mos kelmasa.",
    ),
    TextDef(
        key="rate_limited",
        label="Juda tez so‘rov",
        default="So‘rovlar juda tez yuborildi. Bir daqiqadan keyin urinib ko‘ring.",
        help="Daqiqalik so‘rov limitidan oshganda.",
    ),
    TextDef(
        key="daily_limit_reached",
        label="Kunlik limit tugadi",
        default="Bugungi yuklash limiti bu so‘rov uchun yetarli emas.",
        help="Kunlik yuklash limitidan oshganda.",
    ),
    TextDef(
        key="queued",
        label="Navbatga qo‘shildi",
        default="⏳ So‘rov qabul qilindi, navbatga qo‘shilmoqda...",
        help="So‘rov qabul qilingandan keyin, yuklash boshlanmasdan oldin.",
    ),
    TextDef(
        key="too_many_active",
        label="Faol yuklashlar ko‘p",
        default="Sizda faol yuklashlar soni ko‘p. Avvalgi vazifa tugashini kuting.",
        help="Foydalanuvchining faol job limiti to‘lganda.",
    ),
    TextDef(
        key="queue_full",
        label="Navbat to‘la",
        default="Serverdagi navbat hozir to‘la. Birozdan keyin qayta urinib ko‘ring.",
        help="MAX_QUEUE_SIZE ga yetganda.",
    ),
    TextDef(
        key="server_busy",
        label="Server band (umumiy)",
        default="Server vaqtincha band. Birozdan keyin qayta urinib ko‘ring.",
        help="Kutilmagan baza xatosi yuz berganda (rate-limit tekshiruvida).",
    ),
    TextDef(
        key="server_busy_enqueue",
        label="Server band (navbatga qo‘shishda)",
        default="Server vaqtincha band. Keyinroq qayta urinib ko‘ring.",
        help="Kutilmagan baza xatosi yuz berganda (navbatga qo‘shishda).",
    ),
    TextDef(
        key="enqueue_uncertain",
        label="Navbatga qo‘shilganini tasdiqlab bo‘lmadi",
        default=(
            "⏳ So‘rov navbatga qo‘shilganini hozir tasdiqlab bo‘lmadi. "
            "Video baribir yuborilishi mumkin — hozircha havolani qayta yubormay, javobni kuting."
        ),
        help="Baza ulanishi uzilib, ish saqlangan yoki saqlanmaganini aniqlab bo‘lmaganda.",
    ),
    TextDef(
        key="unexpected_error",
        label="Kutilmagan xato",
        default="So‘rovni qabul qilishda xatolik yuz berdi.",
        help="Yuqoridagilarning hech biriga to‘g‘ri kelmagan xatolarda.",
    ),
    TextDef(
        key="unexpected_download_error",
        label="Kutilmagan yuklash xatosi",
        default="Yuklash vaqtida kutilmagan xatolik yuz berdi. Keyinroq qayta urinib ko‘ring.",
        help="Worker’da media yuklashda tasniflanmagan xato yuz berganda.",
    ),
    TextDef(
        key="checking",
        label="Tekshirilmoqda",
        default="🔎 Instagram kontenti tekshirilmoqda...",
        help="Worker Instagram’dan ma’lumot olishni boshlaganda.",
    ),
    TextDef(
        key="uploading",
        label="Yuklanmoqda",
        default="⬆️ Yuklanmoqda: {index}/{total}\nUzun video bo‘lsa, bu bir necha daqiqa davom etishi mumkin — bot ishlamoqda.",
        help="Har bir media fayl yuborilayotganda. {index} va {total} avtomatik.",
    ),
    TextDef(
        key="still_uploading",
        label="Hali ham yuklanmoqda (heartbeat)",
        default="⏳ Hali ham yuklanmoqda... ({elapsed_seconds} soniya) Katta fayllar uchun bu normal, bot ishlashda davom etmoqda.",
        help=(
            "Yuklash 20 soniyadan ortiq davom etsa, foydalanuvchi \"bot "
            "qotib qoldi\" deb o‘ylamasligi uchun har 20 soniyada qayta "
            "yuboriladigan eslatma. {elapsed_seconds} avtomatik."
        ),
    ),
    TextDef(
        key="done",
        label="Tayyor",
        default="✅ Tayyor. Media fayl(lar) yuborildi.",
        help="Barcha media yuborilib, holat xabarini Telegram o‘chirishga ruxsat bermaganda ko‘rsatiladigan zaxira matn.",
    ),
    TextDef(
        key="partial_carousel",
        label="Qisman carousel",
        default=(
            "⚠️ Faqat 1 ta rasm topildi. Agar bu carousel post bo‘lsa, "
            "Instagram qolgan rasmlarni ochiq ko‘rsatmagani uchun ular "
            "yuklanmagan bo‘lishi mumkin."
        ),
        help="Carousel postdan faqat 1 ta rasm olib bo‘lganda.",
    ),
    TextDef(
        key="media_caption",
        label="Media fayl tagyozuvi (caption)",
        default="MediaHub orqali yuklandi",
        help=(
            "Havoladan pastda chiqadigan oddiy matn. Bir nechta fayl bo‘lsa "
            "(carousel) oxiriga « • 1/3 » kabi raqam avtomatik qo‘shiladi."
        ),
    ),
    TextDef(
        key="media_caption_link_text",
        label="Caption’dagi havola matni",
        default="Video havolasi",
        help=(
            "Caption’ning eng tepasida, original Instagram havolasiga "
            "yashiringan link sifatida chiqadigan matn (masalan «Video "
            "havolasi» yoki «Manba»). Bosilganda foydalanuvchi original "
            "postga o‘tadi."
        ),
    ),
    TextDef(
        key="force_sub_prompt",
        label="Majburiy obuna talabi",
        default=(
            "Botdan foydalanish uchun quyidagi kanal(lar)ga obuna bo‘ling, "
            "so‘ng «Tekshirish» tugmasini bosing."
        ),
        help="Foydalanuvchi kerakli kanal(lar)ga obuna bo‘lmaganda ko‘rsatiladi.",
    ),
    TextDef(
        key="force_sub_confirmed",
        label="Obuna tasdiqlandi",
        default="✅ Obuna tasdiqlandi. Endi botdan foydalanishingiz mumkin.",
        help="«Tekshirish» tugmasi bosilib, obuna tasdiqlanganda.",
    ),
]

# Old persisted jobs may still need this fallback; obsolete audio-mode
# messages are deliberately absent from the admin editor.
_LEGACY_DEFAULTS = {"audio_processing": "🎵 Audio tayyorlanmoqda va yuborilmoqda: {index}/{total}. Iltimos, kuting."}
TEXT_DEFS.extend([
    TextDef("music_searching", "Qo‘shiq qidirilmoqda", "🎧 Qo‘shiq qidirilyapti…", "Qo‘shiqni aniqlash boshlanganda."),
    TextDef("music_not_found", "Qo‘shiq aniqlanmadi", "🔎 Qo‘shiq topilmadi. Ovoz juda qisqa, shovqinli yoki o‘zgartirilgan bo‘lishi mumkin.", "Videodagi qo‘shiq aniqlanmaganda."),
    TextDef("music_found", "Topilgan qo‘shiq", "🎵 Topildi: <b>{title}</b> — {artist}", "{title} — qo‘shiq nomi, {artist} — ijrochi. Ikkalasi xavfsiz almashtiriladi."),
    TextDef("music_preparing", "Topildi, audio tayyorlanmoqda", "🎵 Topildi: <b>{title}</b> — {artist}\nAudio tayyorlanyapti…", "Qo‘shiq aniqlangach. {title} va {artist} avtomatik."),
    TextDef("music_error", "Qo‘shiqni aniqlash xatosi", "Qo‘shiqni qidirib bo‘lmadi. Keyinroq qayta urinib ko‘ring.", "Moslashtirilmasa standart aniq xato sababi ko‘rsatiladi. {detail} bilan shu sababni matnga qo‘shish mumkin."),
    TextDef("music_no_audio", "Videoda ovoz yo‘q", "Bu videoda qo‘shiq qidirish uchun ovoz topilmadi.", "Videodan tanish uchun ovoz olinmaganda."),
    TextDef("music_timeout", "Qo‘shiq qidirish vaqti tugadi", "Qo‘shiq qidirish vaqti tugadi. Keyinroq qayta urinib ko‘ring.", "Tanish xizmati vaqtida javob bermaganda."),
    TextDef("music_busy", "Qo‘shiq xizmati band", "Qo‘shiq qidirish band. Birozdan keyin qayta bosing.", "Server yoki aniqlash xizmati band bo‘lganda. {detail} standart sababni qo‘shadi."),
    TextDef("music_cancelled", "Qo‘shiq qidirish to‘xtatildi", "Qidirish to‘xtatildi. Tugmani qayta bosib urinib ko‘ring.", "Qidirish bekor qilinganda."),
    TextDef("full_music_searching", "To‘liq audio qidirilmoqda", "⬇️ To‘liq audio qidirilyapti va tekshirilyapti…", "Qo‘shiqning to‘liq audiosi tayyorlanayotganda."),
    TextDef("full_music_not_found", "YouTube’da to‘liq audio topilmadi", "Bu qo‘shiqning nomi va ijrochisi mos to‘liq audiosi YouTube’da topilmadi.", "Qo‘shiq tanilgan, ammo YouTube’da mos to‘liq audio topilmaganda. «Qo‘shiq aniqlanmadi» boshqa xabarni o‘zgartiradi."),
    TextDef("full_music_error", "To‘liq qo‘shiq yuklash xatosi", "To‘liq audioni yuborib bo‘lmadi. Keyinroq qayta urinib ko‘ring.", "Moslashtirilmasa standart aniq sabab saqlanadi. {detail} bilan sababni qo‘shish mumkin."),
    TextDef("music_source_unavailable", "YouTube vaqtincha chekladi", "YouTube hozir so‘rovni chekladi. Birozdan keyin qayta urinib ko‘ring.", "YouTube umumiy cheklov qaytarganda."),
    TextDef("post_audio_preparing", "Video audiosi ajratilmoqda", "🎧 Video audiosi ajratilyapti…", "Video audiosi tugmasi bosilganda."),
    TextDef("post_audio_error", "Video audiosini olish xatosi", "Videodan audio ajratib bo‘lmadi. Keyinroq qayta urinib ko‘ring.", "Moslashtirilmasa standart sabab saqlanadi. {detail} bilan sababni qo‘shish mumkin."),
    TextDef("post_audio_busy", "Video audiosi xizmati band", "Audio navbati to‘lgan. Birozdan keyin qayta urinib ko‘ring.", "Video audiosi yoki server xotirasi band bo‘lganda."),
    TextDef("audio_cancelled", "Audio tayyorlash to‘xtatildi", "Audio tayyorlash to‘xtatildi. Keyinroq qayta urinib ko‘ring.", "Audio tayyorlash bekor qilinganda."),
])
TEXT_DEFS_BY_KEY: dict[str, TextDef] = {item.key: item for item in TEXT_DEFS}


@dataclass(frozen=True, slots=True)
class TextCategory:
    label: str
    keys: tuple[str, ...]


TEXT_CATEGORIES = {
    "general": TextCategory("💬 Umumiy", ("start", "help", "inline_help")),
    "downloads": TextCategory("📥 Video va yuklash", (
        "invalid_link", "invalid_instagram_url", "rate_limited", "daily_limit_reached", "queued",
        "too_many_active", "queue_full", "server_busy", "server_busy_enqueue", "enqueue_uncertain",
        "unexpected_error", "unexpected_download_error", "checking", "uploading", "still_uploading",
        "done", "partial_carousel", "media_caption", "media_caption_link_text")),
    "music": TextCategory("🎵 Qo‘shiq", ("music_not_found", "full_music_not_found", "music_searching", "music_found", "music_preparing",
        "music_error", "music_no_audio", "music_timeout", "music_busy", "music_cancelled", "full_music_searching",
        "full_music_error", "music_source_unavailable")),
    "post_audio": TextCategory("🎧 Video audiosi", ("post_audio_preparing", "post_audio_error", "post_audio_busy", "audio_cancelled")),
    "subscription": TextCategory("📡 Majburiy obuna", ("force_sub_prompt", "force_sub_confirmed")),
}
TEXT_CATEGORY_BY_KEY = {key: group for group, category in TEXT_CATEGORIES.items() for key in category.keys}

_CACHE_TTL_SECONDS = 60
_MAX_CACHED_POOLS = 8


@dataclass(slots=True)
class _CacheState:
    values: dict[str, str] = field(default_factory=dict)
    expires_at: float = 0.0
    generation: int = 0
    refresh_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# asyncpg.Pool does not support weak references. Keep a bounded registry so
# separate bot instances never read each other's settings or retain every
# pool created over the process lifetime.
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


async def _cached_values(pool: asyncpg.Pool) -> dict[str, str]:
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
                rows = await conn.fetch("SELECT text_key, text_value FROM mediahub_texts")
            # An admin edit may commit while SELECT is still in flight. Do
            # not turn that older snapshot into a fresh 60-second cache.
            if generation != state.generation or _cache_states.get(pool) is not state:
                continue
            state.values = {row["text_key"]: row["text_value"] for row in rows}
            state.expires_at = time.monotonic() + _CACHE_TTL_SECONDS
            return state.values


async def get_text(pool: asyncpg.Pool, key: str, *, include_public_story_help: bool = False,
                   **format_args: object) -> str:
    """Returns the admin-customized text for `key` if one was saved,
    otherwise the built-in default. Unknown keys return the key itself
    (visibly wrong rather than silently empty, to make mistakes obvious)."""
    values = await _cached_values(pool)
    text_def = TEXT_DEFS_BY_KEY.get(key)
    template = values.get(key) or (text_def.default if text_def else _LEGACY_DEFAULTS.get(key, key))
    if key == "help" and include_public_story_help and HELP_TEMPLATE_VERSION_KEY not in values:
        # Show the complete legacy/default help in both chat and editor.
        # The first save replaces that complete template atomically, so edits
        # may change or remove the story sentence without a hidden append.
        story_help = values.get("public_story_help") or PUBLIC_STORY_HELP_DEFAULT
        template += "\n\n" + story_help
    if format_args:
        try:
            return template.format(**format_args)
        except (KeyError, IndexError, ValueError, AttributeError, TypeError):
            # A saved custom text with a typo'd placeholder shouldn't crash
            # the bot for every user — fall back to the unformatted text.
            return template
    return template


async def set_text(pool: asyncpg.Pool, key: str, value: str, updated_by: int) -> None:
    validate_text(key, value)
    rows = "($1, $2, $3, now())"
    if key == "help":
        rows += ", ('_help_template_v2', '1', $3, now())"
    async with pool.acquire() as conn:
        await conn.execute(
            f"""
            INSERT INTO mediahub_texts (text_key, text_value, updated_by, updated_at)
            VALUES {rows}
            ON CONFLICT (text_key)
            DO UPDATE SET text_value = EXCLUDED.text_value,
                updated_by = EXCLUDED.updated_by, updated_at = EXCLUDED.updated_at
            """,
            key,
            value,
            updated_by,
        )
    _invalidate_cache(pool)


def validate_text(key: str, value: str) -> None:
    if key not in TEXT_DEFS_BY_KEY:
        raise ValueError("Bu matn endi tahrirlanmaydi. Bo‘limni qayta oching.")
    limit = {"media_caption": 800, "media_caption_link_text": 100, "music_found": 1000}.get(
        key, 2000 if key.startswith(("music_", "full_music_", "post_audio_")) else 4000)
    if not value.strip() or len(value.encode("utf-16-le"))//2 > limit:
        raise ValueError(f"Matn bo‘sh bo‘lmasin va {limit} belgidan oshmasin.")
    allowed = {field for _, field, _, _ in Formatter().parse(TEXT_DEFS_BY_KEY[key].default) if field}
    if key in {"music_error", "full_music_error", "music_busy", "post_audio_error", "post_audio_busy", "music_source_unavailable"}:
        allowed.add("detail")
    try:
        expanded = 0
        bounds = {"title": 480, "artist": 400, "detail": 1000, "bot_username": 32,
                  "requests_per_minute": 4, "daily_download_limit": 12,
                  "index": 6, "total": 6, "elapsed_seconds": 12}
        for literal, field, spec, conversion in Formatter().parse(value):
            if field is not None and (field not in allowed or spec or conversion):
                raise ValueError("Matndagi o‘rinbosar noto‘g‘ri. Faqat yordamda ko‘rsatilgan {nom}lardan foydalaning.")
            expanded += len(literal.encode("utf-16-le"))//2 + (bounds.get(field, 0) if field is not None else 0)
    except ValueError as error:
        raise ValueError("Matndagi {…} o‘rinbosarlarni tekshiring; oddiy qavslar uchun {{ va }} yozing.") from error
    if expanded > (1800 if key == "music_found" else limit):
        raise ValueError("O‘rinbosarlar to‘ldirilganda matn juda uzun bo‘ladi. Matnni qisqartiring.")


async def get_error_text(pool: asyncpg.Pool, error: Exception) -> str:
    detail = escape(str(error)[:500])
    key = getattr(error, "text_key", None)
    if key not in TEXT_DEFS_BY_KEY:
        return detail
    try:
        values = await _cached_values(pool)
        # All full-song no-match paths share the exact message shown in the editor.
        if key in values or key == "full_music_not_found":
            return await get_text(pool, key, detail=detail)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
        pass
    return detail


async def reset_text(pool: asyncpg.Pool, key: str) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM mediahub_texts WHERE text_key = $1 "
            "OR ($1 = 'help' AND text_key IN ('public_story_help', '_help_template_v2'))", key)
    _invalidate_cache(pool)


async def get_customized_keys(pool: asyncpg.Pool) -> set[str]:
    return set(await _cached_values(pool)) - {HELP_TEMPLATE_VERSION_KEY}
