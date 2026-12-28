"""Read aggregate counters from the current deployment. Never print a URL or a chat ID."""
import asyncio
from collections import Counter
from datetime import datetime
import json
import re
from pathlib import Path
import subprocess
import sys
from dotenv import dotenv_values

base=Path.home()/"mediahub"
assert base == Path.cwd().resolve()
sha=sys.argv[1]
assert re.fullmatch("[0-9a-f]{40}",sha)
release=base/".runtime"/("rust-"+sha)
assert release.resolve()==release
assert subprocess.check_output([release/"start","revision"],stderr=subprocess.DEVNULL,timeout=10).decode().strip()==sha
ts=(release/"previous-start.sha256").stat().st_mtime
locations = (Path.home()/"admin/logs/sites").resolve()
files=sorted((p for p in locations.rglob("*") if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(locations)
              and p.suffix not in {".gz",".bz2",".xz"} and p.stat().st_mtime>=ts-15),key=lambda p:p.stat().st_mtime)[-8:]
print("CHECK recent_log_files", len(files))
counters=Counter()
timings=[]
stages={"Admission","Queue","Resolve","SourceLock","ResultCache","HeavyQueue","Video","Sample","Fingerprint","Shazam","SongLock","FileCache","FileApi","YoutubeQueue","Search","Download","Probe","Encode","Validate","Upload","Text","Other"}
for p in files:
    with p.open("rb") as f:
        f.seek(max(0,p.stat().st_size-(5<<20)))
        data=f.read(5<<20).decode("utf8","replace")
    for line in data.splitlines():
        line=re.sub(r"(?:\\x1b|\\033|\\u001b|\x1b)?\[[0-9;]*m","",line)
        d=re.search(r"\b20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z",line)
        if d and datetime.fromisoformat(d[0].replace("Z","+00:00")).timestamp()<ts-10:
            continue
        for tag in ("MediaHub ready","update failed","music timing","media accepted","anonymous extractor restarted"):
            if tag in line:
                counters[tag]+=1
        if "music timing" not in line:continue
        row={k:int(v) for k,v in re.findall(r"\b(\w+)=(\d{1,9})\b",line) if k in
             {"samples","shazam_calls","candidates","attempts","video_ms","shazam_ms","search_ms","download_ms","transcode_ms","validate_ms","upload_ms","total_ms","video_bytes"}}
        for key in ("route","mode","result_hit","failure","decoder_fallback","verify"):
            m=re.search(r'\b'+key+r'="?(?:Some\()?(\w+)',line)
            if m and m[1] in stages|{"true","false","None","failed","upload","file_id","text","song","post"}:
                row[key]=m[1]
        if d: row["minute_utc"]=d[0][11:16]
        timings.append(row)
print("CHECK log_counts",json.dumps(counters,sort_keys=True))
for row in timings[-16:]:
    print("AUDIO",json.dumps(row,sort_keys=True,separators=(",",":")))
import requests
import hashlib
h=requests.get("https://zubayr.alwaysdata.net/health",headers={"Cache-Control":"no-cache"},params={"time":int(datetime.now().timestamp())},timeout=15,allow_redirects=False).json()
assert h["revision"]==sha and h["database"]=="ok"
print("CHECK live_revision",sha[:7])
settings=dotenv_values(".env")
for key in ("MUSIC_ENABLED","MUSIC_FULL_ENABLED","MUSIC_FULL_VERIFY_IDENTITY","USE_RAM_TEMP"):
    v=(settings.get(key) or "").lower()
    print("CHECK",key,v if v in ("true","false","0","1") else "default")
print("CHECK library_provisioned",bool(settings.get("MUSIC_LIBRARY_DIR")))
async def database():
    import asyncpg
    db=await asyncpg.connect(settings["DATABASE_URL"],timeout=12,command_timeout=10)
    try:
        async with db.transaction(readonly=True):
            a=await db.fetchval("SELECT count(*) FROM mediahub_audio_result_cache WHERE updated_at>=to_timestamp($1)",ts)
            b=await db.fetchval("SELECT count(*) FROM mediahub_telegram_file_cache WHERE media_type='audio' AND updated_at>=to_timestamp($1)",ts)
            c=await db.fetchval("SELECT count(*) FROM mediahub_webhook_updates WHERE status='failed' AND received_at>=to_timestamp($1)",ts)
            print("CHECK db_recognitions",a,"db_cached_audios",b,"failed_updates",c)
            v=await db.fetchval("SELECT setting_value FROM mediahub_runtime_settings WHERE setting_key='caption_link_enabled'")
            print("CHECK caption_enabled",int(v) if v is not None else "default")
            value=await db.fetchval("SELECT text_value FROM mediahub_texts WHERE text_key='music_source_unavailable'")
            old="YouTube vaqtincha javob bermayapti. Birozdan keyin qayta urinib ko‘ring."
            new="YouTube hozir botga faylni olishga ruxsat bermadi. Qo‘shiqni pastdagi havola orqali ochishingiz mumkin."
            print("CHECK source_text", "default" if value is None else "legacy" if value==old else "current" if value==new else "custom")
            bot=settings["TELEGRAM_BOT_TOKEN"].split(":")[0]
            ids=await db.fetch("SELECT DISTINCT payload->>'id' FROM mediahub_audio_result_cache WHERE updated_at >= to_timestamp($1) AND expires_at > now() AND payload->>'id' ~ '^[0-9]{1,24}$' LIMIT 64",ts)
            keys=[hashlib.sha256(('song:v1:'+bot+':'+verify+':'+json.dumps(item[0])).encode()).hexdigest() for item in ids for verify in ('true','false')]
            hits=await db.fetchval("SELECT count(*) FROM mediahub_telegram_file_cache WHERE media_type='audio' AND source_key=ANY($1::text[]) AND (expires_at IS NULL OR expires_at>now())",keys)
            print("CHECK recent_match_count",len(ids),"valid_full_tracks",hits)
    finally:
        await db.close(timeout=4)
try:asyncio.run(database())
except Exception as exc:print("CHECK database_failed",type(exc).__name__)
bin=release/"yt-dlp"
version=subprocess.run([bin,"--version"],capture_output=True,timeout=10).stdout.decode().strip()
print("CHECK downloader",version if re.fullmatch(r'\d{4}\.\d\d\.\d\d(?:\.\d+)?',version) else 'unknown')
def run(args,tag):
    try:
        r=subprocess.run([bin,"--ignore-config","--no-plugin-dirs","--no-cache-dir","--no-progress","--socket-timeout","12","--retries","1","--extractor-retries","1","--skip-download","--no-check-formats","-J",*args],
            timeout=36,capture_output=True)
        errors=r.stderr.decode("utf8","replace").lower()
        hints=[s for s in ("captcha","403","429","timed out","not a bot","sign in","requested format","runtime","no video","unavailable","challenge","token","tls","certificate","age","skipped") if s in errors]
        print("CHECK",tag,"exit",r.returncode,"reason_flags",hints)
        if r.returncode==0: return json.loads(r.stdout)
    except Exception as exc:print("CHECK",tag,type(exc).__name__)
    return {}
r=run(["--flat-playlist","--","ytsearch3:Big Buck Bunny Blender official animated short film"],"search_metadata")
entries=r.get("entries") or []
print("CHECK search_items",len(entries),"duration_fields",sum(isinstance(x.get("duration"),(int,float)) for x in entries))
if entries and re.fullmatch(r"[a-zA-Z0-9_-]{11}",str(entries[0].get("id",""))):
    v=run(["--no-playlist","--","https://www.youtube.com/watch?v="+entries[0]["id"]],"metadata_only")
    formats=v.get("formats") or []
    print("CHECK num_formats",len(formats),"https_audio_formats",sum(f.get("protocol")=="https" and f.get("vcodec")=="none" and f.get("acodec") not in (None,'none') for f in formats))
