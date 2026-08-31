"""Read Instagram cookies without modifying or logging the source file."""

import warnings
from http.cookiejar import MozillaCookieJar
from pathlib import Path

from .errors import AuthenticationRequired


def load_instagram_cookies(filename: str) -> MozillaCookieJar:
    jar = MozillaCookieJar()
    try:
        # CookieJar's parse warnings may include a complete cookie line.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            jar.load(str(Path(filename).expanduser()), ignore_discard=True, ignore_expires=True)
    except (OSError, ValueError):
        raise AuthenticationRequired(
            "Instagram cookie fayli o‘qilmadi. Netscape formatidagi cookie faylini tekshiring."
        ) from None
    for cookie in list(jar):
        # Browser Netscape exports use 0 for session-only cookies.
        if cookie.expires == 0:
            cookie.expires, cookie.discard = None, True
        domain = cookie.domain.lstrip(".").lower()
        if cookie.is_expired() or (domain != "instagram.com" and not domain.endswith(".instagram.com")):
            jar.clear(cookie.domain, cookie.path, cookie.name)
    return jar


def require_story_session(filename: str) -> MozillaCookieJar:
    if not filename:
        raise AuthenticationRequired(
            "Bu kontent uchun Instagram cookie sozlanmagan. Admin INSTAGRAM_COOKIES_FILE ni sozlashi kerak."
        )
    jar = load_instagram_cookies(filename)
    if not any(c.name == "sessionid" and c.value and not c.is_expired() for c in jar):
        raise AuthenticationRequired(
            "Instagram cookie sessiyasi yo‘q yoki muddati tugagan. Cookie faylini yangilang."
        )
    return jar
