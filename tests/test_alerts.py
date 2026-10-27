import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.alerts import Fault, OwnerAlerts
from app.config import Settings
from app.runtime_marker import RuntimeMarker
from yt_dlp.utils import DownloadError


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


@pytest.mark.asyncio
async def test_extractor_alert_reports_download_error_without_copying_diagnostics():
    bot=MagicMock(send_message=AsyncMock())
    alerts=OwnerAlerts(bot,123)
    alerts.install()
    try:
        logging.getLogger('app.downloader').error('all_fallbacks_exhausted SECRET_URL',extra={'fault_type':DownloadError})
        await asyncio.sleep(0)
        fault=await alerts.queue.get()
        assert fault==Fault('downloader','DownloadError')
        await alerts.send(fault)
        payload=bot.send_message.await_args.args[1]
        assert 'DownloadError' in payload and 'RuntimeError' not in payload and 'SECRET_URL' not in payload
    finally:
        alerts.uninstall()


@pytest.mark.asyncio
async def test_alert_does_not_invent_runtime_error_and_preserves_real_exception_type():
    alerts=OwnerAlerts(MagicMock(),123)
    alerts.install()
    try:
        logging.getLogger('app.downloader').error('SECRET_MESSAGE',extra={'fault_type':'SECRET_TYPE'})
        try:
            raise RuntimeError('SECRET_EXCEPTION')
        except RuntimeError:
            logging.getLogger('app.downloader').exception('SECRET_LOG',extra={'fault_type':DownloadError})
        await asyncio.sleep(0)
        faults=[alerts.queue.get_nowait(),alerts.queue.get_nowait()]
        assert [fault.kind for fault in faults]==['LoggedError','RuntimeError']
    finally:
        alerts.uninstall()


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


@pytest.mark.parametrize("payload", ["null", "[]", "1", '"old"', '{"clean": "false"}', '{"clean": null}', "{"])
def test_invalid_runtime_marker_is_treated_as_unclean_without_preventing_startup(tmp_path, payload):
    (tmp_path / "123.json").write_text(payload)
    marker = RuntimeMarker(123, tmp_path)
    try:
        assert marker.unclean
    finally:
        marker.close()


def test_exclusive_guard_rejects_a_second_process_on_windows(tmp_path):
    import os
    if os.name != "nt":
        pytest.skip("Windows byte-range locking")
    first = RuntimeMarker(123, tmp_path)
    try:
        with pytest.raises(RuntimeError, match="already owns"):
            RuntimeMarker(123, tmp_path)
    finally:
        first.close()


@pytest.mark.asyncio
async def test_restart_alert_distinguishes_previous_exit_from_current_request():
    bot = MagicMock(send_message=AsyncMock())
    alerts = OwnerAlerts(bot, 123)
    await alerts.send(Fault("server_restart", "UncleanShutdown"))
    text = bot.send_message.await_args.args[1]
    assert "qayta ishga tushdi" in text and "Oldingi jarayon" in text
    assert "xato aniqlandi" not in text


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
