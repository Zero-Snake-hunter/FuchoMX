"""Reglas del Once: serie de liguilla, formación, estadísticas, rankings y jugador nuevo."""
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import config
import fantasy_scoring
import jornada_processor
import scoring_penalties
from models import FantasyLineupSubmit
from routers import fantasy
from services import liga_mx_stats_service

FUTURE = datetime.utcnow() + timedelta(days=2)
SLOTS = ["POR_1", "DEF_1", "DEF_2", "DEF_3", "DEF_4", "MED_1", "MED_2", "MED_3",
         "DEL_1", "DEL_2", "DEL_3"]


@pytest.fixture
def fdb(monkeypatch):
    fake = AsyncMongoMockClient()["fucho_test"]
    for mod in ("routers.fantasy", "routers.admin", "once_ranking", "achievements", "fantasy_scoring",
                "scoring_penalties", "jornada_processor"):
        monkeypatch.setattr(f"{mod}.db", fake)
    monkeypatch.setattr(fantasy, "get_active_competition", AsyncMock(return_value="liga_mx"))
    return fake


async def _liguilla(db, **extra):
    jid = (await db.jornadas.insert_one({
        "type": "liguilla", "phase": "final", "season": "Apertura 2026", "competition": "liga_mx",
        "week_number": 20, "is_active": True, "status": "upcoming", **extra})).inserted_id
    teams = [(await db.teams.insert_one({"name": n})).inserted_id for n in ("A", "B", "Eliminado")]
    for home, away in ((teams[0], teams[1]), (teams[1], teams[0])):
        await db.matches.insert_one({"jornada_id": jid, "home_team_id": home, "away_team_id": away,
                                     "status": "scheduled", "start_at": FUTURE})
    players = []
    for i, slot in enumerate(SLOTS):
        doc = {"name": slot, "position": slot[:3], "team_id": teams[i % 2], "competition": "liga_mx"}
        players.append({"player_id": str((await db.players.insert_one(doc)).inserted_id),
                        "position_slot": slot})
    user = ObjectId()
    await db.users.insert_one({"_id": user, "display_name": "Ana"})
    await db.fantasy_teams.insert_one({"user_id": user, "name": "Equipo Ana"})
    return jid, teams, players, user


async def _submit(jid, players, dt, user):
    body = FantasyLineupSubmit(jornada_id=str(jid), players=players, dt_team_id=str(dt) if dt else None)
    return await fantasy.submit_fantasy_lineup(body, current_user={"_id": user})


@pytest.mark.asyncio
async def test_alineacion_valida_de_la_serie(fdb):
    jid, teams, players, user = await _liguilla(fdb)
    await _submit(jid, players, teams[0], user)
    assert await fdb.fantasy_lineups.count_documents({"jornada_id": jid}) == 12


@pytest.mark.asyncio
@pytest.mark.parametrize("caso", ["repetido", "puesto", "formacion", "eliminado", "dt_eliminado", "sin_dt", "cerrada"])
async def test_alineaciones_rechazadas(fdb, caso):
    jid, teams, players, user = await _liguilla(fdb)
    dt = teams[0]
    if caso == "repetido":
        players[2] = {**players[2], "player_id": players[1]["player_id"]}
    elif caso == "puesto":
        players[1] = {**players[1], "player_id": players[10]["player_id"]}
        players[10] = {**players[10], "player_id": str(ObjectId())}
    elif caso == "formacion":
        players[1] = {**players[1], "position_slot": "DEL_4"}
    elif caso == "eliminado":
        await fdb.players.update_one({"_id": ObjectId(players[0]["player_id"])}, {"$set": {"team_id": teams[2]}})
    elif caso == "dt_eliminado":
        dt = teams[2]
    elif caso == "sin_dt":
        dt = None
    elif caso == "cerrada":
        await fdb.jornadas.update_one({"_id": jid}, {"$set": {"is_active": False}})
    with pytest.raises(HTTPException) as exc:
        await _submit(jid, players, dt, user)
    assert exc.value.status_code == 400
    assert await fdb.fantasy_lineups.count_documents({}) == 0


@pytest.mark.asyncio
async def test_la_serie_suma_ida_y_vuelta_y_el_dt_ambos(fdb):
    jid, teams, players, user = await _liguilla(fdb)
    await _submit(jid, players, teams[0], user)
    matches = await fdb.matches.find({"jornada_id": jid}).to_list(2)
    # A gana la ida de local (2-0) y empata la vuelta: DT 2 + 1.
    for m, score in zip(matches, ((2, 0), (1, 1))):
        await fdb.matches.update_one({"_id": m["_id"]}, {"$set": {
            "status": "finished", "home_score": score[0], "away_score": score[1]}})
    striker = ObjectId(players[8]["player_id"])
    for m in matches:
        await fdb.player_match_stats.insert_one(
            {"jornada_id": jid, "match_id": m["_id"], "player_id": striker,
             "position": "DEL", "minutes": 90, "goals": 1})
    live = await fantasy.get_fantasy_results(str(jid), current_user={"_id": user})
    assert (live["total_points"], live["dt_points"]) == (15, 3)
    await fantasy_scoring.calculate_fantasy_points(str(jid))
    await fantasy_scoring.calculate_fantasy_points(str(jid))
    assert (await fdb.users.find_one({"_id": user}))["fantasy_total_points"] == 15


def test_autogol_resta_tres():
    result = fantasy_scoring.calculate_player_points({"own_goal": 1}, "DEF")
    assert result["total_points"] == -3


def _feed():
    def member(pid, status=1, ranking=6.0, stats=(), sub=None):
        m = {"id": pid, "status": status, "ranking": ranking,
             "stats": [{"type": t, "value": v} for t, v in stats]}
        if sub:
            m["substitution"] = sub
        return m

    def event(etype, pid, team, minute, sub=None, stage=9, extra=None):
        return {"eventType": {"id": etype, "subTypeName": sub}, "playerId": pid, "competitorId": team,
                "gameTime": minute, "addedTime": 0, "stageId": stage, "extraPlayers": extra or []}

    return {"game": {
        "homeCompetitor": {"id": 1, "name": "A", "score": 1, "lineups": {"members": [
            member(10, stats=[(30, "90'"), (44, "1/2"), (35, "1")]),
            member(11, stats=[(30, "90'")]),
            member(13, stats=[(30, "30'")]),
            member(12, status=2, stats=[(30, "30'")], sub={"time": 60}),
        ]}},
        "awayCompetitor": {"id": 2, "name": "B", "score": 1, "lineups": {"members": [
            member(20, ranking=8.5, stats=[(30, "90'")]),
        ]}},
        "members": [{"id": i, "name": n} for i, n in
                    ((10, "Portero Uno"), (11, "Defensa Dos"), (12, "Relevo Tres"), (13, "Titular Cuatro"), (20, "Rival Cinco"))],
        "events": [
            event(1, 11, 2, 20, sub="Own Goal"),                    # autogol: gol para B
            event(1000, 12, 1, 60, extra=[13]),
            event(1, 12, 1, 75, sub="Field Goal"),
            event(6, 20, 2, 80),
            event(1, 20, 2, 121, sub="Penalty", stage=11),          # tanda: no cuenta
            event(6, 20, 2, 122, stage=11),
        ],
    }}


@pytest.mark.asyncio
async def test_estadisticas_365(fdb, monkeypatch):
    class Client:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url, headers=None):
            return type("R", (), {"status_code": 200, "content": json.dumps(_feed()).encode()})()

    monkeypatch.setattr(liga_mx_stats_service.httpx, "AsyncClient", Client)
    home, away = ObjectId(), ObjectId()
    for name, pos, team in (("Portero Uno", "POR", home), ("Defensa Dos", "DEF", home), ("Relevo Tres", "DEF", home),
                            ("Titular Cuatro", "DEF", home), ("Rival Cinco", "DEL", away)):
        await fdb.players.insert_one({"name": name, "position": pos, "team_id": team})
    match = {"_id": ObjectId(), "jornada_id": ObjectId(), "ext_id_365": 5, "home_team_id": home, "away_team_id": away}
    await liga_mx_stats_service.sync_match_stats_365(match, fdb)
    rows = {r["player_name"]: r for r in await fdb.player_match_stats.find().to_list(10)}
    assert rows["Portero Uno"]["penalty_saved"] == 1
    assert (rows["Defensa Dos"]["own_goal"], rows["Defensa Dos"]["goals"]) == (1, 0)
    assert rows["Defensa Dos"]["goals_conceded"] == 1 and not rows["Defensa Dos"]["clean_sheet"]
    # Salió al 60: recibió el autogol del 20.  El relevo entró después y no recibió goles.
    assert rows["Titular Cuatro"]["goals_conceded"] == 1
    assert (rows["Relevo Tres"]["goals"], rows["Relevo Tres"]["goals_conceded"]) == (1, 0)
    rival = rows["Rival Cinco"]
    assert (rival["goals"], rival["penalty_missed"], rival["man_of_the_match"]) == (0, 1, True)
    assert not rows["Defensa Dos"]["man_of_the_match"]


@pytest.mark.asyncio
async def test_partido_sin_estadisticas_se_anota_y_se_reintenta(fdb, monkeypatch):
    jid = (await fdb.jornadas.insert_one({"competition": "liga_mx", "processed": True,
                                          "once_recheck_at": datetime(2026, 1, 1)})).inserted_id
    await fdb.matches.insert_one({"jornada_id": jid, "status": "finished",
                                  "home_team_id": ObjectId(), "away_team_id": ObjectId()})
    result = await liga_mx_stats_service.get_jornada_stats(str(jid), fdb)
    assert result["players_saved"] == 0 and len(result["missing"]) == 1
    monkeypatch.setattr(jornada_processor, "_svc_get_player_stats", AsyncMock(return_value=result))
    now = datetime(2026, 1, 2)
    await jornada_processor.recheck_once_stats(now)
    j = await fdb.jornadas.find_one({"_id": jid})
    assert j["once_recheck_at"] == now + timedelta(hours=1)
    monkeypatch.setattr(jornada_processor, "_svc_get_player_stats",
                        AsyncMock(return_value={"players_saved": 22, "missing": []}))
    await jornada_processor.recheck_once_stats(now + timedelta(hours=2))
    assert "once_recheck_at" not in await fdb.jornadas.find_one({"_id": jid})


@pytest.mark.asyncio
async def test_castigo_nuevo_se_ve_en_el_ranking_y_el_viejo_no(fdb):
    jid, _, _, user = await _liguilla(fdb)
    await fdb.points_log.insert_one({"user_id": user, "jornada_id": ObjectId(), "visible": True,
                                     "source": "ONCE_PENALIZACION", "points": -5})  # otra temporada
    idle = (await fdb.users.insert_one({"display_name": "Beto"})).inserted_id
    await fdb.points_log.insert_one({"user_id": idle, "jornada_id": ObjectId(),
                                     "source": "ONCE_PENALIZACION", "points": -5})
    await scoring_penalties._apply_once_penalty(jid, [{"_id": idle}])
    general = (await fantasy.get_fantasy_general_rankings())["rankings"]
    assert [(r["user_name"], r["total_points"]) for r in general] == [("Beto", -5)]
    jornada = (await fantasy.get_fantasy_jornada_rankings(str(jid), current_user=None))["rankings"]
    assert jornada[0]["total_points"] == -5


@pytest.mark.asyncio
async def test_jugador_nuevo_entra_tres_abajo_desde_el_clausura_2027(fdb, monkeypatch):
    jid = (await fdb.jornadas.insert_one({"competition": "liga_mx", "season": "Clausura 2027",
                                          "status": "finished", "week_number": 4, "type": "regular"})).inserted_id
    a, b, inactive = ObjectId(), ObjectId(), ObjectId()
    await fdb.users.insert_many([{"_id": a, "total_points": 90}, {"_id": b, "total_points": 40},
                                 {"_id": inactive, "total_points": -150}])
    for uid, quiniela, once in ((a, 12, 8), (b, 3, 2)):
        await fdb.quiniela_selections.insert_one({"user_id": uid, "jornada_id": jid})
        await fdb.points_log.insert_one({"user_id": uid, "jornada_id": jid, "source": "QUINIELA", "points": quiniela})
        await fdb.fantasy_points_log.insert_one({"user_id": uid, "jornada_id": jid, "total_points": once})
    new = (await fdb.users.insert_one({"display_name": "Nuevo", "total_points": 0})).inserted_id
    assert not await scoring_penalties.apply_late_start(new)  # Apertura 2026: sin cambio
    monkeypatch.setattr(config, "CURRENT_SEASON", "Clausura 2027")
    assert await scoring_penalties.apply_late_start(new)
    u = await fdb.users.find_one({"_id": new})
    assert (u["total_points"], u["fantasy_total_points"]) == (0, -1)
    general = (await fantasy.get_fantasy_general_rankings())["rankings"]
    assert [r["total_points"] for r in general if r["user_name"] == "Nuevo"] == [-1]
    jornada = (await fantasy.get_fantasy_jornada_rankings(str(jid), current_user=None))["rankings"]
    assert "Nuevo" not in [r["user_name"] for r in jornada]


@pytest.mark.asyncio
async def test_solo_cuentan_las_filas_de_365_cuando_existen(fdb):
    jid, match, player = ObjectId(), ObjectId(), ObjectId()
    base = {"jornada_id": jid, "match_id": match, "player_id": player, "minutes": 90}
    await fdb.player_match_stats.insert_many([{**base, "goals": 3}, {**base, "goals": 2}])
    assert len(await fantasy_scoring.playable_player_stats(jid, fdb)) == 1
    await fdb.player_match_stats.insert_one({**base, "goals": 1, "player_365_id": 7})
    assert [s["goals"] for s in await fantasy_scoring.playable_player_stats(jid, fdb)] == [1]


@pytest.mark.asyncio
async def test_no_se_recalcula_el_apertura_sin_force(fdb, monkeypatch):
    from routers import admin
    old = (await fdb.jornadas.insert_one({"competition": "liga_mx", "week_number": 5})).inserted_id
    semis = (await fdb.jornadas.insert_one({"competition": "liga_mx", "type": "liguilla",
                                            "season": "Apertura 2026"})).inserted_id
    import config
    monkeypatch.setattr(config, "CURRENT_SEASON", "Clausura 2027")
    with pytest.raises(HTTPException) as exc:
        await admin.process_jornada_endpoint(str(old), current_user={})
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException):
        await admin._guard_closed_season(str(semis), force=False)   # toda temporada cerrada, liguilla incluida
    await admin._guard_closed_season(str(old), force=True)
    monkeypatch.setattr(config, "CURRENT_SEASON", "Apertura 2026")
    await admin._guard_closed_season(str(old), force=False)          # la temporada en curso sí se puede


@pytest.mark.asyncio
async def test_sin_torneo_empezado_el_nuevo_inicia_en_cero(fdb, monkeypatch):
    monkeypatch.setattr(config, "CURRENT_SEASON", "Clausura 2027")
    await fdb.users.insert_one({"total_points": 50})
    assert not await scoring_penalties.apply_late_start(ObjectId())


@pytest.mark.asyncio
@pytest.mark.parametrize("season,con_bono", [("Apertura 2026", True), ("Clausura 2027", False)])
async def test_bono_de_nuevos_solo_en_temporadas_anteriores(fdb, season, con_bono):
    jornada = {"_id": ObjectId(), "competition": "liga_mx", "season": season, "week_number": 1,
               "start_date": datetime(2026, 1, 10), "sin_castigos": True}
    await fdb.jornadas.insert_one(jornada)
    await fdb.users.insert_one({"total_points": 0, "created_at": datetime(2026, 1, 1)})
    result = await scoring_penalties.apply_jornada_close_adjustments(jornada, [{"status": "finished"}])
    assert (result["quiniela_new_user_bonus"] == 1) is con_bono
