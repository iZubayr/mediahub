"""One anonymous Instagram extractor, sequential requests over private pipes."""
import copy
import json
import os
import re
import struct
import sys
import time

import yt_dlp
from yt_dlp.extractor.instagram import InstagramIE as BaseInstagramIE
from yt_dlp.version import __version__

# Lock the CLI semantics to the release exercised with this adapter.
if __version__ != '2026.08.19':
    sys.exit(2)
options = yt_dlp.parse_options(sys.argv[1:]).ydl_opts
if options.get('cookiefile') or options.get('cookiesfrombrowser'):
    sys.exit(2)
# The CLI's default 'only_download' can swallow an extraction error and
# return None with a non-zero process status. This process stays alive, so
# surface that error immediately instead of turning a denial into a miss.
options['ignoreerrors'] = False
out = sys.stdout.buffer
sys.stdout = sys.stderr


def reply(tag, body=b'', init=0):
    if len(body) > 8 << 20:
        tag, body = b'S', b''
    out.write(struct.pack('>cII', tag, len(body), init) + body)
    out.flush()


def anonymous(client):
    return not any(c.name in ('sessionid', 'ds_user_id') for c in client.cookiejar)


class InstagramIE(BaseInstagramIE):
    """Keep the access decision that yt-dlp otherwise strips from its output."""
    confirmed_share = False
    requested_code = ''

    def _check_access(self, media):
        age = media.get('age_limit')
        if (isinstance(age, (int, float)) and age >= 18) or media.get('is_age_restricted'):
            raise yt_dlp.utils.ExtractorError('age-restricted', expected=True)
        if (media.get('is_besties_media') or media.get('audience') == 'besties'
                or media.get('is_unpublished')):
            raise yt_dlp.utils.ExtractorError('private', expected=True)
        owner = media.get('user') or {}
        if not isinstance(owner, dict) or (owner.get('is_private') and not (
                self.confirmed_share and media.get('code') == self.requested_code)):
            raise yt_dlp.utils.ExtractorError('private', expected=True)

    def _download_json(self, url, *args, **kwargs):
        result = super()._download_json(url, *args, **kwargs)
        if url != 'https://www.instagram.com/api/graphql' or not isinstance(result, dict):
            return result
        data = result.get('data')
        outer = data.get('xig_polaris_media') if isinstance(data, dict) else None
        if not isinstance(outer, dict):
            return result
        media = outer.get('if_not_gated_logged_out')
        if not isinstance(media, dict) or not media:
            return result
        # A 39-character link can carry a grant for exactly one post. Never
        # try a shorter URL, treat a gated response as a grant, or reuse it.
        code = self.requested_code
        if outer.get('gating_ruling'):
            raise yt_dlp.utils.ExtractorError("This content isn't available to everyone", expected=True)
        owner = media.get('user')
        self.confirmed_share = (
            len(code) == 39 and code == media.get('code') == outer.get('code')
            and outer.get('gating_ruling') is None
            and isinstance(owner, dict) and isinstance(owner.get('is_private'), bool)
        )
        self._check_access(media)
        return result

    def _extract_product(self, product_info, *args, **kwargs):
        # The HTML fallback does not pass through _download_json.
        for entry in product_info if isinstance(product_info, list) else [product_info]:
            if not isinstance(entry, dict):
                continue
            self._check_access(entry)
        return super()._extract_product(product_info, *args, **kwargs)


def serve():
    # Warm only for a running bot. The check command, tests and standalone
    # probes do not contact Instagram until a public URL is supplied.
    warm_enabled = os.environ.get('MEDIAHUB_WARM_SESSION') == '1'
    warm = warm_enabled
    ready = False
    pending = None
    while True:
        # Limit anonymous cookie and extractor state without reloading Python,
        # yt-dlp and curl. A denial resets this client as well.
        with yt_dlp.YoutubeDL(copy.deepcopy(options), auto_init=False) as client:
            extractor = InstagramIE()
            client.add_info_extractor(extractor)
            if not ready:
                reply(b'R')
                ready = True
            if warm:
                warm = False
                try:
                    extractor.initialize()
                except (yt_dlp.utils.DownloadError, yt_dlp.utils.ExtractorError):
                    continue
            last = time.monotonic()
            for _ in range(24):
                if not anonymous(client):
                    return
                raw = pending or sys.stdin.buffer.readline(128)
                pending = None
                if not re.fullmatch(rb'https://www\.instagram\.com/(?:p|reel|tv)/[\w-]{1,40}/\n', raw):
                    return
                started = time.monotonic()
                if started - last >= 600:
                    # Expire stale anonymous cookies, not the interpreter.
                    pending = raw
                    break
                init_ms = None
                try:
                    extractor.initialize()
                    init_ms = round((time.monotonic() - started) * 1000)
                    if not anonymous(client):
                        return
                    link = raw.decode().strip()
                    extractor.requested_code = link.rstrip('/').rsplit('/', 1)[-1]
                    extractor.confirmed_share = False
                    info = client.extract_info(link, download=False)
                    if not isinstance(info, dict) or not anonymous(client):
                        return
                    info.pop('mediahub_share', None)
                    if len(extractor.requested_code) > 28:
                        if not extractor.confirmed_share:
                            raise yt_dlp.utils.ExtractorError('private', expected=True)
                        info['mediahub_share'] = True
                    client.post_extract(info)
                    if not anonymous(client):
                        return
                    reply(b'V', json.dumps(client.sanitize_info(info)).encode(), init_ms)
                    last = time.monotonic()
                except (yt_dlp.utils.DownloadError, yt_dlp.utils.ExtractorError) as exc:
                    if not anonymous(client):
                        return
                    if init_ms is None:
                        init_ms = round((time.monotonic() - started) * 1000)
                    error = str(exc).encode()
                    # Rotate an anonymous session after an empty post while
                    # the caller is still checking its native fallback. Do
                    # not eagerly open sessions after actual access denials.
                    if b'Instagram sent an empty media response.' in error:
                        warm = warm_enabled
                    if len(error) <= 65536:
                        reply(b'E', error, init_ms)
                    else:
                        reply(b'S', init=init_ms)
                    break
            else:
                # Rotate after a full successful batch, outside the request.
                warm = warm_enabled


serve()
