from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from mongomock_motor import AsyncMongoMockClient

import jornada_processor
import routers.teams as teams
import scheduler

NOW = datetime.utcnow()


def d(days):
    return NOW + timedelta(days=days)


def J(name, week, start, end, **kw):
    doc = {"name": name, "competition": "liga_mx", "week_number": week,
           "start_date": d(start), "end_date": d(end), "status": "upcoming", "is_active": False}
    doc.update(kw)
    return doc


@pytest.fixture
def db(monkeypatch):
    fake = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(teams, "db", fake)
    monkeypatch.setattr(jornada_processor, "db", fake)
    monkeypatch.setattr(teams, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(scheduler, "db", fake)
    monkeypatch.setattr(scheduler, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(scheduler, "notify_jornada_open", AsyncMock())
    monkeypatch.setattr(jornada_processor, "_process_jornada_core", AsyncMock(return_value={}))
    monkeypatch.setattr("config.CURRENT_SEASON", "Apertura 2026")
    return fake


async def get(db):
    # Un ciclo del scheduler (cierra, avanza, sanea) y luego la petición pública, que solo lee.
    await scheduler._auto_close_and_advance_jornada()
    res = await teams.get_current_jornada()
    return (res["jornada"] or {}).get("name"), res


async def active(db, name):
    return (await db.jornadas.find_one({"name": name}))["is_active"]


@pytest.mark.asyncio
async def test_legacy_liguilla_no_gana_ni_se_desactiva(db):
    await db.jornadas.insert_many([
        J("lig_legacy", 19, -200, 5, type="liguilla", is_active=True, status="in_progress"),
        J("reg12", 12, -1, 3, is_active=True, status="in_progress"),
    ])
    name, _ = await get(db)
    assert name == "reg12"
    assert await active(db, "lig_legacy") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [[0, 1], [1, 0]])
async def test_gana_start_date_mas_reciente(db, order):
    docs = [
        J("reg17", 17, -10, 3, is_active=True, status="in_progress"),
        J("lig_ap18", 18, -1, 3, type="liguilla", season="Apertura 2026", is_active=True, status="in_progress"),
    ]
    await db.jornadas.insert_many([docs[i] for i in order])
    name, _ = await get(db)
    assert name == "lig_ap18"
    assert await active(db, "reg17") is False


@pytest.mark.asyncio
async def test_expirada_no_avanza_a_legacy(db):
    await db.jornadas.insert_many([
        J("reg17", 17, -5, -1, is_active=True, status="in_progress", processed=True),
        J("lig_legacy18", 18, -100, 5, type="liguilla"),
    ])
    name, res = await get(db)
    assert name is None
    assert await active(db, "lig_legacy18") is False


@pytest.mark.asyncio
async def test_expirada_avanza_a_apertura_misma_temporada(db):
    await db.jornadas.insert_many([
        J("reg17", 17, -5, -1, is_active=True, status="in_progress", processed=True),
        J("lig_legacy18", 18, -100, 5, type="liguilla"),
        J("lig_ap18", 18, 1, 5, type="liguilla", season="Apertura 2026"),
    ])
    name, _ = await get(db)
    assert name == "lig_ap18"
    assert await active(db, "lig_ap18") is True
    assert await active(db, "lig_legacy18") is False


def _fallback_docs(with_finished):
    docs = [
        J("lig_legacy18", 18, -100, 5, type="liguilla"),
        J("clausura27_1", 1, 1, 5, season="Clausura 2027"),
        J("reg5", 5, 1, 5),
        J("lig_ap18", 18, 1, 5, type="liguilla", season="Apertura 2026"),
    ]
    if with_finished:
        docs.append(J("reg17", 17, -30, -20, status="finished", processed=True))
    return docs


@pytest.mark.asyncio
async def test_fallback_con_semana_terminada(db):
    await db.jornadas.insert_many(_fallback_docs(True))
    name, _ = await get(db)
    assert name == "lig_ap18"
    assert await active(db, "reg5") is False
    assert await active(db, "lig_legacy18") is False
    assert await active(db, "clausura27_1") is False


@pytest.mark.asyncio
async def test_fallback_sin_semana_terminada(db):
    await db.jornadas.insert_many(_fallback_docs(False))
    name, _ = await get(db)
    assert name == "reg5"


# Step 5b no tiene test: con el fallback exigiendo end_date >= now y Step 2
# tratando toda jornada activa con end_date < now, "end_date pasado" nunca se
# cumple en 5b (solo por una carrera de milisegundos). El codigo de 5b queda igual.


async def _stale_setup(db):
    await db.jornadas.insert_many([
        J("reg10", 10, -180, -170, is_active=True, status="in_progress"),
        J("reg11", 11, -165, -160),
        J("reg17", 17, -10, -3, status="finished", processed=True),
    ])


@pytest.mark.asyncio
async def test_current_no_procesa_jornada_reemplazada(db):
    await _stale_setup(db)
    name, _ = await get(db)
    jornada_processor._process_jornada_core.assert_not_awaited()
    j10 = await db.jornadas.find_one({"name": "reg10"})
    assert j10["is_active"] is False and j10["status"] == "finished"
    assert await active(db, "reg11") is False
    assert name is None


@pytest.mark.asyncio
async def test_current_control_si_procesa_la_expirada_vigente(db):
    await db.jornadas.insert_many([
        J("reg17", 17, -5, -1, is_active=True, status="in_progress"),
        J("reg18", 18, 1, 5),
    ])
    name, _ = await get(db)
    jornada_processor._process_jornada_core.assert_awaited_once()
    assert name == "reg18"


def test_next_week_query_sin_week_number_no_coincide():
    from seasons import next_week_query
    assert next_week_query({"week_number": None}, "liga_mx") == {"_id": None}
    assert next_week_query({}, "liga_mx") == {"_id": None}


@pytest.mark.asyncio
async def test_fallback_ignora_expiradas(db):
    await db.jornadas.insert_many([J("reg5", 5, -10, -1), J("reg6", 6, 1, 5)])
    name, _ = await get(db)
    assert name == "reg6"


@pytest.mark.asyncio
async def test_scheduler_auto_close_no_cierra_reemplazada(db, monkeypatch):
    import scheduler
    monkeypatch.setattr(scheduler, "db", db)
    monkeypatch.setattr(scheduler, "get_active_competition", AsyncMock(return_value="liga_mx"))
    close = AsyncMock()
    monkeypatch.setattr(scheduler, "close_and_advance_jornada", close)
    await _stale_setup(db)
    await scheduler._auto_close_and_advance_jornada()
    close.assert_not_awaited()
    j10 = await db.jornadas.find_one({"name": "reg10"})
    assert j10["is_active"] is False and j10["status"] == "finished"
    assert await active(db, "reg11") is False


async def _run_one_loop(scheduler, monkeypatch, db):
    import asyncio
    from services.scores_service import _STATUS_MAP
    finished = next(k for k, v in _STATUS_MAP.items() if v == "finished")
    monkeypatch.setattr(scheduler, "db", db)
    monkeypatch.setattr(scheduler, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(scheduler, "_check_reminder", AsyncMock())
    monkeypatch.setattr("jornada_processor.db", db)
    monkeypatch.setattr(scheduler, "notify_jornada_open", AsyncMock())
    monkeypatch.setattr(scheduler, "run_liguilla_automation", AsyncMock())
    monkeypatch.setattr(scheduler, "_fetch_365scores", AsyncMock(return_value=[{"statusGroup": finished}]))
    monkeypatch.setattr(scheduler, "_svc_get_match_results", AsyncMock(return_value={}))
    monkeypatch.setattr(scheduler.asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
    await scheduler._auto_update_scores()


@pytest.mark.asyncio
async def test_scheduler_fin_de_dia_no_procesa_reemplazada(db, monkeypatch):
    import scheduler
    proc, liguilla = AsyncMock(return_value={}), AsyncMock()
    monkeypatch.setattr("jornada_processor._process_jornada_core", proc)
    monkeypatch.setattr(scheduler, "_process_liguilla_phase", liguilla)
    await _stale_setup(db)
    j10 = await db.jornadas.find_one({"name": "reg10"})
    await db.matches.insert_one({"jornada_id": j10["_id"], "status": "finished"})
    await _run_one_loop(scheduler, monkeypatch, db)
    proc.assert_not_awaited()
    liguilla.assert_not_awaited()
    j10 = await db.jornadas.find_one({"name": "reg10"})
    assert j10["is_active"] is False and j10["status"] == "finished"


@pytest.mark.asyncio
async def test_scheduler_fin_de_dia_control_procesa_vigente(db, monkeypatch):
    import scheduler
    proc = AsyncMock(return_value={})
    monkeypatch.setattr("jornada_processor._process_jornada_core", proc)
    monkeypatch.setattr(scheduler, "_process_liguilla_phase", AsyncMock())
    await db.jornadas.insert_one(J("reg17", 17, -2, 3, is_active=True, status="in_progress"))
    j = await db.jornadas.find_one({"name": "reg17"})
    await db.matches.insert_one({"jornada_id": j["_id"], "status": "finished"})
    await _run_one_loop(scheduler, monkeypatch, db)
    proc.assert_awaited_once()


async def _closed_newer(db, **kw):
    doc = J("reg17", 17, -10, -3, status="finished", processed=True)
    doc.update(kw)
    await db.jornadas.insert_one(doc)


async def _superseded(db, name="reg10"):
    from seasons import is_superseded
    j = await db.jornadas.find_one({"name": name})
    return await is_superseded(db, j, "liga_mx")


@pytest.mark.asyncio
async def test_finished_sin_processed_no_reemplaza(db):
    await db.jornadas.insert_one(J("reg10", 10, -180, -170, is_active=True))
    await _closed_newer(db, processed=False)
    assert await _superseded(db) is False


@pytest.mark.asyncio
async def test_finished_con_start_futuro_no_reemplaza(db):
    await db.jornadas.insert_one(J("reg10", 10, -180, -170, is_active=True))
    await _closed_newer(db, start_date=d(5))
    assert await _superseded(db) is False


@pytest.mark.asyncio
async def test_activa_no_vencida_no_es_reemplazada(db, monkeypatch):
    import scheduler
    monkeypatch.setattr(scheduler, "db", db)
    monkeypatch.setattr(scheduler, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(scheduler, "close_and_advance_jornada", AsyncMock())
    await db.jornadas.insert_one(J("reg10", 10, -180, 5, is_active=True, status="in_progress"))
    await _closed_newer(db)
    assert await _superseded(db) is False
    await scheduler._auto_close_and_advance_jornada()
    assert await active(db, "reg10") is True


@pytest.mark.asyncio
async def test_manual_activation_sobrevive_scheduler_y_get(db, monkeypatch):
    import scheduler
    monkeypatch.setattr(scheduler, "db", db)
    monkeypatch.setattr(scheduler, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(scheduler, "close_and_advance_jornada", AsyncMock())
    await db.jornadas.insert_one(J("reg10", 10, -180, -170, is_active=True,
                                   status="in_progress", manual_activation=True))
    await _closed_newer(db)
    assert await _superseded(db) is False
    await scheduler._auto_close_and_advance_jornada()
    assert await active(db, "reg10") is True
    await teams.get_current_jornada()
    # Vencida y activada a mano: sigue el flujo normal de expirada, sin marca superseded.
    j = await db.jornadas.find_one({"name": "reg10"})
    assert j.get("superseded") is not True


@pytest.mark.asyncio
async def test_superseded_marca_y_last_finished_week_la_ignora(db):
    from seasons import last_finished_week
    await _stale_setup(db)
    await get(db)
    j10 = await db.jornadas.find_one({"name": "reg10"})
    assert j10["superseded"] is True
    await db.jornadas.update_one({"name": "reg10"}, {"$set": {"week_number": 30}})
    assert await last_finished_week(db, "liga_mx", "Apertura 2026") == 17


@pytest.mark.asyncio
async def test_stats_usa_jornada_de_la_temporada(db, monkeypatch):
    import routers.stats as stats_mod
    monkeypatch.setattr(stats_mod, "db", db)
    monkeypatch.setattr(stats_mod, "get_active_competition", AsyncMock(return_value="liga_mx"))
    await db.jornadas.insert_many([
        J("lig_legacy", 19, -200, 5, type="liguilla", is_active=True),
        J("reg12", 12, -1, 3, is_active=True),
    ])
    res = await stats_mod.get_admin_stats(current_user={"role": "admin"})
    assert res["jornadas"]["activa"] == 12
    assert res["jornada_activa_info"]["week_number"] == 12


@pytest.mark.asyncio
async def test_admin_reset_jornada_avanza_la_de_la_temporada(db, monkeypatch):
    import routers.admin as admin_mod
    monkeypatch.setattr(admin_mod, "db", db)
    monkeypatch.setattr(admin_mod, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(admin_mod, "notify_jornada_open", AsyncMock())
    await db.jornadas.insert_many([
        J("lig_legacy", 19, -200, 5, type="liguilla", is_active=True),
        J("reg12", 12, -1, 3, is_active=True),
        J("reg13", 13, 4, 8),
    ])
    res = await admin_mod.reset_jornada(week=None, reminder_hours=2, current_user={"role": "admin"})
    assert res["closed_week"] == 12 and res["active_week"] == 13
    assert await active(db, "reg13") is True
    assert await active(db, "lig_legacy") is True


@pytest.mark.asyncio
async def test_admin_activate_marca_manual_activation(db, monkeypatch):
    import routers.admin as admin_mod
    monkeypatch.setattr(admin_mod, "db", db)
    await db.jornadas.insert_one(J("reg10", 10, -180, -170))
    j = await db.jornadas.find_one({"name": "reg10"})
    await admin_mod.activate_jornada(str(j["_id"]), current_user={"role": "admin"})
    assert (await db.jornadas.find_one({"name": "reg10"}))["manual_activation"] is True
