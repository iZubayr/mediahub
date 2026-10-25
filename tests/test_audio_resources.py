from app import audio_resources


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
    monkeypatch.setattr(audio_resources.Path, "read_text", lambda path: "VmRSS: 211600 kB\n")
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
        rss[0] = 200000
    monkeypatch.setattr(audio_resources, "_release_unused_memory", reclaim)
    assert audio_resources.audio_memory_available(48)


def test_parallel_work_reserves_other_children_before_they_finish_starting():
    slots = audio_resources.AudioSlots(4)
    slots._active = 3
    assert audio_resources.audio_reserve_mb(slots, 56) == 184
    slots._active = 1
    assert audio_resources.audio_reserve_mb(slots, 56) == 56
