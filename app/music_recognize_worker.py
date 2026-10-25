"""Short-lived fingerprint worker; native audio memory exits with the process."""

import asyncio
import json
import os
from pathlib import Path
import sys
import wave


async def recognize(path):
    if path.stat().st_size > 512 * 1024:
        raise ValueError("Segment exceeds the limit")
    with wave.open(str(path), "rb") as audio:
        if (audio.getnchannels() != 1 or audio.getsampwidth() != 2 or audio.getframerate() != 16000
                or not 0 < audio.getnframes() <= 12 * 16000):
            raise ValueError("Invalid bounded PCM segment")
    for variable in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "TOKIO_WORKER_THREADS"):
        os.environ[variable] = "1"
    import httpx
    from shazamio import Shazam

    class HTTPClient:
        async def request(self, method, url, *args, **kwargs):
            if kwargs.pop("proxy", None) is not None:
                raise ValueError("Proxy not supported")
            response = await client.request(method, url, *args, **kwargs)
            response.raise_for_status()
            return response.json()

    async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=10), follow_redirects=False,
                                 limits=httpx.Limits(max_connections=1, max_keepalive_connections=1)) as client:
        result = await Shazam(http_client=HTTPClient(), segment_duration_seconds=12).recognize(str(path))
    if not isinstance(result, dict) or not isinstance(result.get("matches"), list):
        raise ValueError("Invalid recognition response")
    track = result.get("track") or {}
    if not isinstance(track, dict):
        raise ValueError("Invalid track")
    safe = {key: value[:limit] for key, limit in (
        ("title", 300), ("subtitle", 300), ("url", 2048), ("key", 30), ("trackadamid", 30)
    ) if isinstance((value := track.get(key)), str)}
    return {"matches": [{}] if result["matches"] else [], "track": safe}


def main():
    try:
        if len(sys.argv) != 2:
            raise ValueError("Expected one local segment")
        result = asyncio.run(recognize(Path(sys.argv[1])))
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0
    except Exception:
        print('{"error":"recognition_unavailable"}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
