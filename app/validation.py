import re
from urllib.parse import urlparse

from .errors import InvalidInstagramUrl


ALLOWED_HOSTS = {"instagram.com", "www.instagram.com", "instagr.am", "www.instagr.am"}
URL_PATTERN = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
STORY_PATH = re.compile(r"/stories/([A-Za-z0-9._]{1,30})(?:/([0-9]+))?/?")


def is_story_url(value: str) -> bool:
    return urlparse(value).path.startswith("/stories/")


def extract_url(text: str) -> str | None:
    match = URL_PATTERN.search(text)
    if not match:
        return None
    return match.group(0).rstrip(".,!?)]}")


def extract_urls(text: str) -> list[str]:
    """Returns every URL found in `text`, in the order they appear.
    Duplicates are removed (keeping first occurrence) so pasting the same
    link twice doesn't queue it twice."""
    seen: set[str] = set()
    urls: list[str] = []
    for match in URL_PATTERN.finditer(text):
        url = match.group(0).rstrip(".,!?)]}")
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def validate_instagram_url(value: str, *, allow_stories: bool = False) -> str:
    try:
        parsed = urlparse(value.strip())
        host = (parsed.hostname or "").lower().rstrip(".")
    except ValueError as error:
        # urlparse rejects malformed brackets and invalid Unicode authority
        # characters before our normal host checks can run.
        raise InvalidInstagramUrl("Instagram havolasi noto‘g‘ri. To‘liq havolani yuboring.") from error

    if parsed.scheme not in {"http", "https"} or host not in ALLOWED_HOSTS:
        raise InvalidInstagramUrl("Faqat Instagram havolalari qo‘llab-quvvatlanadi.")
    if parsed.username or parsed.password or ":" in parsed.netloc.rsplit("@", 1)[-1]:
        raise InvalidInstagramUrl("Instagram havolasida login yoki port bo‘lmasligi kerak.")

    if not parsed.path or parsed.path == "/":
        raise InvalidInstagramUrl("Media post yoki Reel havolasini yuboring.")

    if parsed.path.startswith("/stories/") and not allow_stories:
        raise InvalidInstagramUrl(
            "Bu kontentni yuklash faqat adminlar uchun ruxsat etilgan. "
            "Post yoki Reel havolasini yuboring."
        )

    supported_prefixes = ("/p/", "/reel/", "/reels/", "/tv/")
    if allow_stories:
        supported_prefixes += ("/stories/",)
    if not parsed.path.startswith(supported_prefixes):
        raise InvalidInstagramUrl("Bu Instagram havolasi media postga o‘xshamaydi.")

    if is_story_url(value):
        match = STORY_PATH.fullmatch(parsed.path)
        if not match or match.group(1) == "highlights":
            raise InvalidInstagramUrl("Instagram media havolasi noto‘g‘ri yoki to‘liq emas. To‘liq havolani yuboring.")
    elif not re.fullmatch(r"/(?:p|reel|reels|tv)/[A-Za-z0-9_-]+/?", parsed.path):
        raise InvalidInstagramUrl("Post yoki Reel havolasi to‘liq emas.")

    return value.strip()
