"""Reuse verified CA stores without sharing HTTP sessions or cookie jars."""

from functools import lru_cache
import os
import ssl
from threading import Lock

import certifi


_lock = Lock()


@lru_cache(maxsize=4)
def _context(cafile, capath):
    return ssl.create_default_context(cafile=cafile, capath=capath)


def http_ssl_context(*, trust_env=True):
    # Match HTTPX's default CA selection, including administrator overrides.
    # Cookie jars, connection pools and headers stay private to each client.
    cafile = os.environ.get("SSL_CERT_FILE") if trust_env else None
    capath = os.environ.get("SSL_CERT_DIR") if trust_env and not cafile else None
    if not cafile and not capath:
        cafile = certifi.where()
    # lru_cache alone can initialize the same cold key in multiple threads.
    with _lock:
        return _context(cafile, capath)
