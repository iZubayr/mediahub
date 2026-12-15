import os
import re
import shutil
import struct
import subprocess
from unittest.mock import patch

import httpx
import pytest

from app import mp4_audio


def atom(kind, payload=b"", *, extended=False, size_zero=False):
    if extended:
        return struct.pack(">I4sQ", 1, kind, 16 + len(payload)) + payload
    return struct.pack(">I4s", 0 if size_zero else 8 + len(payload), kind) + payload


def track(handler, *, extended=False):
    hdlr = atom(b"hdlr", b"\0" * 8 + handler + b"\0" * 12, extended=extended)
    return atom(b"trak", atom(b"mdia", hdlr, extended=extended), extended=extended)


def mp4(*handlers, extra=b"", tail=False, extended=False):
    ftyp = atom(b"ftyp", b"isom\0\0\0\0isommp42", extended=extended)
    moov = atom(b"moov", b"".join(track(h, extended=extended) for h in handlers) + extra, extended=extended)
    mdat = atom(b"mdat", b"v" * (1024 * 1024 if tail else 20), extended=extended)
    return ftyp + (mdat + moov if tail else moov + mdat)


class CountingStream(httpx.SyncByteStream):
    def __init__(self, body, chunk_size=4096):
        self.body = body
        self.chunk_size = chunk_size
        self.produced = 0
        self.closed = False

    def __iter__(self):
        for start in range(0, len(self.body), self.chunk_size):
            chunk = self.body[start:start + self.chunk_size]
            self.produced += len(chunk)
            yield chunk

    def close(self):
        self.closed = True


class Source:
    def __init__(self, body, *, ignore_range=False):
        self.body = body
        self.ignore_range = ignore_range
        self.requests = []
        self.streams = []

    def __call__(self, request):
        self.requests.append(request)
        if self.ignore_range:
            body = self.body
            headers = {"Content-Length": str(len(body))}
            status = 200
        else:
            start, end = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", request.headers["range"]).groups())
            end = min(end, len(self.body) - 1)
            body = self.body[start:end + 1]
            headers = {
                "Content-Range": f"bytes {start}-{end}/{len(self.body)}",
                "Content-Length": str(len(body)),
            }
            status = 206
        stream = CountingStream(body)
        self.streams.append(stream)
        return httpx.Response(status, headers=headers, stream=stream)

    @property
    def downloaded(self):
        return sum(stream.produced for stream in self.streams)


def probe_with(handler, *, headers=None):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    with patch.object(mp4_audio.httpx, "Client", return_value=client):
        return mp4_audio.probe_mp4_audio(
            "https://cdn.test/video.mp4?signature=secret", headers
        )


@pytest.mark.parametrize("handlers,expected", [
    ((b"vide", b"soun"), True),
    ((b"vide",), False),
    ((b"soun",), True),
    ((b"meta",), None),
    ((), None),
])
@pytest.mark.parametrize("extended", [False, True])
def test_probes_actual_handlers_in_both_box_size_encodings(handlers, expected, extended):
    source = Source(mp4(*handlers, extended=extended))
    assert probe_with(source) is expected
    assert source.downloaded <= mp4_audio.MAX_PROBE_BYTES
    assert all(stream.closed for stream in source.streams)


def test_ignores_soun_words_and_fake_handler_in_non_track_payloads():
    fake_audio = atom(b"udta", track(b"soun") + b"hdlr" + b"soun")
    assert probe_with(Source(mp4(b"vide", extra=fake_audio))) is False


def test_only_mdia_handler_counts_not_track_or_movie_metadata():
    invalid_path = atom(b"hdlr", b"\0" * 8 + b"soun" + b"\0" * 12)
    data = atom(b"ftyp", b"isom\0\0\0\0") + atom(
        b"moov", atom(b"trak", invalid_path + atom(b"mdia", atom(
            b"hdlr", b"\0" * 8 + b"vide" + b"\0" * 12
        )))
    )
    assert probe_with(Source(data)) is False


@pytest.mark.parametrize("handlers,expected", [((b"vide", b"soun"), True), ((b"vide",), False)])
def test_skips_mdat_to_tail_moov_without_downloading_media(handlers, expected):
    source = Source(mp4(*handlers, tail=True, extended=True))
    assert probe_with(source) is expected
    assert len(source.requests) == 2
    assert source.downloaded < 70 * 1024
    second_start = int(source.requests[1].headers["range"].split("=")[1].split("-")[0])
    assert second_start > 1024 * 1024


def test_supports_small_complete_200_when_server_ignores_range():
    source = Source(mp4(b"vide", b"soun"), ignore_range=True)
    assert probe_with(source) is True
    assert len(source.requests) == 1
    assert source.downloaded == len(source.body)


def test_refuses_large_ignored_range_before_reading_body():
    source = Source(mp4(b"vide", b"soun", tail=True), ignore_range=True)
    assert probe_with(source) is None
    assert source.downloaded == 0
    assert len(source.requests) == 1
    assert source.streams[0].closed


def test_unknown_length_ignored_range_is_not_downloaded():
    stream = CountingStream(b"x" * (mp4_audio.MAX_PROBE_BYTES * 2))
    assert probe_with(lambda request: httpx.Response(200, stream=stream)) is None
    assert stream.produced == 0 and stream.closed


def test_overrides_range_and_encoding_without_mutating_extractor_headers():
    source = Source(mp4(b"vide", b"soun"))
    original = {"accept-encoding": "gzip", "range": "bytes=100-", "Referer": "https://instagram.com/"}
    assert probe_with(source, headers=original) is True
    request = source.requests[0]
    assert request.headers.get_list("accept-encoding") == ["identity"]
    assert request.headers.get_list("range") == ["bytes=0-65535"]
    assert request.headers["Referer"] == original["Referer"]
    assert original["range"] == "bytes=100-" and original["accept-encoding"] == "gzip"


@pytest.mark.parametrize("headers", [
    {},
    {"Content-Range": "bytes 1-99/100"},
    {"Content-Range": "bytes 0-99/99"},
    {"Content-Range": "bytes 0-999999/1000000"},
    {"Content-Range": "bytes 0-99/*"},
    {"Content-Range": "bytes 0-99/100", "Content-Length": "99"},
    {"Content-Range": "bytes 0-99/100", "Content-Length": "bad"},
    {"Content-Range": "bytes 0-99/100", "Content-Encoding": "gzip"},
    {"Content-Range": "bytes 0-99/100", "Content-Type": "text/html"},
])
def test_invalid_partial_response_is_indeterminate_and_not_read(headers):
    stream = CountingStream(b"x" * 100)
    assert probe_with(lambda request: httpx.Response(206, headers=headers, stream=stream)) is None
    assert stream.produced == 0 and stream.closed


@pytest.mark.parametrize("status", [301, 302, 403, 404, 416, 500])
def test_http_failure_and_redirect_are_not_followed(status):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, headers={"Location": "https://other.test/video.mp4"})

    assert probe_with(respond) is None
    assert len(calls) == 1


@pytest.mark.parametrize("data", [
    b"",
    b"<html>soun</html>",
    struct.pack(">I4s", 4, b"ftyp"),
    struct.pack(">I4sQ", 1, b"ftyp", 12),
    atom(b"ftyp", b"isom"),
    atom(b"ftyp", b"isom\0\0\0\0x"),
    atom(b"moov", track(b"vide") + track(b"soun")),
    atom(b"ftyp", b"isom\0\0\0\0") + atom(b"moov", b"bad"),
    atom(b"ftyp", b"isom\0\0\0\0") + atom(b"moov", atom(b"trak")),
    atom(b"ftyp", b"isom\0\0\0\0") + atom(b"moov", struct.pack(">I4s", 4096, b"trak")),
    mp4(b"vide", b"soun")[:-30],
])
def test_malformed_and_non_mp4_are_indeterminate(data):
    assert probe_with(Source(data)) is None


def test_zero_length_box_extends_to_its_parent_end():
    data = atom(b"ftyp", b"isom\0\0\0\0") + atom(b"moov", track(b"vide"), size_zero=True)
    assert probe_with(Source(data)) is False


def test_truncated_range_body_cannot_establish_no_audio():
    data = mp4(b"vide", b"soun")
    stream = CountingStream(data[:20])

    def respond(request):
        return httpx.Response(206, headers={"Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}"}, stream=stream)

    assert probe_with(respond) is None
    assert stream.closed


def test_changed_total_size_between_range_requests_is_rejected():
    source = Source(mp4(b"vide", b"soun", tail=True))

    def respond(request):
        response = source(request)
        if len(source.requests) == 2:
            response.headers["Content-Range"] = response.headers["Content-Range"].rsplit("/", 1)[0] + "/9999999"
        return response

    assert probe_with(respond) is None
    assert source.streams[-1].produced == 0


def test_timeout_returns_unknown_without_logging_signed_url(caplog):
    def fail(request):
        raise httpx.ReadTimeout("private signed URL signature=secret", request=request)

    assert probe_with(fail) is None
    assert "secret" not in caplog.text


def test_total_deadline_stops_slow_body_without_new_requests(monkeypatch):
    current = [0.0]
    monkeypatch.setattr(mp4_audio, "monotonic", lambda: current[0])

    class SlowStream(CountingStream):
        def __iter__(self):
            for chunk in super().__iter__():
                current[0] += 3.0
                yield chunk

    body = mp4(b"vide", b"soun", tail=True)[:65536]
    stream = SlowStream(body)
    calls = []

    def respond(request):
        calls.append(request)
        assert 0 < request.extensions["timeout"]["read"] <= 5.0
        assert 0 < request.extensions["timeout"]["connect"] <= 4.0
        return httpx.Response(206, headers={"Content-Range": "bytes 0-65535/2000000"}, stream=stream)

    assert probe_with(respond) is None
    assert len(calls) == 1 and stream.produced == 3 * stream.chunk_size
    assert stream.closed


def test_request_and_aggregate_byte_limits_on_sparse_boxes():
    data = atom(b"ftyp", b"isom\0\0\0\0")
    data += b"".join(atom(b"free", b"x" * 70000) for _ in range(10))
    data += atom(b"moov", track(b"vide") + track(b"soun"))
    source = Source(data)
    assert probe_with(source) is None
    assert len(source.requests) == mp4_audio.MAX_PROBE_REQUESTS
    assert source.downloaded == mp4_audio.MAX_PROBE_BYTES
    assert all(stream.closed for stream in source.streams)


def test_many_small_boxes_are_bounded():
    data = atom(b"ftyp", b"isom\0\0\0\0")
    data += atom(b"moov", atom(b"free") * (mp4_audio._MAX_BOXES + 1) + track(b"soun"))
    assert probe_with(Source(data)) is None


@pytest.mark.parametrize("has_audio", [False, True])
@pytest.mark.parametrize("faststart", [False, True])
def test_real_generated_mp4_headers(tmp_path, has_audio, faststart):
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is optional and used only to generate test fixtures")
    target = tmp_path / "sample.mp4"
    args = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
        "-i", "color=c=black:s=64x64:r=2:d=0.5",
    ]
    if has_audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.5"]
    args += ["-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p"]
    if has_audio:
        args += ["-c:a", "aac", "-shortest"]
    if faststart:
        args += ["-movflags", "+faststart"]
    subprocess.run(
        args + [str(target)], check=True, capture_output=True, timeout=20,
        **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
    )
    assert probe_with(Source(target.read_bytes())) is has_audio


@pytest.mark.parametrize("audio", [True, False])
@pytest.mark.parametrize("changed", ["none", "etag", "size", "ignored"])
def test_tail_probe_reuses_held_prefix_and_rejects_changed_body(audio, changed):
    data = mp4(*([b"vide", b"soun"] if audio else [b"vide"]), tail=True)
    source = Source(data, ignore_range=changed == "ignored")
    seed = mp4_audio.ProbeSeed(data[:65536], len(data) + (changed == "size"), '"v1"', None)

    def handler(request):
        response = source(request)
        response.headers["etag"] = '"v2"' if changed == "etag" else '"v1"'
        return response

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with patch.object(mp4_audio.httpx, "Client", return_value=client):
        result = mp4_audio.probe_mp4_audio("https://example.invalid/v.mp4", seed=seed)
    assert result is (audio if changed == "none" else None)
    assert len(source.requests) == 1
    assert not source.requests[0].headers["range"].startswith("bytes=0-")
    assert source.downloaded < 65536
