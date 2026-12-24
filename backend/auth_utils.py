import time

import bcrypt
import jwt
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException, status

from config import SECRET_KEY, ALGORITHM, ACCESS_TOKEN_EXPIRE_MINUTES


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')


def verify_password(password: str, hashed: str) -> bool:
    # bcrypt 5 rechaza más de 72 bytes; antes los ignoraba. Se recorta para que las cuentas viejas sigan entrando.
    return bcrypt.checkpw(password.encode('utf-8')[:72], hashed.encode('utf-8'))


def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    now = datetime.utcnow()
    expire = now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire, "iat": int(time.time())})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token ha expirado"
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token inválido"
        )


def token_revoked(user: dict, payload: dict) -> bool:
    """Una contraseña cambiada anula todas las sesiones anteriores (token emitido antes del cambio)."""
    changed = user.get("password_changed_at")
    if not changed:
        return False
    iat = payload.get("iat")
    return iat is None or iat < int(changed.replace(tzinfo=timezone.utc).timestamp())
