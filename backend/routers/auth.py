import html
import logging
import hashlib
import secrets
from datetime import datetime, timedelta

import resend
from fastapi import APIRouter, Depends, HTTPException, Request, status

from achievements import award_achievement
from auth_utils import create_access_token, hash_password, verify_password
from config import RESEND_API_KEY, FRONTEND_URL
from database import db
from dependencies import get_current_user
import rate_limit
from scoring_penalties import apply_late_start
from models import (
    RecoverPasswordRequest,
    RegisterPushTokenRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserRegister,
    UserLogin,
    UserResponse,
    serialize_user,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth")


@router.post("/register", response_model=TokenResponse)
async def register(user_data: UserRegister, request: Request):
    await rate_limit.hit_and_check(
        f"register-ip:{rate_limit.client_ip(request)}", rate_limit.REGISTER_IP_MAX, rate_limit.REGISTER_IP_WINDOW_MINUTES)
    existing_user = await db.users.find_one({"email": user_data.email})
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El correo ya está registrado"
        )

    user_dict = {
        "email": user_data.email,
        "password_hash": hash_password(user_data.password),
        "display_name": user_data.display_name,
        "avatar_base64": None,
        "total_points": 0,
        "created_at": datetime.utcnow()
    }

    result = await db.users.insert_one(user_dict)
    user_dict["_id"] = result.inserted_id

    try:
        if await apply_late_start(result.inserted_id):
            user_dict = await db.users.find_one({"_id": result.inserted_id})
    except Exception as exc:
        logger.error(f"Late start error: {exc}")

    await award_achievement(result.inserted_id, "first_login")
    access_token = create_access_token({"sub": str(result.inserted_id)})
    logger.info(f"New user registered: {user_data.email}")

    return TokenResponse(
        access_token=access_token,
        user=serialize_user(user_dict)
    )


@router.post("/login", response_model=TokenResponse)
async def login(credentials: UserLogin, request: Request):
    await rate_limit.hit_and_check(
        f"login-ip:{rate_limit.client_ip(request)}", rate_limit.LOGIN_IP_MAX, rate_limit.LOGIN_WINDOW_MINUTES)
    rl_key = f"login:{credentials.email.lower()}"
    await rate_limit.hit_and_check(rl_key, rate_limit.LOGIN_MAX_FAILURES, rate_limit.LOGIN_WINDOW_MINUTES)

    user = await db.users.find_one({"email": credentials.email})
    if not user or not verify_password(credentials.password, user["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales inválidas"
        )

    await rate_limit.clear(rl_key)

    access_token = create_access_token({"sub": str(user["_id"])})

    # Veteran: 30 días en la app
    if user.get("created_at"):
        days = (datetime.utcnow() - user["created_at"]).days
        if days >= 30:
            await award_achievement(user["_id"], "veteran")

    logger.info(f"User logged in: {credentials.email}")

    return TokenResponse(
        access_token=access_token,
        user=serialize_user(user)
    )


@router.get("/me", response_model=UserResponse)
async def get_me(current_user: dict = Depends(get_current_user)):
    return serialize_user(current_user)


def _recovery_email_html(display_name: str, reset_link: str) -> str:
    safe_name = html.escape(display_name)
    return f"""
    <div style="background:#0a0a0a;padding:40px;font-family:sans-serif;max-width:480px;margin:0 auto;border-radius:8px">
      <h2 style="color:#E63946;margin:0 0 4px;font-size:20px;letter-spacing:1px">FUCHO MX</h2>
      <p style="color:#ffffff;font-size:18px;font-weight:bold;margin:0 0 16px">Recupera tu contraseña</p>
      <p style="color:#aaaaaa;font-size:14px;line-height:1.6;margin:0 0 24px">
        Hola {safe_name}, recibimos una solicitud para restablecer la contraseña de tu cuenta.
        Si no fuiste tú, ignora este correo.
      </p>
      <a href="{reset_link}"
         style="display:inline-block;background:#C02030;color:#ffffff;text-decoration:none;
                padding:14px 28px;border-radius:8px;font-weight:bold;font-size:15px">
        Restablecer contraseña
      </a>
      <p style="color:#555555;font-size:12px;margin:24px 0 0">
        Este enlace expira en 1 hora.<br>
        FuchoMX · Aguascalientes, México
      </p>
    </div>
    """


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@router.post("/recover-password")
async def recover_password(request: RecoverPasswordRequest, http_request: Request):
    await rate_limit.hit_and_check(
        f"recover-ip:{rate_limit.client_ip(http_request)}", 10, rate_limit.RECOVER_WINDOW_MINUTES)
    _response = {"message": "Si el correo existe, recibirás instrucciones para recuperar tu contraseña"}
    rl_key = f"recover:{request.email.lower()}"
    await rate_limit.hit_and_check(rl_key, rate_limit.RECOVER_MAX_REQUESTS, rate_limit.RECOVER_WINDOW_MINUTES)

    user = await db.users.find_one({"email": request.email})
    if not user:
        return _response

    token = secrets.token_urlsafe(32)
    expires = datetime.utcnow() + timedelta(hours=1)
    # En la base solo se guarda el hash del token: quien lea la colección no puede usarlo.
    await db.users.update_one(
        {"_id": user["_id"]},
        {"$set": {"password_reset_token_hash": _hash_token(token), "password_reset_expires": expires},
         "$unset": {"password_reset_token": ""}},
    )

    reset_link = f"{FRONTEND_URL}/reset-password?token={token}"
    try:
        resend.api_key = RESEND_API_KEY
        resend.Emails.send({
            "from": "noreply@distrito.digital",
            "to": request.email,
            "subject": "Recupera tu contraseña de FuchoMX",
            "html": _recovery_email_html(user["display_name"], reset_link),
        })
        logger.info(f"Password recovery email sent to: {request.email}")
    except Exception as exc:
        logger.error(f"Error sending recovery email to {request.email}: {exc}")

    return _response


@router.post("/reset-password")
async def reset_password(request: ResetPasswordRequest):
    user = await db.users.find_one({"password_reset_token_hash": _hash_token(request.token)})
    if not user:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Token inválido o expirado")
    if datetime.utcnow() > user.get("password_reset_expires", datetime.min):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Token inválido o expirado")

    await db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {"password_hash": hash_password(request.new_password), "password_changed_at": datetime.utcnow()},
            "$unset": {"password_reset_token": "", "password_reset_token_hash": "", "password_reset_expires": ""},
        },
    )
    # Quien recupera su cuenta no debe seguir bloqueado por fallos anteriores.
    await rate_limit.clear(f"login:{user['email'].lower()}")
    logger.info(f"Password reset successful for: {user['email']}")
    return {"message": "Contraseña actualizada correctamente"}


@router.post("/push-token")
async def register_push_token(
    request: RegisterPushTokenRequest,
    current_user: dict = Depends(get_current_user),
):
    token = request.token.strip()
    if not token.startswith("ExponentPushToken["):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Token de push inválido. Debe empezar con 'ExponentPushToken['",
        )
    await db.users.update_one(
        {"_id": current_user["_id"]},
        {"$addToSet": {"push_tokens": token}},
    )
    logger.info(f"Push token registrado para {current_user['email']}")
    return {"message": "Token registrado"}
