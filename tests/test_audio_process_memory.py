import asyncio
import sys
import subprocess
from pathlib import Path

import pytest

from app import audio_resources, full_music


MIB = 1024 * 1024


def test_fallback_snapshot_includes_live_workers_and_safety_headroom(monkeypatch):
    monkeypatch.setattr(audio_resources, "_integer", lambda path: None)
    monkeypatch.setattr(audio_resources, "_process_memory", lambda: (160 * MIB, 130 * MIB))
    monkeypatch.setattr(audio_resources, "_children_memory", lambda: (50 * MIB, 35 * MIB), raising=False)
    snapshot = audio_resources.audio_memory_snapshot()
    assert snapshot["used_mb"] == 210
    assert snapshot["safe_budget_mb"] == 240
    assert snapshot["headroom_mb"] == 30


@pytest.mark.asyncio
async def test_running_child_completes_even_when_memory_metrics_exceed_the_old_limit(monkeypatch):
    monkeypatch.setattr(audio_resources, "_cgroup_budget", lambda: (256 * MIB, 300 * MIB))
    code, output = await full_music._run_process(sys.executable, "-c", "import time;time.sleep(.1);print('bounded-result')")
    assert (code, output) == (0, b"bounded-result\r\n" if sys.platform == "win32" else b"bounded-result\n")
    assert not any(task.get_name().startswith("audio-memory-") for task in asyncio.all_tasks())


@pytest.mark.skipif(not Path("/proc/self/status").is_file(), reason="Linux process tree required")
def test_linux_process_tree_accounts_for_a_real_live_child():
    child = subprocess.Popen([sys.executable, "-c",
        "import time;data=bytearray(12*1024*1024);print('ready',flush=True);time.sleep(20)"],
        stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "ready"
        rss, pss = audio_resources._children_memory()
        assert rss >= 12 * MIB
        assert pss >= 12 * MIB
        assert audio_resources._children_memory(include_pss=False)[0] >= 12 * MIB
    finally:
        child.terminate()
        child.wait(timeout=5)
        child.stdout.close()
