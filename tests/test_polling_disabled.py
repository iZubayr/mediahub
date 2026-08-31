import pytest
from app import bot, standalone, worker


def test_old_standalone_command_cannot_start_polling():
    with pytest.raises(SystemExit, match="Polling is disabled"):
        standalone.main()


@pytest.mark.asyncio
async def test_old_bot_command_cannot_start_polling():
    with pytest.raises(SystemExit, match="Polling is disabled"):
        await bot.main()


@pytest.mark.asyncio
async def test_old_worker_command_cannot_duplicate_embedded_workers():
    with pytest.raises(SystemExit, match="embedded"):
        await worker.main()
