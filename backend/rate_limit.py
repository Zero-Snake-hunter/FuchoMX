"""Límite de intentos para endpoints de auth, persistido en MongoDB.

Cuenta por clave (p. ej. "login:<email>|<ip>").
"""
import logging
import re
from datetime import datetime, timedelta

from fastapi import HTTPException, status

from database import db

logger = logging.getLogger(__name__)

COLLECTION = "auth_rate_limits"
# Debe ser >= a la ventana más larga que se use (recover: 60 min).
TTL_SECONDS = 3600

# 5 fallos por correo Y conexión: quien falle a propósito con un correo ajeno solo
# se bloquea a sí mismo. El tope por correo, más alto, frena intentos desde muchas IP.
LOGIN_MAX_FAILURES = 5
LOGIN_EMAIL_MAX = 50
LOGIN_WINDOW_MINUTES = 15
RECOVER_MAX_REQUESTS = 3
RECOVER_WINDOW_MINUTES = 60
# Por IP (además de por correo): frena a quien prueba muchos correos desde un mismo lugar.
LOGIN_IP_MAX = 30
REGISTER_IP_MAX = 10
REGISTER_IP_WINDOW_MINUTES = 60


_warned_no_cf = False


def client_ip(request) -> str:
    """IP real del visitante. Cloudflare (delante de Render) escribe CF-Connecting-IP y
    el visitante no puede falsificarla; X-Forwarded-For sí, y solo queda de respaldo
    para no contar a todos como una misma IP si faltara la primera."""
    global _warned_no_cf
    ip = request.headers.get("cf-connecting-ip", "").strip()
    if ip:
        return ip[:64]
    if not _warned_no_cf:
        _warned_no_cf = True
        logger.warning("rate_limit: sin CF-Connecting-IP; el límite por IP usa X-Forwarded-For (falsificable)")
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


async def ensure_indexes() -> None:
    # Best-effort: un fallo aquí no debe tumbar el arranque de la app. Sin el
    # índice TTL el límite sigue funcionando; solo no se borran los registros.
    # Ojo: cambiar TTL_SECONDS con el índice ya creado requiere un `collMod`
    # manual en Atlas (si no, create_index falla con IndexOptionsConflict).
    try:
        await db[COLLECTION].create_index("created_at", expireAfterSeconds=TTL_SECONDS)
        await db[COLLECTION].create_index([("key", 1), ("created_at", 1)])
    except Exception:
        logger.exception("rate_limit: no se pudieron crear los índices")


async def hit_and_check(key: str, limit: int, window_minutes: int) -> None:
    """Registra este intento y lanza 429 si con él se supera el límite.

    Insertar antes de contar evita que peticiones en paralelo se cuelen todas
    por debajo del límite. Si se rechaza, se borra su propio registro para que
    los intentos bloqueados no alarguen el bloqueo.
    """
    result = await db[COLLECTION].insert_one({"key": key, "created_at": datetime.utcnow()})
    since = datetime.utcnow() - timedelta(minutes=window_minutes)
    count = await db[COLLECTION].count_documents({"key": key, "created_at": {"$gte": since}})
    if count > limit:
        await db[COLLECTION].delete_one({"_id": result.inserted_id})
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos. Espera unos minutos e inténtalo de nuevo.",
        )


async def clear(key: str) -> None:
    await db[COLLECTION].delete_many({"key": key})


async def clear_login(email: str) -> None:
    """Quita los fallos de login de un correo desde cualquier conexión."""
    await db[COLLECTION].delete_many({"key": {"$regex": "^login:" + re.escape(email.lower()) + r"(\||$)"}})
