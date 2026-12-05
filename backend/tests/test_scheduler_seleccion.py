import inspect
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from mongomock_motor import AsyncMongoMockClient

import jornada_processor
import scheduler
from seasons import select_active_jornada


def _docs():
    return [
        {"name": "lig_legacy", "competition": "liga_mx", "type": "liguilla", "is_active": True,
         "start_date": datetime(2026, 5, 14), "week_number": 18},
        {"name": "reg_legacy", "competition": "liga_mx", "is_active": True,
         "start_date": datetime(2026, 5, 29), "week_number": 17},
        {"name": "lig_apertura", "competition": "liga_mx", "type": "liguilla", "season": "Apertura 2026",
         "is_active": True, "start_date": datetime(2026, 12, 2), "week_number": 18},
    ]


async def _seed(order):
    db = AsyncMongoMockClient()["t"]
    docs = _docs()
    await db.jornadas.insert_many([dict(docs[i]) for i in order])
    return db


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [[0, 1, 2], [2, 1, 0]])
async def test_select_gana_la_temporada_actual(order):
    db = await _seed(order)
    j = await select_active_jornada(db, "liga_mx")
    assert j["name"] == "lig_apertura"


@pytest.mark.asyncio
async def test_select_solo_legacy_liguilla_es_none():
    db = AsyncMongoMockClient()["t"]
    await db.jornadas.insert_one(_docs()[0])
    assert await select_active_jornada(db, "liga_mx") is None


@pytest.mark.asyncio
async def test_select_solo_regular():
    db = AsyncMongoMockClient()["t"]
    await db.jornadas.insert_one(_docs()[1])
    assert (await select_active_jornada(db, "liga_mx"))["name"] == "reg_legacy"


@pytest.mark.asyncio
async def test_select_extra():
    db = await _seed([0, 1, 2])
    j = await select_active_jornada(db, "liga_mx", extra={"type": {"$ne": "liguilla"}})
    assert j["name"] == "reg_legacy"


@pytest.mark.asyncio
async def test_select_desempate_por_id():
    db = AsyncMongoMockClient()["t"]
    sd = datetime(2026, 12, 1)
    await db.jornadas.insert_one({"name": "a", "competition": "liga_mx", "season": "Apertura 2026",
                                  "is_active": True, "start_date": sd})
    await db.jornadas.insert_one({"name": "b", "competition": "liga_mx", "season": "Apertura 2026",
                                  "is_active": True, "start_date": sd})
    assert (await select_active_jornada(db, "liga_mx"))["name"] == "b"


@pytest.mark.asyncio
async def test_select_world_cup_sin_filtro_de_temporada():
    db = AsyncMongoMockClient()["t"]
    await db.jornadas.insert_one({"name": "wc", "competition": "world_cup_2026", "is_active": True})
    assert (await select_active_jornada(db, "world_cup_2026"))["name"] == "wc"


async def _close_setup(monkeypatch, with_apertura):
    db = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(jornada_processor, "db", db)
    monkeypatch.setattr(jornada_processor, "_process_jornada_core", AsyncMock())
    r = await db.jornadas.insert_one({"competition": "liga_mx", "week_number": 17, "is_active": True,
                                      "processed": True})
    leg = await db.jornadas.insert_one({"competition": "liga_mx", "type": "liguilla", "week_number": 18,
                                        "is_active": False})
    ap = None
    if with_apertura:
        ap = await db.jornadas.insert_one({"competition": "liga_mx", "type": "liguilla", "week_number": 18,
                                           "season": "Apertura 2026", "is_active": False})
    return db, r.inserted_id, leg.inserted_id, ap.inserted_id if ap else None


@pytest.mark.asyncio
async def test_close_no_cruza_a_liguilla_legacy(monkeypatch):
    db, rid, leg, _ = await _close_setup(monkeypatch, False)
    res = await jornada_processor.close_and_advance_jornada(rid)
    assert res["next_jornada"] is None
    assert (await db.jornadas.find_one({"_id": leg}))["is_active"] is False


@pytest.mark.asyncio
async def test_close_activa_liguilla_de_la_misma_temporada(monkeypatch):
    db, rid, leg, ap = await _close_setup(monkeypatch, True)
    res = await jornada_processor.close_and_advance_jornada(rid)
    assert res["next_jornada"]["id"] == str(ap)
    assert (await db.jornadas.find_one({"_id": ap}))["is_active"] is True
    assert (await db.jornadas.find_one({"_id": leg}))["is_active"] is False


@pytest.mark.asyncio
async def test_auto_close_upcoming_solo_temporada_actual(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(scheduler, "db", db)
    monkeypatch.setattr(scheduler, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(scheduler, "notify_jornada_open", AsyncMock())
    ids = {}
    for name, extra in [("clausura27", {"season": "Clausura 2027", "week_number": 1}),
                        ("apertura", {"week_number": 5})]:
        r = await db.jornadas.insert_one({"competition": "liga_mx", "status": "upcoming",
                                          "is_active": False, **extra})
        ids[name] = r.inserted_id
        await db.matches.insert_one({"jornada_id": r.inserted_id, "status": "scheduled"})
    await scheduler._auto_close_and_advance_jornada()
    assert (await db.jornadas.find_one({"_id": ids["apertura"]}))["is_active"] is True
    assert (await db.jornadas.find_one({"_id": ids["clausura27"]}))["is_active"] is False


def test_scheduler_sin_lookups_activos_sin_orden():
    assert 'find_one({"is_active": True, "competition"' not in inspect.getsource(scheduler)


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_select_regulares_sin_season_gana_la_mas_reciente_y_avisa(caplog, reverse):
    db = AsyncMongoMockClient()["t"]
    docs = [
        {"name": "stale", "competition": "liga_mx", "is_active": True, "start_date": datetime(2026, 5, 29)},
        {"name": "real", "competition": "liga_mx", "is_active": True, "start_date": datetime(2026, 11, 20)},
    ]
    if reverse:
        docs.reverse()
    await db.jornadas.insert_many(docs)
    with caplog.at_level("WARNING", logger="seasons"):
        j = await select_active_jornada(db, "liga_mx")
    assert j["name"] == "real"
    assert any("Varias jornadas activas" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_close_no_activa_siguiente_ya_finalizada(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(jornada_processor, "db", db)
    monkeypatch.setattr(jornada_processor, "_process_jornada_core", AsyncMock())
    r = await db.jornadas.insert_one({"competition": "liga_mx", "week_number": 5, "is_active": True,
                                      "processed": True})
    n = await db.jornadas.insert_one({"competition": "liga_mx", "week_number": 6, "is_active": False,
                                      "status": "finished", "processed": True})
    res = await jornada_processor.close_and_advance_jornada(r.inserted_id)
    assert res["next_jornada"] is None
    assert (await db.jornadas.find_one({"_id": n.inserted_id}))["is_active"] is False


def _sched(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    monkeypatch.setattr(scheduler, "db", db)
    monkeypatch.setattr(scheduler, "get_active_competition", AsyncMock(return_value="liga_mx"))
    monkeypatch.setattr(scheduler, "notify_jornada_open", AsyncMock())
    return db


async def _upcoming(db, **kw):
    r = await db.jornadas.insert_one({"competition": "liga_mx", "status": "upcoming",
                                      "is_active": False, **kw})
    await db.matches.insert_one({"jornada_id": r.inserted_id, "status": "scheduled"})
    return r.inserted_id


@pytest.mark.asyncio
async def test_auto_close_no_abre_si_hay_liguilla_activa(monkeypatch):
    db = _sched(monkeypatch)
    await db.jornadas.insert_one({"competition": "liga_mx", "type": "liguilla", "season": "Apertura 2026",
                                  "is_active": True, "phase": "semis"})
    up = await _upcoming(db, week_number=5)
    await scheduler._auto_close_and_advance_jornada()
    assert (await db.jornadas.find_one({"_id": up}))["is_active"] is False


@pytest.mark.asyncio
async def test_auto_close_respeta_cota_inferior_por_finalizadas(monkeypatch):
    db = _sched(monkeypatch)
    await db.jornadas.insert_one({"competition": "liga_mx", "week_number": 17, "status": "finished",
                                  "is_active": False})
    old = await _upcoming(db, week_number=5)
    new = await _upcoming(db, week_number=18, season="Apertura 2026")
    await scheduler._auto_close_and_advance_jornada()
    assert (await db.jornadas.find_one({"_id": old}))["is_active"] is False
    assert (await db.jornadas.find_one({"_id": new}))["is_active"] is True


@pytest.mark.asyncio
async def test_start_date_no_datetime_no_rompe(monkeypatch):
    db = _sched(monkeypatch)
    r = await db.jornadas.insert_one({"competition": "liga_mx", "week_number": 5, "is_active": True,
                                      "start_date": "2026-05-29"})
    await db.matches.insert_one({"jornada_id": r.inserted_id, "status": "finished"})
    await scheduler._auto_close_and_advance_jornada()
    assert (await db.jornadas.find_one({"_id": r.inserted_id}))["is_active"] is True


@pytest.mark.asyncio
async def test_recordatorio_solo_de_la_jornada_seleccionada(monkeypatch):
    db = _sched(monkeypatch)
    notify = AsyncMock()
    monkeypatch.setattr(scheduler, "notify_jornada_reminder", notify)
    now = datetime(2026, 11, 29, 12)
    old = await db.jornadas.insert_one({"competition": "liga_mx", "is_active": True, "week_number": 3,
                                        "start_date": datetime(2026, 5, 29), "notified_reminder": False})
    new = await db.jornadas.insert_one({"competition": "liga_mx", "is_active": True, "week_number": 15,
                                        "start_date": datetime(2026, 11, 20), "notified_reminder": True})
    for jid in (old.inserted_id, new.inserted_id):
        await db.matches.insert_one({"jornada_id": jid, "status": "scheduled",
                                     "start_at": datetime(2026, 11, 29, 13)})
    await scheduler._check_reminder("liga_mx", now)
    notify.assert_not_awaited()
    await db.jornadas.update_one({"_id": new.inserted_id}, {"$set": {"notified_reminder": False}})
    await scheduler._check_reminder("liga_mx", now)
    notify.assert_awaited_once()


@pytest.mark.asyncio
async def test_auto_close_temporada_nueva_ignora_finalizadas_de_la_anterior(monkeypatch):
    db = _sched(monkeypatch)
    monkeypatch.setattr("config.CURRENT_SEASON", "Clausura 2027")
    await db.jornadas.insert_one({"competition": "liga_mx", "week_number": 17, "status": "finished",
                                  "is_active": False})
    new = await _upcoming(db, week_number=1, season="Clausura 2027")
    await scheduler._auto_close_and_advance_jornada()
    assert (await db.jornadas.find_one({"_id": new}))["is_active"] is True
