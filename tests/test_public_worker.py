"""Exercise the Rust bot's bundled helper with the pinned real library, offline."""
import json
from pathlib import Path
import struct
import subprocess
import sys

WORKER = (Path(__file__).parents[1] / "src/public_worker.py").read_text()
ARGS = (
    "--ignore-config --no-plugin-dirs --no-cache-dir --no-progress --socket-timeout 12 "
    "--retries 1 --extractor-retries 1 --no-warnings --no-cookies --no-cookies-from-browser "
    "--use-extractors Instagram --ignore-no-formats-error --no-check-formats "
    "--dump-single-json --skip-download --"
).split()
FIXTURE = """
import sys
def offline(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise RuntimeError('no network in tests')
sys.addaudithook(offline)
from yt_dlp.extractor.instagram import InstagramIE
from yt_dlp.utils import ExtractorError
def initialize(self):
    assert not hasattr(self, 'requests')
    self.requests = 0
def lookup(self, url):
    self.requests += 1
    code = url.split('/')[-2]
    if code == 'Private':
        raise ExtractorError('private', expected=True)
    return dict(id=code, title=str(self.requests), formats=[dict(
        url='https://fixture.cdninstagram.com/' + code + '.mp4',
        ext='mp4', vcodec='h264', acodec='aac', width=720, height=1280)])
InstagramIE._real_initialize = initialize
InstagramIE._real_extract = lookup
"""


def frames(*urls):
    proc = subprocess.run(
        [sys.executable, "-I", "-u", "-c", FIXTURE + WORKER, *ARGS],
        input=b"".join(u.encode() + b"\n" for u in urls),
        capture_output=True, timeout=12, check=True,
    )
    data = proc.stdout
    result = []
    while data:
        tag, size, _ = struct.unpack(">cII", data[:9])
        assert len(data) >= 9 + size
        result.append((tag, data[9:9+size]))
        data = data[9+size:]
    assert result.pop(0) == (b"R", b"")
    return result


def test_private_response_resets_the_session_before_the_next_link():
    prefix = "https://www.instagram.com/reel/"
    replies = frames(*(prefix + c + "/" for c in ("A", "B", "A", "Private", "C")))
    assert [t for t, _ in replies] == [b"V", b"V", b"V", b"E", b"V"]
    assert b"private" in replies[3][1]
    for n, (code, (_, raw)) in enumerate(zip("ABA", replies), 1):
        item = json.loads(raw)
        assert (item["id"], item["title"]) == (code, str(n))
        assert (item["width"], item["height"], item["acodec"]) == (720, 1280, "aac")
    # The persistent pipe remains open. A new extractor must handle C.
    next_item = json.loads(replies[4][1])
    assert (next_item["id"], next_item["title"]) == ("C", "1")


def test_pipe_rejects_noncanonical_input_and_rotates_sessions_after_24_requests():
    url = "https://www.instagram.com/p/Valid/"
    assert not frames("https://example.invalid/p/Bad/", url)
    replies = frames(*([url] * 26))
    assert [tag for tag, _ in replies] == [b"V"] * 26
    assert [int(json.loads(raw)["title"]) for _, raw in replies] == [*range(1, 25), 1, 2]
