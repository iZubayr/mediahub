"""Report aggregate timings of known audio outcomes. No request content or identifiers are emitted."""
from pathlib import Path
import gzip
import re
import sys
import math
import statistics
import time

ANSI=re.compile(r"(?:\\x1b|\\033|\\u001b|\x1b)?\[[0-9;]*m")
PYSTAGE=re.compile(r"\baudio_stage kind=full stage=(upload|cached_upload|youtube_search|youtube_download) outcome=(success|failed)\b")
RUST=re.compile(r'\b(route|mode|failure|denial_hit|youtube_hit)="?(?:Some\()?(\w+)')
LIMIT=8<<20


UPLOAD=re.compile(r"\baudio_stage kind=(full|post|post_audio) stage=(upload|cached_upload) outcome=success elapsed_ms=(\d{1,7})\b")
def event(raw):
    if b"music timing" not in raw and b"audio_stage kind=" not in raw:
        return
    line=ANSI.sub("",raw.decode("utf-8","replace"))
    py=UPLOAD.search(line)
    if py:
        return (f"py_{py[1]}_{py[2]}",int(py[3]))
    if "music timing" not in line:
        return
    values=dict(RUST.findall(line))
    mode=values.get("mode")
    route=values.get("route")
    if mode not in {"post","song"} or route not in {"upload","library","file_id","text"}:
        return
    durations=dict(re.findall(r"\b(upload_ms|file_api_ms|search_ms|download_ms|total_ms)=(\d{1,7})\b",line))
    if route=="text":
        return ("rust_"+mode+"_text_total",int(durations["total_ms"])) if "total_ms" in durations else None
    key="file_api_ms" if route=="file_id" else "upload_ms"
    if key in durations:
        return ("rust_"+mode+"_"+route, int(durations[key]))


def history(site):
    paths=[]
    for file in site.rglob("*"):
        if file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(site):
            continue
        if file.suffix in (".bz2",".xz",".zip",".zst"):
            continue
        paths.append((file.stat().st_mtime,file))
    total=0
    counts={}
    read=skipped=partial=0
    for _,file in sorted(paths,reverse=True)[:120]:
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
                counts.setdefault(result[0],[]).append(result[1])
    print("CHECK log_scan files",read,"available",len(paths),"partial",partial,"skipped",skipped)
    for key,observations in sorted(counts.items()):
        values=sorted(observations)
        print("CHECK timing",key,"n",len(values),"min_ms",values[0],
              "median_ms",statistics.median(values),"p95_ms",values[math.ceil(len(values)*.95)-1],
              "max_ms",values[-1])
    print("CHECK current_audio_upload_samples",sum(len(v) for k,v in counts.items() if k.startswith("rust_") and k.endswith("_upload")))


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


if __name__=="__main__":
    main(sys.argv[1])
