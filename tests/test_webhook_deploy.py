import httpx
import pytest

from app.check_webhook import check_webhook
from app.config import Settings
from app.restart_service import DeploySettings, restart


@pytest.mark.asyncio
@pytest.mark.parametrize("revision,url,expected", [("new", "https://bot.example/telegram/webhook", True), ("old", "https://bot.example/telegram/webhook", False), ("new", "", False)])
async def test_live_check_is_read_only_and_rejects_old_build_or_wrong_webhook(monkeypatch, revision, url, expected):
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "mode": "webhook", "delivery": "stream", "workers": "embedded", "revision": revision})
        return httpx.Response(200, json={"ok": True, "result": {"url": url, "pending_update_count": 0}})

    cls = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: cls(transport=httpx.MockTransport(respond), **kwargs))
    settings = Settings(TELEGRAM_BOT_TOKEN="123:secret", PUBLIC_BASE_URL="https://bot.example", TELEGRAM_WEBHOOK_SECRET="s" * 32)
    assert await check_webhook(settings, "new") is expected
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("command,disabled,expected", [("/venv/python -m app.webhook", False, True), ("python -m app.standalone", False, False), ("python -m app.webhook", True, False)])
async def test_restart_targets_only_enabled_webhook_service(monkeypatch, command, disabled, expected):
    methods = []

    def respond(request):
        methods.append(request.method)
        assert request.url.host == "api.alwaysdata.com"
        assert request.url.path.startswith("/v1/service/123/")
        return httpx.Response(200, json={"command": command, "is_disabled": disabled})

    cls = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: cls(transport=httpx.MockTransport(respond), **kwargs))
    settings = DeploySettings(_env_file=None, ALWAYSDATA_API_TOKEN="secret", ALWAYSDATA_ACCOUNT="example", ALWAYSDATA_SERVICE_ID=123)
    assert await restart(settings) is expected
    assert methods == (["GET", "POST"] if expected else ["GET"])
