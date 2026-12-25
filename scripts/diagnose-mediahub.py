"""Read-only health checks. Never print a log line, message, media identifier, URL, account or credential."""
import asyncio, collections, gzip, json, os, re, sys, time
from pathlib import Path
from dotenv import dotenv_values

root = Path.home() / "mediahub"
assert root == Path.cwd()
release = sys.argv[1]
assert re.fullmatch(r'[a-f0-9]{40}', release)
assert (root / '.runtime' / ('rust-' + release) / 'mediahub').is_file()
cfg = dotenv_values(".env")

def error_type(ex):
    c=getattr(ex,'sqlstate','')
    return type(ex).__name__ + ('_'+c if c and re.fullmatch('[0-9A-Z]{5}',c) else '')

def logs():
    base = (Path.home() / "admin/logs/sites").resolve()
    files = sorted((p for p in base.rglob("*") if p.is_file() and p.resolve().is_relative_to(base)
                    and p.stat().st_mtime > time.time() - 36*3600), key=lambda x:x.stat().st_mtime)
    tags = ['MediaHub ready','anonymous extractor ready','anonymous extractor restarted',
            'anonymous extractor','delivery failed','media accepted','update failed','worker failed',
            'maintenance failed','slow statement','slow threshold','Telegram rejected video URL',
            'panicked at','Killed','out of memory','connection closed','no space left','restart',
            'public MP4 inspection','public audio recovery','server closed','database error','timeout',
            'PostgreSQL','pool timed out','terminating connection','ERROR','WARN']
    found = collections.Counter()
    events=[]
    for p in files[-14:]:
        try:
            with (gzip.open if p.suffix=='.gz' else open)(p,'rb') as fh:
                if p.suffix!='.gz':
                    fh.seek(max(0,p.stat().st_size-(7<<20)))
                data=fh.read(7<<20).decode('utf8','replace')
        except Exception:
            continue
        for line in data.splitlines():
            line=re.sub(r'(?:\\x1b|\\033|\\u001b|\x1b)?\[[0-9;]*m','',line)
            tag=next((t for t in tags if t in line),None)
            if not tag:continue
            found[tag]+=1
            if tag in ('WARN','ERROR','slow threshold','slow statement','PostgreSQL','timeout'): continue
            out = {k:int(v) for k,v in re.findall(r'\b(queue_ms|init_ms|lookup_ms|before_worker_ms|api_ms|worker_ms|webhook_to_api_ms|inspect_ms|recovery_ms)=(\d{1,7})\b',line)}
            out.update({k:v for k,v in re.findall(r'\b(media|db|success|reused|metadata_hit|recovered)=(true|false)\b',line)})
            m=re.search(r'\breason=(?:Some\()?(Invalid|Expired|Login|Age|Audience|Session|Private|Limited|Missing|Unavailable|Size|Audio|Timeout|Tool|None)\b',line)
            if m: out["reason"]=m[1]
            dt=re.search(r'\b20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d',line)
            if dt:
                from datetime import datetime, timezone
                out['age_s']=int(time.time()-datetime.fromisoformat(dt[0]).replace(tzinfo=timezone.utc).timestamp())
            events.append((tag,out))
    print('DIAG logs',len(files),json.dumps(found,separators=(',',':')))
    for t,out in events[-55:]:
        print('DIAG event',t,json.dumps(out,separators=(',',':')))

async def db():
    import asyncpg
    c=await asyncpg.connect(cfg['DATABASE_URL'],timeout=9,command_timeout=5,statement_cache_size=0)
    try:
        async with c.transaction(readonly=True):
            for title,sql in [
                ('queue',"""SELECT COUNT(*) FILTER(WHERE status='queued') AS waiting, COUNT(*) FILTER(WHERE status='processing') AS working,COUNT(*) FILTER(WHERE status='interrupted') AS interrupted,COALESCE(max(extract(epoch FROM now()-claimed_at))::int,0) AS oldest FROM mediahub_jobs"""),
                ('recent',"""SELECT COUNT(*) FILTER(WHERE status='failed') AS failed,COUNT(*) FILTER(WHERE status='done') AS ok,COUNT(*) FILTER(WHERE status NOT IN ('done','failed')) AS pending,COALESCE(max(extract(epoch FROM finished_at-received_at)*1000)::int,0) AS slowest_ms FROM mediahub_webhook_updates WHERE received_at>now()-interval '24 hours'"""),
                ('limits',"""SELECT (SELECT COUNT(*) FROM pg_stat_activity WHERE usename=current_user) AS current_connections,(SELECT rolconnlimit FROM pg_roles WHERE rolname=current_user) AS max_connections,(SELECT COUNT(*) FROM pg_indexes WHERE tablename='mediahub_jobs' AND indexdef LIKE '%UNIQUE%') AS unique_keys, current_setting('transaction_isolation')='read committed' AS isolation_ok, (SELECT COUNT(*) FROM pg_proc WHERE proname='mediahub_enqueue_download' AND pronargs=11) AS admission"""),
                ('uncompleted',"""SELECT COUNT(*) FILTER(WHERE NOT failed AND remaining>0) AS unfinished, COUNT(*) FILTER(WHERE failed AND remaining>0) AS partial, COALESCE(max(remaining),0) AS largest FROM mediahub_source_messages WHERE created_at>now()-interval '24 hours'""")
            ]:
                async with c.transaction():
                    r=await c.fetchrow(sql)
                    print('DIAG',title,json.dumps(dict(r),separators=(',',':')))
    finally:
        await c.close()
logs()
try:
    asyncio.run(db())
except Exception as ex:
    print("DIAG db_error",error_type(ex))
print("DIAG settings", {k:int(cfg[k]) for k in ('STUCK_JOB_TIMEOUT_SECONDS','DATABASE_POOL_MAX_SIZE','DATABASE_POOL_MIN_SIZE','WORKER_CONCURRENCY','UPDATE_WORKER_CONCURRENCY','DOWNLOAD_TIMEOUT_SECONDS','UPLOAD_TIMEOUT_SECONDS') if str(cfg.get(k,'')).isdigit()})
