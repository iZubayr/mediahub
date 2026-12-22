"""Read MediaHub timing fields only. Never emit the raw log, request, URL or account information."""
from datetime import datetime
from pathlib import Path
import re, sys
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
        "rejected_url_ms","primary_ms","recovery_ms","alternatives_ms","redirect_ms","recovered_header_ms","before_worker_ms","ready_ms","first_body_ms","api_start_ms",
        "api_ms","worker_ms","body_feed_ms","after_body_ms","webhook_to_api_ms"}
timings = []
seen_ready = False
for path in sorted(paths, key=lambda p: p.stat().st_mtime)[-6:]:
    with path.open("rb") as f:
        f.seek(max(0,path.stat().st_size-(4<<20)))
        data = f.read(4<<20)
    data=data.decode("utf8","replace")
    for line in data.splitlines():
        line=re.sub(r"\x1b\[[0-9;]*m","",line)
        if "MediaHub ready" in line and release in line:
            seen_ready=True
            continue
        t=re.search(r"\b20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z",line)
        if t:
            if datetime.fromisoformat(t[0].replace("Z","+00:00")).timestamp()<start-1:
                continue
        elif not seen_ready:
            continue
        if "slow audio recovery redirect, starting one extra read" in line:
            timings.append(("audio recovery", {"parallel_read":True}))
            continue
        if "second audio recovery redirect completed first" in line:
            timings.append(("audio recovery", {"parallel_won":True}))
            continue
        if "public access confirmed for saved video" in line:
            timings.append(("revalidated", {"verified_file":True}))
            continue
        tag=next((word for word in ["media accepted","anonymous extractor","public MP4","public audio recovery","Telegram rejected video URL","anonymous extractor restarted"] if word in line),None)
        if not tag: continue
        line=re.sub(r'(?:\\x1b|\\033|\\u001b|\x1b)?\[[0-9;]*m','',line)
        fields = {k:int(v) for k,v in re.findall(r"\b([a-z_]+_ms)=(\d{1,7})\b",line) if k in keys}
        for k,v in re.findall(r'\b(metadata_hit|process_ready|success|url_rejected|primed|reused|primary_silent|found|recovered)=(true|false)\b',line):
            fields[k] = v=="true"
        if tag=="media accepted":
            route=re.search(r'\broute="?([a-z_]+)"?',line)
            if not route or route[1] not in ("url","primed","file_id","multipart"): continue
            if not re.search(r'\bsource="?(reel|post)"?',line) or not re.search(r'\bformat="?video"?',line): continue
            fields["route"]=route[1]
            for k,v in re.findall(r'\b(count|item|bytes)=(\d{1,9})\b',line): fields[k]=int(v)
        if fields:
            timings.append((tag,fields))
print("Release startup log confirmed",seen_ready)
for tag,fields in timings[-12:]:
    print("PERF",tag,json.dumps(fields,separators=(",",":")))
