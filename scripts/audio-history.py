"""Read the prerequisites for isolated client tests, without accessing the bot settings."""
from pathlib import Path
import os, platform, re, shutil, subprocess, sys, time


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
    version = subprocess.check_output([release/"yt-dlp","--ignore-config","--version"], text=True, timeout=15).strip()
    assert version == "2026.12.12"
    print("CHECK cli", version)
    print("CHECK platform",platform.machine(),platform.libc_ver(),sys.version_info[:2])
    print("CHECK tools",*[os.access(release/name,os.X_OK) for name in ("ffmpeg","ffprobe")])
    node=shutil.which("node")
    version=subprocess.check_output([node, "--version"],text=True,timeout=12,stderr=subprocess.DEVNULL).strip() if node else "none"
    assert re.fullmatch(r"none|v[0-9.]+",version)
    print("CHECK node",version)
    print("CHECK runtime_space",shutil.disk_usage(base/".runtime").free>=160*1024*1024)
    print("CHECK tmp",os.access("/dev/shm",os.W_OK),shutil.disk_usage("/dev/shm").free>=12*1024*1024)
    print("CHECK idle",health["music_slots"]["active"]==0,health["music_slots"]["waiting"]==0)


if __name__=="__main__":
    main(sys.argv[1])
