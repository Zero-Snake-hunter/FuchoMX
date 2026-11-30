import importlib
import pkgutil

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

import routers
from config import ADMIN_EMAIL
from dependencies import get_admin_user


@pytest.mark.asyncio
async def test_email_de_admin_sin_rol_no_da_acceso():
    with pytest.raises(HTTPException) as exc:
        await get_admin_user({"email": ADMIN_EMAIL})
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_rol_admin_da_acceso():
    user = {"email": "otro@ejemplo.mx", "role": "admin"}
    assert await get_admin_user(user) is user


@pytest.mark.asyncio
async def test_otro_rol_no_da_acceso():
    with pytest.raises(HTTPException) as exc:
        await get_admin_user({"email": "x@ejemplo.mx", "role": "user"})
    assert exc.value.status_code == 403


def test_todas_las_rutas_admin_exigen_get_admin_user():
    sin_guardia = []
    for info in pkgutil.iter_modules(routers.__path__):
        mod = importlib.import_module(f"routers.{info.name}")
        router = getattr(mod, "router", None)
        if router is None:
            continue
        for route in router.routes:
            if isinstance(route, APIRoute) and route.path.startswith("/admin"):
                calls = {d.call for d in route.dependant.dependencies}
                if get_admin_user not in calls:
                    sin_guardia.append(f"{mod.__name__} {route.path}")
    assert sin_guardia == []


def test_admin_email_solo_se_usa_para_enmascarar_nombres():
    from pathlib import Path

    permitidos = {"fantasy.py", "leagues.py", "quiniela.py"}
    carpeta = Path(__file__).resolve().parent.parent / "routers"
    usan = {p.name for p in carpeta.glob("*.py") if "ADMIN_EMAIL" in p.read_text(encoding="utf-8")}
    assert usan <= permitidos
