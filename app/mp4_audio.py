"""Inspect MP4 track headers without downloading or decoding the video.

This is a conservative, bounded probe: ``None`` means that the file could not
be inspected, not that it has no audio. Only a complete, valid movie header
containing a video track can establish ``False``.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import re
from time import monotonic
from typing import Literal

import httpx

from .http_tls import http_ssl_context


MAX_PREFIX_BYTES = 256 * 1024
MAX_PROBE_BYTES = 512 * 1024
MAX_PROBE_REQUESTS = 8
PROBE_TIMEOUT_SECONDS = 8.0
_CONNECT_TIMEOUT_SECONDS = 4.0
_READ_TIMEOUT_SECONDS = 5.0
_RANGE_BYTES = 64 * 1024
_MAX_BOXES = 4096
_CONTENT_RANGE = re.compile(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)")


class _Indeterminate(Exception):
    """Internal control flow; never carries a source URL or response body."""


@dataclass(frozen=True, slots=True)
class _Box:
    kind: bytes
    payload: int
    end: int


@dataclass(frozen=True, slots=True)
class ProbeSeed:
    prefix: bytes
    total: int
    etag: str | None
    modified: str | None


class _Reader:
    def __init__(
        self, client: httpx.Client, url: str, headers: Mapping[str, str] | None
    ) -> None:
        self.client = client
        self.url = url
        self.headers = httpx.Headers(headers)
        self.headers["Accept-Encoding"] = "identity"
        self.deadline = monotonic() + PROBE_TIMEOUT_SECONDS
        self.bytes_read = 0
        self.requests = 0
        self.total: int | None = None
        self.can_seek = True
        self.windows: list[tuple[int, bytes]] = []
        self.boxes = 0
        self.seed: ProbeSeed | None = None

    def remaining_time(self) -> float:
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise _Indeterminate
        return remaining

    def read(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or length > MAX_PROBE_BYTES:
            raise _Indeterminate
        result = bytearray()
        while len(result) < length:
            self.remaining_time()
            position = offset + len(result)
            if self.total is not None and position >= self.total:
                raise _Indeterminate
            for start, content in self.windows:
                if start <= position < start + len(content):
                    amount = min(length - len(result), start + len(content) - position)
                    result.extend(content[position - start:position - start + amount])
                    break
            else:
                self._fetch(position)
        return bytes(result)

    @staticmethod
    def _length(value: str | None) -> int | None:
        if value is None:
            return None
        if not value.isascii() or not value.isdecimal():
            raise _Indeterminate
        return int(value)

    def _fetch(self, offset: int) -> None:
        budget = MAX_PROBE_BYTES - self.bytes_read
        if (
            budget <= 0
            or self.requests >= MAX_PROBE_REQUESTS
            or (self.windows and not self.can_seek)
        ):
            raise _Indeterminate
        end = offset + min(_RANGE_BYTES, budget) - 1
        if self.total is not None:
            end = min(end, self.total - 1)
        if end < offset:
            raise _Indeterminate
        headers = self.headers.copy()
        headers["Range"] = f"bytes={offset}-{end}"
        remaining = self.remaining_time()
        timeout = httpx.Timeout(
            connect=min(_CONNECT_TIMEOUT_SECONDS, remaining),
            read=min(_READ_TIMEOUT_SECONDS, remaining),
            write=min(_READ_TIMEOUT_SECONDS, remaining),
            pool=min(_READ_TIMEOUT_SECONDS, remaining),
        )
        self.requests += 1
        # Redirects are deliberately not followed: each probe has a strict
        # request budget, and extraction already supplies the CDN file URL.
        with self.client.stream(
            "GET", self.url, headers=headers, timeout=timeout, follow_redirects=False
        ) as response:
            self.remaining_time()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise _Indeterminate
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type.startswith("text/") or content_type in {
                "application/json", "application/xhtml+xml",
            }:
                raise _Indeterminate
            length = self._length(response.headers.get("content-length"))
            if self.seed is not None:
                if (response.status_code != 206
                        or response.headers.get("etag") != self.seed.etag
                        or response.headers.get("last-modified") != self.seed.modified):
                    raise _Indeterminate
            if response.status_code == 206:
                match = _CONTENT_RANGE.fullmatch(response.headers.get("content-range", ""))
                if match is None:
                    raise _Indeterminate
                first, last, total = map(int, match.groups())
                if first != offset or not first <= last <= end or total <= last:
                    raise _Indeterminate
                if self.total is not None and total != self.total:
                    raise _Indeterminate
                self.total = total
                expected = last - first + 1
                if length is not None and length != expected:
                    raise _Indeterminate
            elif response.status_code == 200:
                # An ignored Range is usable only as a small complete file.
                # Reject a large/unknown body before reading it; attempting
                # to reach a tail moov in such a body would download video.
                if offset != 0 or "content-range" in response.headers:
                    raise _Indeterminate
                if length is None or not 0 < length <= budget:
                    raise _Indeterminate
                self.total = length
                self.can_seek = False
                expected = length
            else:
                raise _Indeterminate
            if expected > budget:
                raise _Indeterminate
            data = bytearray()
            chunks = response.iter_raw()
            while len(data) < expected:
                self.remaining_time()
                try:
                    chunk = next(chunks)
                except StopIteration:
                    raise _Indeterminate from None
                self.remaining_time()
                if len(chunk) > expected - len(data):
                    raise _Indeterminate
                self.bytes_read += len(chunk)
                data.extend(chunk)
            self.windows.append((offset, bytes(data)))

    def box(self, offset: int, parent_end: int | None) -> _Box:
        self.boxes += 1
        if self.boxes > _MAX_BOXES:
            raise _Indeterminate
        if parent_end is not None and parent_end - offset < 8:
            raise _Indeterminate
        header = self.read(offset, 8)
        size = int.from_bytes(header[:4], "big")
        header_size = 8
        if size == 1:
            if parent_end is not None and parent_end - offset < 16:
                raise _Indeterminate
            size = int.from_bytes(self.read(offset + 8, 8), "big")
            header_size = 16
        elif size == 0:
            limit = parent_end if parent_end is not None else self.total
            if limit is None:
                raise _Indeterminate
            size = limit - offset
        end = offset + size
        if size < header_size or (parent_end is not None and end > parent_end):
            raise _Indeterminate
        if self.total is not None and end > self.total:
            raise _Indeterminate
        return _Box(header[4:8], offset + header_size, end)


def _children(reader: _Reader, parent: _Box):
    offset = parent.payload
    while offset < parent.end:
        child = reader.box(offset, parent.end)
        yield child
        offset = child.end


def _track_handler(reader: _Reader, track: _Box) -> bytes:
    handler: bytes | None = None
    media_count = 0
    for child in _children(reader, track):
        if child.kind != b"mdia":
            continue
        media_count += 1
        if media_count > 1:
            raise _Indeterminate
        for media_child in _children(reader, child):
            if media_child.kind != b"hdlr":
                continue
            # FullBox version/flags, pre_defined, handler_type, reserved[3].
            if handler is not None or media_child.end - media_child.payload < 24:
                raise _Indeterminate
            header = reader.read(media_child.payload, 12)
            if header[0] != 0:
                raise _Indeterminate
            handler = header[8:12]
    if handler is None:
        raise _Indeterminate
    return handler


def _inspect(reader: _Reader) -> bool | None:
    offset = 0
    found_file_type = False
    while reader.total is None or offset < reader.total:
        box = reader.box(offset, reader.total)
        if box.kind == b"ftyp":
            # major_brand + minor_version, then zero or more four-byte brands.
            if found_file_type or box.end - box.payload < 8 or (box.end - box.payload) % 4:
                raise _Indeterminate
            found_file_type = True
        elif box.kind == b"moov":
            if not found_file_type:
                raise _Indeterminate
            handlers = {
                _track_handler(reader, child)
                for child in _children(reader, box)
                if child.kind == b"trak"
            }
            if b"soun" in handlers:
                return True
            return False if b"vide" in handlers else None
        elif not found_file_type and box.kind not in {b"free", b"skip", b"wide"}:
            raise _Indeterminate
        offset = box.end
    return None


def probe_mp4_audio(
    url: str, headers: Mapping[str, str] | None = None, *, seed: ProbeSeed | None = None
) -> bool | None:
    """Return whether an MP4 has an audio track, or ``None`` if unknown.

    Reads at most 512 KiB of advertised response bodies in at most eight
    requests. A monotonic eight-second budget and short per-read timeouts
    bound slow sources. No video samples are decoded, no file is created,
    and neither URLs nor network exceptions are logged or propagated.
    """
    try:
        with httpx.Client(verify=http_ssl_context()) as client:
            reader = _Reader(client, url, headers)
            if seed is not None:
                if not 0 < len(seed.prefix) <= min(seed.total, MAX_PROBE_BYTES):
                    return None
                reader.total = seed.total
                reader.seed = seed
                reader.windows.append((0, seed.prefix))
                reader.bytes_read = len(seed.prefix)
            return _inspect(reader)
    except (_Indeterminate, httpx.HTTPError, ValueError, TypeError, OverflowError):
        return None


def inspect_prefix(data: bytes, total: int) -> Literal["audible", "seek", "unknown"]:
    """Only complete movie metadata can confirm audio. A seek still requires a validated probe."""
    if not 16 <= len(data) <= MAX_PREFIX_BYTES or data[4:8] != b"ftyp":
        return "unknown"
    reader = _Reader(None, "", None)
    reader.windows = [(0, data)]
    reader.can_seek = False
    offset = 0
    try:
        while offset < len(data):
            box = reader.box(offset, None)
            # No further prefix chunk can contain the movie header. Reuse
            # the existing range reader and its size and validator checks.
            if box.kind == b"mdat" and MAX_PREFIX_BYTES <= box.end <= total - 8:
                return "seek"
            if box.end > len(data):
                return "unknown"
            if box.kind == b"moov":
                tracks = [_track_handler(reader, child) for child in _children(reader, box)
                          if child.kind == b"trak"]
                if tracks.count(b"vide") == 1 and b"soun" in tracks:
                    return "audible"
                return "unknown"
            if box.kind not in {b"ftyp", b"free", b"skip", b"wide"}:
                return "unknown"
            if box.kind == b"ftyp" and (offset or box.end - box.payload < 8
                                       or (box.end - box.payload) % 4):
                return "unknown"
            offset = box.end
    except _Indeterminate:
        pass
    return "unknown"


def audible_prefix(data: bytes) -> bool:
    return inspect_prefix(data, len(data)) == "audible"
