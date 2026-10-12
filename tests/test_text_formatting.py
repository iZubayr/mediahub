from unittest.mock import AsyncMock, MagicMock

import pytest

from app.texts import get_text


@pytest.mark.asyncio
@pytest.mark.parametrize("template", [
    "Yuklanmoqda: {index",
    "Yuklanmoqda: {index.missing}",
    "Yuklanmoqda: {index[0]}",
    "Yuklanmoqda: {index:invalid}",
    "Yuklanmoqda: {unknown}",
])
async def test_malformed_saved_template_does_not_break_media_delivery(monkeypatch, template):
    monkeypatch.setattr("app.texts._cached_values", AsyncMock(return_value={"uploading": template}))
    assert await get_text(MagicMock(), "uploading", index=1, total=3) == template


@pytest.mark.asyncio
async def test_valid_saved_template_still_substitutes_values(monkeypatch):
    monkeypatch.setattr("app.texts._cached_values", AsyncMock(return_value={"uploading": "Fayl {index}/{total}"}))
    assert await get_text(MagicMock(), "uploading", index=1, total=3) == "Fayl 1/3"
