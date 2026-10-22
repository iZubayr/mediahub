import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.alerts import Fault, OwnerAlerts
from app.config import Settings
from app.runtime_marker import RuntimeMarker


@pytest.mark.asyncio
async def test_error_notifications_are_sanitized_deduplicated_and_bounded():
    bot = MagicMock(send_message=AsyncMock())
    alerts = OwnerAlerts(bot, 123)
    alerts.install()
    try:
        try:
            raise OSError("https://signed.example/SECRET_TOKEN")
        except OSError:
            logging.getLogger("app.worker").exception("input SECRET_TOKEN")
        await asyncio.sleep(0)
        assert alerts.queue.qsize() == 1
        fault = await alerts.queue.get()
        await alerts.send(fault)
        payload = bot.send_message.await_args.args[1]
        assert "SECRET_TOKEN" not in payload and "OSError" in payload
        for _ in range(50):
            alerts.enqueue(fault)
        assert alerts.queue.empty()
        for index in range(100):
            alerts.enqueue(Fault(f"stage{index}", "Failure"))
        assert alerts.queue.qsize() <= 5  # first notification used one of six slots
    finally:
        alerts.uninstall()


@pytest.mark.asyncio
async def test_notification_failure_does_not_stop_the_sender():
    bot = MagicMock(send_message=AsyncMock(side_effect=[OSError("offline"), None]))
    alerts = OwnerAlerts(bot, 123)
    alerts.enqueue(Fault("first", "OSError"))
    alerts.enqueue(Fault("second", "RuntimeError"))
    task = asyncio.create_task(alerts.run())
    try:
        await asyncio.wait_for(alerts.queue.join(), timeout=1)
        assert bot.send_message.await_count == 2 and not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_alert_recipient_is_only_the_explicit_owner_or_unique_admin():
    assert Settings(ADMIN_IDS="123").error_notification_recipient == 123
    assert Settings(ADMIN_IDS="123,456").error_notification_recipient is None
    assert Settings(ADMIN_IDS="123,456", ERROR_NOTIFY_CHAT_ID=456).error_notification_recipient == 456


def test_unclean_shutdown_marker_and_clean_restart(tmp_path):
    first = RuntimeMarker(123, tmp_path)
    assert not first.unclean
    first.lock.close()  # Simulated process exit without graceful cleanup.
    second = RuntimeMarker(123, tmp_path)
    assert second.unclean
    second.close()
    third = RuntimeMarker(123, tmp_path)
    assert not third.unclean
    third.close()


def test_exclusive_guard_rejects_a_second_process_on_linux(tmp_path):
    import os
    if os.name == "nt":
        pytest.skip("Deployment guard uses Linux flock")
    first = RuntimeMarker(123, tmp_path)
    try:
        with pytest.raises(RuntimeError, match="already owns"):
            RuntimeMarker(123, tmp_path)
    finally:
        first.close()
