import httpx
import pytest

import app.restart_service as restart_module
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
@pytest.mark.parametrize("stage", ["health", "telegram", "webhook_info"])
@pytest.mark.parametrize("body", [None, [], "private-response-body", 42])
async def test_live_check_handles_unexpected_json_without_leaking_details(monkeypatch, capsys, stage, body):
    def respond(request):
        if request.url.path == "/health":
            data = body if stage == "health" else {
                "status": "ok", "mode": "webhook", "delivery": "stream", "workers": "embedded",
            }
        else:
            data = body if stage == "telegram" else {"ok": True, "result": body}
        import json
        return httpx.Response(200, content=json.dumps(data))

    cls = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: cls(transport=httpx.MockTransport(respond), **kwargs))
    settings = Settings(TELEGRAM_BOT_TOKEN="123:private-token", PUBLIC_BASE_URL="https://bot.example",
                        TELEGRAM_WEBHOOK_SECRET="s" * 32)
    assert await check_webhook(settings) is False
    output = capsys.readouterr().out
    assert "FAIL:" in output
    assert "private-token" not in output
    assert "private-response-body" not in output


@pytest.mark.asyncio
@pytest.mark.parametrize("command,disabled,expected", [
    ("/venv/python -m app.webhook", False, True),
    ('"/home/example/my venv/bin/python3.12" -u -X dev -W ignore -m app.webhook', False, True),
    ("python3 -OB -Xdev -Wignore -m app.webhook", False, True),
    ("python -m app.standalone", False, False),
    ("python -m app.webhook", True, False),
    ("python -m app.webhook_old", False, False),
    ("echo -m app.webhook", False, False),
    ('python -c "print(123)" -m app.webhook', False, False),
    ("python -V -m app.webhook", False, False),
    ("python -m app.webhook && echo done", False, False),
    ('python -m "app.webhook', False, False),
    ("python -W", False, False),
    ("", False, False),
    (None, False, False),
])
async def test_restart_targets_only_enabled_webhook_service(monkeypatch, command, disabled, expected):
    methods = []

    def respond(request):
        methods.append(request.method)
        assert request.url.host == "api.alwaysdata.com"
        assert request.url.path.startswith("/v1/service/123/")
        assert request.headers["authorization"] == "Basic c2VjcmV0IGFjY291bnQ9ZXhhbXBsZTo="
        if request.method == "POST":
            return httpx.Response(204)
        return httpx.Response(200, json={"command": command, "is_disabled": disabled})

    cls = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: cls(transport=httpx.MockTransport(respond), **kwargs))
    settings = DeploySettings(_env_file=None, ALWAYSDATA_API_TOKEN="secret", ALWAYSDATA_ACCOUNT="example", ALWAYSDATA_SERVICE_ID=123)
    assert await restart(settings) is expected
    assert methods == (["GET", "POST"] if expected else ["GET"])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,command,expected", [
    ("user_program", "/venv/python -m app.webhook", True),
    ("reverse_proxy", "/venv/python -m app.webhook", False),
    ("user_program", "python3 dark_chat.py", False),
    ("user_program", "python -m app.webhook && echo done", False),
])
async def test_restart_site_takes_precedence_and_validates_target(monkeypatch, kind, command, expected):
    requests = []

    def respond(request):
        requests.append(request)
        assert request.url.path.startswith("/v1/site/456/")
        if request.method == "POST":
            assert request.url.path == "/v1/site/456/restart/"
            return httpx.Response(204)
        return httpx.Response(200, json={"type": kind, "command": command})

    cls = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: cls(transport=httpx.MockTransport(respond), **kwargs))
    settings = DeploySettings(_env_file=None, ALWAYSDATA_API_TOKEN="secret", ALWAYSDATA_ACCOUNT="example",
                              ALWAYSDATA_SITE_ID=456, ALWAYSDATA_SERVICE_ID=123)
    assert await restart(settings) is expected
    assert [request.method for request in requests] == (["GET", "POST"] if expected else ["GET"])


def test_deploy_settings_allow_site_without_service():
    settings = DeploySettings(_env_file=None, ALWAYSDATA_API_TOKEN="secret", ALWAYSDATA_ACCOUNT="example",
                              ALWAYSDATA_SITE_ID=456)
    assert settings.site_id == 456
    assert settings.service_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"null", b"[]", b'"private-response-body"', b"not-json"])
async def test_restart_rejects_invalid_service_response_without_printing_it(monkeypatch, capsys, body):
    methods = []

    def respond(request):
        methods.append(request.method)
        return httpx.Response(200, content=body)

    cls = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: cls(transport=httpx.MockTransport(respond), **kwargs))
    settings = DeploySettings(_env_file=None, ALWAYSDATA_API_TOKEN="private-api-token", ALWAYSDATA_ACCOUNT="example", ALWAYSDATA_SERVICE_ID=123)
    assert await restart(settings) is False
    assert methods == ["GET"]
    output = capsys.readouterr().out
    assert "service lookup" in output
    assert "private-api-token" not in output
    assert "private-response-body" not in output


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_method,status", [("GET", 401), ("GET", 404), ("POST", 403), ("POST", 503)])
async def test_restart_http_errors_report_only_operation_and_status(monkeypatch, capsys, failed_method, status):
    methods = []

    def respond(request):
        methods.append(request.method)
        if request.method == failed_method:
            return httpx.Response(status, text="private-response-body private-api-token")
        return httpx.Response(200, json={"command": "python -m app.webhook", "is_disabled": False})

    cls = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: cls(transport=httpx.MockTransport(respond), **kwargs))
    settings = DeploySettings(_env_file=None, ALWAYSDATA_API_TOKEN="private-api-token", ALWAYSDATA_ACCOUNT="example", ALWAYSDATA_SERVICE_ID=123)
    assert await restart(settings) is False
    assert methods == (["GET"] if failed_method == "GET" else ["GET", "POST"])
    output = capsys.readouterr().out
    assert f"HTTP {status}" in output
    assert ("service lookup" if failed_method == "GET" else "service restart") in output
    assert "private-api-token" not in output
    assert "private-response-body" not in output
    assert "https://" not in output


@pytest.mark.asyncio
async def test_restart_network_errors_do_not_print_exception_details(monkeypatch, capsys):
    def respond(request):
        raise httpx.ConnectError("private-exception-detail private-api-token", request=request)

    cls = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: cls(transport=httpx.MockTransport(respond), **kwargs))
    settings = DeploySettings(_env_file=None, ALWAYSDATA_API_TOKEN="private-api-token", ALWAYSDATA_ACCOUNT="example", ALWAYSDATA_SERVICE_ID=123)
    assert await restart(settings) is False
    output = capsys.readouterr().out
    assert "service lookup" in output
    assert "private-api-token" not in output
    assert "private-exception-detail" not in output


@pytest.mark.parametrize("provided,invalid_names", [
    ({}, {"ALWAYSDATA_API_TOKEN", "ALWAYSDATA_ACCOUNT", "ALWAYSDATA_SERVICE_ID"}),
    ({"ALWAYSDATA_API_TOKEN": "private-api-token", "ALWAYSDATA_ACCOUNT": "example"}, {"ALWAYSDATA_SERVICE_ID"}),
    ({"ALWAYSDATA_API_TOKEN": "  ", "ALWAYSDATA_ACCOUNT": "example", "ALWAYSDATA_SERVICE_ID": 123}, {"ALWAYSDATA_API_TOKEN"}),
    ({"ALWAYSDATA_API_TOKEN": "private-api-token", "ALWAYSDATA_ACCOUNT": "private invalid account", "ALWAYSDATA_SERVICE_ID": 123}, {"ALWAYSDATA_ACCOUNT"}),
])
def test_deploy_check_names_invalid_settings_without_values(monkeypatch, provided, invalid_names):
    for name in restart_module.DEPLOY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("sys.argv", ["app.restart_service", "--check"])
    monkeypatch.setattr(restart_module, "DeploySettings", lambda: DeploySettings(_env_file=None, **provided))
    with pytest.raises(SystemExit) as error:
        restart_module.main()
    message = str(error.value)
    for name in restart_module.DEPLOY_VARIABLES:
        assert (name in message) is (name in invalid_names)
    assert "private-api-token" not in message
    assert "private invalid account" not in message


def test_deploy_check_does_not_send_restart(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["app.restart_service", "--check"])
    monkeypatch.setattr(restart_module, "DeploySettings", lambda: DeploySettings(
        _env_file=None, ALWAYSDATA_API_TOKEN="private-api-token", ALWAYSDATA_ACCOUNT="example", ALWAYSDATA_SERVICE_ID=123,
    ))
    monkeypatch.setattr(restart_module, "restart", lambda settings: pytest.fail("--check must not request a restart"))
    restart_module.main()
    output = capsys.readouterr().out
    assert "no restart requested" in output
    assert "private-api-token" not in output
