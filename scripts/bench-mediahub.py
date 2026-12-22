"""Benchmark a public regression fixture, without any database, chat or bot requests."""
from pathlib import Path
import ast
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

import time, requests, urllib.parse, struct
from yt_dlp import YoutubeDL
from yt_dlp.extractor.instagram import InstagramIE


def boxes(data):
    while len(data) >= 8:
        n,tag = struct.unpack(">I4s",data[:8])
        if n < 8 or n > len(data):
            return
        yield tag,data[8:n]
        data = data[n:]


def audio(data):
    movie = next((x for tag,x in boxes(data) if tag == b"moov"),None)
    if not movie:
        return None
    tracks = {part[8:12] for tag,track in boxes(movie) if tag == b"trak"
              for name,media in boxes(track) if name == b"mdia"
              for kind,part in boxes(media) if kind == b"hdlr"}
    return b"soun" in tracks if b"vide" in tracks else None


def test_source(ipv4):
    opts = dict(quiet=True, no_warnings=True, skip_download=True, cachedir=False,
                check_formats=False, socket_timeout=10, extractor_retries=0, retries=0)
    if ipv4:
        opts["source_address"]="0.0.0.0"
    t=time.monotonic()
    with YoutubeDL(opts,auto_init=False) as y:
        y.add_info_extractor(InstagramIE())
        v=y.extract_info(source,download=False)
    assert v.get("availability") in [None,"public"] and v.get("age_limit",0) < 18
    eligible=[f for f in v["formats"] if f.get("ext")=="mp4" and f.get("vcodec")!="none" and
              f.get("protocol")=="https" and not f.get("format_id","").startswith("dash")
              and not f.get("fragments")]
    print("BENCH ipv4",ipv4,"metadata_ms",round(1000*(time.monotonic()-t)),"formats",len(eligible),
          "has_audio",v.get("has_audio") is True,"silent flag",v.get("has_audio") is False,
          "has audio stream",any(f.get("vcodec")=="none" and f.get("acodec")!="none" for f in v["formats"]))
    seen=set()
    for f in eligible[:3]:
        url=f["url"]
        u=urllib.parse.urlsplit(url)
        assert u.scheme=="https" and u.hostname.endswith((".cdninstagram.com",".fbcdn.net")) and not u.username and not u.password
        if url in seen:
            continue
        seen.add(url)
        t=time.monotonic()
        with requests.get(url,headers={"Accept-Encoding":"identity","Range":"bytes=0-65535","Referer":"https://www.instagram.com/"},timeout=6,stream=True,allow_redirects=False) as r:
            data=r.raw.read(65536)
            print("BENCH header",r.status_code,"audio",audio(data),"advised silent",f.get("acodec")=="none",
                  "ms",round(1000*(time.monotonic()-t)),flush=True)

for ipv4 in (False,True):
    try:
        test_source(ipv4)
    except Exception as exc:
        print("BENCH source check unavailable",type(exc).__name__)
