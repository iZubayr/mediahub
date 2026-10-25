"""Small native fingerprint worker without ShazamIO's optional audio stack.

The wire request matches ShazamIO 0.8.1's ``send_recognize_request_v2``.
Importing that high-level client also imports NumPy, pydub and its schema
tree; this worker needs only the installed Rust recognizer and HTTP client.
"""

import asyncio
import json
import math
import os
from pathlib import Path
import sys
from uuid import uuid4
import wave
from contextlib import AsyncExitStack


MAX_SEGMENT_BYTES = 512 * 1024
MAX_RESPONSE_BYTES = 256 * 1024
MAX_OUTPUT_BYTES = 32768
REQUEST_URL = (
    "https://amp.shazam.com/discovery/v5/en-US/GB/iphone/-/tag/{uuid_1}/{uuid_2}"
    "?sync=true&webv3=true&sampling=true&connected=&shazamapiversion=v3"
    "&sharehub=true&hubv5minorversion=v5.1&hidelb=true&video=v3"
)
REQUEST_HEADERS = {
    "X-Shazam-Platform": "IPHONE",
    "X-Shazam-AppVersion": "14.1.0",
    "Accept": "*/*",
    "Accept-Language": "en-US",
    "Accept-Encoding": "gzip, deflate",
    "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 6.0.1; D6603 Build/23.5.A.0.570)",
}


def _validate_segment(path):
    if path.stat().st_size > MAX_SEGMENT_BYTES:
        raise ValueError("Segment exceeds the limit")
    with wave.open(str(path), "rb") as audio:
        if (audio.getnchannels() != 1 or audio.getsampwidth() != 2 or audio.getframerate() != 16000
                or not 0 < audio.getnframes() <= 12 * 16000):
            raise ValueError("Invalid bounded PCM segment")


def _client(connections):
    import httpx
    return httpx.AsyncClient(timeout=httpx.Timeout(20, connect=10), follow_redirects=False,
        trust_env=False, limits=httpx.Limits(max_connections=connections, max_keepalive_connections=connections))


async def _post_signature(client, url, payload):
    for attempt in range(2):
        delay = None
        async with client.stream("POST", url, headers=REQUEST_HEADERS, json=payload) as response:
            if response.status_code == 429 and attempt == 0:
                try:
                    wait = float(response.headers.get("retry-after", "1"))
                    if math.isfinite(wait) and 0 <= wait <= 2:
                        delay = wait
                except (ValueError, OverflowError):
                    pass
            if delay is None:
                response.raise_for_status()
                declared = response.headers.get("content-length")
                if declared is not None and (not declared.isascii() or not declared.isdecimal()
                                              or int(declared) > MAX_RESPONSE_BYTES):
                    raise ValueError("Invalid recognition response length")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=16384):
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise ValueError("Recognition response exceeds the limit")
                    body.extend(chunk)
                return json.loads(body)
        # Release the response/connection before waiting. Longer waits fail
        # into the parent's cooldown rather than blocking an audio worker.
        await asyncio.sleep(delay)


async def recognize(path, *, client=None):
    _validate_segment(path)
    for variable in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "TOKIO_WORKER_THREADS"):
        os.environ[variable] = "1"
    from shazamio_core import Recognizer

    async with AsyncExitStack() as stack, asyncio.timeout(30):
        signature = await Recognizer(segment_duration_seconds=12).recognize_path(value=str(path), options=None)
        payload = {
            "timezone": "Europe/Moscow",
            "signature": {"uri": signature.signature.uri, "samplems": signature.signature.samples},
            "timestamp": signature.timestamp,
            "context": {},
            "geolocation": {},
        }
        url = REQUEST_URL.format(uuid_1=str(uuid4()).upper(), uuid_2=str(uuid4()).upper())
        if client is None:
            client = await stack.enter_async_context(_client(1))
        result = await _post_signature(client, url, payload)
    if not isinstance(result, dict) or not isinstance(result.get("matches"), list):
        raise ValueError("Invalid recognition response")
    track = result.get("track") or {}
    if not isinstance(track, dict):
        raise ValueError("Invalid track")
    safe = {key: value[:limit] for key, limit in (
        ("title", 300), ("subtitle", 300), ("url", 2048), ("key", 30), ("trackadamid", 30)
    ) if isinstance((value := track.get(key)), str)}
    return {"matches": [{}] if result["matches"] else [], "track": safe}


async def recognize_batch(paths):
    if len(paths) != 2 or paths[0] == paths[1]:
        raise ValueError("Expected two distinct local samples")
    for path in paths:
        _validate_segment(path)
    # Serial requests avoid a burst from a shared hosting IP and reuse TLS.
    # Both samples must still pass identity verification in the parent.
    async with _client(1) as client:
        return [await recognize(path, client=client) for path in paths]


def main():
    try:
        if len(sys.argv) == 4 and sys.argv[1] == "--batch":
            result = asyncio.run(recognize_batch([Path(path) for path in sys.argv[2:]]))
        elif len(sys.argv) == 2:
            result = asyncio.run(recognize(Path(sys.argv[1])))
        else:
            raise ValueError("Expected one local segment")
        payload = json.dumps(result, ensure_ascii=True, allow_nan=False)
        if len(payload) > MAX_OUTPUT_BYTES:
            raise ValueError("Recognition result exceeds the limit")
        print(payload)
        return 0
    except Exception as error:
        # TaskGroup wraps the provider's status in an ExceptionGroup. Keep
        # only its safe type/status so failures remain diagnosable without URLs.
        while isinstance(error, BaseExceptionGroup) and error.exceptions:
            error = error.exceptions[0]
        status = getattr(getattr(error, "response", None), "status_code", None)
        detail = {"error":"recognition_unavailable", "kind":type(error).__name__,
                  "status":status if isinstance(status,int) else None}
        if status == 429:
            try:
                wait = float(error.response.headers.get("retry-after", "30"))
                detail["retry_after"] = min(3600, max(30, math.ceil(wait))) if math.isfinite(wait) else 30
            except (ValueError, OverflowError):
                detail["retry_after"] = 30
        print(json.dumps(detail))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
