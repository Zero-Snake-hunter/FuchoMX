"""Segunda revisión de marcadores terminados y estadísticas de quien cambió de equipo."""
from datetime import datetime, timedelta

import pytest
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient

import config
import jornada_processor
import quiniela_points
import score_recheck
from services import liga_mx_stats_service as stats

KICKOFF = datetime(2027, 1, 11, 2, 0)


@pytest.fixture
def rdb(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    for mod in (score_recheck, jornada_processor, quiniela_points):
        monkeypatch.setattr(mod, "db", db)
    return db


async def _setup(db, monkeypatch, feed=(2, 1), processed=True, season=None, **match):
    jid = (await db.jornadas.insert_one({"competition": "liga_mx", "season": season or config.CURRENT_SEASON,
                                         "processed": processed, "week_number": 1})).inserted_id
    mid = (await db.matches.insert_one({"jornada_id": jid, "status": "finished", "ext_id_365": 9, "start_at": KICKOFF,
                                        "home_score": 1, "away_score": 1, **match})).inserted_id
    users = {}
    for name, pick, points in (("local", "HOME", 0), ("empate", "DRAW", 3), ("visita", "AWAY", 0)):
        uid = (await db.users.insert_one({"total_points": 10 + points})).inserted_id
        await db.quiniela_selections.insert_one({"user_id": uid, "jornada_id": jid, "match_id": mid, "selection": pick})
        if points and processed:
            await db.points_log.insert_one({"user_id": uid, "jornada_id": jid, "source": "QUINIELA", "points": points})
        users[name] = uid
    calls = []

    async def fetch(*_a, **_k):
        calls.append(1)
        return [{"id": 9, "statusGroup": 4, "homeCompetitor": {"score": feed[0]}, "awayCompetitor": {"score": feed[1]}}] if feed else []
    monkeypatch.setattr(score_recheck, "_fetch_365scores", fetch)
    return jid, mid, users, calls


async def _totals(db, users):
    return {n: (await db.users.find_one({"_id": u}))["total_points"] for n, u in users.items()}


@pytest.mark.asyncio
async def test_corrige_marcador_y_puntos_una_sola_vez(rdb, monkeypatch):
    jid, mid, users, calls = await _setup(rdb, monkeypatch)
    now = KICKOFF + timedelta(hours=3)
    assert await score_recheck.recheck_scores(now - timedelta(minutes=1)) == [] and calls == []  # aún no toca
    assert await score_recheck.recheck_scores(now) == [mid]
    m = await rdb.matches.find_one({"_id": mid})
    assert (m["home_score"], m["away_score"], m["points_pending"]) == (2, 1, False)
    assert await _totals(rdb, users) == {"local": 13, "empate": 10, "visita": 10}
    assert (await rdb.jornadas.find_one({"_id": jid}))["once_recheck_at"]
    await score_recheck.recheck_scores(now)
    assert len(calls) == 1                                                                        # no consulta de más
    for h in (8, 26, 40):
        assert await score_recheck.recheck_scores(KICKOFF + timedelta(hours=h)) == []
    assert len(calls) == 3
    assert await _totals(rdb, users) == {"local": 13, "empate": 10, "visita": 10}


@pytest.mark.asyncio
async def test_sin_procesar_solo_corrige_el_marcador(rdb, monkeypatch):
    _, mid, users, _ = await _setup(rdb, monkeypatch, processed=False)
    before = await _totals(rdb, users)
    assert await score_recheck.recheck_scores(KICKOFF + timedelta(hours=3)) == [mid]
    assert await _totals(rdb, users) == before and await rdb.points_log.count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"score_manual": True}, {"season": "Apertura 2026"}])
async def test_no_toca_lo_manual_ni_temporadas_cerradas(rdb, monkeypatch, extra):
    monkeypatch.setattr(config, "CURRENT_SEASON", "Clausura 2027")
    _, mid, users, _ = await _setup(rdb, monkeypatch, **extra)
    assert await score_recheck.recheck_scores(KICKOFF + timedelta(hours=3)) == []
    assert (await rdb.matches.find_one({"_id": mid}))["home_score"] == 1


@pytest.mark.asyncio
async def test_si_la_fuente_no_responde_se_reintenta(rdb, monkeypatch):
    _, mid, _, _ = await _setup(rdb, monkeypatch, feed=None)
    await score_recheck.recheck_scores(KICKOFF + timedelta(hours=3))
    assert "score_checks" not in await rdb.matches.find_one({"_id": mid})


@pytest.mark.asyncio
async def test_retoma_una_correccion_a_medias(rdb, monkeypatch):
    _, mid, users, _ = await _setup(rdb, monkeypatch, home_score=2, points_pending=True, score_checks=3)
    await score_recheck.recheck_scores(KICKOFF + timedelta(hours=30))
    assert await _totals(rdb, users) == {"local": 13, "empate": 10, "visita": 10}
    assert (await rdb.matches.find_one({"_id": mid}))["points_pending"] is False


@pytest.mark.asyncio
async def test_las_stats_siguen_a_quien_cambio_de_equipo(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    home, away, other = ObjectId(), ObjectId(), ObjectId()
    pid = (await db.players.insert_one({"name": "Denzell García", "player_365_id": 77, "team_id": other,
                                        "position": "DEF", "in_squad": True})).inserted_id
    game = {"game": {
        "homeCompetitor": {"id": 1, "name": "A", "score": 0, "lineups": {"members": [
            {"id": 77, "status": 1, "stats": [{"type": 30, "value": "90"}]}]}},
        "awayCompetitor": {"id": 2, "name": "B", "score": 0, "lineups": {"members": []}},
        "members": [{"id": 77, "name": "Denzell García"}], "events": []}}

    class Client:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False
        async def get(self, *_a, **_k):
            import json
            return type("R", (), {"status_code": 200, "content": json.dumps(game).encode()})()
    monkeypatch.setattr(stats.httpx, "AsyncClient", Client)
    match = {"_id": ObjectId(), "jornada_id": ObjectId(), "ext_id_365": 9, "home_team_id": home, "away_team_id": away}
    out = await stats.sync_match_stats_365(match, db)
    assert out["players_matched"] == 1 and out["players_unmatched"] == 0
    assert (await db.player_match_stats.find_one({}))["player_id"] == pid
