"""Measure the historical metadata stage only. No media or user data is stored."""
import sys, re, hashlib, time
from pathlib import Path
src=sys.stdin.buffer.read()
if hashlib.sha256(src).hexdigest()!='c0926b15a145ee6b4da728d0c493e60e11eb0865654acdb64c364e13cb0978c9':
    raise SystemExit("Historical worker mismatch")
worker={'__name__':'mediahub_historical_probe'}
exec(compile(src,'full_music_source.py','exec'),worker)
pkg,chosen=sys.argv[1:3]
assert re.fullmatch(r'[A-Za-z0-9_-]{11}',chosen)
worker['_load_isolated_package'](pkg)
worker['_reuse_clients']=True
from yt_dlp.version import __version__
from yt_dlp import YoutubeDL
def stop_media(*args,**kwargs):
    raise RuntimeError("Media fetching disabled")
YoutubeDL.process_info=stop_media
YoutubeDL.dl=stop_media
opts=worker['_download_options'](Path("disabled.media"),24<<20,600)
assert opts['format']=='bestaudio[ext=m4a][acodec^=mp4a]'
opts.update(skip_download=True,check_formats=False,simulate=True)
print('CHECK Historical Python 33a884f, yt-dlp',__version__)
for tag,id in [('song',chosen),('control','jNQXAC9IVRw')]:
    start=time.monotonic()
    try:
        with worker['_client'](opts) as client:
            info=client.extract_info('https://www.youtube.com/watch?v='+id,download=False,process=False)
            formats=info.get("formats",[])
            ready=sum(1 for f in formats if f.get("vcodec")=="none" and f.get("ext")=="m4a" and str(f.get("acodec")).startswith("mp4a"))
            print("CHECK",tag,"ok legacy m4a",ready,"metadata_ms",round((time.monotonic()-start)*1000))
    except Exception as exc:
        message=str(exc).lower()
        print("CHECK",tag,type(exc).__name__,"sign_in", "sign in" in message, "bot_challenge","not a bot" in message,"format_error","requested format" in message,"ms",round((time.monotonic()-start)*1000))
