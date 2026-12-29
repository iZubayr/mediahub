"""Count only known audio outcomes. No request content or identifiers are emitted."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
import gzip
import json
import re
import subprocess
import sys
import time

ZONE=timezone(timedelta(hours=5))
ANSI=re.compile(r"(?:\\x1b|\\033|\\u001b|\x1b)?\[[0-9;]*m")
STAMP=re.compile(r"\b(20\d\d-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(?:[.,]\d+)?(Z|[+-]\d\d:\d\d)?")
PYSTAGE=re.compile(r"\baudio_stage kind=full stage=(upload|cached_upload|youtube_search|youtube_download) outcome=(success|failed)\b")
RUST=re.compile(r'\b(route|mode|failure|denial_hit|youtube_hit)="?(?:Some\()?(\w+)')
LIMIT=8<<20


def event(raw):
    if b"music timing" not in raw and b"audio_stage kind=full" not in raw:
        return
    line=ANSI.sub("",raw.decode("utf-8","replace"))
    stage=PYSTAGE.search(line)
    if stage:
        key="python_"+"_".join(stage.groups())
    elif "music timing" in line:
        values=dict(RUST.findall(line))
        if values.get("mode")!="song":
            return
        route=values.get("route")
        if route in ("upload","file_id","library"):
            key="rust_"+route
        elif route=="text" and values.get("denial_hit")=="true":
            key="rust_denial_hit"
        elif route=="text" and values.get("failure") in ("Download","Search","Encode","Validate","Upload"):
            key="rust_text_"+values["failure"]
        elif route=="text":
            key="rust_other_text"
        else:
            key="rust_other"
    else:
        return
    day="unknown"
    stamp=STAMP.search(line)
    if stamp:
        try:
            date,clock,zone=stamp.groups()
            if zone:
                when=datetime.fromisoformat(date+"T"+clock+("+00:00" if zone=="Z" else zone))
                day=when.astimezone(ZONE).date().isoformat()
            else:
                day=date+"_logtime"
        except ValueError:
            pass
    return day,key


def history(site):
    paths=[]
    for file in site.rglob("*"):
        if file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(site):
            continue
        if file.suffix in (".bz2",".xz",".zip",".zst"):
            continue
        paths.append((file.stat().st_mtime,file))
    total=0
    counts=Counter()
    read=skipped=partial=0
    for _,file in sorted(paths,reverse=True)[:90]:
        if total >= 64<<20:
            break
        reader=gzip.open if file.suffix==".gz" else open
        try:
            with reader(file,"rb") as f:
                data=f.read(LIMIT+1)
        except (OSError,EOFError):
            skipped+=1
            continue
        read+=1
        total+=len(data)
        if len(data)>LIMIT:
            partial+=1
            data=data[:LIMIT].rpartition(b"\n")[0]
        for line in data.splitlines():
            result=event(line)
            if result:
                counts[result]+=1
    print("CHECK log_scan files",read,"available",len(paths),"partial",partial,"skipped",skipped)
    for (day,key),n in sorted(counts.items()):
        print("CHECK outcome",day,key,n)
    print("CHECK totals",json.dumps(sum_counts(counts),sort_keys=True))


def sum_counts(counts):
    sums=Counter()
    for (_,key),n in counts.items():
        sums[key]+=n
    return sums


def metadata(release):
    started=time.monotonic()
    try:
        result=subprocess.run([release/"yt-dlp","--ignore-config","--no-plugin-dirs","--no-cache-dir",
            "--no-progress","--socket-timeout","10","--retries","0","--extractor-retries","0",
            "--skip-download","--simulate","--no-check-formats","--no-playlist","-J","--",
            "https://www.youtube.com/watch?v=jNQXAC9IVRw"],timeout=28,capture_output=True)
    except subprocess.TimeoutExpired:
        print("CHECK metadata_only_control timeout")
        return
    err=result.stderr.lower()
    formats=json.loads(result.stdout).get("formats",[]) if result.returncode==0 else []
    print("CHECK metadata_only_control exit",result.returncode,"formats",len(formats),
          "sign_in",b"sign in" in err,"bot_check",b"not a bot" in err,
          "elapsed_ms",round((time.monotonic()-started)*1000))


def main(sha):
    import requests
    assert re.fullmatch("[a-f0-9]{40}",sha)
    base=Path.home()/"mediahub"
    assert base==Path.cwd().resolve()
    release=base/".runtime"/("rust-"+sha)
    assert release.resolve()==release
    health=requests.get("https://zubayr.alwaysdata.net/health",params={"history":time.time_ns()},
                        timeout=14,allow_redirects=False,headers={"Cache-Control":"no-cache"}).json()
    assert health["revision"]==sha and health["status"]=="ok" and health["database"]=="ok"
    print("CHECK active",sha[:7])
    history((Path.home()/"admin/logs/sites").resolve())
    metadata(release)


if __name__=="__main__":
    main(sys.argv[1])
