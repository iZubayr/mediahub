"""Check only non-music metadata. Do not fetch media or send messages."""
from pathlib import Path
import json, re, subprocess, sys, time


def metadata(release):
    started=time.monotonic()
    try:
        result=subprocess.run([release/"yt-dlp","--ignore-config","--no-plugin-dirs","--no-cache-dir",
            "--no-progress","--socket-timeout","10","--retries","0","--extractor-retries","0",
            "--skip-download","--simulate","--no-check-formats","--no-playlist","-J","--",
            "https://www.youtube.com/watch?v=jNQXAC9IVRw"],timeout=28,capture_output=True)
    except subprocess.TimeoutExpired:
        print("CHECK metadata_only_control timeout")
        return
    err=result.stderr.lower()
    formats=json.loads(result.stdout).get("formats",[]) if result.returncode==0 else []
    print("CHECK metadata_only_control exit",result.returncode,"formats",len(formats),
          "sign_in",b"sign in" in err,"bot_check",b"not a bot" in err,
          "elapsed_ms",round((time.monotonic()-started)*1000))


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
    metadata(release)


if __name__=="__main__":
    main(sys.argv[1])
