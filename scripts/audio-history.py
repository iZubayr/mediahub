"""Read the prerequisites for isolated client tests, without accessing the bot settings."""
from pathlib import Path
import os, tempfile, platform, re, shutil, subprocess, sys, time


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
    # The login shell can expose a version manager instead of the actual executable.
    assert node
    with tempfile.TemporaryDirectory(dir=base/".runtime",prefix="node-test-") as tmp:
        entry=Path(tmp)/"ok.mjs"
        entry.write_text("console.log(process.version);")
        env=dict(HOME=tmp,TMPDIR=tmp,PATH="/usr/local/bin:/usr/bin:/bin",LANG="C.UTF-8")
        script=[node,"-p","process.execPath"]
        real=Path(subprocess.check_output(script,stderr=subprocess.DEVNULL,text=True,timeout=12,cwd=tmp).strip())
        assert real.is_absolute() and real.is_file() and os.access(real,os.X_OK)
        print("CHECK node_wrapper",real.resolve()!=Path(node).resolve())
        for name,path in [("wrapper",node),("binary",real)]:
            proc=subprocess.run([path,"--max-old-space-size=60",entry],cwd=tmp,env=env,capture_output=True,timeout=12)
            flags=[f for f in ("not found","no such file","not set","alwaysdata","invalid","unsupported","permission denied","executable","version","environment","available","bad option","unknown option","memory","user","home","missing","path","cannot","command") if f in proc.stderr.decode(errors="ignore").lower()]
            print("CHECK node_test",name,proc.returncode,proc.stdout.strip()==version.encode(),flags)
    for file in ("memory.max","memory.current","memory.high"):
        path=Path("/sys/fs/cgroup")/file
        if path.is_file():
            value=path.read_text().strip()
            print("CHECK cgroup",file,int(value)//1048576 if value.isdecimal() else "unbounded")
    print("CHECK runtime_space",shutil.disk_usage(base/".runtime").free>=160*1024*1024)
    print("CHECK tmp",os.access("/dev/shm",os.W_OK),shutil.disk_usage("/dev/shm").free>=12*1024*1024)
    print("CHECK idle",health["music_slots"]["active"]==0,health["music_slots"]["waiting"]==0)


if __name__=="__main__":
    main(sys.argv[1])
