import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from app import standalone
from app.config import Settings


@pytest.mark.asyncio
async def test_polling_stop_waits_for_worker_cleanup_before_closing_database(monkeypatch):
    worker_started = asyncio.Event()
    cleanup_finished = asyncio.Event()

    async def run_worker(*args):
        worker_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleanup_finished.set()

    async def polling(*args):
        await worker_started.wait()

    async def close_pool():
        assert cleanup_finished.is_set()

    pool = MagicMock(close=AsyncMock(side_effect=close_pool))
    settings = Settings(TELEGRAM_BOT_TOKEN="123:fake", WORKER_CONCURRENCY=1)
    monkeypatch.setattr(standalone, "Settings", lambda: settings)
    monkeypatch.setattr(standalone, "configure_logging", lambda: None)
    monkeypatch.setattr(standalone, "create_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr(standalone, "DownloadQueue", lambda *args: MagicMock(recover_stuck=AsyncMock()))
    monkeypatch.setattr(standalone, "InstagramDownloader", MagicMock())
    monkeypatch.setattr(standalone, "Bot", lambda **kwargs: MagicMock(session=MagicMock(close=AsyncMock())))
    monkeypatch.setattr(standalone, "create_dispatcher", lambda *args: MagicMock(start_polling=AsyncMock(side_effect=polling)))
    monkeypatch.setattr(standalone, "setup_menu_button", AsyncMock())
    monkeypatch.setattr(standalone, "_supervised_worker", run_worker)
    await asyncio.wait_for(standalone.main(), timeout=1)
    pool.close.assert_awaited_once()
