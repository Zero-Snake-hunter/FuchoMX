import pytest

BASE = {"email": "nuevo@ejemplo.mx", "password": "secreto1", "display_name": "Nuevo"}


@pytest.mark.asyncio
@pytest.mark.parametrize("campo,valor", [("role", "admin"), ("is_admin", True), ("role", "user")])
async def test_register_rechaza_campos_de_rol(auth_client, mock_db, campo, valor):
    r = await auth_client.post("/api/auth/register", json={**BASE, campo: valor})
    assert r.status_code == 422
    assert await mock_db.users.find_one({"email": BASE["email"]}) is None


@pytest.mark.asyncio
async def test_register_normal_no_guarda_rol(auth_client, mock_db):
    r = await auth_client.post("/api/auth/register", json=BASE)
    assert r.status_code == 200
    user = await mock_db.users.find_one({"email": BASE["email"]})
    assert "role" not in user and "is_admin" not in user


@pytest.mark.asyncio
async def test_register_sigue_ignorando_otros_campos_extra(auth_client, mock_db):
    r = await auth_client.post("/api/auth/register", json={**BASE, "total_points": 999})
    assert r.status_code == 200
    user = await mock_db.users.find_one({"email": BASE["email"]})
    assert user["total_points"] == 0
