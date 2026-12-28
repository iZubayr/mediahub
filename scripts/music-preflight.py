"""Read only three audio settings and resource limits for the selected release."""
import asyncio
import re
import subprocess
import sys
from pathlib import Path
from dotenv import dotenv_values

root = Path.home() / "mediahub"
assert Path.cwd().resolve() == root
revision = sys.argv[1]
assert re.fullmatch("[0-9a-f]{40}", revision)
launcher = root / ".runtime" / ("rust-" + revision) / "start"
assert launcher.resolve() == launcher
assert subprocess.check_output([launcher, "revision"], timeout=15, stderr=subprocess.DEVNULL).decode().strip() == revision
keys = ("music_concurrency", "audio_concurrency", "music_full_concurrency")
settings = dotenv_values(".env")
for key in (*keys, "webhook_update_workers", "music_full_max_size_mb"):
    value = settings.get(key.upper()) or ""
    print("CONFIG", key, int(value) if re.fullmatch(r"\d{1,4}", value) else "default")
for key in ("memory.max", "memory.high", "memory/memory.limit_in_bytes"):
    path = Path("/sys/fs/cgroup") / key
    try:
        value = path.read_text().strip()
        if value.isdecimal() and int(value) < 1 << 50:
            print("SSH memory cap MiB", int(value) >> 20)
    except OSError:
        pass
print("SSH tmpfs writable", Path("/dev/shm").is_dir())

async def inspect():
    import asyncpg
    db = await asyncpg.connect(settings["DATABASE_URL"], timeout=12, command_timeout=10)
    try:
        async with db.transaction(readonly=True):
            rows = await db.fetch(
                "SELECT setting_key, setting_value FROM mediahub_runtime_settings WHERE setting_key = ANY($1::text[])",
                list(keys),
            )
        print("DB overrides", len(rows))
        for row in rows:
            if row[0] in keys:
                print("OVERRIDE", row[0], int(row[1]))
    finally:
        await db.close(timeout=6)

try:
    asyncio.run(inspect())
except Exception:
    print("DB overrides not available via read-only check")
