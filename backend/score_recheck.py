"""Segunda revisión de marcadores ya terminados.

Mientras queda un partido pendiente, el scheduler refresca todos los marcadores de la
jornada; al terminar el último dejaba de consultarlos. Si la fuente corregía después
(gol al final, VAR), el error se quedaba: pasó en la vuelta de la final del Apertura 2026.

Cada partido se vuelve a comparar con 365Scores a las 3, 8 y 26 horas de su inicio. Si el
marcador cambió se corrige y, si la jornada ya estaba procesada, se ajusta la quiniela
(suma y resta solo la diferencia) y se pide el repaso del Once. No toca temporadas
cerradas ni marcadores capturados a mano, y no recalcula logros ya entregados.
"""
import logging
from datetime import datetime, timedelta

import config
from database import db
from jornada_processor import _claim_db_lock, _process_lock
from quiniela_points import logged_points, match_result
from seasons import jornada_season
from services.scores_service import _STATUS_MAP, _fetch_365scores, _sanitize_score

logger = logging.getLogger(__name__)

CHECK_AFTER = (timedelta(hours=3), timedelta(hours=8), timedelta(hours=26))
WINDOW = timedelta(days=4)


def _checks_due(match: dict, now: datetime) -> int:
    return sum(1 for wait in CHECK_AFTER if now - match["start_at"] >= wait)


async def recheck_scores(now: datetime | None = None) -> list:
    """Retorna los partidos corregidos en esta pasada."""
    now = now or datetime.utcnow()
    for match in await db.matches.find({"points_pending": True}).to_list(20):
        await _settle(match)  # corrección que se quedó a medias (p. ej. un reinicio)

    matches = await db.matches.find({
        "status": "finished", "ext_id_365": {"$ne": None}, "score_manual": {"$ne": True},
        "start_at": {"$gte": now - WINDOW, "$lte": now - CHECK_AFTER[0]},
    }).to_list(100)
    due = [m for m in matches if _checks_due(m, now) > (m.get("score_checks") or 0)]
    jornadas = {j["_id"]: j for j in await db.jornadas.find(
        {"_id": {"$in": [m["jornada_id"] for m in due]}}).to_list(None)}
    due = [m for m in due if m["jornada_id"] in jornadas
           and jornadas[m["jornada_id"]].get("competition", "liga_mx") == "liga_mx"
           and jornada_season(jornadas[m["jornada_id"]]) == config.CURRENT_SEASON]
    if not due:
        return []

    starts = [m["start_at"] for m in due]
    games = await _fetch_365scores(min(starts) - timedelta(days=1), max(starts) + timedelta(days=1))
    if not games:
        return []  # la fuente no respondió: no cuenta como revisión
    by_id = {g.get("id"): g for g in games}
    corrected = []
    for match in due:
        game = by_id.get(match["ext_id_365"]) or {}
        if _STATUS_MAP.get(game.get("statusGroup")) == "finished":
            home = _sanitize_score((game.get("homeCompetitor") or {}).get("score"))
            away = _sanitize_score((game.get("awayCompetitor") or {}).get("score"))
            if (home is not None and away is not None
                    and (home, away) != (match.get("home_score"), match.get("away_score"))):
                if not await _correct(match, home, away):
                    continue  # la jornada se está procesando: se reintenta en el siguiente ciclo
                corrected.append(match["_id"])
        await db.matches.update_one({"_id": match["_id"]}, {"$set": {"score_checks": _checks_due(match, now)}})
    return corrected


async def _with_jornada_lock(jornada_id, action) -> bool:
    key = str(jornada_id)
    async with _process_lock:
        if not await _claim_db_lock(key):
            return False
        try:
            return await action()
        finally:
            await db.processing_locks.update_one(
                {"_id": key}, {"$set": {"expires_at": datetime.utcnow() - timedelta(seconds=1)}})


async def _correct(match: dict, home: int, away: int) -> bool:
    old = {"home_score": match.get("home_score"), "away_score": match.get("away_score")}

    async def action():
        jornada = await db.jornadas.find_one({"_id": match["jornada_id"]}) or {}
        processed = jornada.get("processed") is True
        result = await db.matches.update_one(
            {"_id": match["_id"], **old, "score_manual": {"$ne": True}},
            {"$set": {"home_score": home, "away_score": away, "score_before_fix": old,
                      "score_fixed_at": datetime.utcnow(), "points_pending": processed}})
        if not result.modified_count:
            return False
        logger.warning(f"🛠️ Marcador corregido en partido {match['_id']}: "
                       f"{old['home_score']}-{old['away_score']} → {home}-{away}")
        if processed:
            await _settle_points(match["_id"], jornada)
        return True
    return await _with_jornada_lock(match["jornada_id"], action)


async def _settle(match: dict) -> bool:
    async def action():
        jornada = await db.jornadas.find_one({"_id": match["jornada_id"]}) or {}
        if jornada_season(jornada) != config.CURRENT_SEASON:
            await db.matches.update_one({"_id": match["_id"]}, {"$set": {"points_pending": False}})
            return True
        await _settle_points(match["_id"], jornada)
        return True
    return await _with_jornada_lock(match["jornada_id"], action)


async def _settle_points(match_id, jornada: dict) -> None:
    """Deja la quiniela de quienes eligieron este partido en lo que corresponde al marcador
    actual. Compara contra lo ya registrado, así que repetirlo no duplica ni resta de más."""
    finished = await db.matches.find({"jornada_id": jornada["_id"], "status": "finished"}).to_list(None)
    results = {m["_id"]: match_result(m) for m in finished
               if m.get("home_score") is not None and m.get("away_score") is not None}
    users = await db.quiniela_selections.distinct("user_id", {"match_id": match_id})
    adjusted = 0
    for user_id in users:
        picks = await db.quiniela_selections.find({"user_id": user_id, "jornada_id": jornada["_id"]}).to_list(None)
        earned = sum(3 for p in picks if results.get(p.get("match_id")) == p.get("selection"))
        logged = await logged_points(user_id, jornada["_id"])
        delta = earned - sum(e.get("points", 0) for e in logged)
        if not delta:
            continue
        if logged:
            await db.points_log.update_one({"_id": logged[0]["_id"]}, {"$inc": {"points": delta}})
        else:
            await db.points_log.insert_one({"user_id": user_id, "jornada_id": jornada["_id"], "source": "QUINIELA",
                                            "points": delta, "created_at": datetime.utcnow()})
        await db.users.update_one({"_id": user_id}, {"$inc": {"total_points": delta}})
        adjusted += 1
    # El Once (jugadores y DT) se recalcula en el siguiente repaso (recheck_once_stats).
    await db.jornadas.update_one({"_id": jornada["_id"]},
                                 {"$set": {"once_recheck_at": datetime.utcnow(), "once_recheck_count": 0}})
    await db.matches.update_one({"_id": match_id}, {"$set": {"points_pending": False}})
    logger.warning(f"🛠️ Quiniela ajustada a {adjusted} usuario(s) por corrección de marcador")
    if jornada.get("type") == "liguilla":
        logger.error("❗ La corrección fue en liguilla: revisar que el clasificado y el bracket sigan bien")
