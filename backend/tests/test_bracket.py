from datetime import datetime

import pytest
from bson import ObjectId
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import config
from liguilla_bracket import build_rounds
from routers import liguilla

# Orden = posición en la tabla.
NAMES = ["Toluca", "Cruz Azul", "Monterrey", "Guadalajara", "Pachuca", "Club América", "León", "Atlas"]


@pytest.fixture
def fdb(monkeypatch):
    fake = AsyncMongoMockClient()["fucho_test"]
    monkeypatch.setattr("routers.liguilla.db", fake)
    monkeypatch.setattr(config, "CURRENT_SEASON", "Apertura 2026")
    monkeypatch.setattr(liguilla, "_kickoff_now", lambda: datetime(2026, 12, 5))

    async def competition():
        return "liga_mx"

    async def standings(_competition):
        out = []
        for i, name in enumerate(NAMES):
            team = await fake.teams.find_one({"name": name})
            out.append({"id": str(team["_id"]), "name": name, "short_name": name[:3].upper(),
                        "shield_url": "", "position": i + 1})
        return out

    monkeypatch.setattr(liguilla, "get_active_competition", competition)
    monkeypatch.setattr(liguilla, "compute_standings", standings)
    return fake


async def _seed(db):
    return {n: (await db.teams.insert_one({"name": n, "competition": "liga_mx"})).inserted_id for n in NAMES}


async def _phase(db, ids, phase, rows, season="Apertura 2026"):
    jid = (await db.jornadas.insert_one({"competition": "liga_mx", "type": "liguilla",
                                         "phase": phase, "season": season})).inserted_id
    for leg, home, hs, as_, away in rows:
        await db.matches.insert_one({
            "jornada_id": jid, "leg": leg, "home_team_id": ids[home], "away_team_id": ids[away],
            "home_score": hs, "away_score": as_, "status": "scheduled" if hs is None else "finished",
            "start_at": datetime(2026, 12, 3 if leg == "ida" else 6),
        })


SEMIS = [("ida", "Toluca", 2, 1, "Cruz Azul"), ("vuelta", "Cruz Azul", None, None, "Toluca"),
         ("ida", "Monterrey", 0, 0, "Guadalajara"), ("vuelta", "Guadalajara", None, None, "Monterrey")]


def _names(tie):
    return [t["name"] for t in tie["teams"]]


@pytest.mark.asyncio
async def test_apertura_cuartos_historicos_y_semis(fdb):
    ids = await _seed(fdb)
    await _phase(fdb, ids, "semis", SEMIS)
    data = await liguilla.get_liguilla_bracket(current_user=None)

    assert data["temporada"] == "Apertura 2026"
    assert data["status"] == "semifinales"
    assert data["predictions_open"] is False
    cuartos = data["rounds"]["cuartos"]
    assert [_names(t) for t in cuartos] == [
        ["Toluca", "Atlas"], ["Cruz Azul", "León"],
        ["Monterrey", "Club América"], ["Guadalajara", "Pachuca"],
    ]
    assert [t["aggregate"] for t in cuartos] == [[4, 2], [6, 2], [2, 0], [5, 3]]
    assert all(t["winner_id"] == t["teams"][0]["id"] for t in cuartos)
    left, right = data["rounds"]["semis"]
    assert _names(left) == ["Toluca", "Cruz Azul"] and left["aggregate"] == [2, 1]
    assert left["winner_id"] is None and right["winner_id"] is None
    assert data["rounds"]["final"] is None


@pytest.mark.asyncio
async def test_final_define_finalistas_y_campeon_manual(fdb):
    ids = await _seed(fdb)
    await _phase(fdb, ids, "semis", SEMIS)
    await _phase(fdb, ids, "final", [("ida", "Monterrey", 1, 1, "Cruz Azul"),
                                     ("vuelta", "Cruz Azul", 0, 0, "Monterrey")])
    data = await liguilla.get_liguilla_bracket(current_user=None)
    assert _names(data["rounds"]["final"]) == ["Cruz Azul", "Monterrey"]
    assert data["rounds"]["champion"] is None
    assert [t["decided_by"] for t in data["rounds"]["semis"]] == ["siguiente_fase"] * 2

    await fdb.liguilla_results.insert_one({"temporada": "Apertura 2026", "champion": "MON"})
    data = await liguilla.get_liguilla_bracket(current_user=None)
    assert data["rounds"]["champion"]["name"] == "Monterrey"
    assert data["status"] == "finalizado"


def test_empate_global_avanza_mejor_sembrado():
    teams = {str(i): {"id": str(i), "name": f"E{i}", "short_name": f"E{i}", "position": i} for i in (1, 8)}
    games = [{"leg": leg, "status": "finished", "home_team_id": h, "away_team_id": a,
              "home_score": 1, "away_score": 1} for leg, h, a in (("ida", "8", "1"), ("vuelta", "1", "8"))]
    tie = next(t for t in build_rounds({"cuartos": games}, teams)["cuartos"] if t)
    assert tie["winner_id"] == "1" and tie["decided_by"] == "posicion"


@pytest.mark.asyncio
async def test_temporada_anterior_no_se_mezcla(fdb):
    ids = await _seed(fdb)
    await _phase(fdb, ids, "semis", SEMIS, season="Clausura 2026")
    user = {"_id": ObjectId()}
    await fdb.bracket_predictions.insert_one({"user_id": user["_id"], "champion": "viejo"})
    data = await liguilla.get_liguilla_bracket(current_user=user)
    assert data["rounds"]["semis"] == [None, None]
    assert data["my_prediction"] is None


@pytest.mark.asyncio
async def test_predicciones_cerradas_una_vez_empezada(fdb):
    await _seed(fdb)
    with pytest.raises(HTTPException) as err:
        await liguilla.submit_bracket_prediction({"champion": "x"}, current_user={"_id": ObjectId()})
    assert err.value.status_code == 409


@pytest.mark.asyncio
async def test_prediccion_nueva_temporada_conserva_la_anterior(fdb, monkeypatch):
    await _seed(fdb)
    monkeypatch.setattr(config, "CURRENT_SEASON", "Clausura 2027")
    user = {"_id": ObjectId()}
    await fdb.bracket_predictions.insert_one({"user_id": user["_id"], "champion": "viejo"})
    await liguilla.submit_bracket_prediction({"champion": "nuevo"}, current_user=user)
    saved = await fdb.bracket_predictions.find({"user_id": user["_id"]}).to_list(5)
    assert sorted(p["champion"] for p in saved) == ["nuevo", "viejo"]
    data = await liguilla.get_liguilla_bracket(current_user=user)
    assert data["my_prediction"]["champion"] == "nuevo" and data["predictions_open"] is True
