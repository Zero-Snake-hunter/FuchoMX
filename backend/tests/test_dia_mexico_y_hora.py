"""El día se calcula en hora de México y la hora de un partido terminado se puede corregir."""
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

from models import UpdateKickoffRequest, UpdatePlayerNumberRequest
from mx_time import games_of_mx_today, mx_date, mx_midnight_utc
from routers import admin

# 5-dic 20:00 en México = 6-dic 02:00 UTC
NOW = datetime(2026, 12, 6, 2)


def test_el_dia_no_cambia_a_las_18_de_mexico():
    assert mx_date(NOW).isoformat() == "2026-12-05"
    assert mx_midnight_utc(NOW) == datetime(2026, 12, 5, 6)


@pytest.mark.asyncio
async def test_partidos_de_hoy_en_mexico():
    def game(gid, start, group=2):
        return {"id": gid, "startTime": start, "statusGroup": group}

    fetch = AsyncMock(return_value=[
        game(1, "2026-12-06T03:00:00+00:00"),     # 5-dic 21:00 MX
        game(2, "2026-12-07T02:07:00+00:00"),     # 6-dic MX
        game(3, "2026-12-05T01:00:00+00:00", 4),  # 4-dic MX, terminado
        game(4, "2026-12-05T05:00:00+00:00", 3),  # 4-dic 23:00 MX, aún en vivo
        {"id": 5, "statusGroup": 4},              # sin hora: se conserva
    ])
    assert [g["id"] for g in await games_of_mx_today(fetch, NOW)] == [1, 4, 5]
    assert fetch.await_args.args == (datetime(2026, 12, 4), datetime(2026, 12, 6))


async def _match(db, active=False, status="finished"):
    jid = (await db.jornadas.insert_one({"is_active": active})).inserted_id
    return (await db.matches.insert_one({
        "jornada_id": jid, "status": status, "start_at": datetime(2026, 9, 13, 17)})).inserted_id


@pytest.fixture
def db(monkeypatch):
    fake = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(admin, "db", fake)
    return fake


def _body(value):
    return UpdateKickoffRequest(start_at=value)


@pytest.mark.asyncio
async def test_corrige_la_hora_y_la_guarda_en_utc(db):
    mid = await _match(db)
    res = await admin.update_match_kickoff(str(mid), _body("2026-09-12T21:15:00-06:00"), current_user={})
    assert res["before"] == "2026-09-13T17:00:00" and res["after"] == "2026-09-13T03:15:00"
    assert (await db.matches.find_one({"_id": mid}))["start_at"] == datetime(2026, 9, 13, 3, 15)


@pytest.mark.asyncio
@pytest.mark.parametrize("active,status,value,code", [
    (True, "finished", "2026-09-13T03:15:00Z", 409),
    (False, "scheduled", "2026-09-13T03:15:00Z", 409),
    (False, "finished", "2026-10-13T03:15:00Z", 400),
])
async def test_rechaza_cambios_de_hora_no_permitidos(db, active, status, value, code):
    mid = await _match(db, active, status)
    with pytest.raises(HTTPException) as exc:
        await admin.update_match_kickoff(str(mid), _body(value), current_user={})
    assert exc.value.status_code == code
    assert (await db.matches.find_one({"_id": mid}))["start_at"] == datetime(2026, 9, 13, 17)


@pytest.mark.asyncio
async def test_corrige_el_dorsal_sin_tocar_lo_demas(db):
    pid = (await db.players.insert_one({"name": "X", "number": 16, "stats": {"goals": 3}})).inserted_id
    res = await admin.update_player_number(str(pid), UpdatePlayerNumberRequest(number=19), current_user={})
    assert (res["before"], res["after"]) == (16, 19)
    player = await db.players.find_one({"_id": pid})
    assert player["number"] == 19 and player["stats"] == {"goals": 3}
