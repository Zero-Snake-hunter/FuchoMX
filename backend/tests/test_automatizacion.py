"""Resultados, puntos y avance de jornada automáticos."""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from mongomock_motor import AsyncMongoMockClient

import jornada_processor
import scheduler
from routers import teams


@pytest.fixture
def fdb(monkeypatch):
    fake = AsyncMongoMockClient()["fucho_test"]
    for mod in ("scheduler", "jornada_processor", "scoring_penalties", "fantasy_scoring", "quiniela_points",
                "achievements", "routers.teams"):
        monkeypatch.setattr(f"{mod}.db", fake)
    for mod in (scheduler, teams):
        monkeypatch.setattr(mod, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(scheduler, "notify_jornada_open", AsyncMock())
    monkeypatch.setattr(jornada_processor, "_svc_get_match_results", AsyncMock(return_value={}))
    monkeypatch.setattr(jornada_processor, "_svc_get_player_stats", AsyncMock(return_value={}))
    monkeypatch.setattr(jornada_processor, "check_and_award_achievements_after_jornada",
                        AsyncMock(return_value=[]))
    return fake


async def _jornada(db, end_in_hours=24, **extra):
    now = datetime.utcnow()
    jid = (await db.jornadas.insert_one({
        "competition": "liga_mx", "season": "Apertura 2026", "week_number": 8, "is_active": True,
        "processed": False, "status": "in_progress", "start_date": now - timedelta(days=3),
        "end_date": now + timedelta(hours=end_in_hours), **extra})).inserted_id
    done = (await db.matches.insert_one({
        "jornada_id": jid, "status": "finished", "home_score": 1, "away_score": 0,
        "start_at": now - timedelta(days=2), "home_team_id": "a", "away_team_id": "b"})).inserted_id
    late = (await db.matches.insert_one({
        "jornada_id": jid, "status": "scheduled", "start_at": now - timedelta(hours=3),
        "home_team_id": "c", "away_team_id": "d"})).inserted_id
    user = (await db.users.insert_one({"total_points": 0})).inserted_id
    for m in (done, late):
        await db.quiniela_selections.insert_one(
            {"user_id": user, "jornada_id": jid, "match_id": m, "selection": "HOME"})
    return jid, late, user


def _feed_finishes(db, monkeypatch, match_id):
    async def results(jornada_id, _db):
        await db.matches.update_one(
            {"_id": match_id}, {"$set": {"status": "finished", "home_score": 2, "away_score": 0}})
        return {"matches_updated": 1}
    mock = AsyncMock(side_effect=results)
    monkeypatch.setattr(scheduler, "_svc_get_match_results", mock)
    return mock


async def _points(db, user):
    return (await db.users.find_one({"_id": user}))["total_points"]


@pytest.mark.asyncio
async def test_procesar_antes_de_tiempo_no_pierde_puntos(fdb, monkeypatch):
    jid, late, user = await _jornada(fdb)
    await jornada_processor._process_jornada_core(str(jid))
    assert await _points(fdb, user) == 3
    assert (await fdb.jornadas.find_one({"_id": jid}))["processed"] is False
    jornada_processor.check_and_award_achievements_after_jornada.assert_not_awaited()

    _feed_finishes(fdb, monkeypatch, late)
    await scheduler._sync_started_matches("liga_mx")
    await scheduler._auto_close_and_advance_jornada()
    j = await fdb.jornadas.find_one({"_id": jid})
    assert j["processed"] is True and j["is_active"] is False
    assert await _points(fdb, user) == 6
    await jornada_processor._process_jornada_core(str(jid))
    assert await _points(fdb, user) == 6
    logs = await fdb.points_log.find({"source": "QUINIELA"}).to_list(10)
    assert [e["points"] for e in logs] == [6]


@pytest.mark.asyncio
async def test_sync_no_consulta_si_nada_ha_empezado(fdb, monkeypatch):
    jid, late, _ = await _jornada(fdb)
    await fdb.matches.update_one({"_id": late}, {"$set": {"start_at": datetime.utcnow() + timedelta(days=1)}})
    mock = _feed_finishes(fdb, monkeypatch, late)
    assert await scheduler._sync_started_matches("liga_mx") is False
    mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_liguilla_se_cierra_sin_depender_del_feed_de_hoy(fdb, monkeypatch):
    jid, late, user = await _jornada(fdb, type="liguilla", phase="semis", status="upcoming")
    _feed_finishes(fdb, monkeypatch, late)
    await scheduler._sync_started_matches("liga_mx")
    j = await fdb.jornadas.find_one({"_id": jid})
    assert j["processed"] is True and j["is_active"] is False and j["status"] == "finished"
    assert await _points(fdb, user) == 6


@pytest.mark.asyncio
async def test_current_no_cierra_jornada_recien_vencida_con_pendientes(fdb):
    jid, _, _ = await _jornada(fdb, end_in_hours=-1)
    res = await teams.get_current_jornada()
    assert res["jornada"]["id"] == str(jid)
    j = await fdb.jornadas.find_one({"_id": jid})
    assert j["is_active"] is True and j["processed"] is False


@pytest.mark.asyncio
async def test_liguilla_procesada_a_mano_se_cierra_sola(fdb):
    jid, late, _ = await _jornada(fdb, type="liguilla", phase="semis")
    await fdb.matches.update_one({"_id": late}, {"$set": {"status": "finished", "home_score": 0, "away_score": 0}})
    await fdb.jornadas.update_one({"_id": jid}, {"$set": {"processed": True}})
    await scheduler._sync_started_matches("liga_mx")
    j = await fdb.jornadas.find_one({"_id": jid})
    assert j["is_active"] is False and j["status"] == "finished"


def test_pospuesto_no_se_consulta():
    from match_state import awaiting_result
    assert awaiting_result({"status": "postponed", "start_at": datetime(2026, 1, 1)}) is False


# ── El scheduler cierra lo que antes cerraba solo GET /jornadas/current ───────

@pytest.mark.asyncio
async def test_scheduler_cierra_vencida_con_pospuesto(fdb):
    jid, late, user = await _jornada(fdb, end_in_hours=-1)
    await fdb.matches.update_one({"_id": late}, {"$set": {"status": "postponed"}})
    await scheduler._auto_close_and_advance_jornada()
    j = await fdb.jornadas.find_one({"_id": jid})
    assert j["is_active"] is False and j["status"] == "finished" and j["processed"] is True


@pytest.mark.asyncio
async def test_scheduler_no_cierra_vencida_reciente_con_partido_pendiente(fdb):
    jid, _, _ = await _jornada(fdb, end_in_hours=-1)
    await scheduler._auto_close_and_advance_jornada()
    assert (await fdb.jornadas.find_one({"_id": jid}))["is_active"] is True


@pytest.mark.asyncio
async def test_scheduler_cierra_pasado_el_margen_de_3_dias(fdb):
    jid, _, user = await _jornada(fdb, end_in_hours=-(24 * 3 + 1))
    await scheduler._auto_close_and_advance_jornada()
    j = await fdb.jornadas.find_one({"_id": jid})
    assert j["is_active"] is False and j["status"] == "finished"   # cerrada igual que lo hacía el endpoint
    assert await _points(fdb, user) == 3                       # solo el partido que sí se jugó


@pytest.mark.asyncio
async def test_scheduler_no_cierra_si_no_ha_vencido_con_pospuesto(fdb):
    jid, late, _ = await _jornada(fdb, end_in_hours=24)
    await fdb.matches.update_one({"_id": late}, {"$set": {"status": "postponed"}})
    await scheduler._auto_close_and_advance_jornada()
    assert (await fdb.jornadas.find_one({"_id": jid}))["is_active"] is True


def test_regla_de_cierre_exige_jornada_empezada_y_con_partidos():
    from match_state import jornada_ready_to_close
    now = datetime(2027, 1, 20)
    done = [{"status": "finished"}]
    assert jornada_ready_to_close({"start_date": now - timedelta(days=1)}, done, now) is True
    assert jornada_ready_to_close({"start_date": now + timedelta(days=1)}, done, now) is False   # huérfanos
    assert jornada_ready_to_close({"start_date": now - timedelta(days=1)}, [], now) is False     # sin vencer
    assert jornada_ready_to_close({"start_date": now - timedelta(days=5), "end_date": now - timedelta(days=1)}, [], now) is True


@pytest.mark.asyncio
async def test_current_es_solo_lectura(fdb):
    """La petición pública no cierra, procesa, activa ni cambia estados."""
    jid, late, user = await _jornada(fdb, end_in_hours=-(24 * 4))
    await fdb.matches.update_one({"_id": late}, {"$set": {"status": "postponed"}})
    antes = [d async for d in fdb.jornadas.find({})]
    res = await teams.get_current_jornada()
    assert res["jornada"]["id"] == str(jid)                     # se sigue sirviendo hasta que el scheduler cierre
    assert [d async for d in fdb.jornadas.find({})] == antes
    assert await _points(fdb, user) == 0
    await scheduler._auto_close_and_advance_jornada()           # el scheduler sí la cierra
    assert (await fdb.jornadas.find_one({"_id": jid}))["is_active"] is False
