"""Durable per-user audio mode and its two control messages."""

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError


logger = logging.getLogger(__name__)


async def get_audio_session(pool, chat_id: int, user_id: int):
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT command_message_id, status_message_id FROM mediahub_audio_sessions "
            "WHERE chat_id = $1 AND user_id = $2", chat_id, user_id,
        )


async def save_audio_session(pool, chat_id: int, user_id: int, command_id: int, status_id: int):
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO mediahub_audio_sessions
                (chat_id, user_id, command_message_id, status_message_id)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (chat_id, user_id) DO UPDATE
            SET command_message_id = EXCLUDED.command_message_id,
                status_message_id = EXCLUDED.status_message_id
            """, chat_id, user_id, command_id, status_id,
        )


async def stop_audio_session(pool, chat_id: int, user_id: int, status_id: int):
    async with pool.acquire() as conn:
        # An old button cannot turn off a newer /audio session.
        return await conn.fetchrow(
            "DELETE FROM mediahub_audio_sessions "
            "WHERE chat_id = $1 AND user_id = $2 AND status_message_id = $3 "
            "RETURNING command_message_id, status_message_id", chat_id, user_id, status_id,
        )


async def delete_audio_messages(bot: Bot, chat_id: int, session) -> None:
    for key in ("command_message_id", "status_message_id"):
        try:
            await bot.delete_message(chat_id=chat_id, message_id=session[key])
        except TelegramAPIError:
            # The mode is already off even if Telegram cannot delete old messages.
            logger.warning("audio_control_delete_failed chat_id=%s message_id=%s", chat_id, session[key])
