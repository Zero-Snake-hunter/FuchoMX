"""Pruebas de las correcciones de diciembre 2026: puntos del Once, alineación,
castigos, bracket y cambio de temporada automático."""
from datetime import datetime, timedelta

import pytest
from bson import ObjectId
from fastapi import HTTPException

import config
import fantasy_scoring
from fantasy_scoring import calculate_player_points, derive_clean_sheet_fields, normalize_player_stats
import bracket_points
import season_rollover
from season_rollover import season_for


# ── Puntos: el esquema de ESPN (plural / is_mvp) ya puntúa igual que el de 365 ──

def test_espn_y_365_dan_los_mismos_puntos():
    s365 = {"minutes": 90, "clean_sheet": True, "yellow_card": 1}
    espn = {"minutes": 90, "clean_sheet": True, "yellow_cards": 1}
    assert calculate_player_points(s365, "DEF")["total_points"] == 5
    assert calculate_player_points(espn, "DEF")["total_points"] == 5


def test_portero_mvp_y_atajadas_desde_esquema_espn():
    stats = {"minutes": 90, "clean_sheet": True, "saves": 4, "is_mvp": True}
    assert calculate_player_points(stats, "POR")["total_points"] == 10  # 2+5+1+2


def test_delantero_roja_y_autogol_desde_esquema_espn():
    stats = {"minutes": 90, "goals": 1, "red_cards": 1, "own_goals": 1}
    assert calculate_player_points(stats, "DEL")["total_points"] == 0  # 2+4-3(roja)-3(autogol)


def test_normalizar_no_pierde_campos():
    out = normalize_player_stats({"minutes": 45, "goals": 2})
    assert out["minutes"] == 45 and out["goals"] == 2 and out["yellow_card"] == 0


def test_porteria_a_cero_se_deriva_del_marcador():
    match = {"status": "finished", "home_team_id": "A", "away_team_id": "B", "home_score": 2, "away_score": 0}
    assert derive_clean_sheet_fields({"minutes": 90}, match, "A")["clean_sheet"] is True
    local = derive_clean_sheet_fields({"minutes": 90}, match, "B")
    assert local["clean_sheet"] is False and local["goals_conceded"] == 2
    # una fuente que ya trae el dato no se pisa
    assert derive_clean_sheet_fields({"clean_sheet": False, "goals_conceded": 1}, match, "A")["clean_sheet"] is False


# ── Alineación: duplicados y formación ────────────────────────────────────────

@pytest.fixture
def fdb(monkeypatch):
    from mongomock_motor import AsyncMongoMockClient
    db = AsyncMongoMockClient()["t"]
    for mod in ("fantasy_scoring", "scoring_penalties", "bracket_points", "season_rollover"):
        monkeypatch.setattr(f"{mod}.db", db)
    from routers import fantasy
    monkeypatch.setattr(fantasy, "db", db)
    async def _noop(*a, **k):
        return None
    monkeypatch.setattr(fantasy, "award_achievement", _noop)
    return db


SLOTS = ["POR_1", "DEF_1", "DEF_2", "DEF_3", "DEF_4", "MED_1", "MED_2", "MED_3", "DEL_1", "DEL_2", "DEL_3"]


async def _jornada_futura(db):
    j = await db.jornadas.insert_one({"competition": "liga_mx", "status": "in_progress", "is_active": True})
    await db.matches.insert_one({"jornada_id": j.inserted_id, "status": "scheduled",
                                 "start_at": datetime.utcnow() + timedelta(days=1)})
    return j.inserted_id


async def _submit(db, jid, players, dt=None):
    from models import FantasyLineupSubmit
    from routers import fantasy
    user = ObjectId()
    await db.fantasy_teams.insert_one({"user_id": user})
    if dt is None:
        dt = str((await db.teams.insert_one({"name": "DT"})).inserted_id)
    body = FantasyLineupSubmit(jornada_id=str(jid), players=players, dt_team_id=dt)
    return await fantasy.submit_fantasy_lineup(body, current_user={"_id": user, "email": "x@y.z"})


async def _players_validos(db):
    out = []
    for slot in SLOTS:
        r = await db.players.insert_one({"name": slot, "position": slot[:3]})
        out.append({"player_id": str(r.inserted_id), "position_slot": slot})
    return out


@pytest.mark.asyncio
async def test_alineacion_valida_se_guarda(fdb):
    jid = await _jornada_futura(fdb)
    await _submit(fdb, jid, await _players_validos(fdb))
    assert await fdb.fantasy_lineups.count_documents({}) == 12  # 11 jugadores + DT


@pytest.mark.asyncio
async def test_mismo_jugador_once_veces_se_rechaza(fdb):
    jid = await _jornada_futura(fdb)
    r = await fdb.players.insert_one({"name": "Goleador", "position": "DEL"})
    players = [{"player_id": str(r.inserted_id), "position_slot": s} for s in SLOTS]
    with pytest.raises(HTTPException) as e:
        await _submit(fdb, jid, players)
    assert e.value.status_code == 400
    assert await fdb.fantasy_lineups.count_documents({}) == 0


@pytest.mark.asyncio
async def test_jugador_en_posicion_equivocada_se_rechaza(fdb):
    jid = await _jornada_futura(fdb)
    players = await _players_validos(fdb)
    r = await fdb.players.insert_one({"name": "Portero", "position": "POR"})
    players[-1] = {"player_id": str(r.inserted_id), "position_slot": "DEL_2"}
    with pytest.raises(HTTPException) as e:
        await _submit(fdb, jid, players)
    assert e.value.status_code == 400


@pytest.mark.asyncio
async def test_ids_invalidos_dan_400_no_500(fdb):
    jid = await _jornada_futura(fdb)
    players = await _players_validos(fdb)
    players[0]["player_id"] = "no-es-un-id"
    with pytest.raises(HTTPException) as e:
        await _submit(fdb, jid, players)
    assert e.value.status_code == 400


@pytest.mark.asyncio
async def test_formacion_mezclada_se_rechaza(fdb):
    jid = await _jornada_futura(fdb)
    players = await _players_validos(fdb)
    players[-1]["position_slot"] = "MED_4"   # 4-4-2 (no es la formación oficial 4-3-3)
    with pytest.raises(HTTPException):
        await _submit(fdb, jid, players)


@pytest.mark.asyncio
async def test_calculo_ignora_duplicados_ya_guardados(fdb):
    """Aunque quede una alineación vieja con el mismo jugador 11 veces, puntúa una vez."""
    jid = ObjectId()
    user, team, pid = ObjectId(), ObjectId(), ObjectId()
    await fdb.users.insert_one({"_id": user, "fantasy_total_points": 0})
    await fdb.fantasy_teams.insert_one({"_id": team, "user_id": user, "name": "t"})
    await fdb.players.insert_one({"_id": pid, "name": "X", "position": "DEL"})
    await fdb.player_match_stats.insert_one({"player_id": pid, "jornada_id": jid, "position": "DEL",
                                             "minutes": 90, "goals": 1})
    for s in SLOTS:
        await fdb.fantasy_lineups.insert_one({"fantasy_team_id": team, "jornada_id": jid, "player_id": pid,
                                              "position_slot": s, "is_dt": False})
    res = await fantasy_scoring.calculate_fantasy_points(str(jid))
    assert res["rankings"][0]["total_points"] == 6  # 2 + 4, una sola vez (antes: 66)


# ── Castigos: solo a quien pudo participar ────────────────────────────────────

@pytest.mark.asyncio
async def test_castigos_no_aplican_a_quien_se_registro_con_la_jornada_en_marcha(fdb):
    import scoring_penalties as sp
    start = datetime.utcnow() - timedelta(days=3)
    jornada = {"_id": ObjectId(), "start_date": start, "competition": "liga_mx", "week_number": 1}
    viejo, nuevo, solo_quiniela = ObjectId(), ObjectId(), ObjectId()
    await fdb.users.insert_many([
        {"_id": viejo, "created_at": start - timedelta(days=30), "total_points": 0, "fantasy_total_points": 0},
        {"_id": nuevo, "created_at": start + timedelta(days=1), "total_points": 0, "fantasy_total_points": 0},
        {"_id": solo_quiniela, "created_at": start - timedelta(days=30), "total_points": 0, "fantasy_total_points": 0},
    ])
    await fdb.fantasy_teams.insert_many([
        {"user_id": viejo, "created_at": start - timedelta(days=1)},
        {"user_id": nuevo, "created_at": start + timedelta(days=1)},
    ])
    users = await fdb.users.find().to_list(None)
    assert await sp._apply_quiniela_penalty(jornada["_id"], 9, users, jornada) == 2  # viejo y solo_quiniela
    assert await sp._apply_once_penalty(jornada["_id"], users, jornada) == 2         # viejo y solo_quiniela (regla vigente)
    assert (await fdb.users.find_one({"_id": nuevo}))["total_points"] == 0           # el nuevo no se castiga
    assert (await fdb.users.find_one({"_id": nuevo}))["fantasy_total_points"] == 0
    assert (await fdb.users.find_one({"_id": viejo}))["fantasy_total_points"] == -5


# ── Bracket ───────────────────────────────────────────────────────────────────

def test_puntos_de_bracket_cuartos_semis_campeon():
    actual = {"cuartos": {"a", "b", "c", "d"}, "semis": {"a", "c"}, "campeon": {"a"}}
    pred = {"cuartos_picks": ["a", "b", "x", "y"], "semis_picks": ["a", "z"], "champion": "a"}
    assert bracket_points.score_prediction(pred, actual) == {"cuartos": 10, "semis": 10, "campeon": 25}


def test_sin_campeon_definido_no_hay_puntos_de_campeon():
    rounds = {"cuartos": [], "semis": [], "champion": None}
    assert bracket_points.actual_results(rounds)["campeon"] == set()


# ── Cambio de temporada ───────────────────────────────────────────────────────

def test_temporada_por_fecha():
    assert season_for(datetime(2026, 12, 19, 21, 0)) == "Apertura 2026"
    assert season_for(datetime(2026, 12, 19, 23, 59)) == "Apertura 2026"
    assert season_for(datetime(2026, 12, 20, 0, 0)) == "Clausura 2027"   # el Apertura ya terminó: se cierra al desplegar
    assert season_for(datetime(2027, 1, 1, 6, 0)) == "Clausura 2027"
    assert season_for(datetime(2027, 6, 30, 12, 0)) == "Clausura 2027"
    assert season_for(datetime(2027, 7, 1, 6, 0)) == "Apertura 2027"


@pytest.mark.asyncio
async def test_rollover_archiva_reinicia_una_sola_vez(fdb, monkeypatch):
    monkeypatch.setattr(config, "CURRENT_SEASON", "Apertura 2026")
    monkeypatch.setattr(season_rollover, "_seeded", {"Clausura 2027"})
    a, b = ObjectId(), ObjectId()
    await fdb.users.insert_many([
        {"_id": a, "display_name": "A", "total_points": 50, "fantasy_total_points": 20},
        {"_id": b, "display_name": "B", "total_points": 80, "fantasy_total_points": 0},
    ])
    # primer arranque dentro de la misma temporada: no reinicia nada
    assert await season_rollover.ensure_current_season(datetime(2026, 12, 19, 21, 0)) is None
    assert (await fdb.users.find_one({"_id": a}))["total_points"] == 50
    # se cierra el Apertura: archiva y reinicia
    info = await season_rollover.ensure_current_season(datetime(2026, 12, 20, 7, 0))
    assert info["from"] == "Apertura 2026" and info["to"] == "Clausura 2027" and info["archived"] == 2
    assert config.CURRENT_SEASON == "Clausura 2027"
    assert (await fdb.users.find_one({"_id": a}))["total_points"] == 0
    arch = await fdb.season_archives.find_one({"season": "Apertura 2026", "user_id": b})
    assert arch["quiniela_points"] == 80 and arch["quiniela_rank"] == 1
    # puntos nuevos de la temporada nueva no se borran en la siguiente revisión
    await fdb.users.update_one({"_id": a}, {"$set": {"total_points": 3}})
    assert await season_rollover.ensure_current_season(datetime(2026, 12, 21, 7, 0)) is None
    assert (await fdb.users.find_one({"_id": a}))["total_points"] == 3
    monkeypatch.setattr(config, "CURRENT_SEASON", "Apertura 2026")


def test_calendario_clausura_2027_completo():
    from clausura_2027_data import FIXTURES
    from collections import Counter
    assert len(FIXTURES) == 153
    assert set(Counter(f[0] for f in FIXTURES).values()) == {9}
    for week in range(1, 18):  # cada equipo juega una vez por jornada
        teams = [t for f in FIXTURES if f[0] == week for t in (f[1], f[2])]
        assert len(teams) == len(set(teams)) == 18
    pares = {frozenset((f[1], f[2])) for f in FIXTURES}
    assert len(pares) == 153  # una vuelta: nadie repite rival


@pytest.mark.asyncio
async def test_seed_no_destructivo_y_sin_duplicar(fdb, monkeypatch):
    import season_seed
    from clausura_2027_data import FIXTURES
    monkeypatch.setattr(season_seed, "db", fdb)
    sns = sorted({t for f in FIXTURES for t in (f[1], f[2])})
    await fdb.teams.insert_many([{"short_name": s, "name": s, "competition": "liga_mx"} for s in sns])
    viejo = await fdb.jornadas.insert_one({"competition": "liga_mx", "season": "Apertura 2026", "week_number": 1})
    r1 = await season_seed.seed_regular_season("Clausura 2027", FIXTURES)
    r2 = await season_seed.seed_regular_season("Clausura 2027", FIXTURES)
    assert (r1["jornadas"], r1["matches"]) == (17, 153) and (r2["jornadas"], r2["matches"]) == (0, 0)
    assert await fdb.jornadas.find_one({"_id": viejo.inserted_id}) is not None
    j1 = await fdb.jornadas.find_one({"season": "Clausura 2027", "week_number": 1})
    assert j1["status"] == "upcoming" and j1["is_active"] is False


@pytest.mark.asyncio
async def test_seed_avisa_si_falta_un_equipo(fdb, monkeypatch):
    import season_seed
    from clausura_2027_data import FIXTURES
    monkeypatch.setattr(season_seed, "db", fdb)
    await fdb.teams.insert_one({"short_name": "AME", "name": "América", "competition": "liga_mx"})
    r = await season_seed.seed_regular_season("Clausura 2027", FIXTURES)
    assert r["created"] is False and "ATE" in r["missing_teams"]
    assert await fdb.jornadas.count_documents({}) == 0


@pytest.mark.asyncio
async def test_candado_en_mongo_impide_doble_proceso(fdb, monkeypatch):
    import jornada_processor as jp
    monkeypatch.setattr(jp, "db", fdb)
    assert await jp._claim_db_lock("j1") is True
    assert await jp._claim_db_lock("j1") is False          # otra instancia lo tiene
    await fdb.processing_locks.update_one({"_id": "j1"}, {"$set": {"expires_at": datetime.utcnow() - timedelta(seconds=1)}})
    assert await jp._claim_db_lock("j1") is True            # expirado: se puede retomar


def test_temporada_nunca_retrocede():
    from season_rollover import season_order
    assert season_order("Clausura 2027") > season_order("Apertura 2026")
    assert season_order("Apertura 2027") > season_order("Clausura 2027")


@pytest.mark.asyncio
async def test_config_adelantado_no_reinicia_puntos_hoy(fdb, monkeypatch):
    """Si alguien cambia config.py a Clausura 2027 antes del 1-ene, hoy no se borra nada."""
    monkeypatch.setattr(config, "CURRENT_SEASON", "Clausura 2027")
    monkeypatch.setattr(season_rollover, "_seeded", {"Apertura 2026", "Clausura 2027"})
    u = ObjectId()
    await fdb.users.insert_one({"_id": u, "total_points": 40, "fantasy_total_points": 5})
    assert await season_rollover.ensure_current_season(datetime(2026, 12, 19, 21, 0)) is None
    assert (await fdb.users.find_one({"_id": u}))["total_points"] == 40
    assert config.CURRENT_SEASON == "Apertura 2026"          # la fecha manda
    info = await season_rollover.ensure_current_season(datetime(2027, 1, 1, 7, 0))
    assert info and (await fdb.users.find_one({"_id": u}))["total_points"] == 0
    monkeypatch.setattr(config, "CURRENT_SEASON", "Apertura 2026")


@pytest.mark.asyncio
async def test_override_hacia_atras_se_ignora(fdb, monkeypatch):
    monkeypatch.setattr(config, "CURRENT_SEASON", "Apertura 2026")
    monkeypatch.setattr(season_rollover, "_seeded", {"Apertura 2026", "Clausura 2027"})
    await season_rollover.ensure_current_season(datetime(2027, 1, 2, 7, 0))
    await fdb.config.insert_one({"key": "season_override", "value": "Apertura 2026"})
    u = ObjectId()
    await fdb.users.insert_one({"_id": u, "total_points": 9, "fantasy_total_points": 0})
    assert await season_rollover.ensure_current_season(datetime(2027, 1, 3, 7, 0)) is None
    assert (await fdb.users.find_one({"_id": u}))["total_points"] == 9
    monkeypatch.setattr(config, "CURRENT_SEASON", "Apertura 2026")


@pytest.mark.asyncio
async def test_cierre_no_cierra_si_otra_instancia_procesa(fdb, monkeypatch):
    import jornada_processor as jp
    monkeypatch.setattr(jp, "db", fdb)
    j = await fdb.jornadas.insert_one({"competition": "liga_mx", "week_number": 3, "status": "in_progress",
                                       "is_active": True, "processed": False})
    assert await jp._claim_db_lock(str(j.inserted_id)) is True   # "otra instancia" procesando
    res = await jp.close_and_advance_jornada(j.inserted_id)
    assert res.get("skipped") is True
    doc = await fdb.jornadas.find_one({"_id": j.inserted_id})
    assert doc["is_active"] is True and doc["status"] == "in_progress"   # sigue abierta, sin perder puntos


def test_suplente_no_carga_con_todos_los_goles():
    match = {"status": "finished", "home_team_id": "A", "away_team_id": "B", "home_score": 0, "away_score": 4}
    out = derive_clean_sheet_fields({"minutes": 5}, match, "A")
    assert out["clean_sheet"] is False and out["goals_conceded"] == 0
    assert derive_clean_sheet_fields({"minutes": 90}, {**match, "home_score": None}, "A") == {"minutes": 90}


# ── Cierre automático de resultados (sin captura manual) ──────────────────────

def test_lector_de_penales_del_feed():
    import season_results
    game = {"homeCompetitor": {"penaltyScore": 4}, "awayCompetitor": {"penaltyScore": 5}}
    assert season_results.shootout_scores(game) == (4, 5)
    assert season_results.shootout_scores({"homeCompetitor": {"score": 2}, "awayCompetitor": {"score": 1}}) is None
    assert season_results.shootout_scores({"penalties": [3, 3]}) is None  # empate no es una tanda válida


@pytest.mark.asyncio
async def test_campeon_conocido_se_define_y_califica_una_sola_vez(fdb, monkeypatch):
    import season_results
    monkeypatch.setattr(season_results, "db", fdb)
    calls = []

    async def fake_grade(season):
        calls.append(season)
        return {"season": season, "champion": "CAZ"}

    monkeypatch.setattr(bracket_points, "grade_bracket", fake_grade)
    await season_results.apply_known_results()
    await season_results.apply_known_results()
    res = await fdb.liguilla_results.find_one({"temporada": "Apertura 2026"})
    assert res["champion"] == "CAZ" and calls == ["Apertura 2026"]


@pytest.mark.asyncio
async def test_no_pisa_un_campeon_ya_capturado(fdb, monkeypatch):
    import season_results
    monkeypatch.setattr(season_results, "db", fdb)

    async def fake_grade(season):
        return {}

    monkeypatch.setattr(bracket_points, "grade_bracket", fake_grade)
    await fdb.liguilla_results.insert_one({"temporada": "Apertura 2026", "champion": "CAZ", "graded_at": datetime.utcnow()})
    assert await season_results.apply_known_results() == []


@pytest.mark.asyncio
async def test_bracket_de_temporada_cerrada_abona_al_archivo(fdb, monkeypatch):
    import types
    monkeypatch.setattr(config, "CURRENT_SEASON", "Clausura 2027")
    uid = ObjectId()
    await fdb.users.insert_one({"_id": uid, "total_points": 0})
    await fdb.season_archives.insert_one({"season": "Apertura 2026", "user_id": uid, "quiniela_points": 100})
    await fdb.bracket_predictions.insert_one({"user_id": uid, "temporada": "Apertura 2026", "champion": "cruz",
                                              "cuartos_picks": [], "semis_picks": []})
    from routers import liguilla
    import liguilla_bracket

    async def teams(_c):
        return {}

    async def matches(_s, _t):
        return {}

    monkeypatch.setattr(liguilla, "_bracket_teams", teams)
    monkeypatch.setattr(liguilla, "_season_liguilla", matches)
    monkeypatch.setattr(bracket_points, "get_active_competition", lambda: _coro("liga_mx"))
    monkeypatch.setattr(liguilla_bracket, "build_rounds",
                        lambda *a, **k: {"cuartos": [], "semis": [], "final": None, "champion": {"id": "cruz"}})
    out = await bracket_points.grade_bracket("Apertura 2026")
    assert out["awards"] == 1
    assert (await fdb.users.find_one({"_id": uid}))["total_points"] == 0                  # la temporada nueva no se toca
    assert (await fdb.season_archives.find_one({"user_id": uid}))["quiniela_points"] == 125
    monkeypatch.setattr(config, "CURRENT_SEASON", "Apertura 2026")


async def _coro(v):
    return v


# ── Correcciones de la segunda revisión (A1–A4) ───────────────────────────────

def test_a1_listas_largas_no_dan_mas_puntos():
    actual = {"cuartos": {"a", "b", "c", "d"}, "semis": {"a", "c"}, "campeon": {"a"}}
    todos = list("abcdefghijklmnopqr")  # los 18 equipos
    pred = {"cuartos_picks": todos, "semis_picks": todos, "champion": "a"}
    # solo cuentan los primeros 4 y 2 distintos: a,b,c,d -> 20; a,b -> 10 (a acierta)
    assert bracket_points.score_prediction(pred, actual) == {"cuartos": 20, "semis": 10, "campeon": 25}
    pred = {"cuartos_picks": list("rqponmlkjihgfedcba"), "semis_picks": list("rqponmlkjihgfedcba"), "champion": "a"}
    assert bracket_points.score_prediction(pred, actual) == {"cuartos": 0, "semis": 0, "campeon": 25}


@pytest.mark.asyncio
async def test_a1_el_envio_rechaza_mas_equipos_de_los_que_caben(fdb, monkeypatch):
    from routers import liguilla
    teams = {str(i): {"id": str(i)} for i in range(18)}
    with pytest.raises(HTTPException) as e:
        liguilla._validate_bracket_picks({"cuartos_picks": list(teams), "semis_picks": ["1", "2"], "champion": "1"}, teams)
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        liguilla._validate_bracket_picks({"cuartos_picks": ["1", "1"], "semis_picks": [], "champion": None}, teams)
    with pytest.raises(HTTPException):
        liguilla._validate_bracket_picks({"cuartos_picks": ["1"], "semis_picks": ["1", "2"], "champion": "9"}, teams)
    ok = liguilla._validate_bracket_picks(
        {"cuartos_picks": ["1", "2", "3", "4"], "semis_picks": ["1", "3"], "champion": "3"}, teams)
    assert ok == (["1", "2", "3", "4"], ["1", "3"], "3")


@pytest.mark.asyncio
async def test_a2_etapa_incompleta_no_se_abona_y_luego_si(fdb, monkeypatch):
    import liguilla_bracket
    from routers import liguilla
    uid = ObjectId()
    await fdb.users.insert_one({"_id": uid, "total_points": 0})
    await fdb.bracket_predictions.insert_one({"user_id": uid, "temporada": "Apertura 2026",
                                              "cuartos_picks": ["a", "b", "c", "d"], "semis_picks": [], "champion": None})
    async def teams(_c):
        return {}
    async def matches(_s, _t):
        return {}
    monkeypatch.setattr(liguilla, "_bracket_teams", teams)
    monkeypatch.setattr(liguilla, "_season_liguilla", matches)
    monkeypatch.setattr(bracket_points, "get_active_competition", lambda: _coro("liga_mx"))

    def ties(ids):
        return [{"winner_id": i} for i in ids]
    monkeypatch.setattr(liguilla_bracket, "build_rounds", lambda *a, **k: {
        "cuartos": ties(["a", "b"]) + [None, None], "semis": [], "final": None, "champion": None})
    assert (await bracket_points.grade_bracket("Apertura 2026"))["awards"] == 0   # 2 de 4: no se abona
    monkeypatch.setattr(liguilla_bracket, "build_rounds", lambda *a, **k: {
        "cuartos": ties(["a", "b", "c", "d"]), "semis": [], "final": None, "champion": None})
    assert (await bracket_points.grade_bracket("Apertura 2026"))["awards"] == 1
    assert (await fdb.users.find_one({"_id": uid}))["total_points"] == 20


@pytest.mark.asyncio
async def test_a3_campeon_capturado_distinto_no_se_califica(fdb, monkeypatch):
    import season_results
    monkeypatch.setattr(season_results, "db", fdb)
    calls = []

    async def fake_grade(season):
        calls.append(season)
        return {"champion": "CAZ"}

    monkeypatch.setattr(bracket_points, "grade_bracket", fake_grade)
    await fdb.liguilla_results.insert_one({"temporada": "Apertura 2026", "champion": "Cruz Azul"})
    assert await season_results.apply_known_results() == []
    assert calls == []
    assert "graded_at" not in await fdb.liguilla_results.find_one({"temporada": "Apertura 2026"})


@pytest.mark.asyncio
async def test_a3_si_el_cuadro_no_reconoce_al_campeon_no_se_marca_calificado(fdb, monkeypatch):
    import season_results
    monkeypatch.setattr(season_results, "db", fdb)

    async def fake_grade(season):
        return {"champion": None}

    monkeypatch.setattr(bracket_points, "grade_bracket", fake_grade)
    await season_results.apply_known_results()
    assert "graded_at" not in await fdb.liguilla_results.find_one({"temporada": "Apertura 2026"})


# ── Cierre del Apertura: marcador corregido y selector por temporada ─────────

@pytest.mark.asyncio
async def test_correccion_de_marcador_ajusta_la_quiniela_y_es_idempotente(fdb, monkeypatch):
    import season_results
    monkeypatch.setattr(season_results, "db", fdb)
    gdl, caz = ObjectId(), ObjectId()
    await fdb.teams.insert_many([{"_id": gdl, "short_name": "GDL"}, {"_id": caz, "short_name": "CAZ"}])
    jid = (await fdb.jornadas.insert_one({"type": "liguilla", "phase": "final", "season": "Apertura 2026"})).inserted_id
    mid = (await fdb.matches.insert_one({"jornada_id": jid, "leg": "vuelta", "home_team_id": gdl, "away_team_id": caz,
                                         "home_score": 1, "away_score": 1, "status": "finished"})).inserted_id
    u1, u2, u3 = ObjectId(), ObjectId(), ObjectId()
    for u, pick in ((u1, "DRAW"), (u2, "HOME"), (u3, "AWAY")):
        await fdb.users.insert_one({"_id": u, "total_points": 10})
        await fdb.quiniela_selections.insert_one({"user_id": u, "match_id": mid, "jornada_id": jid, "selection": pick})
    await fdb.points_log.insert_one({"user_id": u1, "jornada_id": jid, "source": "QUINIELA", "points": 3})
    assert await season_results.apply_score_corrections() != []
    assert await season_results.apply_score_corrections() == []                    # una sola vez
    m = await fdb.matches.find_one({"_id": mid})
    assert (m["home_score"], m["away_score"]) == (2, 1)
    totals = {u: (await fdb.users.find_one({"_id": u}))["total_points"] for u in (u1, u2, u3)}
    assert totals == {u1: 7, u2: 13, u3: 10}                                        # -3 / +3 / sin cambio
    assert (await fdb.points_log.find_one({"user_id": u1, "source": "QUINIELA"}))["points"] == 0
    assert (await fdb.points_log.find_one({"user_id": u2, "source": "QUINIELA"}))["points"] == 3


@pytest.mark.asyncio
async def test_selector_de_jornadas_solo_de_la_temporada_en_curso(fdb, monkeypatch):
    from routers import quiniela
    monkeypatch.setattr(quiniela, "db", fdb)
    monkeypatch.setattr(config, "CURRENT_SEASON", "Clausura 2027")

    async def comp():
        return "liga_mx"
    monkeypatch.setattr(quiniela, "get_active_competition", comp)
    await fdb.jornadas.insert_many([
        {"competition": "liga_mx", "week_number": 1, "season": "Apertura 2026"},
        {"competition": "liga_mx", "week_number": 1, "season": "Clausura 2027"},
        {"competition": "liga_mx", "week_number": 2, "season": "Clausura 2027"},
    ])
    out = await quiniela.list_quiniela_jornadas()
    assert sorted(j["week_number"] for j in out["jornadas"]) == [1, 2]   # solo las del Clausura, sin J1 repetida
    monkeypatch.setattr(config, "CURRENT_SEASON", "Apertura 2026")
