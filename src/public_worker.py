"""One anonymous Instagram extractor, sequential requests over private pipes."""
import copy
import json
import os
import re
import struct
import sys
import time

import yt_dlp
from yt_dlp.extractor.instagram import InstagramIE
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
                    info = client.extract_info(raw.decode().strip(), download=False)
                    if not isinstance(info, dict) or not anonymous(client):
                        return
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
                    if len(error) <= 65536:
                        reply(b'E', error, init_ms)
                    else:
                        reply(b'S', init=init_ms)
                    break
            else:
                # Rotate after a full successful batch, outside the request.
                warm = warm_enabled


serve()
