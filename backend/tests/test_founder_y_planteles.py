"""Logro Canterano Fundador 2026 y sincronización de planteles con 365Scores."""
from datetime import datetime, timedelta

import pytest
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient

import founder_badge
import roster_sync
from services import roster_365_service as svc


@pytest.fixture
def fdb(monkeypatch):
    db = AsyncMongoMockClient()["t"]
    for mod in (founder_badge, roster_sync):
        monkeypatch.setattr(mod, "db", db)
    import achievements
    monkeypatch.setattr(achievements, "db", db)
    return db


# ── Canterano Fundador 2026 ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_solo_activos_reciben_el_logro_y_una_sola_vez(fdb):
    quiniela, once, fantasma = ObjectId(), ObjectId(), ObjectId()
    team = ObjectId()
    await fdb.fantasy_teams.insert_one({"_id": team, "user_id": once})
    await fdb.quiniela_selections.insert_one({"user_id": quiniela, "match_id": ObjectId()})
    await fdb.fantasy_lineups.insert_one({"fantasy_team_id": team, "jornada_id": ObjectId()})
    await fdb.users.insert_one({"_id": fantasma})
    now = datetime(2026, 12, 19)
    assert (await founder_badge.award_founders(dry_run=True, now=now))["would_award"] == 2
    assert await fdb.user_achievements.count_documents({}) == 0          # el simulacro no escribe
    assert (await founder_badge.award_founders(now=now))["awarded"] == 2
    assert (await founder_badge.award_founders(now=now))["awarded"] == 0  # idempotente
    got = {a["user_id"] for a in await fdb.user_achievements.find({"achievement_id": "founder_2026"}).to_list(10)}
    assert got == {quiniela, once}


@pytest.mark.asyncio
async def test_despues_del_corte_no_se_otorga_salvo_en_el_cambio_de_temporada(fdb):
    await fdb.quiniela_selections.insert_one({"user_id": ObjectId(), "match_id": ObjectId()})
    late = datetime(2026, 12, 20, 7, 0)
    assert (await founder_badge.award_founders(now=late))["awarded"] == 0
    assert (await founder_badge.award_founders(now=late, force=True))["awarded"] == 1


def test_el_logro_esta_en_el_catalogo():
    from achievements import ACHIEVEMENTS_BY_ID
    assert ACHIEVEMENTS_BY_ID["founder_2026"]["title"] == "Canterano Fundador 2026"


# ── Planteles ─────────────────────────────────────────────────────────────────

def test_normalize_squad_omite_a_quien_no_tiene_posicion():
    payload = {"squads": [{"athletes": [
        {"id": 1, "name": "Oscar Jimenez", "jerseyNum": 1, "position": {"id": 1, "name": "Portero"}},
        {"id": 2, "name": "Defensa X", "position": {"id": 2}},
        {"id": 3, "name": "Sin puesto", "position": {"id": 0}},
        {"id": 4, "name": "Sin posicion"},
    ]}]}
    out = svc.normalize_squad(payload)
    assert [(p["player_365_id"], p["position"]) for p in out] == [(1, "POR"), (2, "DEF")]


def _squad(n, extra=None):
    base = [{"player_365_id": 1000 + i, "name": f"Jugador Real {chr(65 + i)}", "position": "MED",
             "number": i + 1, "birthdate": None, "height": None} for i in range(n)]
    return base + (extra or [])


@pytest.mark.asyncio
async def test_plan_vincula_crea_revisa_y_marca_los_que_ya_no_estan(fdb):
    team = {"_id": ObjectId(), "short_name": "ATE", "name": "Atlante"}
    existing = [
        {"_id": ObjectId(), "name": "Jugador Real A", "number": 99, "position": "MED"},          # se vincula y cambia dorsal
        {"_id": ObjectId(), "name": "Portero Atlante 1", "number": 1, "position": "POR"},        # placeholder: ya no está
        {"_id": ObjectId(), "name": "Carlos Perez", "position": "DEL"},                          # parecido a uno nuevo
    ]
    squad = _squad(2, [{"player_365_id": 5, "name": "Carlos Perez Lopez", "position": "DEL", "number": 9,
                        "birthdate": None, "height": None}])
    plan = await roster_sync.plan_team(team, squad, existing)
    assert [x["player"] for x in plan["link"]] == ["Jugador Real A"]  # solo el nombre exacto se vincula solo
    assert plan["update"][0]["changes"]["number"] == {"from": 99, "to": 1}
    assert plan["missing"] == ["Portero Atlante 1"]
    assert [p["name"] for p in plan["create"]] == ["Jugador Real B"]
    assert plan["review"][0]["incoming"] == "Carlos Perez Lopez"


@pytest.mark.asyncio
async def test_sync_no_aplica_con_partido_en_juego_ni_con_plantel_incompleto(fdb, monkeypatch):
    await fdb.teams.insert_one({"short_name": "ATE", "name": "Atlante", "competition": "liga_mx"})

    async def fake_fetch(_cid):
        return _squad(20)
    monkeypatch.setattr(roster_sync, "fetch_squad", fake_fetch)
    jid = (await fdb.jornadas.insert_one({"is_active": True})).inserted_id
    await fdb.matches.insert_one({"jornada_id": jid, "status": "live", "start_at": datetime.utcnow()})
    assert "en juego" in (await roster_sync.sync_rosters(apply=True, only="ATE"))["error"]
    await fdb.jornadas.delete_many({})

    async def short_fetch(_cid):
        return _squad(3)
    monkeypatch.setattr(roster_sync, "fetch_squad", short_fetch)
    out = await roster_sync.sync_rosters(apply=True, only="ATE")
    assert out["teams"] == [] and "incompleto" in out["errors"][0]


@pytest.mark.asyncio
async def test_sync_aplica_sin_borrar_y_oculta_placeholders(fdb, monkeypatch):
    team_id = (await fdb.teams.insert_one({"short_name": "ATE", "name": "Atlante", "competition": "liga_mx"})).inserted_id
    ph = (await fdb.players.insert_one({"name": "Portero Atlante 1", "team_id": team_id, "position": "POR",
                                        "competition": "liga_mx"})).inserted_id
    real = (await fdb.players.insert_one({"name": "Jugador Real A", "team_id": team_id, "position": "MED",
                                          "number": 50, "competition": "liga_mx"})).inserted_id

    async def fake_fetch(_cid):
        return _squad(20)
    monkeypatch.setattr(roster_sync, "fetch_squad", fake_fetch)
    dry = await roster_sync.sync_rosters(apply=False, only="ATE")
    assert dry["applied"] is False and await fdb.players.count_documents({}) == 2   # dry-run no escribe
    await roster_sync.sync_rosters(apply=True, only="ATE")
    assert await fdb.players.count_documents({}) == 21                                  # 2 que había + 19 nuevos (nada se borra)
    assert (await fdb.players.find_one({"_id": ph}))["in_squad"] is False              # oculto, no borrado
    r = await fdb.players.find_one({"_id": real})
    assert r["player_365_id"] == 1000 and r["number"] == 1 and r["in_squad"] is True
    assert await fdb.players.count_documents({"in_squad": True, "competition": "liga_mx"}) == 20


@pytest.mark.asyncio
async def test_auto_sync_corre_a_diario_con_jornada_activa_y_espera_si_hay_partido(fdb, monkeypatch):
    await fdb.teams.insert_one({"short_name": "ATE", "name": "Atlante", "competition": "liga_mx"})
    calls = []

    async def fake_fetch(cid):
        calls.append(cid)
        return _squad(20)
    monkeypatch.setattr(roster_sync, "fetch_squad", fake_fetch)
    monkeypatch.setattr(roster_sync, "TEAM_365_TO_SHORT", {2087: "ATE"})
    now = datetime(2027, 1, 9, 1, 30)
    jid = (await fdb.jornadas.insert_one({"is_active": True})).inserted_id
    await fdb.matches.insert_one({"jornada_id": jid, "status": "scheduled", "start_at": now - timedelta(minutes=30)})
    assert await roster_sync.auto_sync_daily(now) is None and calls == []                      # en juego: espera
    await fdb.matches.update_one({}, {"$set": {"status": "finished"}})
    assert await roster_sync.auto_sync_daily(now) is not None and calls == [2087]             # jornada activa: corre
    assert await roster_sync.auto_sync_daily(now + timedelta(hours=23)) is None
    assert await roster_sync.auto_sync_daily(now + timedelta(hours=24)) is not None and len(calls) == 2


@pytest.mark.asyncio
async def test_auto_sync_reintenta_si_un_equipo_falla(fdb, monkeypatch):
    await fdb.teams.insert_one({"short_name": "ATE", "name": "Atlante", "competition": "liga_mx"})

    async def bad_fetch(_cid):
        return None
    monkeypatch.setattr(roster_sync, "fetch_squad", bad_fetch)
    monkeypatch.setattr(roster_sync, "TEAM_365_TO_SHORT", {2087: "ATE"})
    now = datetime(2026, 12, 21, 12, 0)
    await roster_sync.auto_sync_daily(now)
    assert "last_ok" not in await fdb.config.find_one({"_id": roster_sync.AUTO_KEY})
    assert await roster_sync.auto_sync_daily(now + timedelta(minutes=30)) is None   # aún no pasa 1 h
    assert await roster_sync.auto_sync_daily(now + timedelta(hours=1)) is not None


# ── Cambios de equipo ─────────────────────────────────────────────────────────

DENZELL = {"player_365_id": 77, "name": "Denzell García", "position": "DEF", "number": 4,
           "birthdate": None, "height": None}


async def _two_teams(fdb, monkeypatch, atl_extra, jua_extra):
    ids = {}
    for short in ("ATL", "JUA"):
        ids[short] = (await fdb.teams.insert_one({"short_name": short, "name": short, "competition": "liga_mx"})).inserted_id
    pid = (await fdb.players.insert_one({"name": "Denzell García", "player_365_id": 77, "team_id": ids["JUA"],
                                         "position": "MED", "number": 22, "in_squad": True,
                                         "competition": "liga_mx"})).inserted_id
    squads = {1: [{**p, "player_365_id": p["player_365_id"] + 5000, "name": "Atl " + p["name"]} for p in _squad(20)] + atl_extra,
              2: _squad(20) + jua_extra}

    async def fetch(cid):
        return squads[cid]
    monkeypatch.setattr(roster_sync, "fetch_squad", fetch)
    return ids, pid


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [{1: "ATL", 2: "JUA"}, {2: "JUA", 1: "ATL"}])
async def test_quien_cambia_de_equipo_conserva_su_ficha(fdb, monkeypatch, order):
    ids, pid = await _two_teams(fdb, monkeypatch, [DENZELL], [])
    monkeypatch.setattr(roster_sync, "TEAM_365_TO_SHORT", order)
    await roster_sync.sync_rosters(apply=True)
    docs = await fdb.players.find({"player_365_id": 77}).to_list(None)
    assert [d["_id"] for d in docs] == [pid]          # misma ficha, sin duplicado
    assert docs[0]["team_id"] == ids["ATL"] and docs[0]["in_squad"] is True
    assert docs[0]["number"] == 4 and docs[0]["position"] == "DEF"


@pytest.mark.asyncio
async def test_en_dos_planteles_o_sin_confirmar_no_se_mueve_ni_se_duplica(fdb, monkeypatch):
    ids, pid = await _two_teams(fdb, monkeypatch, [DENZELL], [DENZELL])
    monkeypatch.setattr(roster_sync, "TEAM_365_TO_SHORT", {1: "ATL", 2: "JUA"})
    out = await roster_sync.sync_rosters(apply=True)
    docs = await fdb.players.find({"player_365_id": 77}).to_list(None)
    assert len(docs) == 1 and docs[0]["team_id"] == ids["JUA"]
    assert out["details"]["ATL"]["review"][0]["reason"] == "aparece en dos planteles"


@pytest.mark.asyncio
async def test_la_posicion_no_cambia_con_la_jornada_ya_empezada(fdb, monkeypatch):
    ids, _ = await _two_teams(fdb, monkeypatch, [DENZELL], [])
    monkeypatch.setattr(roster_sync, "TEAM_365_TO_SHORT", {1: "ATL", 2: "JUA"})
    jid = (await fdb.jornadas.insert_one({"is_active": True})).inserted_id
    await fdb.matches.insert_one({"jornada_id": jid, "status": "finished"})
    await roster_sync.sync_rosters(apply=True)
    doc = await fdb.players.find_one({"player_365_id": 77})
    assert doc["team_id"] == ids["ATL"] and doc["position"] == "MED"


@pytest.mark.asyncio
async def test_no_vacia_un_plantel_si_la_fuente_se_ve_mal(fdb, monkeypatch):
    team = (await fdb.teams.insert_one({"short_name": "ATE", "name": "Atlante", "competition": "liga_mx"})).inserted_id
    await fdb.players.insert_many([{"name": f"Viejo {i}", "player_365_id": 9000 + i, "team_id": team, "position": "MED",
                                    "in_squad": True, "competition": "liga_mx"} for i in range(20)])

    async def other(_cid):
        return _squad(20)
    monkeypatch.setattr(roster_sync, "fetch_squad", other)
    out = await roster_sync.sync_rosters(apply=True, only="ATE")
    assert "sospechoso" in out["errors"][0]
    assert await fdb.players.count_documents({"in_squad": True}) == 20 == await fdb.players.count_documents({})
