"""Benchmark a public regression fixture, without any database, chat or bot requests."""
from pathlib import Path
import ast
import os
import json
import re
import subprocess
import sys

root = Path.home() / "mediahub"
assert root == Path.cwd()
sha = sys.argv[1]
assert re.fullmatch("[a-f0-9]{40}",sha)
launcher = root / ".runtime" / ("rust-"+sha) / "start"
source = None
for line in (root / "tests/test_public_audio_recovery.py").read_text().splitlines():
    if line.startswith("SOURCE = "):
        source=ast.literal_eval(line.split("=",1)[1].strip())
        break
assert source and re.fullmatch(r"https://www\.instagram\.com/reel/[A-Za-z0-9_-]{5,24}/", source)
assert subprocess.check_output([launcher,"revision"],text=True,stderr=subprocess.DEVNULL).strip()==sha
print("BENCH checking existing public audio fixture",flush=True)
for enabled in [False, True]:
    env=dict(os.environ)
    if not enabled:
        env["INSTAGRAM_AUDIO_RECOVERY_PROVIDER"]="disabled"
    print("BENCH recovery allowed by server" if enabled else "BENCH direct audio only", flush=True)
    p=subprocess.run([launcher,"probe-cold",source],env=env,capture_output=True,text=True,timeout=90)
    for raw in p.stdout.splitlines():
        line=re.sub(r"\x1b\[[0-9;]*m","",raw)
        if line.startswith("{"):
            d=json.loads(line)
            if "resolve_ms" in d and len(d["items"])==1:
                item=d["items"][0]
                print("BENCH video",int(d["sample"]),int(d["resolve_ms"]),item.get("audio") is True,item.get("dimensions")==[720,1280],int(item.get("mp4_bytes") or 0))
            continue
        timing={k:int(v) for k,v in re.findall(r"\b([a-z_]+_ms)=(\d{1,7})\b",line) if k in
            {"startup_ms","init_ms","lookup_ms","inspect_ms","prime_ms","probe_ms","primary_ms","alternatives_ms","recovery_ms","redirect_ms","recovered_header_ms","header_ms","url_ms","extract_ms","reserve_ms"}}
        summary={k:v for k,v in re.findall(r"\b([a-z_]+)=(true|false)\b",line) if k in
            {"reused","success","audio","muted","hedged","recovered","found","process_ready","primary_silent","cached"}}
        if timing:
            print("BENCH timings",json.dumps({**timing,**summary},separators=(",",":")))
    print("BENCH exit",p.returncode)
