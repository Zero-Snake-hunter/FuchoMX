import pytest
from mongomock_motor import AsyncMongoMockClient

from seasons import jornada_season, season_query

FIXTURES = [
    {"name": "regular_sin_season", "type": None},
    {"name": "liguilla_sin_season", "type": "liguilla", "phase": "semis"},
    {"name": "liguilla_apertura", "type": "liguilla", "phase": "semis", "season": "Apertura 2026"},
    {"name": "regular_clausura", "season": "Clausura 2026"},
    {"name": "liguilla_none", "type": "liguilla", "phase": "semis", "season": None},
    {"name": "liguilla_vacia", "type": "liguilla", "phase": "semis", "season": ""},
]


async def _seed():
    db = AsyncMongoMockClient()["t"]
    docs = []
    for f in FIXTURES:
        d = {k: v for k, v in f.items() if not (k == "type" and v is None)}
        docs.append(d)
    await db.jornadas.insert_many([dict(d) for d in docs])
    return db, docs


@pytest.mark.asyncio
@pytest.mark.parametrize("season", ["Apertura 2026", "Clausura 2026", "Apertura 2027"])
async def test_season_query_equivale_a_jornada_season(season):
    db, docs = await _seed()
    got = {d["name"] async for d in db.jornadas.find(season_query(season))}
    expected = {d["name"] for d in docs if jornada_season(d) == season}
    assert got == expected


@pytest.mark.asyncio
async def test_default_regular_no_depende_de_current_season(monkeypatch):
    monkeypatch.setattr("config.CURRENT_SEASON", "Clausura 2027")
    db = AsyncMongoMockClient()["t"]
    await db.jornadas.insert_one({"name": "reg"})
    assert jornada_season({}) == "Apertura 2026"
    assert await db.jornadas.count_documents(season_query("Clausura 2027")) == 0
    assert await db.jornadas.count_documents(season_query("Apertura 2026")) == 1


def test_jornada_season_defaults():
    assert jornada_season({"type": "liguilla"}) == "Clausura 2026"
    assert jornada_season({}) == "Apertura 2026"
    assert jornada_season({"type": "liguilla", "season": "Apertura 2026"}) == "Apertura 2026"


@pytest.mark.asyncio
async def test_season_query_se_combina_con_otras_claves():
    db, _ = await _seed()
    q = {"type": "liguilla", "phase": "semis", **season_query("Clausura 2026")}
    got = {d["name"] async for d in db.jornadas.find(q)}
    assert got == {"liguilla_sin_season", "liguilla_none", "liguilla_vacia"}
    q2 = {"$and": [{"type": "liguilla", "phase": "semis"}, season_query("Apertura 2026")]}
    got2 = {d["name"] async for d in db.jornadas.find(q2)}
    assert got2 == {"liguilla_apertura"}
