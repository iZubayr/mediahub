import pytest

from app.db import SCHEMA
from app.texts import get_text, reset_text, set_text
from test_atomic_admission import admission_db


@pytest.mark.asyncio
async def test_migration_removes_existing_link_archive_and_preserves_ordinary_settings(admission_db):
    async with admission_db.pool.acquire() as conn:
        await conn.execute('''
            CREATE TABLE mediahub_download_history (user_id bigint, source_url text);
            CREATE TABLE mediahub_watched_users (user_id bigint, added_by bigint);
            INSERT INTO mediahub_download_history VALUES (123, 'https://example.test/fixture');
            INSERT INTO mediahub_watched_users VALUES (123, 456);
            INSERT INTO mediahub_texts (text_key,text_value) VALUES
                ('start','Welcome fixture'),('audio_started','retired'),('audio_processing','retired');
        ''')
        await conn.execute(SCHEMA)
        await conn.execute(SCHEMA)
        assert await conn.fetchval("SELECT to_regclass('mediahub_download_history')") is None
        assert await conn.fetchval("SELECT to_regclass('mediahub_watched_users')") is None
        assert await conn.fetchval("SELECT text_value FROM mediahub_texts WHERE text_key='start'")=='Welcome fixture'
        assert await conn.fetchval("SELECT count(*) FROM mediahub_texts WHERE text_key IN ('audio_started','audio_processing')")==0


@pytest.mark.asyncio
async def test_music_text_edit_and_reset_roundtrip_uses_real_database(admission_db):
    await set_text(admission_db.pool,'music_not_found','Fixture: topilmadi.',updated_by=123)
    assert await get_text(admission_db.pool,'music_not_found')=='Fixture: topilmadi.'
    await reset_text(admission_db.pool,'music_not_found')
    assert 'Qo‘shiq topilmadi' in await get_text(admission_db.pool,'music_not_found')
