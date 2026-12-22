"""Select a checked Rust launcher at the existing site path or restore the previous one."""
import fcntl
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import requests
from dotenv import dotenv_values

os.umask(0o077)
operation, previous, release = sys.argv[1:]
root = Path("/home/zubayr/mediahub")
assert root == Path.cwd().resolve() == Path.home() / "mediahub"
assert all(re.fullmatch("[0-9a-f]{40}", x) for x in (previous, release))
assert previous != release
old = root / ".runtime" / ("rust-" + previous)
new = root / ".runtime" / ("rust-" + release)
assert old.resolve() == old and new.resolve() == new
start = root / ".runtime" / "rust-9e19c625b32a93d065189868edbb6ceff7fedcd5" / "start"
assert start.resolve() == start
candidate = new / "start"
backup = new / "previous-start"
for path in (start, candidate, new / "mediahub", old / "mediahub"):
    assert path.is_file() and not path.is_symlink() and os.access(path, os.X_OK)
lock = (new / "switch.lock").open("a")
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
forward = ('#!/usr/bin/env bash\nset -eu\nexec "' + str(candidate) + '" "$@"\n').encode()


def revision(launcher):
    return subprocess.check_output([launcher, "revision"], stderr=subprocess.DEVNULL, timeout=12).decode().strip()


def replace(data):
    with tempfile.NamedTemporaryFile(dir=start.parent, prefix=".new-launcher-", delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(), 0o700)
        os.fsync(f.fileno())
    try:
        subprocess.run(["bash", "-n", tmp], check=True, capture_output=True)
        os.replace(tmp, start)
    finally:
        tmp.unlink(missing_ok=True)


def health(expected, idle):
    h = requests.get("https://zubayr.alwaysdata.net/health", timeout=12, allow_redirects=False)
    assert h.status_code == 200
    state = h.json()
    assert state["runtime"] == "rust" and state["mode"] == "webhook"
    assert state["database"] == "ok" and state["status"] == "ok"
    assert state["revision"] == expected
    if expected == release:
        assert state["telegram_api"] == "cloud" and state["resident_extractors"] == 1
    if idle:
        assert all(state[k]["active"] == 0 for k in ("media_worker_slots", "update_worker_slots"))
    settings = dotenv_values(".env")
    assert settings["PUBLIC_BASE_URL"].rstrip("/") == "https://zubayr.alwaysdata.net"
    token = settings["TELEGRAM_BOT_TOKEN"]
    assert re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token)
    try:
        resp = requests.get("https://api.telegram.org/bot" + token + "/getWebhookInfo",
                            timeout=15, allow_redirects=False)
        info = resp.json()["result"]
        assert resp.status_code == 200 and info["url"] == "https://zubayr.alwaysdata.net" + settings.get("WEBHOOK_PATH", "/telegram/webhook")
        if idle:
            assert info["pending_update_count"] == 0
    except Exception:
        raise SystemExit("Telegram webhook or pending updates check failed.") from None
    print("Health, PostgreSQL, webhook and delivery mode verified.")


assert revision(old / "mediahub") == previous
if operation == "rollback":
    assert start.read_bytes() == forward and backup.is_file() and not backup.is_symlink()
    assert hashlib.sha256(backup.read_bytes()).hexdigest() == (new / "previous-start.sha256").read_text().strip()
    replace(backup.read_bytes())
    assert revision(start) == previous
    print("Previous launcher restored for the next restart.")
    sys.exit(0)

assert operation in {"prepare", "verify"}
assert revision(candidate) == release
assert hashlib.sha256((new / "mediahub").read_bytes()).hexdigest() == (new / "mediahub.sha256").read_text().split()[0]
if operation == "verify":
    health(release, idle=False)
    subprocess.run([candidate, "verify"], check=True, capture_output=True, timeout=40)
    print("The new Rust release is serving the Telegram webhook.")
    sys.exit(0)

assert revision(start) == previous
original = start.read_bytes()
assert original == ('#!/usr/bin/env bash\nset -eu\nexec "' + str(old / "start") + '" "$@"\n').encode()
subprocess.run([candidate, "check"], check=True, capture_output=True, timeout=75)
if not backup.exists():
    with backup.open("xb") as f:
        f.write(original)
        os.fchmod(f.fileno(), 0o700)
    (new / "previous-start.sha256").write_text(hashlib.sha256(original).hexdigest() + "\n")
assert not backup.is_symlink() and backup.read_bytes() == original
assert (new / "previous-start.sha256").read_text().strip() == hashlib.sha256(original).hexdigest()
health(previous, idle=True)
assert start.read_bytes() == original
replace(forward)
try:
    assert revision(start) == release
except BaseException:
    if start.read_bytes() == forward:
        replace(original)
    raise
print("Prepared a single site restart. The previous launcher and binary are preserved.")
