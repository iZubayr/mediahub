from app import audio_resources
import pytest


@pytest.fixture(autouse=True)
def no_real_children_in_unit_memory_readings(monkeypatch):
    monkeypatch.setattr(audio_resources, "_children_memory", lambda **kwargs: (0, 0))


def test_low_pss_cannot_override_a_nearly_full_rss_budget(monkeypatch):
    monkeypatch.setattr(audio_resources, "_integer", lambda path: None)
    def read(path):
        if str(path).endswith("smaps_rollup"):
            return "Pss: 168000 kB\nSwapPss: 0 kB\n"
        return "VmRSS: 209818 kB\n"
    monkeypatch.setattr(audio_resources.Path, "read_text", read)
    # This previously admitted another worker to the crashing 256 MiB bot.
    # Reducing the framework footprint provides real space for that worker.
    assert not audio_resources.audio_memory_available(56)


def test_genuine_pss_pressure_still_rejects_the_source_worker(monkeypatch):
    monkeypatch.setattr(audio_resources, "_integer", lambda path: None)
    def read(path):
        if str(path).endswith("smaps_rollup"):
            return "Pss: 235520 kB\nSwapPss: 0 kB\n"
        return "VmRSS: 250000 kB\n"
    monkeypatch.setattr(audio_resources.Path, "read_text", read)
    assert not audio_resources.audio_memory_available(56)


def test_visible_cgroup_limit_takes_precedence_over_low_pss(monkeypatch):
    values={"/sys/fs/cgroup/memory.max":256*1024*1024,
            "/sys/fs/cgroup/memory.current":240*1024*1024}
    monkeypatch.setattr(audio_resources, "_integer", lambda path: values.get(path))
    monkeypatch.setattr(audio_resources.Path,"read_text",lambda path:"Pss: 10000 kB\nVmRSS: 20000 kB\n")
    assert not audio_resources.audio_memory_available(56)


def test_memory_snapshot_reports_the_budget_used_for_admission(monkeypatch):
    monkeypatch.setattr(audio_resources,"_integer",lambda path:None)
    def read(path):
        return "Pss: 180224 kB\nSwapPss: 1024 kB\n" if str(path).endswith("smaps_rollup") else "VmRSS: 210000 kB\n"
    monkeypatch.setattr(audio_resources.Path,"read_text",read)
    snapshot=audio_resources.audio_memory_snapshot()
    assert snapshot["basis"]=="process_tree_rss"
    assert snapshot["used_mb"]==205.1
    assert snapshot["budget_mb"]==256
    assert snapshot["safe_budget_mb"]==240
    assert snapshot["headroom_mb"]==34.9


def test_invalid_pss_never_bypasses_the_rss_fallback(monkeypatch):
    monkeypatch.setattr(audio_resources,"_integer",lambda path:None)
    def read(path):
        return "Pss: 0 kB\n" if str(path).endswith("smaps_rollup") else "VmRSS: 320000 kB\n"
    monkeypatch.setattr(audio_resources.Path,"read_text",read)
    assert not audio_resources.audio_memory_available(56)
    assert audio_resources.audio_memory_snapshot()["basis"]=="process_tree_rss"


def test_visible_cgroup_pressure_rejects_audio_before_creating_a_child(monkeypatch):
    values = {"/sys/fs/cgroup/memory.max":512*1024*1024,
              "/sys/fs/cgroup/memory.current":400*1024*1024}
    monkeypatch.setattr(audio_resources, "_integer", lambda path: values.get(path))
    monkeypatch.setattr(audio_resources.Path, "read_text", lambda path: "VmRSS: 100000 kB\n")
    assert not audio_resources.audio_memory_available(192)
    assert audio_resources.audio_memory_available(64)


def test_parent_rss_ceiling_applies_without_a_visible_cgroup(monkeypatch):
    monkeypatch.setattr(audio_resources, "_integer", lambda path: None)
    monkeypatch.setattr(audio_resources.Path, "read_text", lambda path: "VmRSS: 320000 kB\n")
    assert not audio_resources.audio_memory_available()


def test_fallback_reserves_child_memory_inside_the_256_mib_budget(monkeypatch):
    monkeypatch.setattr(audio_resources, "_integer", lambda path: None)
    monkeypatch.setattr(audio_resources.Path, "read_text", lambda path: "VmRSS: 190000 kB\n")
    assert audio_resources.audio_memory_available(48)
    assert not audio_resources.audio_memory_available(64)
    monkeypatch.setattr(audio_resources.Path, "read_text", lambda path: "VmRSS: 230000 kB\n")
    assert not audio_resources.audio_memory_available(40)


def test_unavailable_platform_metrics_keep_other_hard_bounds_usable(monkeypatch):
    monkeypatch.setattr(audio_resources, "_integer", lambda path: None)
    def missing(path):
        raise OSError("not available")
    monkeypatch.setattr(audio_resources.Path, "read_text", missing)
    assert audio_resources.audio_memory_available()


def test_pressure_reclaims_unused_pages_before_deciding_admission(monkeypatch):
    monkeypatch.setattr(audio_resources, "_integer", lambda path: None)
    rss = [230000]
    monkeypatch.setattr(audio_resources.Path, "read_text", lambda path: f"VmRSS: {rss[0]} kB\n")
    def reclaim():
        rss[0] = 190000
    monkeypatch.setattr(audio_resources, "_release_unused_memory", reclaim)
    assert audio_resources.audio_memory_available(48)


def test_parallel_work_reserves_other_children_before_they_finish_starting():
    slots = audio_resources.AudioSlots(4)
    slots._active = 3
    assert audio_resources.audio_reserve_mb(slots, 56) == 184
    slots._active = 1
    assert audio_resources.audio_reserve_mb(slots, 56) == 56
