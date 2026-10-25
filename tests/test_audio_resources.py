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


def test_unavailable_platform_metrics_keep_other_hard_bounds_usable(monkeypatch):
    monkeypatch.setattr(audio_resources, "_integer", lambda path: None)
    def missing(path):
        raise OSError("not available")
    monkeypatch.setattr(audio_resources.Path, "read_text", missing)
    assert audio_resources.audio_memory_available()
