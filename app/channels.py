from dataclasses import dataclass
import re

import asyncpg


@dataclass(slots=True)
class ForceSubChannel:
    channel_id: int
    chat_ref: str
    title: str | None
    invite_link: str | None
    added_by: int


def normalize_chat_ref(raw: str) -> str | None:
    """Accepts @username, t.me/username links, or numeric chat ids
    (private channels are always negative, e.g. -1001234567890) and returns
    a normalized reference suitable for Bot.get_chat_member, or None if the
    input doesn't look like any of those."""
    value = raw.strip()
    if not value:
        return None

    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if value.lower().startswith(prefix):
            value = "@" + value[len(prefix):].lstrip("/")
            break

    if value.startswith("@"):
        username = value[1:]
        if re.fullmatch(r"[A-Za-z0-9_]+", username):
            return "@" + username
        return None

    if re.fullmatch(r"-?[0-9]{1,19}", value):
        chat_id = int(value)
        if -(2**63) <= chat_id <= 2**63 - 1 and chat_id != 0:
            return str(chat_id)

    return None


async def list_channels(pool: asyncpg.Pool) -> list[ForceSubChannel]:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM mediahub_force_sub_channels ORDER BY added_at"
        )
    return [
        ForceSubChannel(
            channel_id=row["channel_id"],
            chat_ref=row["chat_ref"],
            title=row["title"],
            invite_link=row["invite_link"],
            added_by=row["added_by"],
        )
        for row in rows
    ]


async def add_channel(
    pool: asyncpg.Pool,
    chat_ref: str,
    title: str | None,
    invite_link: str | None,
    added_by: int,
) -> ForceSubChannel | None:
    """Returns None if this chat_ref is already in the list (unique constraint)."""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO mediahub_force_sub_channels (chat_ref, title, invite_link, added_by)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (chat_ref) DO NOTHING
            RETURNING *
            """,
            chat_ref,
            title,
            invite_link,
            added_by,
        )
    if row is None:
        return None
    return ForceSubChannel(
        channel_id=row["channel_id"],
        chat_ref=row["chat_ref"],
        title=row["title"],
        invite_link=row["invite_link"],
        added_by=row["added_by"],
    )


async def remove_channel(pool: asyncpg.Pool, chat_ref: str) -> bool:
    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM mediahub_force_sub_channels WHERE chat_ref = $1",
            chat_ref,
        )
    return result.split()[-1] != "0"


async def remove_channel_by_id(pool: asyncpg.Pool, channel_id: int) -> ForceSubChannel | None:
    """Delete the exact row represented by an inline button, even in an old panel."""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "DELETE FROM mediahub_force_sub_channels WHERE channel_id = $1 RETURNING *",
            channel_id,
        )
    if row is None:
        return None
    return ForceSubChannel(
        channel_id=row["channel_id"],
        chat_ref=row["chat_ref"],
        title=row["title"],
        invite_link=row["invite_link"],
        added_by=row["added_by"],
    )


async def remove_channel_by_index(pool: asyncpg.Pool, index: int) -> ForceSubChannel | None:
    """1-based index into the list as shown by /channels, for convenience
    so the admin can type '/removechannel 2' instead of the exact ref."""
    channels = await list_channels(pool)
    if index < 1 or index > len(channels):
        return None
    target = channels[index - 1]
    removed = await remove_channel(pool, target.chat_ref)
    return target if removed else None
