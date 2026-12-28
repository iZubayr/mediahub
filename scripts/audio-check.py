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
settings=dotenv_values(".env")
for key in ("MUSIC_ENABLED","MUSIC_FULL_ENABLED","MUSIC_FULL_VERIFY_IDENTITY","USE_RAM_TEMP"):
    v=(settings.get(key) or "").lower()
    print("CHECK",key,v if v in ("true","false","0","1") else "default")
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
# Try only the official pinned metadata client. No media is retrieved and no
# permanent packages or account credentials are installed.
import requests
import tempfile
import hashlib
import zipfile
import os
import shutil
assert re.fullmatch(r'[1-9]\d+',settings['ADMIN_IDS'].strip())
admin=int(settings['ADMIN_IDS'])
tok=settings['TELEGRAM_BOT_TOKEN']
def call(name,body):
    try:
        r=requests.post('https://api.telegram.org/bot'+tok+'/'+name,json=body,timeout=12,allow_redirects=False)
        assert r.status_code==200 and r.json()['ok']
        return r.json()['result']
    except Exception:
        raise SystemExit("Telegram validation failed") from None
assert call('getMe',{})['id']==int(tok.split(':')[0])
assert call('getWebhookInfo',{})['url']=='https://zubayr.alwaysdata.net'+settings.get('WEBHOOK_PATH','/telegram/webhook')
chat=call('getChat',{'chat_id':admin})
assert chat['id']==admin and chat['type']=='private'
print("CHECK bot, webhook and sole private admin verified")
print("CHECK Python",sys.version_info[:2],"JS runtime",bool(shutil.which('deno')))
url='https://files.pythonhosted.org/packages/c8/b0/648ddb4e9c0a03af66f85e363f8034def1ca281c48e73118238e00676299/yt_dlp-2026.12.12-py3-none-any.whl'
with tempfile.TemporaryDirectory() as td:
    client=Path(td)/"client.whl"
    payload=requests.get(url,timeout=15,allow_redirects=False)
    assert payload.status_code==200
    assert hashlib.sha256(payload.content).hexdigest()=='76b13e5485f34841bf10807be1103bb9d8e0551c0aef9aedbfd0e8eb69d9d974'
    client.write_bytes(payload.content)
    with zipfile.ZipFile(client) as z:z.extractall(td)
    bin=Path(td)/'run'
    bin.write_text('#!'+sys.executable+'\nimport sys\nsys.path.insert(0,'+repr(td)+')\nimport yt_dlp\nyt_dlp.main()\n')
    bin.chmod(0o700)
    assert subprocess.check_output([bin,'--version'],timeout=12,stderr=subprocess.DEVNULL).decode().strip()=='2026.12.12'
    print("CHECK isolated metadata client verified, 2026.12.12")
    r=run(["--flat-playlist","--","ytsearch3:Big Buck Bunny Blender official animated short film"],"search_metadata")
    entries=r.get("entries") or []
    print("CHECK search_items",len(entries),"duration_fields",sum(isinstance(x.get("duration"),(int,float)) for x in entries))
    if entries and re.fullmatch(r"[a-zA-Z0-9_-]{11}",str(entries[0].get("id",""))):
        v=run(["--no-playlist","--","https://www.youtube.com/watch?v="+entries[0]["id"]],"metadata_only")
        formats=v.get("formats") or []
        print("CHECK num_formats",len(formats),"https_audio_formats",sum(f.get("protocol")=="https" and f.get("vcodec")=="none" and f.get("acodec") not in (None,'none') for f in formats))
