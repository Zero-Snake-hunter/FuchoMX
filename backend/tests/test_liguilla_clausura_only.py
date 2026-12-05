from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient

import scheduler
from routers import liguilla


@pytest.fixture
def fdb(monkeypatch):
    fake = AsyncMongoMockClient()["fucho_test"]
    monkeypatch.setattr("scheduler.db", fake)
    monkeypatch.setattr("routers.liguilla.db", fake)
    monkeypatch.setattr(scheduler, "_svc_get_match_results", AsyncMock(return_value={"matches_updated": 0}))
    monkeypatch.setattr(scheduler, "_process_jornada_core", _fake_core(fake))
    return fake


def _fake_core(db):
    async def core(jornada_id):
        await db.jornadas.update_one({"_id": ObjectId(jornada_id)}, {"$set": {"processed": True}})
        return {}
    return AsyncMock(side_effect=core)


async def _teams(db):
    ids = {}
    for sn in ["CAZ", "GDL", "PUM", "PAC"]:
        ids[sn] = (await db.teams.insert_one({"short_name": sn, "name": {"CAZ": "Cruz Azul", "PUM": "Pumas UNAM", "PAC": "Pachuca", "GDL": "Guadalajara"}[sn]})).inserted_id
    return ids


async def _semis(db, teams, season=None, status="finished"):
    doc = {"type": "liguilla", "phase": "semis", "is_active": True, "processed": False, "status": "in_progress"}
    if season:
        doc["season"] = season
    jid = (await db.jornadas.insert_one(doc)).inserted_id
    for a, b in [("CAZ", "GDL"), ("PUM", "PAC")]:
        await db.matches.insert_one({"jornada_id": jid, "home_team_id": teams[a], "away_team_id": teams[b],
                                     "home_score": 2, "away_score": 0, "status": status})
    return await db.jornadas.find_one({"_id": jid})


async def _apertura_final(db):
    return (await db.jornadas.insert_one({"type": "liguilla", "phase": "final", "season": "Apertura 2026",
                                          "is_active": False, "processed": False, "status": "upcoming"})).inserted_id


async def _final(db):
    jid = (await db.jornadas.insert_one({"type": "liguilla", "phase": "final", "is_active": False,
                                         "processed": False, "status": "upcoming"})).inserted_id
    return jid


@pytest.mark.asyncio
async def test_apertura_semis_no_toca_final_legacy(fdb):
    t = await _teams(fdb)
    semis = await _semis(fdb, t, season="Apertura 2026")
    fid = await _final(fdb)
    await scheduler._process_liguilla_phase(semis)
    s = await fdb.jornadas.find_one({"_id": semis["_id"]})
    assert s["processed"] and not s["is_active"] and s["status"] == "finished"
    f = await fdb.jornadas.find_one({"_id": fid})
    assert f["is_active"] is False
    assert await fdb.matches.count_documents({"jornada_id": fid}) == 0


@pytest.mark.asyncio
async def test_legacy_semis_activa_final(fdb):
    t = await _teams(fdb)
    semis = await _semis(fdb, t)
    aid = await _apertura_final(fdb)
    fid = await _final(fdb)
    await scheduler._process_liguilla_phase(semis)
    a = await fdb.jornadas.find_one({"_id": aid})
    assert a["is_active"] is False
    assert await fdb.matches.count_documents({"jornada_id": aid}) == 0
    f = await fdb.jornadas.find_one({"_id": fid})
    assert f["is_active"] is True
    assert await fdb.matches.count_documents({"jornada_id": fid}) == 2


@pytest.mark.asyncio
async def test_apertura_semis_pendiente_no_cambia(fdb):
    t = await _teams(fdb)
    semis = await _semis(fdb, t, season="Apertura 2026", status="scheduled")
    await scheduler._process_liguilla_phase(semis)
    s = await fdb.jornadas.find_one({"_id": semis["_id"]})
    assert s["is_active"] is True and not s["processed"]


@pytest.mark.asyncio
async def test_create_crea_legacy_con_apertura_presente(fdb):
    aid = (await fdb.jornadas.insert_one({"type": "liguilla", "phase": "semis", "season": "Apertura 2026",
                                          "is_active": True})).inserted_id
    res = await liguilla.create_liguilla_jornadas(current_user={})
    assert len(res["created"]) == 3
    legacy = await fdb.jornadas.find({"type": "liguilla", "season": "Clausura 2026"}).to_list(10)
    assert len(legacy) == 3
    assert await fdb.jornadas.count_documents({"type": "liguilla"}) == 4
    a = await fdb.jornadas.find_one({"_id": aid})
    assert a["season"] == "Apertura 2026" and a["is_active"] is True


@pytest.mark.asyncio
async def test_create_no_crea_si_existen_legacy(fdb):
    for ph in ["cuartos", "semis", "final"]:
        await fdb.jornadas.insert_one({"type": "liguilla", "phase": ph})
    res = await liguilla.create_liguilla_jornadas(current_user={})
    assert res["created"] == []
    assert await fdb.jornadas.count_documents({}) == 3


@pytest.mark.asyncio
async def test_activate_final_solo_legacy(fdb):
    await _teams(fdb)
    ap = (await fdb.jornadas.insert_one({"type": "liguilla", "phase": "semis", "season": "Apertura 2026",
                                         "is_active": True})).inserted_id
    leg = (await fdb.jornadas.insert_one({"type": "liguilla", "phase": "semis", "is_active": True})).inserted_id
    aid = await _apertura_final(fdb)
    fid = await _final(fdb)
    await liguilla.activate_liguilla_final(finalist="PUM", current_user={})
    a = await fdb.jornadas.find_one({"_id": aid})
    assert a["is_active"] is False
    assert await fdb.matches.count_documents({"jornada_id": aid}) == 0
    assert (await fdb.jornadas.find_one({"_id": fid}))["is_active"] is True
    assert await fdb.matches.count_documents({"jornada_id": fid}) == 2
    assert (await fdb.jornadas.find_one({"_id": ap}))["is_active"] is True
    assert (await fdb.jornadas.find_one({"_id": leg}))["is_active"] is False


@pytest.mark.asyncio
async def test_semis_inactiva_no_se_procesa(fdb):
    t = await _teams(fdb)
    semis = await _semis(fdb, t, season="Apertura 2026")
    await fdb.jornadas.update_one({"_id": semis["_id"]}, {"$set": {"is_active": False}})
    await scheduler._process_liguilla_phase(semis)
    s = await fdb.jornadas.find_one({"_id": semis["_id"]})
    assert not s["processed"] and s["status"] == "in_progress"
