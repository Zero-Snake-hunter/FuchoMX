import asyncio
import logging
from datetime import datetime, timedelta

from bson import ObjectId

from achievements import check_and_award_achievements_after_jornada
from database import db
from fantasy_scoring import calculate_fantasy_points
from match_state import all_settled
from quiniela_points import add_missing_points
from seasons import next_week_query
from scoring_penalties import apply_jornada_close_adjustments
from services.liga_mx_stats_service import get_jornada_stats as _svc_get_player_stats
from services.scores_service import get_match_results as _svc_get_match_results

logger = logging.getLogger(__name__)

# El scheduler y /jornadas/current corren en el mismo proceso y podrían procesar a
# la vez la misma jornada: en serie, el segundo ya ve los puntos del primero.
_process_lock = asyncio.Lock()


LOCK_TTL = timedelta(minutes=15)


async def _claim_db_lock(jornada_id: str) -> bool:
    """Candado en Mongo (además del asyncio): sirve aunque haya varios procesos o
    instancias del backend. Expira solo, por si un proceso muere a la mitad."""
    now = datetime.utcnow()
    try:
        await db.processing_locks.update_one(
            {"_id": jornada_id, "expires_at": {"$lt": now}},
            {"$set": {"expires_at": now + LOCK_TTL, "claimed_at": now}},
            upsert=True,
        )
        return True
    except Exception as exc:  # DuplicateKeyError: otro proceso lo tiene y no ha expirado
        if "duplicate" in str(exc).lower() or "E11000" in str(exc):
            return False
        raise


async def processing_busy(jornada_id: str) -> bool:
    """True si otra instancia está procesando la jornada ahora mismo."""
    lock = await db.processing_locks.find_one({"_id": str(jornada_id)})
    return bool(lock and lock.get("expires_at") and lock["expires_at"] > datetime.utcnow())


async def _process_jornada_core(jornada_id: str) -> dict:
    async with _process_lock:
        if not await _claim_db_lock(jornada_id):
            logger.info(f"⏭️ Jornada {jornada_id} ya la está procesando otra instancia")
            return {"jornada_id": jornada_id, "skipped": "en proceso por otra instancia", "complete": False}
        try:
            return await _process_jornada_unlocked(jornada_id)
        finally:
            await db.processing_locks.update_one(
                {"_id": jornada_id}, {"$set": {"expires_at": datetime.utcnow() - timedelta(seconds=1)}}
            )


async def _process_jornada_unlocked(jornada_id: str) -> dict:
    """
    Orquesta el procesamiento completo de una jornada:
    1. Resultados de partidos (365Scores → ESPN fallback)
    1.5. Cierre de jornada: castigos por no seleccionar + bonus nuevos usuarios
    2. Puntos de Quiniela
    3. Stats de jugadores (365Scores)
    4. Puntos de Fantasy
    5. Logros y achievements
    Marca la jornada como processed=True solo si no le quedan partidos pendientes.
    """
    jornada_obj_id = ObjectId(jornada_id)
    jornada = await db.jornadas.find_one({"_id": jornada_obj_id})
    if not jornada:
        return {"error": "Jornada no encontrada"}

    logger.info(f"🔄 Procesando jornada {jornada.get('week_number')} ({jornada_id})")

    # Paso 1: Actualizar resultados de partidos
    scores_result = await _svc_get_match_results(jornada_id, db)
    logger.info(f"  ✅ Scores: {scores_result.get('matches_updated')}/{scores_result.get('matches_total')} actualizados")

    # Paso 1.5: Cierre de jornada — castigos por no seleccionar + bonus de nuevos usuarios
    # (no-op si aún quedan partidos sin terminar; idempotente si ya se aplicó)
    close_result = {"applied": False}
    try:
        all_matches = await db.matches.find({"jornada_id": jornada_obj_id}).to_list(100)
        close_result = await apply_jornada_close_adjustments(jornada, all_matches)
    except Exception as exc:
        logger.error(f"  ❌ Jornada close adjustments error: {exc}")

    # Paso 2: Calcular puntos de Quiniela
    quiniela_updated = 0
    try:
        matches_done = await db.matches.find(
            {"jornada_id": jornada_obj_id, "status": "finished"}
        ).to_list(100)

        matches_done = [m for m in matches_done
                        if m.get("home_score") is not None and m.get("away_score") is not None]
        if matches_done:
            match_results_map = {}
            for m in matches_done:
                h, a = m.get("home_score", 0), m.get("away_score", 0)
                if h > a:
                    result_val = "HOME"
                elif a > h:
                    result_val = "AWAY"
                else:
                    result_val = "DRAW"
                match_results_map[m["_id"]] = result_val

            all_selections = await db.quiniela_selections.find(
                {"jornada_id": jornada_obj_id}
            ).to_list(None)

            user_sels: dict = {}
            for sel in all_selections:
                user_sels.setdefault(sel["user_id"], []).append(sel)

            for uid, sels in user_sels.items():
                pts = sum(
                    3 for s in sels
                    if s.get("match_id") in match_results_map
                    and s["selection"] == match_results_map[s["match_id"]]
                )
                # Solo suma lo que falta: reprocesar no duplica y los partidos
                # que terminan después sí cuentan.
                if await add_missing_points(uid, jornada_obj_id, pts) > 0:
                    quiniela_updated += 1
    except Exception as exc:
        logger.error(f"  ❌ Quiniela points error: {exc}")

    # Paso 3: Stats de jugadores
    stats_result = await _svc_get_player_stats(jornada_id, db)
    logger.info(f"  ✅ Player stats: {stats_result.get('players_saved')} jugadores guardados")

    # Paso 4: Calcular puntos Fantasy
    fantasy_updated = 0
    try:
        f_result = await calculate_fantasy_points(jornada_id)
        fantasy_updated = f_result.get("teams_processed", 0)
    except Exception as exc:
        logger.error(f"  ❌ Fantasy points error: {exc}")

    # La jornada solo queda "procesada" cuando ya no tiene partidos pendientes; si
    # se procesa antes, el cierre la vuelve a correr y suma lo que falte.
    complete = all_settled(await db.matches.find({"jornada_id": jornada_obj_id}).to_list(100))

    # Paso 5: Logros (llevan rachas: solo una vez, con la jornada completa)
    achievements_awarded = 0
    if complete and jornada.get("processed") is not True:
        try:
            user_ids = await db.users.distinct("_id", {})
            for uid in user_ids:
                awarded = await check_and_award_achievements_after_jornada(uid, jornada_id)
                achievements_awarded += len(awarded)
        except Exception as exc:
            logger.error(f"  ❌ Achievements error: {exc}")

    if complete:
        done = {"processed": True, "processed_at": datetime.utcnow()}
        if jornada.get("processed") is not True:
            # Las estadísticas se corrigen después del partido: segunda pasada.
            missing = stats_result.get("missing", [])
            wait = timedelta(minutes=30) if missing else timedelta(hours=6)
            done.update(once_stats_missing=missing, once_recheck_at=datetime.utcnow() + wait,
                        once_recheck_count=0)
        await db.jornadas.update_one({"_id": jornada_obj_id}, {"$set": done})

    summary = {
        "jornada_id":           jornada_id,
        "week_number":          jornada.get("week_number"),
        "scores_updated":       scores_result.get("matches_updated", 0),
        "scores_not_found":     scores_result.get("matches_not_found", []),
        "quiniela_updated":     quiniela_updated,
        "player_stats_saved":   stats_result.get("players_saved", 0),
        "fantasy_updated":      fantasy_updated,
        "achievements_awarded": achievements_awarded,
        "jornada_close":        close_result,
        "complete":             complete,
        "processed_at":         datetime.utcnow().isoformat(),
    }
    logger.info(f"✅ Jornada {jornada.get('week_number')} procesada: {summary}")
    return summary


ONCE_MAX_RECHECKS = 12


async def recheck_once_stats(now: datetime | None = None) -> int:
    """Vuelve a pedir las estadísticas de jornadas ya procesadas y recalcula el
    Once (solo mueve la diferencia). Reintenta cada hora mientras falten partidos."""
    now = now or datetime.utcnow()
    due = await db.jornadas.find({"once_recheck_at": {"$lte": now}}).to_list(5)
    for jornada in due:
        jornada_id = str(jornada["_id"])
        count = jornada.get("once_recheck_count", 0) + 1
        try:
            async with _process_lock:
                result = await _svc_get_player_stats(jornada_id, db)
                await calculate_fantasy_points(jornada_id)
            missing = result.get("missing", [])
        except Exception as exc:
            logger.error(f"❌ Once: repaso de la jornada {jornada_id} falló: {exc}")
            missing = jornada.get("once_stats_missing") or ["error"]
        update = {"$set": {"once_stats_missing": missing, "once_recheck_count": count}}
        if missing and count < ONCE_MAX_RECHECKS:
            update["$set"]["once_recheck_at"] = now + timedelta(hours=1)
        else:
            update["$unset"] = {"once_recheck_at": ""}
            if missing:
                logger.error(f"❌ Once: jornada {jornada_id} quedó sin estadísticas en {len(missing)} partido(s)")
        await db.jornadas.update_one({"_id": jornada["_id"]}, update)
    return len(due)


async def close_and_advance_jornada(jornada_oid: ObjectId, reminder_hours: int = 2) -> dict:
    """
    Cierra una jornada (status=finished, is_active=False) y activa de
    inmediato la siguiente por week_number+1 en la misma competition —
    status=in_progress, is_active=True, partidos desbloqueados — sin
    importar su start_date. Si la jornada todavía no tiene processed=True,
    corre _process_jornada_core antes de cerrarla para no dejar puntos de
    quiniela/fantasy sin calcular.

    Comparte esta lógica /admin/quiniela/cerrar-jornada (acción manual del
    admin) y el auto-scheduler (cierre automático) — así ambos cierran y
    abren jornadas exactamente igual.
    """
    jornada = await db.jornadas.find_one({"_id": jornada_oid})
    if not jornada:
        return {"error": "Jornada no encontrada"}

    if not jornada.get("processed", False):
        processed = await _process_jornada_core(str(jornada_oid))
        if processed.get("skipped"):
            # Otra instancia la está procesando: NO se cierra ni se avanza (si no,
            # la jornada quedaría cerrada sin puntos). El siguiente ciclo reintenta.
            return {"skipped": True, "reason": processed["skipped"]}

    current_week = jornada["week_number"]
    competition = jornada.get("competition", "liga_mx")
    await db.jornadas.update_one({"_id": jornada_oid}, {"$set": {"status": "finished", "is_active": False}})

    next_jornada = await db.jornadas.find_one(
        next_week_query(jornada, competition), sort=[("start_date", -1)]
    )
    next_info = None
    if next_jornada:
        await db.jornadas.update_one({"_id": next_jornada["_id"]}, {"$set": {
            "status": "in_progress", "is_active": True,
            "reminder_hours": reminder_hours, "notified_reminder": False,
        }})
        await db.matches.update_many(
            {"jornada_id": next_jornada["_id"]}, {"$set": {"locked": False}}
        )
        next_info = {"id": str(next_jornada["_id"]), "week_number": next_jornada["week_number"]}

    return {"closed_week": current_week, "next_jornada": next_info}
