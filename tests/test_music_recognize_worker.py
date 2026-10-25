import asyncio
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
import wave

import httpx
import pytest

from app.full_music import _run_process
from app.music import MusicRecognitionError, MusicService
from app.music_recognize_worker import recognize
from app.config import Settings
from app import music_recognize_worker as worker


def pcm_segment(path):
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\x00\x00" * 16000)
    return path


def test_native_protocol_does_not_import_the_large_shazamio_dependency_tree(tmp_path):
    source = pcm_segment(tmp_path / "sample.wav")
    script = r'''
import asyncio, json, sys
import httpx
from pathlib import Path
from app.music_recognize_worker import recognize

original_client = httpx.AsyncClient
def handler(request):
    return httpx.Response(200, json={"matches": [], "track": {}})
def client(*args, **kwargs):
    return original_client(*args, transport=httpx.MockTransport(handler), **kwargs)
httpx.AsyncClient = client
result = asyncio.run(recognize(Path(sys.argv[1])))
forbidden = [name for name in sys.modules if name.split(".", 1)[0] in {"shazamio", "numpy", "pydub"}]
print(json.dumps({"result": result, "forbidden": forbidden}))
'''
    completed = subprocess.run([sys.executable, "-c", script, str(source)],
        capture_output=True, text=True, timeout=25)
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["result"]["matches"] == []
    assert result["forbidden"] == []


def mock_native_protocol(monkeypatch, response):
    seen = {}

    class NativeRecognizer:
        def __init__(self, *, segment_duration_seconds):
            seen["duration"] = segment_duration_seconds

        async def recognize_path(self, *, value, options):
            seen["source"], seen["options"] = value, options
            return SimpleNamespace(signature=SimpleNamespace(uri="data:audio/vnd.shazam.sig;base64,example", samples=12000),
                timestamp=123456789)

    def handle(request):
        seen["request"] = request
        seen["requests"] = seen.get("requests", 0) + 1
        return response(request)

    original_client = httpx.AsyncClient

    def client(*args, **kwargs):
        seen["client_options"] = kwargs
        return original_client(*args, transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setitem(sys.modules, "shazamio_core", SimpleNamespace(Recognizer=NativeRecognizer))
    monkeypatch.setattr(httpx, "AsyncClient", client)
    return seen


@pytest.mark.asyncio
async def test_native_fingerprint_wire_contract_and_sanitized_response(monkeypatch, tmp_path):
    def response(request):
        return httpx.Response(200, json={"matches": [{"unneeded": "ignored"}], "track": {
            "title": "T" * 500, "subtitle": "A" * 500, "url": "U" * 3000,
            "key": "123", "trackadamid": "456", "private": "discarded",
        }, "provider_secret": "discarded"})

    seen = mock_native_protocol(monkeypatch, response)
    result = await recognize(pcm_segment(tmp_path / "sample.wav"))
    request = seen["request"]
    assert request.method == "POST"
    assert request.url.scheme == "https" and request.url.host == "amp.shazam.com"
    assert request.url.path.startswith("/discovery/v5/en-US/GB/iphone/-/tag/")
    assert request.url.params["shazamapiversion"] == "v3"
    assert json.loads(request.content) == {
        "timezone": "Europe/Moscow", "signature": {"uri": "data:audio/vnd.shazam.sig;base64,example", "samplems": 12000},
        "timestamp": 123456789, "context": {}, "geolocation": {},
    }
    assert seen["duration"] == 12 and seen["options"] is None
    assert seen["client_options"]["trust_env"] is False
    assert seen["client_options"]["follow_redirects"] is False
    assert "authorization" not in request.headers and "cookie" not in request.headers
    assert result == {"matches": [{}], "track": {
        "title": "T" * 300, "subtitle": "A" * 300, "url": "U" * 2048, "key": "123", "trackadamid": "456",
    }}


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"not json", b"{}", b'{"matches":{}}', b'{"matches":[{}],"track":["bad"]}'])
async def test_malformed_provider_responses_are_rejected(monkeypatch, tmp_path, body):
    mock_native_protocol(monkeypatch, lambda request: httpx.Response(200, content=body))
    with pytest.raises(ValueError):
        await recognize(pcm_segment(tmp_path / "sample.wav"))


@pytest.mark.asyncio
async def test_provider_response_byte_limit_does_not_depend_on_content_length(monkeypatch, tmp_path):
    class LargeResponse(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(worker.MAX_RESPONSE_BYTES // 16384 + 1):
                yield b"x" * 16384

    mock_native_protocol(monkeypatch, lambda request: httpx.Response(200, stream=LargeResponse()))
    with pytest.raises(ValueError, match="response exceeds"):
        await recognize(pcm_segment(tmp_path / "sample.wav"))


@pytest.mark.asyncio
async def test_declared_oversize_response_is_rejected_before_body(monkeypatch, tmp_path):
    mock_native_protocol(monkeypatch, lambda request: httpx.Response(200,
        headers={"content-length": str(worker.MAX_RESPONSE_BYTES + 1)}, content=b"{}"))
    with pytest.raises(ValueError, match="response length"):
        await recognize(pcm_segment(tmp_path / "sample.wav"))


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 429, 503])
async def test_provider_errors_do_not_redirect_or_retry(monkeypatch, tmp_path, status):
    seen = mock_native_protocol(monkeypatch, lambda request: httpx.Response(status,
        headers={"location": "https://untrusted.test/private", "retry-after": "120"}, content=b"provider secret"))
    with pytest.raises(httpx.HTTPStatusError):
        await recognize(pcm_segment(tmp_path / "sample.wav"))
    assert seen["requests"] == 1


@pytest.mark.asyncio
async def test_transient_provider_throttle_retries_once_after_closing_response(monkeypatch, tmp_path):
    responses = iter([429, 200])
    seen = mock_native_protocol(monkeypatch, lambda request: httpx.Response(next(responses),
        headers={"retry-after": "0"}, json={"matches": [], "track": {}}))
    result = await recognize(pcm_segment(tmp_path / "sample.wav"))
    assert result["matches"] == [] and seen["requests"] == 2


@pytest.mark.asyncio
async def test_fingerprint_batch_does_not_burst_parallel_provider_requests(monkeypatch, tmp_path):
    active, peak = 0, 0
    async def recognize_one(path, *, client):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        return {"matches": [], "track": {}}
    monkeypatch.setattr(worker, "recognize", recognize_one)
    result = await worker.recognize_batch([pcm_segment(tmp_path / "one.wav"), pcm_segment(tmp_path / "two.wav")])
    assert len(result) == 2 and peak == 1


@pytest.mark.asyncio
async def test_provider_throttle_prevents_immediate_repeat_worker(monkeypatch):
    run = AsyncMock(return_value=(2, b'{"kind":"HTTPStatusError","status":429}'))
    monkeypatch.setattr("app.full_music._run_process", run)
    service = MusicService(Settings(_env_file=None))
    try:
        with pytest.raises(MusicRecognitionError):
            await service._recognize_payload("one.wav")
        with pytest.raises(MusicRecognitionError):
            await service._recognize_payload("two.wav")
        assert run.await_count == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_provider_cooldown_honors_retry_delay_then_recovers(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("app.music.monotonic", lambda: now[0])
    run = AsyncMock(side_effect=[(2, b'{"kind":"HTTPStatusError","status":429,"retry_after":120}'),
        (0, b'{"matches":[],"track":{}}')])
    monkeypatch.setattr("app.full_music._run_process", run)
    service = MusicService(Settings(_env_file=None))
    try:
        with pytest.raises(MusicRecognitionError):
            await service._recognize_payload("one.wav")
        now[0] += 119
        with pytest.raises(MusicRecognitionError):
            await service._recognize_payload("two.wav")
        assert run.await_count == 1
        now[0] += 1
        assert (await service._recognize_payload("two.wav"))["matches"] == []
        assert run.await_count == 2
    finally:
        await service.close()


def test_worker_entrypoint_never_prints_exception_diagnostics(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["worker", "sample.wav"])
    monkeypatch.setattr(worker, "recognize", AsyncMock(side_effect=ValueError("PRIVATE https://token.test/secret")))
    assert worker.main() == 2
    output = capsys.readouterr().out
    assert json.loads(output) == {"error":"recognition_unavailable","kind":"ValueError","status":None}
    assert "PRIVATE" not in output and "token.test" not in output


def test_batch_provider_status_survives_grouping_without_exposing_a_url(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["worker", "--batch", "one.wav", "two.wav"])
    request = httpx.Request("POST", "https://private.test/credential")
    error = httpx.HTTPStatusError("PRIVATE", request=request, response=httpx.Response(429, request=request))
    monkeypatch.setattr(worker, "recognize_batch", AsyncMock(side_effect=ExceptionGroup("PRIVATE", [error])))
    assert worker.main() == 2
    output = capsys.readouterr().out
    assert json.loads(output) == {"error": "recognition_unavailable", "kind": "HTTPStatusError", "status": 429, "retry_after": 30}
    assert "PRIVATE" not in output and "private.test" not in output


@pytest.mark.asyncio
async def test_worker_memory_pressure_returns_a_safe_busy_response(monkeypatch):
    from app.full_music import FullMusicBusy
    from app.music import MusicBusy
    monkeypatch.setattr("app.full_music._run_process", AsyncMock(side_effect=FullMusicBusy("Server xotirasi hozir band.")))
    service = MusicService(Settings(_env_file=None))
    try:
        with pytest.raises(MusicBusy, match="xotirasi"):
            await service._recognize_payload("sample.wav")
    finally:
        await service.close()


def test_worker_entrypoint_bounds_output(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["worker", "sample.wav"])
    monkeypatch.setattr(worker, "recognize", AsyncMock(return_value={"oversize": "X" * worker.MAX_OUTPUT_BYTES}))
    assert worker.main() == 2
    assert json.loads(capsys.readouterr().out) == {"error":"recognition_unavailable","kind":"ValueError","status":None}


@pytest.mark.asyncio
async def test_native_child_returns_only_the_validated_recognition_contract(monkeypatch, tmp_path):
    run = AsyncMock(return_value=(0, b'{"matches":[{}],"track":{"title":"Song","subtitle":"Artist","key":"123","trackadamid":"456"}}'))
    monkeypatch.setattr("app.full_music._run_process", run)
    service = MusicService(Settings(TEMP_DIR=str(tmp_path)))
    match = await service._recognize_file(tmp_path / "sample.wav")
    assert match.shazam_key == "123" and match.apple_music_id == "456"
    assert run.await_args.args[1:3] == ("-m", "app.music_recognize_worker")
    assert service._shazam is None and service._http is None
    await service.close()


@pytest.mark.asyncio
async def test_native_child_failure_does_not_expose_provider_diagnostics(monkeypatch, tmp_path):
    monkeypatch.setattr("app.full_music._run_process", AsyncMock(return_value=(2, b'PRIVATE ERROR')))
    service = MusicService(Settings(TEMP_DIR=str(tmp_path)))
    with pytest.raises(MusicRecognitionError, match="vaqtincha") as failure:
        await service._recognize_file(tmp_path / "sample.wav")
    assert "PRIVATE" not in str(failure.value)
    await service.close()


@pytest.mark.asyncio
async def test_two_verification_samples_share_one_child_and_preserve_order(monkeypatch, tmp_path):
    payload = {"matches": [{}], "track": {"title": "Song", "subtitle": "Artist", "key": "123"}}
    run = AsyncMock(return_value=(0, json.dumps([payload, payload]).encode()))
    monkeypatch.setattr("app.full_music._run_process", run)
    service = MusicService(Settings(TEMP_DIR=str(tmp_path)))
    paths = [tmp_path / "first.wav", tmp_path / "second.wav"]
    try:
        results = await service._recognize_files(paths)
        assert [result.shazam_key for result in results] == ["123", "123"]
        run.assert_awaited_once()
        assert run.await_args.args[-3:] == ("--batch", *paths)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_batch_worker_preserves_sample_order(monkeypatch, tmp_path):
    first, second = pcm_segment(tmp_path / "one.wav"), pcm_segment(tmp_path / "two.wav")
    entered = []
    async def recognize(path, *, client=None):
        entered.append(path)
        return {"matches": [], "track": {}}
    monkeypatch.setattr(worker, "recognize", recognize)
    result = await asyncio.wait_for(worker.recognize_batch([first, second]), timeout=1)
    assert len(result) == 2 and entered == [first, second]


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{}, [], [{"matches": []}], [{"matches": []}, {"bad": True}]])
async def test_batch_child_rejects_incomplete_or_malformed_results(monkeypatch, tmp_path, payload):
    monkeypatch.setattr("app.full_music._run_process", AsyncMock(return_value=(0, json.dumps(payload).encode())))
    service = MusicService(Settings(TEMP_DIR=str(tmp_path)))
    try:
        with pytest.raises(MusicRecognitionError):
            await service._recognize_files([tmp_path/"one.wav", tmp_path/"two.wav"])
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_batch_worker_does_not_request_second_sample_after_provider_error(monkeypatch, tmp_path):
    entered = []
    async def recognize(path, *, client=None):
        entered.append(path.name)
        raise ValueError("provider error")
    monkeypatch.setattr(worker, "recognize", recognize)
    with pytest.raises(ValueError):
        await worker.recognize_batch([pcm_segment(tmp_path/"one.wav"), pcm_segment(tmp_path/"two.wav")])
    assert entered == ["one.wav"]


@pytest.mark.asyncio
async def test_oversize_segment_rejected_before_loading_native_dependencies(tmp_path):
    source = tmp_path / "large.wav"
    source.write_bytes(b"x" * (512 * 1024 + 1))
    with pytest.raises(ValueError, match="limit"):
        await recognize(source)
