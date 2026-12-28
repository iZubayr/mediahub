"""One conditional migration. Do not write any bot content to the logs."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import asyncpg
import requests
from dotenv import dotenv_values

base=Path.home()/"mediahub"
assert base == Path.cwd().resolve()
sha=sys.argv[1]
assert re.fullmatch("[0-9a-f]{40}",sha)
release=base/".runtime"/("rust-"+sha)
assert release.resolve()==release
assert subprocess.check_output([release/"start","revision"],stderr=subprocess.DEVNULL,timeout=10).decode().strip()==sha

os.umask(0o077)
cfg=dotenv_values(".env")
h=requests.get("https://zubayr.alwaysdata.net/health",params={"verify":time.time_ns()},timeout=12,allow_redirects=False)
assert h.status_code==200 and h.json()["revision"]==sha and h.json()["database"]=="ok"
assert hashlib.sha256((release/"mediahub").read_bytes()).hexdigest()=="2ca45f6bde02c9b15f11f6d19e720421323cd53dcdf309bce6ed576e7ba29350"
key="music_source_unavailable"
old="YouTube vaqtincha javob bermayapti. Birozdan keyin qayta urinib ko‘ring."
new="YouTube hozir botga faylni olishga ruxsat bermadi. Qo‘shiqni pastdagi havola orqali ochishingiz mumkin."
snapshot=release/"original-source-message.json"

async def main():
    db=await asyncpg.connect(cfg["DATABASE_URL"],timeout=10,command_timeout=8)
    try:
        async with db.transaction():
            await db.execute("SET LOCAL lock_timeout = '2s'")
            row=await db.fetchrow("SELECT text_value,updated_at FROM mediahub_texts WHERE text_key=$1 FOR UPDATE",key)
            if row and row["text_value"]==old:
                before={"key":key,"value":old,"revision":sha,"at":row["updated_at"].isoformat()}
                if not snapshot.exists():
                    with snapshot.open("x") as file:
                        os.fchmod(file.fileno(),0o600)
                        json.dump(before,file)
                        file.flush()
                        os.fsync(file.fileno())
                assert not snapshot.is_symlink() and json.loads(snapshot.read_text())==before
                change=await db.execute("UPDATE mediahub_texts SET text_value=$1,updated_at=now() WHERE text_key=$2 AND text_value=$3 AND updated_at=$4",new,key,old,row["updated_at"])
                assert change=="UPDATE 1"
                print("CHECK only previous default matched, snapshot saved")
            elif row and row["text_value"]!=new:
                print("CHECK custom message retained")
                return
        value=await db.fetchval("SELECT text_value FROM mediahub_texts WHERE text_key=$1",key)
        assert value in (None,new)
        print("CHECK deployed text and database now agree")
        async with db.transaction(readonly=True):
            bot=cfg["TELEGRAM_BOT_TOKEN"].split(":")[0]
            tracks=await db.fetch("SELECT DISTINCT payload->>'id' FROM mediahub_audio_result_cache WHERE expires_at > now() AND payload->>'id' ~ '^[0-9]{1,24}$' LIMIT 4096")
            keys=[hashlib.sha256(('song:v1:'+bot+':'+verify+':'+json.dumps(t[0])).encode()).hexdigest() for t in tracks for verify in ('true','false')]
            matches=await db.fetchval("SELECT count(*) FROM mediahub_telegram_file_cache WHERE media_type='audio' AND source_key=ANY($1::text[]) AND (expires_at IS NULL OR expires_at > now())",keys)
            print("CHECK valid recognition count",len(tracks),"available matching full Telegram audios",matches)
            assert (await db.fetchval("SELECT text_value FROM mediahub_texts WHERE text_key=$1",key)) in (None,new)
    finally:
        await db.close(timeout=4)
try:
    asyncio.run(main())
except Exception as e:
    print("CHECK operation failed",type(e).__name__)
    raise SystemExit(1) from None
