"""Select a checked Rust launcher at the existing site path or restore the previous one."""
import fcntl
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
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
    h = requests.get("https://zubayr.alwaysdata.net/health", params={"probe": time.time_ns()},
                         headers={"Cache-Control": "no-cache"}, timeout=12, allow_redirects=False)
    assert h.status_code == 200
    state = h.json()
    assert state["runtime"] == "rust" and state["mode"] == "webhook"
    assert state["database"] == "ok" and state["status"] == "ok"
    assert state["revision"] == expected
    if expected == release:
        assert state["telegram_api"] == "cloud" and state["resident_extractors"] == 1
        assert state["update_worker_slots"]["capacity"] == 8
        assert state["audio_memory"]["limit_mib"] == 192
    if idle:
        assert all(state[k]["active"] == 0 for k in ("media_worker_slots", "update_worker_slots"))
        assert all(state["music_slots"][key] == 0 for key in ("active","waiting","audio_active","youtube_active"))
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


def check_capacities():
    # Runtime setting reads have a ten-second TTL.
    for _ in range(8):
        response = requests.get("https://zubayr.alwaysdata.net/health", params={"probe": time.time_ns()},
                         headers={"Cache-Control": "no-cache"}, timeout=12, allow_redirects=False)
        assert response.status_code == 200
        live = response.json()
        assert live["revision"] == release and live["status"] == live["database"] == "ok"
        assert live["runtime"] == "rust" and live["update_worker_slots"]["capacity"] == 8
        assert live["audio_memory"]["limit_mib"] == 192
        slots = live["music_slots"]
        if all(slots[k] == 5 for k in ("capacity", "audio_capacity", "youtube_capacity")):
            print("Live Rust music limits 5 / 5 / 5, 8 workers, 192 MiB temporary audio budget.")
            return
        time.sleep(2)
    raise SystemExit("The service has not confirmed all three music limits.")


def music_status():
    # Never print file names, environment values, media or account details.
    settings = dotenv_values(root / ".env")
    configured = (settings.get("MUSIC_LIBRARY_DIR") or "").strip()
    overridden = bool(re.search(r"\bMUSIC_LIBRARY_DIR\s*=", candidate.read_text()))
    if overridden:
        status = "launcher-override"
    elif not configured:
        status = "not-configured"
    else:
        status = "empty-or-unavailable"
        try:
            with os.scandir(configured) as entries:
                for item in entries:
                    if (re.fullmatch(r"[0-9]{1,24}\.mp3", item.name)
                            and item.is_file(follow_symlinks=False)
                            and item.stat(follow_symlinks=False).st_size > 0):
                        status = "candidate-present"
                        break
        except OSError:
            pass
    print("MediaHub full track collection", status)


def status():
    # Expose only release labels and startup times, never requests or raw log lines.
    import re
    from datetime import datetime, timezone
    switched = start.stat().st_mtime
    print("Launcher selection UTC", datetime.fromtimestamp(switched, tz=timezone.utc).isoformat(timespec="seconds"))
    assert start.read_bytes() == forward and revision(start) == release
    response = requests.get("https://zubayr.alwaysdata.net/health", timeout=15, allow_redirects=False,
                            params={"check": int(time.time())}, headers={"Cache-Control": "no-cache"})
    assert response.status_code == 200
    state = response.json()
    def label(sha):
        return "new" if sha == release else "prior" if sha == previous else "other"
    print("Selected new, serving", label(state["revision"]), "workers", int(state["update_worker_slots"]["capacity"]))
    location = (Path.home() / "admin/logs/sites").resolve()
    paths = []
    for p in location.rglob("*"):
        if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(location):
            if p.suffix not in {".gz", ".bz2", ".xz"}:
                paths.append(p)
    found = set()
    recent = 0
    for path in sorted(paths, key=lambda p: p.stat().st_mtime)[-8:]:
        recent += int(path.stat().st_mtime >= switched)
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size-(4 << 20)))
            data = f.read(4 << 20)
        for line in data.decode("utf-8", "replace").splitlines():
            if "MediaHub ready" not in line:
                continue
            line = re.sub(r"\x1b\[[0-9;]*m", "", line)
            stamp = re.search(r"\b20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z", line)
            if stamp and (release in line or previous in line):
                dt = datetime.fromisoformat(stamp[0].replace("Z", "+00:00"))
                found.add((dt, "new" if release in line else "prior"))
    print("Recent site log files", recent)
    for dt, version in sorted(found)[-3:]:
        print("MediaHub startup", dt.isoformat(timespec="seconds"), version, "after switch", dt.timestamp()>=switched-1)
    print("Confirmed new start", any(dt.timestamp()>=switched-1 and version=="new" for dt, version in found))


if operation == "status":
    status()
    music_status()
    sys.exit(0)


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
    assert start.read_bytes() == forward and revision(start) == release
    health(release, idle=False)
    subprocess.run([candidate, "verify"], check=True, capture_output=True, timeout=40)
    check_capacities()
    music_status()
    owner = "3e272271a7acbc3467aacdad5ba7c0061478bdb9"
    worker = root / ".runtime" / ("extractor-" + owner)
    assert worker.resolve() == worker
    assert (worker / ".owner").read_text().strip() == owner
    assert (new / "yt-dlp").resolve() == (worker / "bin/yt-dlp").resolve()
    assert f"export INSTAGRAM_PUBLIC_PYTHON={worker}/bin/python\n" in candidate.read_text()
    assert 'export YT_DLP_BINARY="$here/yt-dlp"\n' in candidate.read_text()
    cli = subprocess.check_output([new / "yt-dlp", "--ignore-config", "--version"],
                                  stderr=subprocess.DEVNULL, text=True, timeout=20)
    libs = subprocess.check_output([worker / "bin/python", "-I", "-c",
        "import yt_dlp.version, curl_cffi;print(yt_dlp.version.__version__,curl_cffi.__version__)"],
        stderr=subprocess.DEVNULL, text=True, timeout=20)
    assert cli.strip() == "2026.12.12" and libs.strip() == "2026.12.12 0.17.0"
    print("Live launcher verified with yt-dlp 2026.12.12 and curl-cffi 0.17.0.")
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
