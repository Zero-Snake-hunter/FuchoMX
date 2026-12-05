"""Cierre de una liguilla cargada con las idas ya jugadas: puntos, sin castigos."""
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from mongomock_motor import AsyncMongoMockClient

import fantasy_scoring
import jornada_processor
import scheduler


@pytest.fixture
def fdb(monkeypatch):
    fake = AsyncMongoMockClient()["fucho_test"]
    for mod in ("scheduler", "jornada_processor", "scoring_penalties", "fantasy_scoring", "quiniela_points", "achievements"):
        monkeypatch.setattr(f"{mod}.db", fake)
    monkeypatch.setattr(jornada_processor, "_svc_get_match_results",
                        AsyncMock(return_value={"matches_updated": 0, "matches_total": 2}))
    monkeypatch.setattr(jornada_processor, "_svc_get_player_stats",
                        AsyncMock(return_value={"players_saved": 0}))
    monkeypatch.setattr(jornada_processor, "check_and_award_achievements_after_jornada",
                        AsyncMock(return_value=[]))
    return fake


async def _scenario(db, season="Apertura 2026", **jornada_extra):
    jid = (await db.jornadas.insert_one({
        "type": "liguilla", "phase": "semis", "season": season, "competition": "liga_mx",
        "week_number": 19, "is_active": True, "processed": False, "status": "in_progress",
        "start_date": datetime(2026, 1, 1), **jornada_extra})).inserted_id
    home = (await db.teams.insert_one({"name": "Toluca"})).inserted_id
    away = (await db.teams.insert_one({"name": "Cruz Azul"})).inserted_id
    base = {"jornada_id": jid, "status": "finished"}
    ida = (await db.matches.insert_one({**base, "home_team_id": home, "away_team_id": away,
                                        "home_score": 2, "away_score": 1, "closed_on_load": True})).inserted_id
    vuelta = (await db.matches.insert_one({**base, "home_team_id": away, "away_team_id": home,
                                           "home_score": 1, "away_score": 0})).inserted_id
    player = (await db.players.insert_one({"name": "Jugador"})).inserted_id
    user = (await db.users.insert_one({"total_points": 0, "fantasy_total_points": 0})).inserted_id
    idle = (await db.users.insert_one({"total_points": 0, "fantasy_total_points": 0})).inserted_id
    team = (await db.fantasy_teams.insert_one({"user_id": user})).inserted_id
    await db.fantasy_lineups.insert_many([
        {"fantasy_team_id": team, "jornada_id": jid, "player_id": player, "is_dt": False},
        {"fantasy_team_id": team, "jornada_id": jid, "dt_team_id": away, "is_dt": True},
    ])
    # En la ida anotó 3; en la vuelta, 1.
    for match_id, goals in ((ida, 3), (vuelta, 1)):
        await db.player_match_stats.insert_one({
            "jornada_id": jid, "match_id": match_id, "player_id": player,
            "position": "DEL", "minutes": 90 if match_id == vuelta else 10, "goals": goals})
    await db.quiniela_selections.insert_one(
        {"user_id": user, "jornada_id": jid, "match_id": vuelta, "selection": "HOME"})
    return jid, user, idle


@pytest.mark.asyncio
async def test_cierre_calcula_puntos_solo_de_la_vuelta_y_sin_castigos(fdb):
    jid, user, idle = await _scenario(fdb, sin_castigos=True)
    await scheduler._process_liguilla_phase(await fdb.jornadas.find_one({"_id": jid}))
    j = await fdb.jornadas.find_one({"_id": jid})
    assert j["processed"] and not j["is_active"] and j["status"] == "finished"
    u = await fdb.users.find_one({"_id": user})
    # Quiniela +3. Once: 2 (minutos) + 4 (gol) + 2 (DT gana la vuelta).
    assert (u["total_points"], u["fantasy_total_points"]) == (3, 8)
    other = await fdb.users.find_one({"_id": idle})
    assert (other["total_points"], other["fantasy_total_points"]) == (0, 0)
    assert await fdb.points_log.count_documents({"source": {"$regex": "PENALIZACION"}}) == 0


@pytest.mark.asyncio
async def test_sin_la_marca_si_hay_castigos(fdb):
    jid, _, idle = await _scenario(fdb)
    await scheduler._process_liguilla_phase(await fdb.jornadas.find_one({"_id": jid}))
    other = await fdb.users.find_one({"_id": idle})
    assert (other["total_points"], other["fantasy_total_points"]) == (-1, -5)


@pytest.mark.asyncio
async def test_reprocesar_no_duplica_puntos(fdb):
    jid, user, _ = await _scenario(fdb, sin_castigos=True)
    await jornada_processor._process_jornada_core(str(jid))
    await jornada_processor._process_jornada_core(str(jid))
    await fantasy_scoring.calculate_fantasy_points(str(jid))
    u = await fdb.users.find_one({"_id": user})
    assert (u["total_points"], u["fantasy_total_points"]) == (3, 8)


@pytest.mark.asyncio
async def test_si_el_proceso_falla_la_fase_queda_abierta(fdb, monkeypatch):
    jid, _, _ = await _scenario(fdb)
    monkeypatch.setattr(scheduler, "_process_jornada_core", AsyncMock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        await scheduler._process_liguilla_phase(await fdb.jornadas.find_one({"_id": jid}))
    j = await fdb.jornadas.find_one({"_id": jid})
    assert j["is_active"] and not j["processed"] and "closing_at" not in j
