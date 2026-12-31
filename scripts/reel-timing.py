"""One-time sealed input for anonymous Instagram probes. Only timing data and outcomes leave the server."""
import base64, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path

os.umask(0o077)
root = Path.home() / 'mediahub'
assert Path.cwd() == root and (root / '.runtime').resolve() == root / '.runtime'
sha, wrapped = sys.argv[1:]
assert re.fullmatch('[0-9a-f]{40}',sha)
run=root/'.runtime'/('rust-'+sha)/'start'
assert subprocess.check_output([run,"revision"],stderr=subprocess.DEVNULL,text=True).strip()==sha
def openssl(*args, buf=None):
    return subprocess.run(['openssl',*args],input=buf,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=12).stdout

def totals():
    from collections import Counter
    from datetime import datetime
    loc = (Path.home() / 'admin/logs/sites').resolve()
    files = [p for p in loc.rglob('*') if p.is_file() and not p.is_symlink()
             and p.resolve().is_relative_to(loc) and p.suffix not in {'.xz','.gz','.bz2'}]
    reasons, metrics, types = Counter(), {}, Counter()
    for p in sorted(files, key=lambda p:p.stat().st_mtime)[-7:]:
        if time.time()-p.stat().st_mtime > 86400: continue
        with p.open('rb') as f:
            f.seek(max(0, p.stat().st_size-4194304))
            lines=f.read(4194304).decode('utf8','replace').splitlines()
        for line in lines:
            if not any(k in line for k in ('anonymous extractor','delivery failed','media accepted','public MP4 stream','public MP4 inspection','public audio recovery')): continue
            line=re.sub(r'\x1b\[[0-9;]*m','',line)
            stamp=re.search(r'\b20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z',line)
            if not stamp or time.time()-datetime.fromisoformat(stamp[0].replace('Z','+00:00')).timestamp()>86400: continue
            reason=re.search(r'\breason=(?:Some\()?(Invalid|Expired|Login|NotPublic|Age|Audience|Session|Private|Limited|Missing|Unavailable|Size|Audio|Timeout|Tool|None)\b',line)
            if reason:
                reasons[reason[1]]+=1
            kind='fail' if 'delivery failed' in line else 'ok' if 'media accepted' in line else 'lookup_fail' if 'success=false' in line else 'lookup_ok' if 'anonymous extractor' in line and 'success=true' in line else 'inspect'
            types[kind]+=1
            for field,value in re.findall(r'\b(queue_ms|init_ms|lookup_ms|before_worker_ms|api_ms|worker_ms|webhook_to_api_ms|inspect_ms|recovery_ms|prime_ms)=(\d{1,7})\b',line):
                metrics.setdefault(kind+'_'+field,[]).append(int(value))
    print('DIAG 24h',dict(types),dict(reasons),flush=True)
    for k,v in sorted(metrics.items()):
        v.sort()
        print('DIAG ms',k,'n',len(v),'median',v[len(v)//2],'max',max(v))
    print('DIAG health samples complete',flush=True)

if wrapped=='prepare':
    totals()
    folder=Path(tempfile.mkdtemp(prefix='.reels-',dir=root/'.runtime'))
    k=folder/'key'
    try:
        openssl('genpkey','-algorithm','RSA','-pkeyopt','rsa_keygen_bits:2048','-out',str(k))
        pub=openssl('pkey','-in',str(k),'-pubout','-outform','DER')
        print('SEAL',folder.name,base64.b64encode(pub).decode())
    except BaseException:
        k.unlink(missing_ok=True)
        folder.rmdir()
        raise
    sys.exit()
assert re.fullmatch(r'\.reels-[a-z0-9_]{8}:[a-zA-Z0-9+/=]{344}',wrapped)
name,data=wrapped.split(':')
folder=root/'.runtime'/name
k=folder/'key'
assert k.resolve()==k and k.is_file() and k.stat().st_mode&0o077==0
try:
    assert time.time()-k.stat().st_mtime < 3600
    codes=openssl('pkeyutl','-decrypt','-inkey',str(k),'-pkeyopt','rsa_padding_mode:oaep','-pkeyopt','rsa_oaep_md:sha256',buf=base64.b64decode(data,validate=True)).decode().split()
finally:
    k.unlink()
    folder.rmdir()
assert len(codes)==1 and all(re.fullmatch('[a-zA-Z0-9_-]{11}',c) for c in codes)
print('DIAG one-time input removed',flush=True)
import io,struct
def frame(pipe):
    raw = pipe.read(9)
    assert len(raw) == 9, 'incomplete worker frame'
    kind, length, init = struct.unpack('>cII', raw)
    assert length <= 8 << 20
    data = pipe.read(length)
    assert len(data) == length
    return kind, data, init



worker={'frame':frame,'BASE':'https://www.instagram.com/reel/', 'OPTIONS':[
    '--ignore-config', '--no-plugin-dirs', '--no-cache-dir', '--no-progress',
    '--socket-timeout', '12', '--retries', '1', '--extractor-retries', '1',
    '--no-warnings', '--no-cookies', '--no-cookies-from-browser', '--use-extractors',
    'Instagram', '--ignore-no-formats-error', '--no-check-formats',
    '--dump-single-json', '--skip-download', '--',
],'HELPER':base64.b64decode(WORKER_SOURCE).decode()}
CODE = r"""
from urllib.parse import urlparse
from time import monotonic
import sys,json
def note(**data):
    print('safe-result '+json.dumps(data),file=sys.stderr,flush=True)
import yt_dlp
from yt_dlp.extractor.instagram import InstagramIE as Base
get=Base._download_json
request=yt_dlp.YoutubeDL.urlopen
def checked(self, req):
    url=getattr(req,'url',req)
    uri=urlparse(url)
    if uri.hostname not in ('www.instagram.com','instagram.com','i.instagram.com'):
        raise RuntimeError('unexpected origin')
    path=uri.path
    endpoint='graphql' if path=='/api/graphql' else 'ruling' if 'get_ruling_for_content' in path else 'page' if path.startswith(('/p/','/reel/')) else 'init'
    now=monotonic()
    try:
        res=request(self,req)
        note(endpoint=endpoint,ms=round((monotonic()-now)*1000),status=res.status,login='/accounts/login' in res.url)
        return res
    except Exception as e:
        note(endpoint=endpoint,ms=round((monotonic()-now)*1000),error=type(e).__name__,status=getattr(e,'status',None))
        if getattr(e,'status',None)==429: raise SystemExit(29)
        raise
yt_dlp.YoutubeDL.urlopen=checked
def inspected(self, url, *args, **kwargs):
    ans=get(self,url,*args,**kwargs)
    if isinstance(ans,dict) and 'get_ruling' in url:
        note(ruling_ok=ans.get('status')=='ok',title=bool(ans.get('title')),audience='audiences' in str(ans) or 'available to everyone' in str(ans),wait='wait a few' in str(ans).lower())
    if isinstance(ans,dict) and url.endswith('/graphql'):
        d=ans.get('data') or {}
        m=(d.get('xig_polaris_media') or {}) if isinstance(d,dict) else {}
        p=m.get('if_not_gated_logged_out') or {}
        gate=m.get('gating_ruling')
        note(product=bool(p),has_gate=bool(gate),gate_type=type(gate).__name__,match=p.get('code')==self.requested_code,public=(p.get('user') or {}).get('is_private') is False,version_count=len(p.get('video_versions') or []),errors=bool(ans.get('errors')),wait='wait a few' in str(ans).lower())
    return ans
Base._download_json=inspected
"""
for i,raw in enumerate(codes):
    code=raw.strip()
    if len(code)!=11: continue
    whitelisted={k:os.environ[k] for k in ('PATH','SYSTEMROOT','SYSTEMDRIVE','WINDIR','PROGRAMDATA','TEMP','TMP','HOME','LANG') if k in os.environ}
    whitelisted['PYTHONIOENCODING']='utf-8'
    t=time.monotonic()
    try:
        proc=subprocess.run([sys.executable,'-I','-u','-c',CODE+'\n'+worker['HELPER'],*worker['OPTIONS']],input=(worker['BASE']+code+'/\n').encode(),capture_output=True,timeout=49,env=whitelisted)
    except subprocess.TimeoutExpired:
        print('DIAG case',i+1,'timeout')
        continue
    print('DIAG case',i+1,'total_ms',round((time.monotonic()-t)*1000),'exit',proc.returncode)
    for line in proc.stderr.splitlines():
        if line.startswith(b'safe-result '): print('DIAG http',json.loads(line[12:]))
    if proc.returncode==29: break
    if not proc.returncode and len(proc.stdout)>=18:
        pipe=io.BytesIO(proc.stdout)
        worker['frame'](pipe)
        tag,data,init=worker['frame'](pipe)
        print('DIAG worker',tag,'init_ms',init)
        if tag==b'V':
            obj=json.loads(data)
            print('DIAG result id_ok',obj.get('id')==code,'formats',len(obj.get('formats') or []),'public_or_unknown',obj.get('availability') in ('public',None),'adult',(obj.get('age_limit') or 0)>=18)
        else:
            e=data.lower()
            print('DIAG error flags',[x for x in ['audiences','available to everyone','private','login','empty media response','rate-limit','429','age-restricted','network','timed out','restricted video','not found','login page','ssl','please wait','access denied'] if x.encode() in e])
            if b'429' in e or b'please wait' in e: break
    else:
        print('DIAG frames bytes',len(proc.stdout),'stderr lines',len(proc.stderr.splitlines()))
