import httpx
import pytest
from unittest.mock import AsyncMock, MagicMock


async def _get_health(monkeypatch, fake_db):
    import server
    monkeypatch.setattr(server, "db", fake_db)
    transport = httpx.ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        return await c.get("/api/health/db")


@pytest.mark.asyncio
async def test_health_db_ok_no_expone_conteo_ni_nombre_db(monkeypatch):
    fake_db = MagicMock()
    fake_db.command = AsyncMock(return_value={"ok": 1})
    r = await _get_health(monkeypatch, fake_db)
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_health_db_error_no_filtra_url_ni_excepcion(monkeypatch):
    fake_db = MagicMock()
    fake_db.command = AsyncMock(
        side_effect=Exception("auth failed mongodb+srv://usuario:secreto@cluster")
    )
    r = await _get_health(monkeypatch, fake_db)
    assert r.status_code == 503
    assert r.json() == {"status": "error"}
    assert "secreto" not in r.text
