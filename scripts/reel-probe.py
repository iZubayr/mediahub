"""One-time sealed input for anonymous Instagram probes. Only timing data and outcomes leave the server."""
import base64, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path

os.umask(0o077)
root = Path.home() / 'mediahub'
assert Path.cwd() == root and (root / '.runtime').resolve() == root / '.runtime'
sha, wrapped, mode = sys.argv[1:]
assert re.fullmatch('[0-9a-f]{40}',sha)
run=root/'.runtime'/('rust-'+sha)/'start'
assert subprocess.check_output([run,"revision"],stderr=subprocess.DEVNULL,text=True).strip()==sha
def openssl(*args, buf=None):
    return subprocess.run(['openssl',*args],input=buf,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=12).stdout
if wrapped=='prepare':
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
assert 1<=len(codes)<=5 and all(re.fullmatch('[a-zA-Z0-9_-]{5,40}',c) for c in codes)
print('DIAG one-time input removed',len(codes),flush=True)
def run_probes():
    for idx,c in enumerate(codes):
        url='https://www.instagram.com/reel/'+c+'/'
        start=time.monotonic()
        result={'case':idx+1}
        try:
            p=subprocess.run([run,'probe-cold',url],capture_output=True,text=True,timeout=40)
            text=re.sub(r'\x1b\[[0-9;]*m','',p.stdout+p.stderr)
            result['rc']=p.returncode
            for key,number in re.findall(r'\b(init_ms|lookup_ms|primary_ms|alternatives_ms|redirect_ms|recovered_header_ms|recovery_ms|inspect_ms)=(\d{1,7})\b',text):
                result[key]=int(number)
            for row in text.splitlines():
                if row.startswith('{'):
                    d=json.loads(row)
                    if 'resolve_ms' in d:
                        result['resolve_ms']=int(d['resolve_ms'])
                        item=d['items'][0]
                        result['video']=item['kind']=='video'
                        result['audio']=item['audio'] is True
                        result['size']=int(item.get('mp4_bytes') or 0)
                        result['dim']=[int(x) for x in (item.get('dimensions') or [])]
            if p.returncode:
                result['class']=next((tag for q,tag in [('kirish kerak','login'),('yoshni','age'),('ayrim foydalanuvchi','audience'),('Yopiq','private'),('topilmadi','missing'),('chekladi','limited'),('vaqti tugadi','timeout'),('ola olmadik','unavailable')] if q in text),'other')
        except Exception as e:
            result['error']=type(e).__name__
        result['elapsed_ms']=int(1000*(time.monotonic()-start))
        print('DIAG probe',json.dumps(result,separators=(',',':')),flush=True)
def formats():
    import yt_dlp
    from yt_dlp.extractor.instagram import InstagramIE
    from urllib.parse import urlparse
    import requests
    import re
    class Quiet:
        def debug(self,msg): pass
        def error(self,msg): pass
        def warning(self,msg): pass
    class Inspector(InstagramIE):
        def _download_json(self,url,*args,**kw):
            j=super()._download_json(url,*args,**kw) or {}
            if not isinstance(j,dict): return j
            if 'graphql' in url:
                g=(j.get('data') or {}).get('xig_polaris_media') or {}
                m=g.get('if_not_gated_logged_out') or {}
                account=m.get('user') or {}
                info.update(product=bool(m), gate=bool(g.get('gating_ruling')),
                            public=account.get('is_private') is False,
                            exact=m.get('code')==args[0], audio=m.get('has_audio') is True,
                            raw=len(m.get('video_versions') or []))
            return j
    opts=dict(skip_download=True,logger=Quiet(),quiet=True,no_warnings=True,extractor_retries=1,check_formats=False,cachedir=False,socket_timeout=10)
    with yt_dlp.YoutubeDL(opts,auto_init=False) as y, requests.Session() as session:
        y.add_info_extractor(Inspector())
        for i,c in enumerate(codes):
            info={'case':i+1}
            try:
                data=y.extract_info('https://www.instagram.com/reel/'+c+'/',download=False)
                if info.get('public') and info.get('exact') and not info.get('gate'):
                    urls=set()
                    for fmt in data.get('formats',[]):
                        u=fmt.get('url')
                        if not u or u in urls: continue
                        parsed=urlparse(u)
                        if not (parsed.scheme=='https' and parsed.hostname and parsed.hostname.endswith(('.cdninstagram.com','.fbcdn.net')) and not parsed.username and not parsed.port):
                            continue
                        urls.add(u)
                        result={'case':i+1,'n':len(urls),'width':int(fmt.get('width') or 0),'height':int(fmt.get('height') or 0),'dash':str(fmt.get('format_id')).startswith('dash'),'audio_only':fmt.get('vcodec')=='none'}
                        if result['dash'] and not result['audio_only']: continue
                        t=time.monotonic()
                        with session.get(u,headers={'Range':'bytes=0-65535','Referer':'https://www.instagram.com/'},allow_redirects=False,stream=True,timeout=6) as r:
                            b=r.raw.read(65536)
                            result.update(status=r.status_code,ms=int(1000*(time.monotonic()-t)),moov=b'moov' in b,audio=b'soun' in b,video=b'vide' in b)
                            size=r.headers.get('Content-Range','').split('/')[-1]
                            if size.isdigit(): result['size']=int(size)
                        print('DIAG track',json.dumps(result,separators=(',',':')))
                        if len(urls)>=10: break
            except Exception as e:
                info['err']=type(e).__name__
            print('DIAG media',json.dumps(info,separators=(',',':')))
if mode=='formats':
    formats()
else:
    run_probes()
