from concurrent.futures import ThreadPoolExecutor
import ssl
from unittest.mock import patch

import certifi
import pytest

from app import http_tls


@pytest.fixture(autouse=True)
def isolate_ca_configuration(monkeypatch):
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    http_tls._context.cache_clear()
    yield
    http_tls._context.cache_clear()


def test_reused_context_keeps_certificate_and_hostname_verification():
    with ThreadPoolExecutor(max_workers=4) as executor:
        contexts = list(executor.map(lambda _: http_tls.http_ssl_context(), range(16)))
    first = contexts[0]
    assert all(context is first for context in contexts)
    assert first.verify_mode == ssl.CERT_REQUIRED
    assert first.check_hostname is True
    assert first.cert_store_stats()["x509_ca"] > 0


@pytest.mark.parametrize("cafile,capath", [("custom-ca.pem", None), (None, "custom-ca-directory"),
                                         ("preferred-ca.pem", "ignored-directory")])
def test_preserves_httpx_environment_ca_precedence(monkeypatch, cafile, capath):
    if cafile:
        monkeypatch.setenv("SSL_CERT_FILE", cafile)
    if capath:
        monkeypatch.setenv("SSL_CERT_DIR", capath)
    with patch("app.http_tls.ssl.create_default_context") as create:
        context = http_tls.http_ssl_context()
        assert http_tls.http_ssl_context() is context
    create.assert_called_once_with(cafile=cafile, capath=None if cafile else capath)


def test_anonymous_client_ignores_environment_ca_and_keeps_separate_ca_context(monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", "configured-private-ca.pem")
    with patch("app.http_tls.ssl.create_default_context") as create:
        create.side_effect = [object(), object()]
        private = http_tls.http_ssl_context()
        public = http_tls.http_ssl_context(trust_env=False)
        assert public is not private
        assert http_tls.http_ssl_context(trust_env=False) is public
    assert create.call_args.kwargs == {"cafile": certifi.where(), "capath": None}


def test_unreadable_configured_ca_fails_closed_instead_of_disabling_verification(monkeypatch, tmp_path):
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing-ca.pem"))
    with pytest.raises(OSError):
        http_tls.http_ssl_context()
