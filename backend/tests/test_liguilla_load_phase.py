from datetime import date, datetime
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from pydantic import ValidationError

from models import LiguillaLoadPhaseRequest
from routers import liguilla

ADMIN = {"email": "admin@example.com", "role": "admin"}


def _game(gid, home, away, start, leg, stage=4):
    return {
        "id": gid, "startTime": start, "stageNum": stage, "legNum": leg,
        "homeCompetitor": {"name": home}, "awayCompetitor": {"name": away},
        "statusGroup": 1,
    }


def _games():
    return [
        _game(4903192, "Toluca", "Cruz Azul", "2026-12-02T14:00:00+00:00", 1),
        _game(4903193, "Monterrey", "Guadalajara", "2026-12-02T14:00:00+00:00", 1),
        _game(4903194, "Cruz Azul", "Toluca", "2026-12-05T02:00:00+00:00", 2),
        _game(4903195, "Guadalajara", "Monterrey", "2026-12-05T01:00:00+00:00", 2),
        _game(4903100, "Pachuca", "Atlas", "2026-11-26T01:00:00+00:00", 1, stage=3),
    ]


@pytest.fixture
def fdb(monkeypatch):
    fake = AsyncMongoMockClient()["fucho_test"]
    monkeypatch.setattr("routers.liguilla.db", fake)
    # Reloj fijo antes de la ida, para que las pruebas no dependan de la fecha real.
    monkeypatch.setattr(liguilla, "_kickoff_now", lambda: datetime(2026, 11, 30))
    return fake


@pytest.fixture
def fetch(monkeypatch):
    mock = AsyncMock(return_value=_games())
    monkeypatch.setattr(liguilla, "_fetch_365scores", mock)
    return mock


async def _seed_teams(db):
    for name in ["Toluca", "Cruz Azul", "Monterrey", "Guadalajara"]:
        await db.teams.insert_one({"name": name, "competition": "liga_mx"})


def _req(**kw):
    base = dict(season="Apertura 2026", stage_num=4, phase="semis",
                desde=date(2026, 12, 1), hasta=date(2026, 12, 6))
    base.update(kw)
    return LiguillaLoadPhaseRequest(**base)


async def _counts(db):
    return await db.jornadas.count_documents({}), await db.matches.count_documents({})


@pytest.mark.asyncio
async def test_dry_run_no_escribe(fdb, fetch):
    await _seed_teams(fdb)
    before = await _counts(fdb)
    res = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    assert await _counts(fdb) == before
    assert res["dry_run"] is True and res["written"] is False
    assert res["week_number"] == 19
    assert res["jornada"]["action"] == "create" and res["jornada"]["id"] is None
    assert res["jornada"]["start_date"] == "2026-12-02T14:00:00"
    assert res["jornada"]["end_date"] == "2026-12-06T02:00:00"
    assert res["jornada"]["active_teams"] == ["Cruz Azul", "Guadalajara", "Monterrey", "Toluca"]
    assert len(res["matches"]) == 4
    assert {m["action"] for m in res["matches"]} == {"create"}
    assert 4903100 not in {m["ext_id_365"] for m in res["matches"]}
    assert res["unmatched"] == [] and res["conflicts"] == []
    args = fetch.await_args.args
    assert args[0] == datetime(2026, 12, 1) and args[1] == datetime(2026, 12, 6)


@pytest.mark.asyncio
async def test_real_run_crea_y_desactiva_solo_misma_temporada(fdb, fetch):
    await _seed_teams(fdb)
    j17 = (await fdb.jornadas.insert_one({"week_number": 17, "competition": "liga_mx", "is_active": True,
                                         "status": "finished", "processed": True,
                                         "start_date": datetime(2026, 11, 20)})).inserted_id
    legacy = (await fdb.jornadas.insert_one({"week_number": 19, "competition": "liga_mx", "type": "liguilla",
                                            "phase": "semis", "is_active": True, "status": "in_progress",
                                            "processed": False})).inserted_id
    res = await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert res["written"] is True and res["jornada"]["id"]
    assert [d["id"] for d in res["deactivate"]] == [str(j17)]

    jornadas = await fdb.jornadas.find({"season": "Apertura 2026", "type": "liguilla"}).to_list(10)
    assert len(jornadas) == 1
    j = jornadas[0]
    assert str(j["_id"]) == res["jornada"]["id"]
    assert j["is_active"] is True and j["status"] == "upcoming" and j["processed"] is False
    assert j["competition"] == "liga_mx" and j["phase"] == "semis" and j["week_number"] == 19
    assert j["start_date"] == datetime(2026, 12, 2, 14, 0)

    matches = await fdb.matches.find({"jornada_id": j["_id"]}).to_list(10)
    assert sorted(m["ext_id_365"] for m in matches) == [4903192, 4903193, 4903194, 4903195]
    m0 = next(m for m in matches if m["ext_id_365"] == 4903192)
    assert m0["start_at"] == datetime(2026, 12, 2, 14, 0) and m0["start_at"].tzinfo is None
    assert m0["status"] == "scheduled" and m0["locked"] is False and m0["home_score"] is None
    assert m0["leg"] == "ida"

    j17_doc = await fdb.jornadas.find_one({"_id": j17})
    assert j17_doc["is_active"] is False and j17_doc["status"] == "finished"
    assert (await fdb.jornadas.find_one({"_id": legacy}))["is_active"] is True


@pytest.mark.asyncio
async def test_idempotente_y_actualiza_horario(fdb, fetch):
    await _seed_teams(fdb)
    await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    res = await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert await _counts(fdb) == (1, 4)
    assert res["jornada"]["action"] == "update"
    assert {m["action"] for m in res["matches"]} == {"unchanged"}

    games = _games()
    games[0]["startTime"] = "2026-12-02T20:30:00+00:00"
    fetch.return_value = games
    res = await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert await _counts(fdb) == (1, 4)
    actions = {m["ext_id_365"]: m["action"] for m in res["matches"]}
    assert actions[4903192] == "update"
    assert actions[4903193] == "unchanged"
    m = await fdb.matches.find_one({"ext_id_365": 4903192})
    assert m["start_at"] == datetime(2026, 12, 2, 20, 30)


@pytest.mark.asyncio
async def test_equipo_no_encontrado(fdb, fetch):
    await _seed_teams(fdb)
    j17 = (await fdb.jornadas.insert_one({"week_number": 17, "competition": "liga_mx", "is_active": True,
                                         "status": "finished"})).inserted_id
    games = _games()
    games[1]["homeCompetitor"]["name"] = "Equipo Inexistente"
    fetch.return_value = games
    before = await _counts(fdb)

    res = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    assert res["written"] is False
    assert res["unmatched"] == [{"name_365": "Equipo Inexistente", "normalized": "Equipo Inexistente"}]

    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert exc.value.status_code == 422
    assert exc.value.detail["unmatched"] == [{"name_365": "Equipo Inexistente", "normalized": "Equipo Inexistente"}]
    assert await _counts(fdb) == before
    assert (await fdb.jornadas.find_one({"_id": j17}))["is_active"] is True


@pytest.mark.asyncio
async def test_conflicto_ext_id_en_otra_jornada(fdb, fetch):
    await _seed_teams(fdb)
    other = (await fdb.jornadas.insert_one({"week_number": 17, "competition": "liga_mx",
                                           "is_active": True})).inserted_id
    await fdb.matches.insert_one({"jornada_id": other, "ext_id_365": 4903192, "status": "finished"})
    before = await _counts(fdb)
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert exc.value.status_code == 422
    assert [c["ext_id_365"] for c in exc.value.detail["conflicts"]] == [4903192]
    assert await _counts(fdb) == before
    assert (await fdb.jornadas.find_one({"_id": other}))["is_active"] is True


@pytest.mark.asyncio
async def test_fase_procesada_409(fdb, fetch):
    await _seed_teams(fdb)
    await fdb.jornadas.insert_one({"competition": "liga_mx", "type": "liguilla", "phase": "semis",
                                   "season": "Apertura 2026", "processed": True})
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert exc.value.status_code == 409
    assert await fdb.matches.count_documents({}) == 0


@pytest.mark.asyncio
async def test_temporada_legacy_400(fdb, fetch):
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(season="Clausura 2026"), current_user=ADMIN)
    assert exc.value.status_code == 400
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_sin_partidos_de_la_fase_404(fdb, fetch):
    await _seed_teams(fdb)
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(stage_num=5, phase="final"), current_user=ADMIN)
    assert exc.value.status_code == 404
    assert await _counts(fdb) == (0, 0)


def test_validacion_rango_fechas():
    with pytest.raises(ValidationError):
        _req(desde=date(2026, 12, 6), hasta=date(2026, 12, 1))
    with pytest.raises(ValidationError):
        _req(desde=date(2026, 11, 1), hasta=date(2026, 12, 6))
    with pytest.raises(ValidationError):
        _req(season="   ")
    with pytest.raises(ValidationError):
        _req(stage_num=0)
    assert _req(season="  Apertura 2026 ").season == "Apertura 2026"


@pytest.mark.asyncio
async def test_http_sin_token_rechazado():
    import server
    transport = httpx.ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/admin/liguilla/load-phase", json={
            "season": "Apertura 2026", "stage_num": 4, "phase": "semis",
            "desde": "2026-12-01", "hasta": "2026-12-06", "dry_run": True})
    assert r.status_code in (401, 403)


@pytest.mark.asyncio
async def test_temporada_distinta_a_la_actual_400(fdb, fetch):
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(season="Clausura 2027"), current_user=ADMIN)
    assert exc.value.status_code == 400
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_mensaje_404(fdb, fetch):
    fetch.return_value = []
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert exc.value.detail == ("No se obtuvieron partidos de 365Scores para stageNum 4 en el rango "
                                "(sin datos o error de consulta)")


async def _jornada_sin_procesar_iniciada(db):
    jid = (await db.jornadas.insert_one({"week_number": 17, "competition": "liga_mx", "is_active": True,
                                        "status": "in_progress", "processed": False,
                                        "start_date": datetime(2026, 11, 20)})).inserted_id
    return jid


@pytest.mark.asyncio
async def test_desactivar_jornada_sin_procesar_bloquea(fdb, fetch):
    await _seed_teams(fdb)
    jid = await _jornada_sin_procesar_iniciada(fdb)
    res = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    assert res["deactivate"][0]["id"] == str(jid) and res["deactivate"][0]["blocking"] is True

    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert exc.value.status_code == 409
    assert [b["id"] for b in exc.value.detail["blocking"]] == [str(jid)]
    assert await _counts(fdb) == (1, 0)
    assert (await fdb.jornadas.find_one({"_id": jid}))["is_active"] is True


@pytest.mark.asyncio
async def test_bloqueo_por_partido_terminado(fdb, fetch):
    await _seed_teams(fdb)
    jid = (await fdb.jornadas.insert_one({"week_number": 17, "competition": "liga_mx", "is_active": True,
                                         "processed": False, "start_date": datetime(2027, 1, 1)})).inserted_id
    await fdb.matches.insert_one({"jornada_id": jid, "status": "finished"})
    res = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    assert res["deactivate"][0]["blocking"] is True and res["deactivate"][0]["forceable"] is False
    before = await _counts(fdb)
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(force_deactivate=True), current_user=ADMIN)
    assert exc.value.status_code == 409
    assert "procésalas primero" in exc.value.detail["message"]
    assert [b["id"] for b in exc.value.detail["blocking"]] == [str(jid)]
    assert await _counts(fdb) == before
    assert (await fdb.jornadas.find_one({"_id": jid}))["is_active"] is True


@pytest.mark.asyncio
async def test_force_deactivate_permite_desactivar(fdb, fetch):
    await _seed_teams(fdb)
    jid = await _jornada_sin_procesar_iniciada(fdb)
    dry = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    assert dry["deactivate"][0]["blocking"] is True and dry["deactivate"][0]["forceable"] is True
    res = await liguilla.load_liguilla_phase(_req(force_deactivate=True), current_user=ADMIN)
    assert res["written"] is True
    j = await fdb.jornadas.find_one({"_id": jid})
    assert j["is_active"] is False and j["status"] == "in_progress" and j["processed"] is False


@pytest.mark.asyncio
async def test_partidos_invalidos(fdb, fetch):
    await _seed_teams(fdb)
    games = _games()
    del games[0]["id"]
    del games[1]["startTime"]
    games[2]["startTime"] = "no-es-fecha"
    fetch.return_value = games
    res = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    assert res["invalid"] == [
        {"id": None, "reason": "sin id"},
        {"id": 4903193, "reason": "startTime ausente o inválido"},
        {"id": 4903194, "reason": "startTime ausente o inválido"},
    ]
    assert [m["ext_id_365"] for m in res["matches"]] == [4903195]
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert exc.value.status_code == 422 and len(exc.value.detail["invalid"]) == 3
    assert await _counts(fdb) == (0, 0)


@pytest.mark.asyncio
async def test_stale_matches_informativo(fdb, fetch):
    await _seed_teams(fdb)
    res = await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert res["stale_matches"] == []
    fetch.return_value = _games()[1:]
    res = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    stale_id = (await fdb.matches.find_one({"ext_id_365": 4903192}))["_id"]
    assert res["stale_matches"] == [{"id": str(stale_id), "ext_id_365": 4903192, "status": "scheduled"}]
    assert await fdb.matches.count_documents({}) == 4


@pytest.mark.asyncio
async def test_creacion_con_recordatorio(fdb, fetch):
    await _seed_teams(fdb)
    await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    j = await fdb.jornadas.find_one({"type": "liguilla"})
    assert j["notified_reminder"] is False and j["reminder_hours"] == 2
    assert j["sin_castigos"] is False


@pytest.mark.asyncio
async def test_partido_terminado_no_se_modifica(fdb, fetch):
    await _seed_teams(fdb)
    await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    await fdb.matches.update_one({"ext_id_365": 4903192},
                                 {"$set": {"status": "finished", "home_score": 2, "away_score": 1}})
    games = _games()
    games[0]["startTime"] = "2026-12-03T20:30:00+00:00"
    fetch.return_value = games
    res = await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert {m["ext_id_365"]: m["action"] for m in res["matches"]}[4903192] == "unchanged"
    m = await fdb.matches.find_one({"ext_id_365": 4903192})
    assert m["start_at"] == datetime(2026, 12, 2, 14, 0)
    assert (m["status"], m["home_score"], m["away_score"]) == ("finished", 2, 1)


@pytest.mark.asyncio
async def test_llaves_incompletas(fdb, fetch):
    await _seed_teams(fdb)
    fetch.return_value = [g for g in _games() if g["legNum"] == 1]
    res = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    assert res["incomplete_ties"] == [
        {"teams": ["Cruz Azul", "Toluca"], "games": 1},
        {"teams": ["Guadalajara", "Monterrey"], "games": 1},
    ]
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert exc.value.status_code == 422 and len(exc.value.detail["incomplete_ties"]) == 2
    assert await _counts(fdb) == (0, 0)


@pytest.mark.asyncio
async def test_llaves_completas_sin_incompletas(fdb, fetch):
    await _seed_teams(fdb)
    res = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    assert res["incomplete_ties"] == []


def _with_result(games, index, group, home=2, away=1):
    games[index]["statusGroup"] = group
    games[index]["homeCompetitor"]["score"] = home
    games[index]["awayCompetitor"]["score"] = away
    return games


def _after_ida(monkeypatch):
    monkeypatch.setattr(liguilla, "_kickoff_now", lambda: datetime(2026, 12, 4))
    games = _with_result(_games(), 0, 4, 2, 1)
    return _with_result(games, 1, 4, 0, 0)


@pytest.mark.asyncio
async def test_ida_jugada_entra_cerrada_con_marcador(fdb, fetch, monkeypatch):
    await _seed_teams(fdb)
    fetch.return_value = _after_ida(monkeypatch)
    res = await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert res["written"] is True
    ida = await fdb.matches.find_one({"ext_id_365": 4903192})
    assert (ida["status"], ida["home_score"], ida["away_score"], ida["closed_on_load"]) == ("finished", 2, 1, True)
    vuelta = await fdb.matches.find_one({"ext_id_365": 4903194})
    assert (vuelta["status"], vuelta["home_score"]) == ("scheduled", None)
    assert "closed_on_load" not in vuelta
    assert (await fdb.jornadas.find_one({"type": "liguilla"}))["sin_castigos"] is True
    # Recargar conserva la marca.
    again = await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert again["jornada"]["sin_castigos"] is True


@pytest.mark.asyncio
async def test_en_vivo_entra_cerrado(fdb, fetch):
    await _seed_teams(fdb)
    fetch.return_value = _with_result(_games(), 0, 3, 1, 0)
    await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    m = await fdb.matches.find_one({"ext_id_365": 4903192})
    assert (m["status"], m["home_score"], m["closed_on_load"]) == ("live", 1, True)


@pytest.mark.asyncio
async def test_hora_pasada_sin_resultado_bloquea(fdb, fetch, monkeypatch):
    await _seed_teams(fdb)
    monkeypatch.setattr(liguilla, "_kickoff_now", lambda: datetime(2026, 12, 4))
    res = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    assert [i["id"] for i in res["invalid"]] == [4903192, 4903193]
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert exc.value.status_code == 422
    assert await _counts(fdb) == (0, 0)


@pytest.mark.asyncio
async def test_terminado_sin_marcador_bloquea(fdb, fetch):
    await _seed_teams(fdb)
    fetch.return_value = _with_result(_games(), 0, 4, -1, -1)
    res = await liguilla.load_liguilla_phase(_req(dry_run=True), current_user=ADMIN)
    assert [i["id"] for i in res["invalid"]] == [4903192]


@pytest.mark.asyncio
async def test_fase_nueva_ya_jugada_completa_bloquea(fdb, fetch):
    await _seed_teams(fdb)
    games = _games()
    for i in range(4):
        _with_result(games, i, 4)
    fetch.return_value = games
    with pytest.raises(HTTPException) as exc:
        await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert exc.value.status_code == 422
    assert await _counts(fdb) == (0, 0)


@pytest.mark.asyncio
async def test_recarga_cierra_partido_ya_cargado(fdb, fetch, monkeypatch):
    await _seed_teams(fdb)
    await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    fetch.return_value = _after_ida(monkeypatch)
    res = await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert {m["ext_id_365"]: m["action"] for m in res["matches"]}[4903192] == "update"
    m = await fdb.matches.find_one({"ext_id_365": 4903192})
    assert (m["status"], m["home_score"], m["away_score"]) == ("finished", 2, 1)
    # Estuvo abierto a picks: sigue contando para el castigo.
    assert "closed_on_load" not in m


@pytest.mark.asyncio
async def test_recarga_no_reabre_partido_en_vivo(fdb, fetch):
    await _seed_teams(fdb)
    await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    await fdb.matches.update_one({"ext_id_365": 4903192}, {"$set": {"status": "live"}})
    games = _games()
    games[0]["startTime"] = "2026-12-03T20:30:00+00:00"
    fetch.return_value = games
    await liguilla.load_liguilla_phase(_req(), current_user=ADMIN)
    assert (await fdb.matches.find_one({"ext_id_365": 4903192}))["status"] == "live"


@pytest.mark.asyncio
async def test_cierre_no_castiga_partidos_cargados_ya_jugados(monkeypatch):
    import scoring_penalties

    fake = AsyncMongoMockClient()["fucho_test"]
    monkeypatch.setattr(scoring_penalties, "db", fake)
    user_id = (await fake.users.insert_one({"total_points": 0})).inserted_id
    jornada = {"_id": "j", "competition": "liga_mx", "week_number": 19,
               "start_date": datetime(2026, 1, 1)}
    matches = [{"status": "finished", "closed_on_load": True},
               {"status": "finished", "closed_on_load": True},
               {"status": "finished"}, {"status": "finished"}]
    await scoring_penalties.apply_jornada_close_adjustments(jornada, matches)
    log = await fake.points_log.find_one({"user_id": user_id, "source": "QUINIELA_PENALIZACION"})
    assert (log["points"], log["matches_sin_pick"]) == (-2, 2)
