"""Cambio de temporada automático.

La temporada sale de la fecha (hora de México): julio-diciembre = "Apertura AAAA",
enero-junio = "Clausura AAAA". Al cambiar, una sola vez y sin intervención:
  1. archiva los puntos de cada usuario en `season_archives` (con su lugar final),
  2. reinicia `users.total_points` y `users.fantasy_total_points` a 0,
  3. actualiza `config.CURRENT_SEASON` para que jornadas, liguilla y rankings
     usen la temporada nueva.
Es idempotente y tolera reinicios del servidor a la mitad (bandera reset_done).
Un `season_override` en db.config permite forzar la temporada si hiciera falta.
"""
import logging
from datetime import datetime, timedelta

import config
from database import db

logger = logging.getLogger(__name__)

MX_OFFSET = timedelta(hours=-6)
STATE_KEY = "season_state"


def season_order(season: str) -> tuple:
    """(año, 0 Clausura / 1 Apertura): permite comparar temporadas."""
    try:
        kind, year = season.split()
        return (int(year), 1 if kind == "Apertura" else 0)
    except Exception:
        return (0, 0)


async def startup_check():
    """Al arrancar el servidor: fija la temporada antes de que el scheduler dé el primer ciclo."""
    try:
        await ensure_current_season()
    except Exception as exc:
        logger.error(f"❌ Error fijando la temporada al arrancar: {exc}")


# El Apertura 2026 terminó el 13-dic-2026 (final, Cruz Azul campeón): la temporada
# nueva empieza ya, con los puntos en 0, y no hasta el 1-ene. Es un caso único; a
# partir de ahí manda la regla de siempre (jul-dic Apertura, ene-jun Clausura).
CLAUSURA_2027_START = datetime(2026, 12, 20, 0, 0)


def season_for(now_utc: datetime) -> str:
    local = now_utc + MX_OFFSET
    season = f"{'Apertura' if local.month >= 7 else 'Clausura'} {local.year}"
    if season == "Apertura 2026" and now_utc >= CLAUSURA_2027_START:
        return "Clausura 2027"
    return season


async def _expected_season(now: datetime) -> str:
    override = await db.config.find_one({"key": "season_override"})
    if override and override.get("value"):
        return override["value"]
    return season_for(now)


async def _archive_and_reset(old_season: str) -> dict:
    """Archiva (upsert, no pisa lo ya archivado) y reinicia los acumulados."""
    if old_season == "Apertura 2026":
        try:  # quien jugó entre el despliegue y el corte también es Canterano Fundador
            from founder_badge import award_founders
            await award_founders(force=True)
        except Exception as exc:
            logger.error(f"❌ Canterano Fundador 2026 al cambiar de temporada: {exc}")
        try:  # marcadores verificados: se corrigen ANTES de archivar los puntos
            from season_results import apply_score_corrections
            await apply_score_corrections()
        except Exception as exc:
            logger.error(f"❌ Corrección de marcadores al cerrar el Apertura: {exc}")
    users = await db.users.find(
        {"$or": [{"total_points": {"$ne": 0}}, {"fantasy_total_points": {"$ne": 0}}]},
        {"display_name": 1, "total_points": 1, "fantasy_total_points": 1},
    ).to_list(None)
    ranked_q = sorted(users, key=lambda u: -(u.get("total_points") or 0))
    ranked_f = sorted(users, key=lambda u: -(u.get("fantasy_total_points") or 0))
    rank_q = {u["_id"]: i + 1 for i, u in enumerate(ranked_q)}
    rank_f = {u["_id"]: i + 1 for i, u in enumerate(ranked_f)}
    for u in users:
        await db.season_archives.update_one(
            {"season": old_season, "user_id": u["_id"]},
            {"$setOnInsert": {
                "display_name": u.get("display_name"),
                "quiniela_points": u.get("total_points") or 0,
                "once_points": u.get("fantasy_total_points") or 0,
                "quiniela_rank": rank_q[u["_id"]],
                "once_rank": rank_f[u["_id"]],
                "archived_at": datetime.utcnow(),
            }},
            upsert=True,
        )
    result = await db.users.update_many({}, {"$set": {"total_points": 0, "fantasy_total_points": 0}})
    return {"archived": len(users), "reset": result.modified_count}


_seeded: set = set()


async def _seed_fixtures_once(season: str) -> None:
    """Crea (sin borrar nada) las jornadas y partidos de la temporada, una vez por arranque."""
    if season in _seeded:
        return
    from season_seed import ensure_season_fixtures
    result = await ensure_season_fixtures(season)
    if result is None or result.get("created"):
        _seeded.add(season)  # sin calendario cargado, o ya creado: no reintentar
    # si faltaban equipos se reintenta en el siguiente ciclo (el error queda en el log)


async def ensure_current_season(now: datetime | None = None) -> dict | None:
    """Llamar al arrancar y en cada ciclo del scheduler. Devuelve info solo si hubo cambio."""
    now = now or datetime.utcnow()
    expected = await _expected_season(now)

    state = await db.config.find_one({"_id": STATE_KEY})
    if not state:
        # Primer arranque con esta versión: se registra la temporada del código
        # (sin reiniciar nada) y, si ya toca otra, se cambia a continuación.
        # Si el código ya trae una temporada POSTERIOR a la de la fecha (alguien
        # adelantó config.py), se parte de la de la fecha: nunca se reinicia por eso.
        initial = config.CURRENT_SEASON if season_order(config.CURRENT_SEASON) <= season_order(expected) else expected
        await db.config.update_one(
            {"_id": STATE_KEY}, {"$setOnInsert": {"key": STATE_KEY, "value": initial, "reset_done": True}}, upsert=True
        )
        state = await db.config.find_one({"_id": STATE_KEY})

    # Un reinicio del servidor a media migración: terminar el reinicio pendiente.
    if state.get("reset_done") is False and state.get("previous"):
        info = await _archive_and_reset(state["previous"])
        await db.config.update_one({"_id": STATE_KEY}, {"$set": {"reset_done": True}})
        logger.info(f"🔁 Reinicio de puntos retomado ({state['previous']}): {info}")

    current = state["value"]
    if season_order(expected) <= season_order(current):
        # Nunca se retrocede de temporada (evita reinicios de puntos por error).
        config.CURRENT_SEASON = current
        await _seed_fixtures_once(current)
        await _seed_fixtures_once("Clausura 2027")
        return None
    if current == expected:
        config.CURRENT_SEASON = current
        await _seed_fixtures_once(current)
        await _seed_fixtures_once("Clausura 2027")  # ya queda cargado; se activa al cambiar la temporada
        return None

    # Reclamo atómico: solo una instancia ejecuta el cambio.
    claimed = await db.config.find_one_and_update(
        {"_id": STATE_KEY, "value": current},
        {"$set": {"value": expected, "previous": current, "reset_done": False, "changed_at": now}},
    )
    if not claimed:
        return None
    config.CURRENT_SEASON = expected
    info = await _archive_and_reset(current)
    await db.config.update_one({"_id": STATE_KEY}, {"$set": {"reset_done": True}})
    await _seed_fixtures_once(expected)
    logger.info(f"🆕 Nueva temporada {expected} (antes {current}): puntos archivados y reiniciados {info}")
    return {"from": current, "to": expected, **info}
