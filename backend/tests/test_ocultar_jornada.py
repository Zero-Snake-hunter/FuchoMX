import pytest
from bson import ObjectId
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

from models import UpdateVisibilityRequest
from routers import admin, leagues, quiniela
from seasons import last_finished_week

ADMIN = {"email": "admin@example.com", "role": "admin"}


@pytest.fixture
def fdb(monkeypatch):
    fake = AsyncMongoMockClient()["fucho_test"]
    for mod in ("routers.admin", "routers.quiniela", "routers.leagues"):
        monkeypatch.setattr(f"{mod}.db", fake)

    async def competition():
        return "liga_mx"

    monkeypatch.setattr(quiniela, "get_active_competition", competition)
    monkeypatch.setattr(leagues, "get_active_competition", competition)
    return fake


async def _jornada(db, week, **extra):
    doc = {"competition": "liga_mx", "week_number": week, "status": "finished", "is_active": False, **extra}
    return (await db.jornadas.insert_one(doc)).inserted_id


@pytest.mark.asyncio
async def test_ocultar_la_saca_de_la_lista_sin_borrarla(fdb):
    await _jornada(fdb, 17)
    extra = await _jornada(fdb, 18)
    result = await admin.update_jornada_visibility(str(extra), UpdateVisibilityRequest(hidden=True), ADMIN)
    assert result["after"] is True
    listed = await quiniela.list_quiniela_jornadas()
    assert [j["week_number"] for j in listed["jornadas"]] == [17]
    assert await last_finished_week(fdb, "liga_mx", "Apertura 2026") == 17
    assert await fdb.jornadas.count_documents({}) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("active,points", [(True, False), (False, True)])
async def test_no_oculta_activa_ni_con_puntos(fdb, active, points):
    jid = await _jornada(fdb, 18, is_active=active)
    if points:
        await fdb.points_log.insert_one({"jornada_id": jid, "points": 3})
    with pytest.raises(HTTPException) as err:
        await admin.update_jornada_visibility(str(jid), UpdateVisibilityRequest(hidden=True), ADMIN)
    assert err.value.status_code == 409


@pytest.mark.asyncio
async def test_jornada_anterior_sigue_siendo_la_17(fdb):
    j17 = await _jornada(fdb, 17)
    await _jornada(fdb, 18, hidden=True)
    user = ObjectId()
    await fdb.points_log.insert_one({"user_id": user, "jornada_id": j17, "points": 6, "source": "QUINIELA"})
    fn = next(getattr(leagues, n) for n in dir(leagues)
              if n.startswith("_") and "points" in n.lower() and callable(getattr(leagues, n)))
    result = await fn([user])
    assert result[user]["jornada_anterior_points"] == 6
