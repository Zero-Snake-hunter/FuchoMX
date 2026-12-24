"""Seguridad ronda 3: IP real, correos, nombres, tamaños, cabeceras, alineaciones privadas y borrar cuenta."""
from datetime import datetime, timedelta

import httpx
import pytest
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient
from pydantic import ValidationError

EMAIL, PASSWORD = "persona@ejemplo.mx", "correcta1"


async def _register(client, email=EMAIL, name="Persona", headers=None, password=PASSWORD):
    return await client.post("/api/auth/register", headers=headers or {},
                             json={"email": email, "password": password, "display_name": name})


async def _login(client, password=PASSWORD, email=EMAIL, ip="1.1.1.1"):
    return await client.post("/api/auth/login", headers={"CF-Connecting-IP": ip},
                             json={"email": email, "password": password})


@pytest.mark.asyncio
async def test_falsificar_x_forwarded_for_no_salta_el_limite(auth_client):
    codes = [(await _register(auth_client, f"u{i}@ejemplo.mx", headers={
        "CF-Connecting-IP": "200.1.1.1", "X-Forwarded-For": f"10.0.0.{i}"})).status_code for i in range(12)]
    assert codes == [200] * 10 + [429] * 2


@pytest.mark.asyncio
async def test_fallar_a_proposito_no_bloquea_al_dueno(auth_client):
    await _register(auth_client)
    codes = [(await _login(auth_client, "mala", ip="6.6.6.6")).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    assert (await _login(auth_client, ip="1.1.1.1")).status_code == 200


@pytest.mark.asyncio
async def test_muchas_ip_contra_un_correo_tienen_tope(auth_client):
    codes = [(await _login(auth_client, "mala", "nadie@ejemplo.mx", ip=f"7.7.7.{i}")).status_code for i in range(51)]
    assert codes[-1] == 429 and set(codes[:50]) == {401}


@pytest.mark.asyncio
async def test_correo_con_mayusculas_es_la_misma_cuenta(auth_client, mock_db):
    assert (await _register(auth_client, "Ana@ejemplo.mx")).status_code == 200
    assert (await _register(auth_client, "ana@ejemplo.mx")).status_code == 400
    assert (await _login(auth_client, email="ANA@ejemplo.mx")).status_code == 200
    # cuenta anterior guardada con mayúsculas
    await mock_db.users.update_one({"email": "ana@ejemplo.mx"}, {"$set": {"email": "Ana@ejemplo.mx"}})
    assert (await _login(auth_client, email="ana@ejemplo.mx")).status_code == 200


@pytest.mark.asyncio
async def test_correo_inexistente_tambien_verifica_un_hash(auth_client, monkeypatch):
    from routers import auth
    calls = []
    monkeypatch.setattr(auth, "verify_password", lambda p, h: calls.append(h) or False)
    assert (await _login(auth_client, email="nadie@ejemplo.mx")).status_code == 401
    assert calls == [auth._DUMMY_HASH]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Staff FuchoMX", "fucho mx", "FUCH0MX", "Admin", "Súper FuchoMX", "ab\u202ecd"])
async def test_nombres_reservados(auth_client, name):
    assert (await _register(auth_client, name=name)).status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Fuchito", "Jorge Alba", "José ⚽", "El Padmin"])
async def test_nombres_normales(auth_client, name):
    assert (await _register(auth_client, name=name)).status_code == 200


@pytest.mark.asyncio
async def test_clave_de_mas_de_72_bytes_se_rechaza(auth_client):
    assert (await _register(auth_client, password="a" * 73)).status_code == 422
    assert (await _register(auth_client, password="a" * 72)).status_code == 200


def test_modelos_rechazan_textos_enormes_y_tipos_raros():
    from models import CreateLeagueRequest, FantasyTeamCreate, QuinielaSubmit
    for bad in (lambda: CreateLeagueRequest(name="A" * 41), lambda: FantasyTeamCreate(name="   "),
                lambda: QuinielaSubmit(jornada_id="x", selections=[{"match_id": ["a"], "selection": "HOME"}]),
                lambda: QuinielaSubmit(jornada_id="x", selections=[{"match_id": "a", "selection": {"$gt": ""}}])):
        with pytest.raises(ValidationError):
            bad()


@pytest.mark.asyncio
async def test_app_real_cabeceras_tamano_docs_e_ids(monkeypatch):
    import server
    from dependencies import get_current_user
    server.app.dependency_overrides[get_current_user] = lambda: {"_id": ObjectId()}
    try:
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            origin = {"Origin": "https://fucho.com.mx"}
            ok = await c.get("/api/ping", headers=origin)
            assert ok.headers["x-frame-options"] == "DENY" and "strict-transport-security" in ok.headers
            for path in ("/docs", "/redoc", "/openapi.json", "/api/fixtures/live", "/api/fixtures/today"):
                assert (await c.get(path)).status_code == 404

            big = await c.post("/api/auth/login", content=b"x" * 600_000, headers=origin)
            assert big.status_code == 413 and big.headers["access-control-allow-origin"] == origin["Origin"]

            async def chunks():
                for _ in range(10):
                    yield b"x" * 100_000
            assert (await c.post("/api/auth/login", content=chunks())).status_code == 413
            assert (await c.get("/api/leagues/no-es-id")).status_code == 400
    finally:
        server.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_alineaciones_solo_las_propias(monkeypatch):
    from routers import fantasy, leagues
    fdb = AsyncMongoMockClient()["once"]
    monkeypatch.setattr("once_ranking.db", fdb)
    for mod in (fantasy, leagues):
        monkeypatch.setattr(mod, "db", fdb)
    me, rival, jid, liga = ObjectId(), ObjectId(), ObjectId(), ObjectId()
    await fdb.private_leagues.insert_one({"_id": liga, "name": "L", "mode": "fantasy"})
    for uid, name in ((me, "Yo"), (rival, "Rival")):
        await fdb.users.insert_one({"_id": uid, "display_name": name})
        tid = (await fdb.fantasy_teams.insert_one({"user_id": uid, "name": name})).inserted_id
        await fdb.league_members.insert_one({"league_id": liga, "user_id": uid})
        await fdb.fantasy_points_log.insert_one({"user_id": uid, "fantasy_team_id": tid, "jornada_id": jid,
                                                 "total_points": 9, "players_breakdown": [{"player_name": "X"}]})

    def seen(out):
        return {r["user_id"]: (len(r["players_breakdown"]), r.get("total_points", r.get("jornada_points")))
                for r in out["rankings"]}
    anon = await fantasy.get_fantasy_jornada_rankings(str(jid), current_user=None)
    assert seen(anon) == {str(me): (0, 9), str(rival): (0, 9)}
    mine = {str(me): (1, 9), str(rival): (0, 9)}
    assert seen(await fantasy.get_fantasy_jornada_rankings(str(jid), current_user={"_id": me})) == mine
    assert seen(await leagues.get_league_jornada_rankings(str(liga), str(jid), current_user={"_id": me})) == mine


@pytest.mark.asyncio
async def test_borrar_cuenta(auth_client, mock_db):
    token = (await _register(auth_client)).json()["access_token"]
    auth = {"Authorization": f"Bearer {token}"}
    uid = (await mock_db.users.find_one({"email": EMAIL}))["_id"]
    other, compartida, sola = ObjectId(), ObjectId(), ObjectId()
    await mock_db.users.insert_one({"_id": other, "email": "otra@ejemplo.mx"})
    await mock_db.private_leagues.insert_many([{"_id": compartida, "owner_id": uid}, {"_id": sola, "owner_id": uid}])
    now = datetime.utcnow()
    await mock_db.league_members.insert_many([
        {"league_id": compartida, "user_id": uid, "joined_at": now - timedelta(days=2)},
        {"league_id": compartida, "user_id": other, "joined_at": now},
        {"league_id": sola, "user_id": uid, "joined_at": now}])
    for u in (uid, other):
        tid = (await mock_db.fantasy_teams.insert_one({"user_id": u})).inserted_id
        await mock_db.fantasy_lineups.insert_one({"fantasy_team_id": tid})
        for coll in ("quiniela_selections", "points_log", "fantasy_points_log", "season_archives", "user_achievements",
                     "user_streaks", "bracket_predictions"):
            await mock_db[coll].insert_one({"user_id": u})

    bad = await auth_client.post("/api/auth/delete-account", json={"password": "mala"}, headers=auth)
    assert bad.status_code == 400 and await mock_db.users.count_documents({"_id": uid}) == 1
    ok = await auth_client.post("/api/auth/delete-account", json={"password": PASSWORD}, headers=auth)
    assert ok.status_code == 200
    assert (await auth_client.get("/api/auth/me", headers=auth)).status_code == 401
    for coll in ("fantasy_teams", "quiniela_selections", "points_log", "fantasy_points_log", "season_archives",
                 "user_achievements", "user_streaks", "bracket_predictions", "league_members"):
        assert await mock_db[coll].count_documents({"user_id": uid}) == 0, coll
        assert await mock_db[coll].count_documents({"user_id": other}) == 1, coll   # lo ajeno no se toca
    assert await mock_db.fantasy_lineups.count_documents({}) == 1
    assert (await mock_db.private_leagues.find_one({"_id": compartida}))["owner_id"] == other
    assert await mock_db.private_leagues.count_documents({"_id": sola}) == 0


@pytest.mark.asyncio
async def test_admin_no_se_borra_desde_la_app(auth_client, mock_db):
    token = (await _register(auth_client)).json()["access_token"]
    await mock_db.users.update_one({"email": EMAIL}, {"$set": {"role": "admin"}})
    r = await auth_client.post("/api/auth/delete-account", json={"password": PASSWORD},
                               headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403 and await mock_db.users.count_documents({}) == 1


def test_cuenta_vieja_con_clave_de_mas_de_72_bytes_sigue_entrando():
    from auth_utils import hash_password, verify_password
    assert verify_password("a" * 90, hash_password("a" * 72))
    assert not verify_password("b" * 90, hash_password("a" * 72))


@pytest.mark.asyncio
async def test_sin_token_responde_403_y_token_malo_401():
    import server
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://test") as c:
        assert (await c.get("/api/auth/me")).status_code == 403
        assert (await c.get("/api/auth/me", headers={"Authorization": "Bearer x"})).status_code == 401
