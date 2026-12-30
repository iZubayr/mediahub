"""Run one ephemeral public speech probe. Only allow fixed paths and aggregate results."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

import requests


def health(revision):
    resp = requests.get("https://zubayr.alwaysdata.net/health", params={"test": time.time_ns()},
                        timeout=15, allow_redirects=False, headers={"Cache-Control":"no-cache"})
    assert resp.status_code == 200
    obj=resp.json()
    assert obj["status"] == obj["database"] == "ok" and obj["revision"] == revision
    assert obj["runtime"] == "rust" and obj["mode"] == "webhook"
    slots = obj["music_slots"]
    assert [slots[k] for k in ("capacity", "audio_capacity", "youtube_capacity")] == [5,5,5]
    assert obj["audio_memory"]["limit_mib"] == 192
    return not any(slots[k] for k in ("active","audio_active","youtube_active","waiting"))


def main(revision, ident, digest):
    os.umask(0o077)
    assert revision == "3e272271a7acbc3467aacdad5ba7c0061478bdb9"
    assert re.fullmatch("[0-9]+-[0-9]+", ident)
    assert re.fullmatch("[a-f0-9]{64}",digest)
    root = Path.home()/"mediahub"
    assert root == Path.cwd().resolve()
    base = root/".runtime"
    assert base.resolve() == base
    tgz = base/(".speech-test-"+ident+".tgz")
    assert tgz.resolve()==tgz and tgz.is_file() and tgz.stat().st_size < (24 << 20)
    assert hashlib.sha256(tgz.read_bytes()).hexdigest() == digest
    release = base/("rust-"+revision)
    assert release.resolve() == release
    ff, fp = release/"ffmpeg", release/"ffprobe"
    assert ff.is_file() and fp.is_file()
    launcher = Path(shutil.which("node"))
    node = Path(subprocess.check_output([launcher,"-p","process.execPath"],stderr=subprocess.DEVNULL,text=True,timeout=14).strip())
    assert node.is_absolute() and node.is_file() and os.access(node,os.X_OK)
    node_v = subprocess.check_output([node,"--version"],env={"PATH":"/usr/bin:/bin"},stderr=subprocess.DEVNULL,text=True,timeout=10).strip()
    print("CHECK node_direct",node.resolve()!=launcher.resolve(),flush=True)
    assert re.fullmatch(r"v[0-9.]+",node_v)
    print("CHECK runtime",revision[:7],node_v,flush=True)
    for i in range(8):
        if health(revision):
            break
        time.sleep(4)
    else:
        raise SystemExit("Bot is busy, comparison deferred.")
    with tempfile.TemporaryDirectory(dir=base,prefix="speech-check-") as temp:
        folder = Path(temp)
        with tarfile.open(tgz,"r:gz") as tf:
            entries=tf.getmembers()
            assert 1 <= len(entries) <= 18000
            assert sum(x.size for x in entries) < 48<<20
            assert sorted(e.name for e in entries) == ["compact.mjs","compare.py","mediahub-zoo-check"]
            assert all((x.isfile() or x.isdir()) and not Path(x.name).is_absolute()
                       and ".." not in Path(x.name).parts for x in entries)
            tf.extractall(folder, members=entries, filter="data")
        binary=folder/"mediahub-zoo-check"
        binary.chmod(0o700)
        print("CHECK probe_files",len(entries),flush=True)
        env={"HOME":temp,"TMPDIR":temp,"LANG":"C.UTF-8","PATH":"/usr/local/bin:/usr/bin:/bin"}
        cmd=[sys.executable,"-B","-I",folder/"compare.py",folder,ff,fp,node]
        # The controller times out and cleans up each individual subprocess.
        run=subprocess.run(cmd,env=env,cwd=temp,capture_output=True,text=True,timeout=350)
        for line in run.stdout.splitlines():
            if line.startswith("CHECK ") and len(line)<=1800 and "://" not in line:
                print(line,flush=True)
        if run.returncode or "CHECK done " not in run.stdout:
            for line in run.stderr.splitlines():
                if re.match(r"^[A-Za-z]+(Error|Expired):",line):
                    print("CHECK runner",line.split(":")[0],flush=True)
            raise SystemExit("A diagnostic control failed.")
    assert not folder.exists()
    health(revision)
    print("CHECK cleaned up and healthy", revision[:7],flush=True)


if __name__=="__main__":
    main(*sys.argv[1:])
