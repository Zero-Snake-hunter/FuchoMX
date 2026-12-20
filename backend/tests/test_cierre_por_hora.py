"""Quiniela y Once se cierran por la hora del partido, no solo por su estado."""
from datetime import datetime, timedelta

import pytest
from bson import ObjectId
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import achievements
from match_state import has_started
from models import FantasyLineupSubmit, QuinielaSubmit
from routers import fantasy, quiniela

PAST = datetime.utcnow() - timedelta(minutes=5)
FUTURE = datetime.utcnow() + timedelta(days=1)


@pytest.fixture
def fdb(monkeypatch):
    fake = AsyncMongoMockClient()["fucho_test"]
    for mod in ("routers.quiniela", "routers.fantasy", "achievements"):
        monkeypatch.setattr(f"{mod}.db", fake)
    return fake


@pytest.mark.parametrize("match,expected", [
    ({"status": "scheduled", "start_at": PAST}, True),
    ({"status": "scheduled", "start_at": FUTURE}, False),
    ({"status": "live", "start_at": FUTURE}, True),
    ({"status": "finished"}, True),
    ({"status": "postponed", "start_at": PAST}, False),
    ({"status": "scheduled"}, False),
])
def test_has_started(match, expected):
    assert has_started(match) is expected


async def _jornada(db, *matches):
    jid = (await db.jornadas.insert_one({"week_number": 19})).inserted_id
    ids = []
    for m in matches:
        doc = {"jornada_id": jid, "home_team_id": ObjectId(), "away_team_id": ObjectId(), **m}
        ids.append((await db.matches.insert_one(doc)).inserted_id)
    return jid, ids


@pytest.mark.asyncio
async def test_quiniela_rechaza_partido_cuya_hora_ya_llego(fdb):
    jid, (started, open_) = await _jornada(
        fdb, {"status": "scheduled", "start_at": PAST}, {"status": "scheduled", "start_at": FUTURE})
    body = QuinielaSubmit(jornada_id=str(jid), selections=[
        {"match_id": str(started), "selection": "HOME"},
        {"match_id": str(open_), "selection": "AWAY"}])
    await quiniela.submit_quiniela(body, current_user={"_id": ObjectId(), "email": "a@example.com"})
    saved = await fdb.quiniela_selections.find().to_list(10)
    assert [s["match_id"] for s in saved] == [open_]


async def _lineup(db, jid):
    user = ObjectId()
    await db.fantasy_teams.insert_one({"user_id": user})
    body = FantasyLineupSubmit(jornada_id=str(jid), players=[
        {"player_id": str(ObjectId()), "position_slot": str(i)} for i in range(11)])
    return await fantasy.submit_fantasy_lineup(body, current_user={"_id": user})


@pytest.mark.asyncio
async def test_once_se_cierra_con_el_primer_partido(fdb):
    jid, _ = await _jornada(
        fdb, {"status": "scheduled", "start_at": PAST}, {"status": "scheduled", "start_at": FUTURE})
    with pytest.raises(HTTPException) as exc:
        await _lineup(fdb, jid)
    assert exc.value.status_code == 400
    assert await fdb.fantasy_lineups.count_documents({}) == 0


@pytest.mark.asyncio
async def test_once_ignora_partidos_cargados_ya_jugados(fdb):
    jid, _ = await _jornada(
        fdb, {"status": "finished", "start_at": PAST, "closed_on_load": True},
        {"status": "scheduled", "start_at": FUTURE})
    await fdb.jornadas.update_one({"_id": jid}, {"$set": {"is_active": True}})
    team = (await fdb.teams.insert_one({"name": "Toluca"})).inserted_id
    slots = ["POR_1", "DEF_1", "DEF_2", "DEF_3", "DEF_4", "MED_1", "MED_2", "MED_3",
             "DEL_1", "DEL_2", "DEL_3"]
    players = []
    for slot in slots:
        doc = {"name": slot, "position": slot[:3], "team_id": team, "competition": "liga_mx"}
        players.append({"player_id": str((await fdb.players.insert_one(doc)).inserted_id),
                        "position_slot": slot})
    user = ObjectId()
    await fdb.fantasy_teams.insert_one({"user_id": user})
    body = FantasyLineupSubmit(jornada_id=str(jid), players=players, dt_team_id=str(team))
    await fantasy.submit_fantasy_lineup(body, current_user={"_id": user})
    assert await fdb.fantasy_lineups.count_documents({}) == 12


@pytest.mark.asyncio
async def test_jornada_perfecta_no_cuenta_partidos_cargados_ya_jugados(fdb):
    jid, (ida, vuelta) = await _jornada(
        fdb, {"status": "finished", "home_score": 1, "away_score": 0, "closed_on_load": True},
        {"status": "finished", "home_score": 2, "away_score": 0})
    user = ObjectId()
    await fdb.users.insert_one({"_id": user})
    await fdb.quiniela_selections.insert_one(
        {"user_id": user, "jornada_id": jid, "match_id": vuelta, "selection": "HOME"})
    awarded = await achievements.check_and_award_achievements_after_jornada(user, str(jid))
    assert "perfect_jornada" in awarded
