"""Bounded, anonymous recovery of a public post's complete video rendition.

Instagram sometimes returns only muted files to this server. Instagramfix
provides an independent public embed; only an official Instagram CDN redirect
is returned. No session, owner cookie, browser or video processing is used.
"""

from html.parser import HTMLParser
from time import monotonic
from urllib.parse import urljoin, urlsplit
import re

import httpx

from .http_tls import http_ssl_context


PROVIDER = "instagramfix.com"
MAX_PAGE_BYTES = 128 * 1024
TIMEOUT_SECONDS = 12.0
_POST_PATH = re.compile(r"/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)/?\Z")
_INSTAGRAM = {"instagram.com", "www.instagram.com", "m.instagram.com"}
_CDNS = ("cdninstagram.com", "fbcdn.net")


def _cdn(url):
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    return (parsed.scheme == "https" and not parsed.username and not parsed.password
            and parsed.port in (None, 443)
            and any(host == suffix or host.endswith("." + suffix) for suffix in _CDNS))


class _Metadata(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.values = {}

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "meta":
            attrs = dict(attrs)
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key in {"og:url", "og:video", "og:video:secure_url", "twitter:player:stream"}:
                value = attrs.get("content")
                if value:
                    self.values.setdefault(key, []).append(value)


def recover_video_url(source_url):
    """Return one official CDN URL, or None; never follows arbitrary hosts."""
    try:
        source = urlsplit(source_url)
        match = _POST_PATH.fullmatch(source.path)
        if source.hostname not in _INSTAGRAM or not match:
            return None
        shortcode = match[1]
        deadline = monotonic() + TIMEOUT_SECONDS
        # A separate anonymous client prevents owner cookies or source headers
        # from reaching the public embed service. Never log response content.
        with httpx.Client(follow_redirects=False, trust_env=False,
                          verify=http_ssl_context(trust_env=False),
                          headers={"User-Agent": "TelegramBot (like TwitterBot)",
                                   "Accept-Encoding": "identity"}) as client:
            page_url = f"https://{PROVIDER}/reel/{shortcode}/"
            with client.stream("GET", page_url, timeout=max(.1, deadline - monotonic())) as response:
                if response.status_code != 200:
                    return None
                content = bytearray()
                for chunk in response.iter_bytes():
                    if monotonic() >= deadline or len(content) + len(chunk) > MAX_PAGE_BYTES:
                        return None
                    content.extend(chunk)
            page = _Metadata()
            page.feed(content.decode("utf-8", errors="replace"))
            values = [urljoin(page_url, value) for key in
                      ("og:video:secure_url", "og:video", "twitter:player:stream")
                      for value in page.values.get(key, [])]
            # This provider's og:url is its homepage. Bind the media endpoint
            # itself to the requested shortcode and first/only slide instead.
            expected = f"https://{PROVIDER}/videos/{shortcode}/1"
            if not values or any(value.rstrip("/") != expected for value in values):
                return None
            url = values[0]
            for _ in range(4):
                if _cdn(url):
                    return url
                parsed = urlsplit(url)
                if (parsed.scheme != "https" or parsed.hostname != PROVIDER
                        or parsed.username or parsed.password or parsed.port not in (None, 443)
                        or parsed.path.rstrip("/") != f"/videos/{shortcode}/1"
                        or monotonic() >= deadline):
                    return None
                with client.stream("GET", url, headers={"Range": "bytes=0-0"},
                                   timeout=max(.1, deadline - monotonic())) as response:
                    if response.status_code not in (301, 302, 303, 307, 308):
                        return None
                    location = response.headers.get("location")
                    if not location:
                        return None
                    url = urljoin(url, location)
        return None
    except (httpx.HTTPError, ValueError):
        return None
