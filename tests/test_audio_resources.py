from app import audio_resources
import pytest


@pytest.fixture(autouse=True)
def no_real_children_in_unit_memory_readings(monkeypatch):
    monkeypatch.setattr(audio_resources, "_children_memory", lambda **kwargs: (0, 0))


def test_memory_snapshot_reports_estimates_without_enforcing_them(monkeypatch):
    monkeypatch.setattr(audio_resources,"_integer",lambda path:None)
    def read(path):
        return "Pss: 180224 kB\nSwapPss: 1024 kB\n" if str(path).endswith("smaps_rollup") else "VmRSS: 210000 kB\n"
    monkeypatch.setattr(audio_resources.Path,"read_text",read)
    snapshot=audio_resources.audio_memory_snapshot()
    assert snapshot["enforced"] is False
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
    assert audio_resources.audio_memory_snapshot()["basis"]=="process_tree_rss"


def test_unavailable_platform_metrics_keep_other_hard_bounds_usable(monkeypatch):
    monkeypatch.setattr(audio_resources, "_integer", lambda path: None)
    def missing(path):
        raise OSError("not available")
    monkeypatch.setattr(audio_resources.Path, "read_text", missing)
    assert audio_resources.audio_memory_snapshot()["used_mb"] is None
