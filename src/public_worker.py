"""One anonymous Instagram extractor, sequential requests over private pipes."""
import json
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


with yt_dlp.YoutubeDL(options, auto_init=False) as client:
    extractor = InstagramIE()
    client.add_info_extractor(extractor)
    reply(b'R')
    for _ in range(24):
        raw = sys.stdin.buffer.readline(128)
        if not re.fullmatch(rb'https://www\.instagram\.com/(?:p|reel|tv)/[\w-]{1,40}/\n', raw):
            break
        if not anonymous(client):
            break
        try:
            started = time.monotonic()
            extractor.initialize()
            init_ms = round((time.monotonic() - started) * 1000)
            if not anonymous(client):
                break
            info = client.extract_info(raw.decode().strip(), download=False)
            if not isinstance(info, dict) or not anonymous(client):
                break
            client.post_extract(info)
            if not anonymous(client):
                break
            reply(b'V', json.dumps(client.sanitize_info(info)).encode(), init_ms)
        except (yt_dlp.utils.DownloadError, yt_dlp.utils.ExtractorError) as exc:
            # Rust classifies the transient text in memory. Never log it.
            error = str(exc).encode()
            if len(error) <= 65536:
                reply(b'E', error)
            else:
                reply(b'S')
            break
