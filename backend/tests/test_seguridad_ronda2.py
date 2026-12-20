"""Seguridad ronda 2: token de recuperación con hash, sesiones anuladas al cambiar la clave,
límite por IP, CORS acotado y picks de rivales ocultos."""
import re
from datetime import datetime, timedelta

import jwt
import pytest
from bson import ObjectId

import config
from auth_utils import create_access_token

EMAIL = "persona@ejemplo.mx"
PASSWORD = "correcta1"


async def _register(client):
    r = await client.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD, "display_name": "Persona"})
    assert r.status_code == 200
    return r.json()["access_token"]


@pytest.mark.asyncio
async def test_token_de_recuperacion_se_guarda_con_hash(auth_client, mock_db, sent_emails):
    await _register(auth_client)
    await auth_client.post("/api/auth/recover-password", json={"email": EMAIL})
    token = re.search(r"token=([\w-]+)", sent_emails.call_args[0][0]["html"]).group(1)
    user = await mock_db.users.find_one({"email": EMAIL})
    assert "password_reset_token" not in user
    assert user["password_reset_token_hash"] != token and len(user["password_reset_token_hash"]) == 64
    ok = await auth_client.post("/api/auth/reset-password", json={"token": token, "new_password": "nueva1234"})
    assert ok.status_code == 200
    again = await auth_client.post("/api/auth/reset-password", json={"token": token, "new_password": "otra12345"})
    assert again.status_code == 400                              # un token sirve una sola vez


def _token(uid, iat_ago: int) -> str:
    import time
    return jwt.encode({"sub": str(uid), "iat": int(time.time()) - iat_ago, "exp": datetime.utcnow() + timedelta(days=1)},
                      config.SECRET_KEY, algorithm=config.ALGORITHM)


@pytest.mark.asyncio
async def test_cambiar_la_clave_anula_las_sesiones_anteriores(auth_client, mock_db):
    await _register(auth_client)
    uid = (await mock_db.users.find_one({"email": EMAIL}))["_id"]
    viejo, nuevo = _token(uid, 120), _token(uid, 0)
    assert (await auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {viejo}"})).status_code == 200
    await mock_db.users.update_one({"_id": uid}, {"$set": {"password_changed_at": datetime.utcnow() - timedelta(seconds=60)}})
    assert (await auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {viejo}"})).status_code == 401
    assert (await auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {nuevo}"})).status_code == 200


def test_el_token_dura_7_dias_y_trae_iat():
    payload = jwt.decode(create_access_token({"sub": "x"}), config.SECRET_KEY, algorithms=[config.ALGORITHM])
    assert "iat" in payload
    assert config.ACCESS_TOKEN_EXPIRE_MINUTES == 60 * 24 * 7


@pytest.mark.asyncio
async def test_registro_limitado_por_ip(auth_client):
    for i in range(10):
        r = await auth_client.post("/api/auth/register", json={
            "email": f"u{i}@ejemplo.mx", "password": PASSWORD, "display_name": f"Usuario{i}"})
        assert r.status_code == 200
    r = await auth_client.post("/api/auth/register", json={"email": "u99@ejemplo.mx", "password": PASSWORD, "display_name": "Usuario99"})
    assert r.status_code == 429


def test_cors_solo_acepta_el_proyecto_propio_en_pages_dev():
    rx = re.compile(config.CORS_PAGES_REGEX)
    assert rx.fullmatch("https://fuchomx.pages.dev")
    assert rx.fullmatch("https://abc123.fuchomx.pages.dev")
    assert not rx.fullmatch("https://atacante.pages.dev")
    assert not rx.fullmatch("https://fuchomx.pages.dev.malo.com")
    assert not rx.fullmatch("https://malofuchomx.pages.dev")


@pytest.mark.asyncio
async def test_resultados_de_liga_no_muestran_picks_de_rivales(monkeypatch):
    from mongomock_motor import AsyncMongoMockClient
    from routers import leagues
    fdb = AsyncMongoMockClient()["fucho_liga"]
    monkeypatch.setattr(leagues, "db", fdb)
    me, rival, liga, jid, mid = ObjectId(), ObjectId(), ObjectId(), ObjectId(), ObjectId()
    h, a = ObjectId(), ObjectId()
    await fdb.users.insert_many([{"_id": me, "display_name": "Yo"}, {"_id": rival, "display_name": "Rival"}])
    await fdb.teams.insert_many([{"_id": h, "short_name": "AAA"}, {"_id": a, "short_name": "BBB"}])
    await fdb.jornadas.insert_one({"_id": jid, "week_number": 1, "status": "finished"})
    await fdb.matches.insert_one({"_id": mid, "jornada_id": jid, "home_team_id": h, "away_team_id": a,
                                  "home_score": 2, "away_score": 0, "status": "finished"})
    await fdb.league_members.insert_many([{"league_id": liga, "user_id": me}, {"league_id": liga, "user_id": rival}])
    await fdb.quiniela_selections.insert_many([
        {"user_id": me, "match_id": mid, "jornada_id": jid, "selection": "HOME"},
        {"user_id": rival, "match_id": mid, "jornada_id": jid, "selection": "AWAY"}])
    out = await leagues.get_league_results(str(liga), str(jid), current_user={"_id": me})
    preds = {p["user_id"]: p for p in out["results"][0]["predictions"]}
    assert preds[str(me)]["selection"] == "HOME" and preds[str(me)]["is_correct"] is True
    assert preds[str(rival)]["selection"] is None and preds[str(rival)]["is_correct"] is None
    assert out["user_points"][str(me)]["points"] == 1 and out["user_points"][str(rival)]["points"] == 0
