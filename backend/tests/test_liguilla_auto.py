"""Carga automática de la siguiente fase, refresco de horarios y recuperación de puntos."""
import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from mongomock_motor import AsyncMongoMockClient

import liguilla_auto
import quiniela_points
from routers import liguilla

NOW = datetime(2026, 12, 7, 12)


def _game(gid, home, away, start, leg, stage):
    return {"id": gid, "startTime": start, "stageNum": stage, "legNum": leg, "statusGroup": 2,
            "homeCompetitor": {"name": home}, "awayCompetitor": {"name": away}}


def _final(home="Toluca", away="Monterrey"):
    return [_game(1, home, away, "2026-12-11T03:00:00+00:00", 1, 5),
            _game(2, away, home, "2026-12-14T02:00:00+00:00", 2, 5)]


@pytest.fixture
def fdb(monkeypatch):
    fake = AsyncMongoMockClient()["fucho_test"]
    for mod in ("liguilla_auto", "routers.liguilla", "quiniela_points"):
        monkeypatch.setattr(f"{mod}.db", fake)
    monkeypatch.setattr(liguilla_auto, "_last_run", None)
    monkeypatch.setattr(liguilla, "_kickoff_now", lambda: NOW)
    return fake


def _feed(monkeypatch, games):
    mock = AsyncMock(return_value=games)
    monkeypatch.setattr(liguilla, "_fetch_365scores", mock)
    return mock


async def _semis(db, **extra):
    for name in ["Toluca", "Cruz Azul", "Monterrey", "Guadalajara", "Pachuca"]:
        await db.teams.insert_one({"name": name, "competition": "liga_mx"})
    return (await db.jornadas.insert_one({
        "competition": "liga_mx", "season": "Apertura 2026", "type": "liguilla", "phase": "semis",
        "week_number": 19, "processed": True, "is_active": False, "status": "finished", "stage_num": 4,
        "active_teams": ["Cruz Azul", "Guadalajara", "Monterrey", "Toluca"], **extra})).inserted_id


@pytest.mark.asyncio
async def test_carga_la_final_cuando_se_publica(fdb, monkeypatch):
    await _semis(fdb)
    _feed(monkeypatch, _final())
    assert await liguilla_auto.run_liguilla_automation("liga_mx", NOW) == "loaded"
    final = await fdb.jornadas.find_one({"phase": "final"})
    assert final["is_active"] and final["week_number"] == 20 and final["stage_num"] == 5
    assert await fdb.matches.count_documents({"jornada_id": final["_id"]}) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("games", [
    [], _final()[:1], _final("Pachuca", "Toluca"), _final("Ganador SF1", "Toluca"),
])
async def test_no_carga_una_final_que_no_cuadra(fdb, monkeypatch, games):
    await _semis(fdb)
    _feed(monkeypatch, games)
    assert await liguilla_auto.run_liguilla_automation("liga_mx", NOW) is None
    assert await fdb.jornadas.count_documents({"phase": "final"}) == 0


@pytest.mark.asyncio
async def test_refresca_horarios_y_respeta_el_intervalo(fdb, monkeypatch):
    await _semis(fdb)
    feed = _feed(monkeypatch, _final())
    await liguilla_auto.run_liguilla_automation("liga_mx", NOW)
    games = _final()
    games[0]["startTime"] = "2026-12-11T01:00:00+00:00"
    feed.return_value = games
    assert await liguilla_auto.run_liguilla_automation("liga_mx", NOW + timedelta(minutes=5)) is None
    assert await liguilla_auto.run_liguilla_automation("liga_mx", NOW + timedelta(minutes=31)) == "refreshed"
    assert (await fdb.matches.find_one({"ext_id_365": 1}))["start_at"] == datetime(2026, 12, 11, 1)
    # Una respuesta incompleta del feed no toca la fase.
    feed.return_value = games[:1]
    assert await liguilla_auto.run_liguilla_automation("liga_mx", NOW + timedelta(minutes=62)) is None


@pytest.mark.asyncio
async def test_fase_sin_stage_num_lo_deduce_de_sus_partidos(fdb, monkeypatch):
    jid = await _semis(fdb, stage_num=None, start_date=datetime(2026, 12, 3))
    await fdb.matches.insert_one({"jornada_id": jid, "ext_id_365": 77})
    _feed(monkeypatch, [_game(77, "Toluca", "Cruz Azul", "2026-12-03T02:00:00+00:00", 1, 4)])
    assert await liguilla_auto._stage_of(await fdb.jornadas.find_one({"_id": jid})) == 4


@pytest.mark.asyncio
async def test_recuperar_puntos_reporta_y_luego_abona_una_sola_vez(fdb):
    start = datetime(2026, 8, 1)
    jid = (await fdb.jornadas.insert_one({
        "competition": "liga_mx", "week_number": 8, "status": "finished",
        "start_date": start, "end_date": start + timedelta(days=3)})).inserted_id
    ids = []
    for kickoff in (start + timedelta(hours=1), start + timedelta(days=2), datetime(2026, 3, 1)):
        ids.append((await fdb.matches.insert_one({
            "jornada_id": jid, "status": "finished", "home_score": 1, "away_score": 0,
            "start_at": kickoff})).inserted_id)
    user = (await fdb.users.insert_one({"total_points": 3, "display_name": "Ana"})).inserted_id
    await fdb.points_log.insert_one({"user_id": user, "jornada_id": jid, "source": "QUINIELA", "points": 3})
    # A tiempo, a tiempo, y uno de un partido de otra temporada.
    for match_id in ids:
        await fdb.quiniela_selections.insert_one({
            "user_id": user, "jornada_id": jid, "match_id": match_id, "selection": "HOME",
            "submitted_at": start - timedelta(days=1)})
    dry = await quiniela_points.recover_quiniela_points()
    assert dry["totals"] == {"Ana": 3} and (await fdb.users.find_one({"_id": user}))["total_points"] == 3
    await quiniela_points.recover_quiniela_points(dry_run=False)
    again = await quiniela_points.recover_quiniela_points(dry_run=False)
    assert again["totals"] == {} and (await fdb.users.find_one({"_id": user}))["total_points"] == 6


@pytest.mark.asyncio
async def test_procesos_simultaneos_no_duplican(monkeypatch):
    import jornada_processor
    running, overlaps = [], []

    async def slow(jornada_id):
        overlaps.append(bool(running))
        running.append(1)
        await asyncio.sleep(0.01)
        running.pop()
        return {}

    monkeypatch.setattr(jornada_processor, "_process_jornada_unlocked", slow)

    async def claim(_):
        return True

    async def release(*a, **k):
        return None

    monkeypatch.setattr(jornada_processor, "_claim_db_lock", claim)
    monkeypatch.setattr(jornada_processor.db, "processing_locks", type("L", (), {"update_one": staticmethod(release)})(), raising=False)
    await asyncio.gather(jornada_processor._process_jornada_core("a"), jornada_processor._process_jornada_core("a"))
    assert overlaps == [False, False]


@pytest.mark.asyncio
async def test_refresco_no_reactiva_una_fase_recien_cerrada(fdb, monkeypatch):
    await _semis(fdb)
    _feed(monkeypatch, _final())
    await liguilla_auto.run_liguilla_automation("liga_mx", NOW)
    real = liguilla.list_active_jornadas

    async def cierra_en_medio(*args, **kwargs):
        # El cierre termina después de que la carga leyó la fase y antes de que escriba.
        await fdb.jornadas.update_one({"phase": "final"}, {"$set": {"processed": True, "is_active": False}})
        return await real(*args, **kwargs)

    monkeypatch.setattr(liguilla, "list_active_jornadas", cierra_en_medio)
    games = _final()
    games[0]["startTime"] = "2026-12-11T01:00:00+00:00"
    _feed(monkeypatch, games)
    assert await liguilla_auto.run_liguilla_automation("liga_mx", NOW + timedelta(minutes=31)) is None
    assert (await fdb.jornadas.find_one({"phase": "final"}))["is_active"] is False
    assert (await fdb.matches.find_one({"ext_id_365": 1}))["start_at"] == datetime(2026, 12, 11, 3)


@pytest.mark.asyncio
async def test_recuperar_puntos_ignora_jornadas_reemplazadas(fdb):
    start = datetime(2026, 8, 1)
    jid = (await fdb.jornadas.insert_one({
        "competition": "liga_mx", "week_number": 8, "status": "finished", "superseded": True,
        "start_date": start, "end_date": start + timedelta(days=3)})).inserted_id
    match_id = (await fdb.matches.insert_one({
        "jornada_id": jid, "status": "finished", "home_score": 1, "away_score": 0,
        "start_at": start + timedelta(hours=1)})).inserted_id
    user = (await fdb.users.insert_one({"total_points": 0, "display_name": "Ana"})).inserted_id
    await fdb.quiniela_selections.insert_one({
        "user_id": user, "jornada_id": jid, "match_id": match_id, "selection": "HOME",
        "submitted_at": start - timedelta(days=1)})
    result = await quiniela_points.recover_quiniela_points(dry_run=False)
    assert result["totals"] == {} and result["jornadas"] == []
    assert (await fdb.users.find_one({"_id": user}))["total_points"] == 0
