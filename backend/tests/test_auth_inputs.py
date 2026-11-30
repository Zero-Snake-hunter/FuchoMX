import pytest

from routers.auth import _recovery_email_html

LINK = "https://fucho.com.mx/reset-password?token=abc"


def test_recovery_email_escapa_display_name():
    out = _recovery_email_html('<a href="https://evil.example">x</a>', LINK)
    assert '<a href="https://evil.example">' not in out
    assert "&lt;a href=&quot;https://evil.example&quot;&gt;" in out


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["ab", "x" * 21, "   ab   "])
async def test_register_rechaza_display_name_fuera_de_rango(auth_client, name):
    r = await auth_client.post("/api/auth/register", json={
        "email": "nombre@ejemplo.mx", "password": "secreto1", "display_name": name,
    })
    assert r.status_code == 422


def test_user_response_no_restringe_display_name():
    from datetime import datetime
    from models import UserResponse

    largo = "Nombre de usuario viejo muy largo"  # > 20 caracteres
    r = UserResponse(id="x", email="viejo@ejemplo.mx", display_name=largo,
                     avatar_base64=None, total_points=0, created_at=datetime.utcnow())
    assert r.display_name == largo


@pytest.mark.asyncio
async def test_register_guarda_display_name_recortado(auth_client, mock_db):
    r = await auth_client.post("/api/auth/register", json={
        "email": "ok@ejemplo.mx", "password": "secreto1", "display_name": "  Jorge  ",
    })
    assert r.status_code == 200
    user = await mock_db.users.find_one({"email": "ok@ejemplo.mx"})
    assert user["display_name"] == "Jorge"


@pytest.mark.asyncio
async def test_register_rechaza_password_menor_a_6(auth_client):
    r = await auth_client.post("/api/auth/register", json={
        "email": "corta@ejemplo.mx", "password": "12345", "display_name": "Pepe",
    })
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_register_acepta_password_de_6(auth_client):
    r = await auth_client.post("/api/auth/register", json={
        "email": "seis@ejemplo.mx", "password": "123456", "display_name": "Pepe",
    })
    assert r.status_code == 200
