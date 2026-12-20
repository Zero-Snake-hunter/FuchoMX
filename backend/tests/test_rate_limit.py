import pytest

EMAIL = "victima@ejemplo.mx"
PASSWORD = "correcta1"


async def _register(client):
    r = await client.post("/api/auth/register", json={
        "email": EMAIL, "password": PASSWORD, "display_name": "Victima",
    })
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_login_bloquea_tras_5_fallos_aunque_la_clave_sea_correcta(auth_client):
    await _register(auth_client)
    for _ in range(5):
        r = await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": "mala"})
        assert r.status_code == 401
    r = await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 429


@pytest.mark.asyncio
async def test_login_exitoso_limpia_el_contador(auth_client, mock_db):
    await _register(auth_client)
    for _ in range(3):
        await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": "mala"})
    r = await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 200
    assert await mock_db.auth_rate_limits.count_documents({"key": f"login:{EMAIL}"}) == 0


@pytest.mark.asyncio
async def test_login_clave_ignora_mayusculas(auth_client):
    await _register(auth_client)
    for i in range(5):
        variante = EMAIL.upper() if i % 2 else EMAIL
        await auth_client.post("/api/auth/login", json={"email": variante, "password": "mala"})
    r = await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 429


@pytest.mark.asyncio
async def test_recover_maximo_3_por_hora_exista_o_no_el_correo(auth_client, sent_emails):
    for email in (EMAIL, "noexiste@ejemplo.mx"):
        for _ in range(3):
            r = await auth_client.post("/api/auth/recover-password", json={"email": email})
            assert r.status_code == 200
        r = await auth_client.post("/api/auth/recover-password", json={"email": email})
        assert r.status_code == 429


@pytest.mark.asyncio
async def test_login_4_fallos_aun_permite_la_clave_correcta(auth_client):
    await _register(auth_client)
    for _ in range(4):
        await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": "mala"})
    r = await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_intentos_bloqueados_no_alargan_el_bloqueo(auth_client, mock_db):
    await _register(auth_client)
    for _ in range(5):
        await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": "mala"})
    for _ in range(5):
        r = await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": "mala"})
        assert r.status_code == 429
    assert await mock_db.auth_rate_limits.count_documents({"key": f"login:{EMAIL}"}) == 5


@pytest.mark.asyncio
async def test_fallos_fuera_de_la_ventana_no_cuentan(auth_client, mock_db):
    from datetime import datetime, timedelta
    await _register(auth_client)
    viejo = datetime.utcnow() - timedelta(minutes=16)
    await mock_db.auth_rate_limits.insert_many(
        [{"key": f"login:{EMAIL}", "created_at": viejo} for _ in range(5)]
    )
    r = await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_rafaga_en_paralelo_de_recover_respeta_el_limite(auth_client, sent_emails, mock_db, monkeypatch):
    import asyncio

    # mongomock nunca cede el control al event loop, así que sin esto gather
    # correría en serie. Forzamos el intercalado en insert_one y count_documents.
    coleccion = type(mock_db.auth_rate_limits)
    for nombre in ("insert_one", "count_documents"):
        original = getattr(coleccion, nombre)

        def envuelto(self, *a, _orig=original, **kw):
            async def run():
                await asyncio.sleep(0)
                return await _orig(self, *a, **kw)
            return run()

        monkeypatch.setattr(coleccion, nombre, envuelto)

    rs = await asyncio.gather(*[
        auth_client.post("/api/auth/recover-password", json={"email": "rafaga@ejemplo.mx"})
        for _ in range(5)
    ])
    assert sum(r.status_code == 200 for r in rs) <= 3


@pytest.mark.asyncio
async def test_ensure_indexes_no_tumba_el_arranque(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    import rate_limit
    fake = MagicMock()
    fake.__getitem__.return_value.create_index = AsyncMock(side_effect=Exception("mongo caído"))
    monkeypatch.setattr(rate_limit, "db", fake)
    await rate_limit.ensure_indexes()  # no debe lanzar


@pytest.mark.asyncio
async def test_reset_de_password_quita_el_bloqueo_de_login(auth_client, mock_db, sent_emails):
    await _register(auth_client)
    for _ in range(5):
        await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": "mala"})
    r = await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 429

    await auth_client.post("/api/auth/recover-password", json={"email": EMAIL})
    import re
    reset_token = re.search(r"token=([\w-]+)", sent_emails.call_args[0][0]["html"]).group(1)
    r = await auth_client.post("/api/auth/reset-password", json={
        "token": reset_token, "new_password": "nueva123",
    })
    assert r.status_code == 200

    r = await auth_client.post("/api/auth/login", json={"email": EMAIL, "password": "nueva123"})
    assert r.status_code == 200
