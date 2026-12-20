"""Logro "Canterano Fundador 2026": reconocimiento a quien participó en la primera
temporada de FuchoMX.

"Activo" = el usuario envió al menos una quiniela o una alineación del Once. Quien se
registró y nunca jugó no lo recibe. Es idempotente (un logro por usuario) y se aplica
solo: una vez al arrancar tras el despliegue y otra justo antes del reinicio de puntos
del cambio de temporada, para incluir a quien jugó entre tanto. Solo existe para la
primera temporada: al cerrarse ya no se otorga a nadie nuevo.
"""
import logging
from datetime import datetime

from achievements import award_achievement
from database import db

logger = logging.getLogger(__name__)

FOUNDER_ID = "founder_2026"
from season_rollover import CLAUSURA_2027_START
FIRST_SEASON_ENDS = CLAUSURA_2027_START  # el logro es solo de la primera temporada


async def active_user_ids() -> set:
    quiniela = await db.quiniela_selections.distinct("user_id")
    lineups = await db.fantasy_lineups.distinct("fantasy_team_id")
    users = set(quiniela)
    if lineups:
        teams = await db.fantasy_teams.find({"_id": {"$in": lineups}}, {"user_id": 1}).to_list(None)
        users |= {t["user_id"] for t in teams if t.get("user_id")}
    return users


async def award_founders(dry_run: bool = False, now: datetime | None = None, force: bool = False) -> dict:
    """force=True lo usa el cambio de temporada, que corre justo después del corte."""
    now = now or datetime.utcnow()
    if now >= FIRST_SEASON_ENDS and not force:
        return {"awarded": 0, "skipped": "la primera temporada ya terminó"}
    active = await active_user_ids()
    already = {a["user_id"] for a in await db.user_achievements.find(
        {"achievement_id": FOUNDER_ID}, {"user_id": 1}).to_list(None)}
    pending = [u for u in active if u not in already]
    if dry_run:
        return {"dry_run": True, "active_users": len(active), "already_have": len(active & already),
                "would_award": len(pending)}
    awarded = 0
    for user_id in pending:
        if await award_achievement(user_id, FOUNDER_ID):
            awarded += 1
    logger.info(f"🌱 Canterano Fundador 2026: {awarded} nuevos ({len(active)} activos)")
    return {"active_users": len(active), "awarded": awarded}


async def startup_award() -> None:
    """Al arrancar: otorga lo pendiente sin dejar caer el servidor si falla."""
    try:
        await award_founders()
    except Exception as exc:
        logger.error(f"❌ Error otorgando Canterano Fundador 2026: {exc}")
