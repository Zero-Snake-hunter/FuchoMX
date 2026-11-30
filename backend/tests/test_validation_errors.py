import httpx
import pytest


async def _post(path, json):
    import server
    transport = httpx.ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        return await c.post(path, json=json)


@pytest.mark.asyncio
async def test_422_no_devuelve_el_cuerpo_enviado():
    r = await _post("/api/auth/register", {
        "email": "no-es-correo", "password": "contrasena-secreta", "display_name": "ab",
    })
    assert r.status_code == 422
    assert "contrasena-secreta" not in r.text
    for err in r.json()["detail"]:
        assert set(err) == {"type", "loc", "msg"}


@pytest.mark.asyncio
async def test_422_conserva_loc_para_el_frontend():
    r = await _post("/api/auth/register", {
        "email": "x@ejemplo.mx", "password": "123", "display_name": "Valido",
    })
    assert r.status_code == 422
    locs = [err["loc"] for err in r.json()["detail"]]
    assert ["body", "password"] in locs


@pytest.mark.asyncio
async def test_422_por_campo_de_rol_no_devuelve_el_cuerpo():
    r = await _post("/api/auth/register", {
        "email": "x@ejemplo.mx", "password": "contrasena-secreta", "display_name": "Valido", "role": "admin",
    })
    assert r.status_code == 422
    assert "contrasena-secreta" not in r.text
