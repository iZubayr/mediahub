"""Offline MP3 controls and one fixed 19-second speech test. No bot credentials or user media."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time


def note(name, **obj):
    print("CHECK", name, json.dumps(obj, separators=(",", ":")), flush=True)


def proc(argv, folder, seconds=45, **settings):
    start = time.monotonic()
    env = dict(HOME=str(folder), TMPDIR=str(folder), LANG="C.UTF-8",
               PATH="/usr/local/bin:/usr/bin:/bin", **settings)
    peak = 0
    aborted = None
    with sp.Popen(argv, cwd=folder, env=env, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE) as p:
        while True:
            try:
                out, err = p.communicate(timeout=0.12)
                break
            except sp.TimeoutExpired:
                try:
                    rss = re.search(r"VmRSS:\s+(\d+)", Path(f"/proc/{p.pid}/status").read_text())
                    if rss:
                        peak = max(peak, int(rss[1]))
                except OSError:
                    pass
                if time.monotonic()-start > seconds or peak > 345*1024:
                    aborted = "timeout" if peak <= 345*1024 else "rss_guard"
                    p.kill()
                    out, err = p.communicate(timeout=5)
                    break
    rows = []
    for raw in out.splitlines():
        if not raw.startswith(b"ZOO ") or len(raw)>500:
            continue
        data = json.loads(raw[4:])
        row = {}
        for k in ("stage", "status", "http", "ms", "formats", "duration", "direct", "duration_ms",
                  "bytes", "itag", "count", "decoder_fallback", "metadata", "state", "library_reason", "code", "kind"):
            v = data.get(k)
            if isinstance(v, (int, bool)) or (isinstance(v, str) and re.fullmatch("[A-Za-z0-9_-]{1,42}", v)):
                row[k] = v
        if "stage" in row and "status" in row:
            rows.append(row)
    if aborted:
        state = aborted
    elif b"Could not find visitor data" in err:
        state = "visitor_data_missing"
    elif b"panicked at" in err:
        state = "client_panic"
    elif b"heap out of memory" in err.lower():
        state = "heap_limit"
    elif b"Cannot find" in err or b"GLIBC_" in err:
        state = "runtime_missing"
    elif b"timed out" in err:
        state = "transport_timeout"
    elif rows:
        state = rows[-1]["status"]
    else:
        state = "no_result"
    return dict(status=state, exit=p.returncode, elapsed_ms=round((time.monotonic()-start)*1000),
                rss_sample_mib=round(peak/1024, 1), steps=rows)


def clip(folder, ff, secs, ext):
    codec = ["-c:a","aac","-f","mp4"] if ext=="mp4" else ["-c:a","libopus","-f","webm"]
    sp.run([ff, "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", secs, "-threads","1", *codec, "control.bin"], cwd=folder, capture_output=True,
           timeout=15, check=True)


def duration(ffprobe, file):
    dur = sp.check_output([ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe",
        "-show_entries", "format=duration", "-of", "csv=p=0", file], stderr=sp.DEVNULL, timeout=8)
    return round(float(dur)*1000)


def check_mp3(folder, binary, ff, fp, expected_ms):
    row = proc([binary,"verify"], folder, seconds=30, CONTROL_MS=str(expected_ms),CONTROL_FFMPEG=str(ff))
    dest = folder/"control.mp3"
    if dest.is_file():
        row["probe_ms"] = duration(fp, dest)
        row["verified"] = row["exit"]==0 and row["status"]=="ok" and abs(row["probe_ms"]-expected_ms)<250
    else:
        row["verified"] = False
    return row


def run(package, ff, fp, node=None, local=False):
    check = package/"mediahub-zoo-check"
    assert check.is_file() and ff.is_file() and fp.is_file()
    shm=Path("/dev/shm")
    temporary = shm if shm.is_dir() and os.access(shm,os.W_OK) and shutil.disk_usage(shm).free > 14<<20 else package
    def newdir():
        return tempfile.TemporaryDirectory(prefix="speech-",dir=temporary)
    note("setup", rustypipe="0.11.4", youtubejs="18.3.0", shm=temporary==shm)
    for ext, seconds in [("mp4","19"), ("webm","19"), ("webm","65"), ("mp4","3.5")]:
        with newdir() as tmp:
            folder = Path(tmp)
            clip(folder, ff, seconds, ext)
            rec = check_mp3(folder, check, ff, fp, 65000 if seconds=="65" else 19000)
            if seconds!="3.5":
                note("synthetic_"+ext+"_"+seconds, **rec)
                assert rec["verified"]
            else:
                note("short_input", **rec)
                assert rec["status"]=="incomplete" and not (folder/"control.mp3").exists()
    if local:
        return
    assert node and node.is_file()
    denied = {"bot_check","forbidden","rate_limit","login_required"}
    for name in ("rustypipe","youtubejs"):
        with newdir() as tmp:
            folder = Path(tmp)
            if name=="rustypipe":
                search = proc([check,"search"],folder,seconds=30)
                note("rustypipe_search", **search)
                if search["status"] in denied:
                    note("rustypipe_result", verified=False, reason="denied_at_search")
                    continue
                cmd = [check]
            else:
                cmd = [node,"--max-old-space-size=224",package/"control.mjs"]
            rec = proc(cmd, folder, seconds=65)
            note(name, **rec)
            src = folder/"control.bin"
            audio = next((v for v in rec["steps"] if v["stage"]=="audio" and v["status"]=="ok"),None)
            if not audio or rec["exit"]!=0:
                note(name+"_result", verified=False, reason=rec["status"])
                continue
            assert src.is_file() and src.stat().st_size==audio["bytes"]<=2<<20
            ms = audio.get("duration_ms") or duration(fp,src)
            if not 18000<=ms<=20500:
                note(name+"_result", verified=False, reason="duration")
                continue
            result=check_mp3(folder,check,ff,fp,ms)
            note(name+"_result", **result)
    note("done", completed=True)


if __name__=="__main__":
    run(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve(),Path(sys.argv[3]).resolve(),
        Path(sys.argv[4]).resolve() if len(sys.argv)>4 else None,local=len(sys.argv)==4)
