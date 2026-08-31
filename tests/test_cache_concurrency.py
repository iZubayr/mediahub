import asyncio
from collections import OrderedDict
from types import SimpleNamespace

import pytest

from app import runtime_settings, texts


class SnapshotPool:
    """A SELECT snapshots rows before its response can be delayed."""

    def __init__(self, key_column, value_column, values):
        self.key_column = key_column
        self.value_column = value_column
        self.values = dict(values)
        self.fetch_count = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.fail_read = False
        self.fail_write = False

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def fetch(self, query):
        self.fetch_count += 1
        snapshot = [
            {self.key_column: key, self.value_column: value}
            for key, value in self.values.items()
        ]
        self.started.set()
        await self.release.wait()
        if self.fail_read:
            self.fail_read = False
            raise RuntimeError("database read unavailable")
        return snapshot

    async def execute(self, query, key, *args):
        if self.fail_write:
            raise RuntimeError("database write unavailable")
        if query.lstrip().startswith("DELETE"):
            self.values.pop(key, None)
        else:
            self.values[key] = args[0]


@pytest.fixture(params=["texts", "runtime_settings"])
def cache_api(request, monkeypatch):
    module = texts if request.param == "texts" else runtime_settings
    clock = [100.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(module, "_cache_states", OrderedDict())
    if module is texts:
        return SimpleNamespace(
            module=module,
            clock=clock,
            pool=lambda value: SnapshotPool("text_key", "text_value", {"start": value}),
            get=lambda pool: texts.get_text(pool, "start"),
            set=lambda pool, value: texts.set_text(pool, "start", value, 1),
            reset=lambda pool: texts.reset_text(pool, "start"),
            key="start",
            old="Earlier greeting",
            new="Updated greeting",
            default=texts.TEXT_DEFS_BY_KEY["start"].default,
        )
    return SimpleNamespace(
        module=module,
        clock=clock,
        pool=lambda value: SnapshotPool(
            "setting_key", "setting_value", {"requests_per_minute": value}
        ),
        get=lambda pool: runtime_settings.get_int(
            pool, "requests_per_minute", SimpleNamespace(requests_per_minute=10)
        ),
        set=lambda pool, value: runtime_settings.set_int(pool, "requests_per_minute", value, 1),
        reset=lambda pool: runtime_settings.reset_int(pool, "requests_per_minute"),
        key="requests_per_minute",
        old=25,
        new=50,
        default=10,
    )


@pytest.mark.asyncio
async def test_concurrent_cold_and_expired_reads_share_one_refresh(cache_api):
    api = cache_api
    pool = api.pool(api.old)
    for expected_reads in (1, 2):
        pool.started.clear()
        pool.release.clear()
        readers = [asyncio.create_task(api.get(pool)) for _ in range(20)]
        await pool.started.wait()
        await asyncio.sleep(0)
        pool.release.set()
        assert await asyncio.gather(*readers) == [api.old] * 20
        assert pool.fetch_count == expected_reads
        assert await api.module.get_customized_keys(pool) == {api.key}
        assert pool.fetch_count == expected_reads
        api.clock[0] += 60


@pytest.mark.asyncio
@pytest.mark.parametrize("reset", [False, True])
async def test_admin_edit_discards_an_older_in_flight_snapshot(cache_api, reset):
    api = cache_api
    pool = api.pool(api.old)
    pool.release.clear()
    reader = asyncio.create_task(api.get(pool))
    await pool.started.wait()

    if reset:
        await api.reset(pool)
    else:
        await api.set(pool, api.new)
    pool.release.set()

    expected = api.default if reset else api.new
    assert await reader == expected
    assert await api.get(pool) == expected
    assert pool.fetch_count == 2
    assert await api.module.get_customized_keys(pool) == (set() if reset else {api.key})


@pytest.mark.asyncio
async def test_pool_values_and_admin_invalidations_are_isolated(cache_api):
    api = cache_api
    first = api.pool(api.old)
    second = api.pool(api.new)
    assert await api.get(first) == api.old
    assert await api.get(second) == api.new
    await api.reset(first)
    assert await api.get(first) == api.default
    assert await api.get(second) == api.new
    assert second.fetch_count == 1


@pytest.mark.asyncio
async def test_failed_refresh_is_retried_without_serving_expired_values(cache_api):
    api = cache_api
    pool = api.pool(api.old)
    assert await api.get(pool) == api.old
    api.clock[0] += 60
    pool.values[api.key] = api.new
    pool.fail_read = True
    with pytest.raises(RuntimeError, match="read unavailable"):
        await api.get(pool)
    assert await api.get(pool) == api.new
    assert pool.fetch_count == 3


@pytest.mark.asyncio
async def test_failed_edit_does_not_publish_unsaved_values(cache_api):
    api = cache_api
    pool = api.pool(api.old)
    assert await api.get(pool) == api.old
    pool.fail_write = True
    with pytest.raises(RuntimeError, match="write unavailable"):
        await api.set(pool, api.new)
    assert await api.get(pool) == api.old
    assert pool.fetch_count == 1


@pytest.mark.asyncio
async def test_pool_registry_evicts_old_pools_without_reusing_values(cache_api, monkeypatch):
    api = cache_api
    monkeypatch.setattr(api.module, "_MAX_CACHED_POOLS", 2)
    first, second, third = (api.pool(value) for value in (api.old, api.new, api.old))
    assert await api.get(first) == api.old
    await api.get(second)
    await api.get(third)
    first.values[api.key] = api.new
    assert await api.get(first) == api.new
    assert first.fetch_count == 2
    assert len(api.module._cache_states) == 2


@pytest.mark.asyncio
async def test_evicted_in_flight_refresh_cannot_restore_an_older_snapshot(cache_api, monkeypatch):
    api = cache_api
    monkeypatch.setattr(api.module, "_MAX_CACHED_POOLS", 1)
    pool = api.pool(api.old)
    pool.release.clear()
    reader = asyncio.create_task(api.get(pool))
    await pool.started.wait()
    await api.get(api.pool(api.old))
    await api.set(pool, api.new)
    pool.release.set()
    assert await reader == api.new
    assert await api.get(pool) == api.new


@pytest.mark.asyncio
async def test_boolean_runtime_reads_share_snapshot_and_invalidate_after_edit(monkeypatch):
    monkeypatch.setattr(runtime_settings, "_cache_states", OrderedDict())
    pool = SnapshotPool("setting_key", "setting_value", {"downloads_enabled": 0})
    assert await runtime_settings.get_bool(pool, "downloads_enabled", True) is False
    assert await runtime_settings.get_bool(pool, "missing_flag", True) is True
    assert pool.fetch_count == 1
    await runtime_settings.set_bool(pool, "downloads_enabled", True, 1)
    assert await runtime_settings.get_bool(pool, "downloads_enabled", False) is True
    assert pool.fetch_count == 2
