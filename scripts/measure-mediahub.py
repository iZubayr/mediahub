"""Read MediaHub timing fields only. Never emit the raw log, request, URL or account information."""
from datetime import datetime, timezone
from pathlib import Path
import os, re, sys
import json

release = sys.argv[1]
assert re.fullmatch(r"[0-9a-f]{40}", release)
root = Path.home() / "mediahub"
assert root == Path.cwd()
start = (root / ".runtime" / ("rust-" + release) / "previous-start.sha256").stat().st_mtime
location = (Path.home() / "admin/logs/sites").resolve()
paths = []
for p in location.rglob("*"):
    if not p.is_file() or not p.resolve().is_relative_to(location):
        continue
    if p.stat().st_mtime >= start-10 and p.suffix not in {".gz",".bz2",".xz"}:
        paths.append(p)
print("Recent site logs available",bool(paths))
keys = {"queue_ms","init_ms","startup_ms","lookup_ms","cli_ms","inspect_ms","prime_ms",
        "rejected_url_ms","before_worker_ms","ready_ms","first_body_ms","api_start_ms",
        "api_ms","worker_ms","body_feed_ms","after_body_ms","webhook_to_api_ms"}
timings = []
seen_ready = False
for path in sorted(paths, key=lambda p: p.stat().st_mtime)[-6:]:
    with path.open("rb") as f:
        f.seek(max(0,path.stat().st_size-(4<<20)))
        data = f.read(4<<20)
    data=data.decode("utf8","replace")
    if release in data:
        tail=data[data.rfind(release):]
        for word in ["anonymous extractor","media accepted","ready_ms","webhook_to_api_ms","lookup_ms","public MP4","Telegram rejected video URL","WARN","ERROR"]:
            print("PERF present",word,word in tail)
    for line in data.splitlines():
        line=re.sub(r"\x1b\[[0-9;]*m","",line)
        if "MediaHub ready" in line and release in line:
            seen_ready=True
            continue
        t=re.search(r"\b20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z",line)
        if t and not seen_ready:
            if datetime.fromisoformat(t[0].replace("Z","+00:00")).timestamp()<start-1:
                continue
        elif not seen_ready and "webhook_to_api_ms" not in line:
            continue
        tag=next((word for word in ["media accepted","anonymous extractor","public MP4","Telegram rejected video URL","anonymous extractor restarted"] if word in line),None)
        if not tag: continue
        if 'ms' in line and not re.search(r'_ms=\d+',line):
            print('PERF escaped separators',tag,[(k,repr(re.sub(r'[a-zA-Z0-9]', 'x',part))) for k,part in re.findall(r'(startup_ms|lookup_ms|worker_ms|api_ms|prime_ms)(.{1,14})',line)][:2])
        line=re.sub(r'(?:\\x1b|\\033|\\u001b|\x1b)?\[[0-9;]*m','',line)
        fields = {k:int(v) for k,v in re.findall(r"\b([a-z_]+_ms)=(\d{1,7})\b",line) if k in keys}
        for k,v in re.findall(r'\b(metadata_hit|process_ready|success|url_rejected|primed|reused)=(true|false)\b',line):
            fields[k] = v=="true"
        if tag=="media accepted":
            route=re.search(r'\broute="?([a-z_]+)"?',line)
            if not route or route[1] not in ("url","primed","file_id","multipart"): continue
            if not re.search(r'\bsource="?(reel|post)"?',line) or not re.search(r'\bformat="?video"?',line): continue
            fields["route"]=route[1]
        if fields:
            timings.append((tag,fields))
print("Release startup log confirmed",seen_ready)
for tag,fields in timings[-12:]:
    print("PERF",tag,json.dumps(fields,separators=(",",":")))
# A read-only check distinguishes webhook acceptance from media delivery.
try:
    import asyncpg, asyncio
    from dotenv import dotenv_values
    async def admissions():
        c=dotenv_values(".env")
        db=await asyncpg.connect(c["DATABASE_URL"],timeout=10,command_timeout=8)
        try:
            async with db.transaction(readonly=True):
                rows=await db.fetch("""SELECT status='done' AS ok,
                    (1000 * extract(epoch FROM finished_at - received_at))::bigint AS processing
                    FROM mediahub_webhook_updates WHERE received_at>to_timestamp($1)
                    AND bot_id=$2 AND chat_id=ANY($3::bigint[]) ORDER BY received_at DESC LIMIT 2""",
                    start,int(c["TELEGRAM_BOT_TOKEN"].split(":")[0]),[int(i) for i in re.findall(r"\d+",c["ADMIN_IDS"])])
                print("PERF admin admission_ms only",[(r["ok"],r["processing"]) for r in reversed(rows)])
                print("PERF new video file stored",await db.fetchval("SELECT EXISTS (SELECT FROM mediahub_telegram_file_cache WHERE media_type='video' AND updated_at>to_timestamp($1))",start))
        finally:
            await db.close()
    asyncio.run(admissions())
except Exception as e:
    print("PERF admission check unavailable",type(e).__name__)
