import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient

import routers.teams as teams
import scheduler

NOW = datetime.utcnow()


@pytest.fixture
def db(monkeypatch):
    fake = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(teams, "db", fake)
    monkeypatch.setattr(scheduler, "db", fake)
    monkeypatch.setattr(teams, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(scheduler, "_process_liguilla_phase", AsyncMock())
    monkeypatch.setattr("config.CURRENT_SEASON", "Apertura 2026")
    return fake


async def _semis(db, statuses):
    jid = (await db.jornadas.insert_one({
        "name": "semis", "competition": "liga_mx", "type": "liguilla", "phase": "semis",
        "season": "Apertura 2026", "week_number": 19, "is_active": True, "status": "in_progress",
        "processed": False, "start_date": NOW - timedelta(days=5), "end_date": NOW - timedelta(hours=1),
    })).inserted_id
    home = (await db.teams.insert_one({"name": "Toluca", "short_name": "TOL", "shield_url": ""})).inserted_id
    away = (await db.teams.insert_one({"name": "Cruz Azul", "short_name": "CAZ", "shield_url": ""})).inserted_id
    for st in statuses:
        await db.matches.insert_one({"jornada_id": jid, "status": st, "home_team_id": home, "away_team_id": away})
    # Siguiente week_number disponible: no debe activarse.
    await db.jornadas.insert_one({"name": "final", "competition": "liga_mx", "type": "liguilla",
                                  "phase": "final", "season": "Apertura 2026", "week_number": 20,
                                  "is_active": False, "status": "upcoming"})
    return jid


@pytest.mark.asyncio
async def test_liguilla_vencida_con_pendientes_sigue_activa(db):
    jid = await _semis(db, ["finished", "scheduled"])
    await scheduler._sync_started_matches("liga_mx")
    res = await teams.get_current_jornada()
    assert res["jornada"]["name"] == "semis"
    j = await db.jornadas.find_one({"_id": jid})
    assert j["is_active"] is True and j["status"] == "in_progress"
    scheduler._process_liguilla_phase.assert_not_awaited()
    assert (await db.jornadas.find_one({"name": "final"}))["is_active"] is False


@pytest.mark.asyncio
async def test_liguilla_vencida_terminada_se_cierra_con_process_liguilla_phase(db):
    jid = await _semis(db, ["finished", "finished"])
    await teams.get_current_jornada()
    scheduler._process_liguilla_phase.assert_not_awaited()          # el endpoint ya no cierra
    await scheduler._sync_started_matches("liga_mx")                # lo cierra el scheduler
    scheduler._process_liguilla_phase.assert_awaited_once()
    assert scheduler._process_liguilla_phase.await_args.args[0]["_id"] == jid


@pytest.mark.asyncio
async def test_cierre_que_falla_sigue_sirviendo_la_jornada(db):
    scheduler._process_liguilla_phase.side_effect = RuntimeError("boom")
    jid = await _semis(db, ["finished", "finished"])
    await scheduler._sync_started_matches("liga_mx")                # el fallo no tumba el ciclo
    res = await teams.get_current_jornada()
    assert res["jornada"]["name"] == "semis"
    assert (await db.jornadas.find_one({"_id": jid}))["is_active"] is True


@pytest.fixture
def real_db(monkeypatch):
    fake = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(teams, "db", fake)
    monkeypatch.setattr(scheduler, "db", fake)
    monkeypatch.setattr(teams, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(scheduler, "_svc_get_match_results", AsyncMock(return_value={"matches_updated": 0}))

    async def core(jornada_id):
        # Doble del núcleo: pide marcadores y marca la jornada como procesada.
        await scheduler._svc_get_match_results(jornada_id, fake)
        await fake.jornadas.update_one({"_id": ObjectId(jornada_id)}, {"$set": {"processed": True}})
        return {}

    monkeypatch.setattr(scheduler, "_process_jornada_core", core)
    monkeypatch.setattr("config.CURRENT_SEASON", "Apertura 2026")
    return fake


@pytest.mark.asyncio
async def test_liguilla_upcoming_vencida_terminada_se_cierra(real_db):
    jid = await _semis(real_db, ["finished", "finished"])
    await real_db.jornadas.update_one({"_id": jid}, {"$set": {"status": "upcoming"}})
    await scheduler._sync_started_matches("liga_mx")
    j = await real_db.jornadas.find_one({"_id": jid})
    assert j["processed"] is True and j["is_active"] is False and j["status"] == "finished"
    assert "closing_at" not in j
    scheduler._svc_get_match_results.assert_awaited_once()


@pytest.mark.asyncio
async def test_liguilla_sin_cierre_se_sigue_sirviendo(real_db):
    jid = await _semis(real_db, ["finished", "finished"])
    # Otra llamada ya tiene reclamada la fase: este request no la cierra.
    await real_db.jornadas.update_one({"_id": jid}, {"$set": {"closing_at": datetime.utcnow()}})
    await scheduler._sync_started_matches("liga_mx")
    res = await teams.get_current_jornada()
    assert res["jornada"]["name"] == "semis"
    j = await real_db.jornadas.find_one({"_id": jid})
    assert j["is_active"] is True and j["processed"] is False
    scheduler._svc_get_match_results.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_liguilla_phase_concurrente_procesa_una_vez(real_db):
    jid = await _semis(real_db, ["finished", "finished"])
    j = await real_db.jornadas.find_one({"_id": jid})

    async def slow_results(*args, **kwargs):
        await asyncio.sleep(0.01)  # cede el control para que la otra llamada se intercale
        return {"matches_updated": 0}

    scheduler._svc_get_match_results.side_effect = slow_results
    await asyncio.gather(scheduler._process_liguilla_phase(j), scheduler._process_liguilla_phase(j))
    scheduler._svc_get_match_results.assert_awaited_once()
    j = await real_db.jornadas.find_one({"_id": jid})
    assert j["processed"] is True and "closing_at" not in j


@pytest.mark.asyncio
async def test_process_liguilla_phase_pendientes_libera_reclamo(real_db):
    jid = await _semis(real_db, ["finished", "scheduled"])
    await scheduler._process_liguilla_phase(await real_db.jornadas.find_one({"_id": jid}))
    j = await real_db.jornadas.find_one({"_id": jid})
    assert "closing_at" not in j and j["processed"] is False and j["is_active"] is True
    scheduler._svc_get_match_results.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes_ago,closed", [(35, True), (15, False)])
async def test_reclamo_abandonado_expira(real_db, minutes_ago, closed):
    jid = await _semis(real_db, ["finished", "finished"])
    claim = (datetime.utcnow() - timedelta(minutes=minutes_ago)).replace(microsecond=0)
    await real_db.jornadas.update_one({"_id": jid}, {"$set": {"closing_at": claim}})
    await scheduler._process_liguilla_phase(await real_db.jornadas.find_one({"_id": jid}))
    j = await real_db.jornadas.find_one({"_id": jid})
    if closed:
        assert j["processed"] is True and j["is_active"] is False and "closing_at" not in j
    else:
        assert j["processed"] is False and j["is_active"] is True and j["closing_at"] == claim


@pytest.mark.asyncio
async def test_liguilla_vencida_sin_partidos_se_sigue_sirviendo(db):
    jid = await _semis(db, [])
    res = await teams.get_current_jornada()
    assert res["jornada"]["name"] == "semis"
    assert (await db.jornadas.find_one({"_id": jid}))["is_active"] is True
    scheduler._process_liguilla_phase.assert_not_awaited()
