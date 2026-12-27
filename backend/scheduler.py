import asyncio
import logging
from datetime import datetime, timedelta

from pymongo import ReturnDocument

import config
from config import LEGACY_LIGUILLA_SEASON
from database import client, db, get_active_competition
from fantasy_scoring import calculate_fantasy_points
from jornada_processor import _process_jornada_core, close_and_advance_jornada, recheck_once_stats
from liguilla_auto import run_liguilla_automation
from match_state import awaiting_result, jornada_ready_to_close
from mx_time import games_of_mx_today
from seasons import (is_superseded, jornada_season, last_finished_week, list_active_jornadas, season_query,
                     select_active_jornada)
from services.push_service import notify_jornada_open, notify_jornada_reminder
from services.scores_service import (
    _fetch_365scores,
    _STATUS_MAP,
    get_match_results as _svc_get_match_results,
)
from services.world_cup_stats_service import get_wc_match_stats

logger = logging.getLogger(__name__)

_scheduler_task: asyncio.Task | None = None


# ── Liguilla phase processor ───────────────────────────────────────────────────

async def _process_liguilla_phase(jornada: dict):
    """Procesa automáticamente una fase de liguilla cuando terminan todos sus partidos.

    Reclama la fase de forma atómica (campo `closing_at`) para que dos llamadas
    concurrentes no la procesen dos veces. Si termina sin marcarla como procesada,
    libera el reclamo; un reclamo de más de 30 minutos (p. ej. tras una caída) se
    considera abandonado y puede volver a reclamarse.
    """
    now = datetime.utcnow()
    claimed = await db.jornadas.find_one_and_update(
        {"$and": [
            {"_id": jornada["_id"], "is_active": True, "processed": {"$ne": True},
             "status": {"$ne": "upcoming"}},
            {"$or": [{"closing_at": {"$exists": False}}, {"closing_at": None},
                     {"closing_at": {"$lt": now - timedelta(minutes=30)}}]},
        ]},
        {"$set": {"closing_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    if claimed is None:
        return
    try:
        await _process_claimed_liguilla_phase(claimed)
    finally:
        await db.jornadas.update_one(
            {"_id": claimed["_id"], "processed": {"$ne": True}}, {"$unset": {"closing_at": ""}}
        )


async def _process_claimed_liguilla_phase(jornada: dict):
    phase = jornada.get("phase", "")
    season = jornada_season(jornada)

    jornada_id = jornada["_id"]
    logger.info(f"🏆 Procesando liguilla fase: {phase}")

    matches = await db.matches.find({"jornada_id": jornada_id}).to_list(20)
    pending = [m for m in matches if m.get("status") != "finished"]
    if pending:
        logger.info(f"⏳ Liguilla {phase}: {len(pending)} partidos pendientes")
        return

    if season != LEGACY_LIGUILLA_SEASON:
        # Mismo proceso que una jornada regular: marcadores, castigos/bonus,
        # puntos de Quiniela y Once, logros. Si falla, la fase no se cierra y se
        # reintenta; los puntos ya aplicados no se duplican.
        processed = await _process_jornada_core(str(jornada_id))
        if processed.get("skipped"):
            logger.info(f"⏭️ Liguilla {phase}: la está procesando otra instancia; se reintenta")
            return
    else:
        try:
            scores_result = await _svc_get_match_results(str(jornada_id), db)
            logger.info(f"✅ Liguilla {phase} scores: {scores_result.get('matches_updated', 0)} actualizados")
        except Exception as e:
            logger.error(f"❌ Error calculando scores liguilla {phase}: {e}")

    await db.jornadas.update_one(
        {"_id": jornada_id},
        {"$set": {"processed": True, "is_active": False, "status": "finished"}, "$unset": {"closing_at": ""}}
    )
    logger.info(f"✅ Liguilla {phase} cerrada automáticamente")

    if season != LEGACY_LIGUILLA_SEASON:
        logger.info(f"🏆 Liguilla {season} fase {phase} cerrada")
        try:
            from bracket_points import grade_bracket
            logger.info(f"🏆 Puntos de bracket: {await grade_bracket(season)}")
        except Exception as exc:
            logger.error(f"❌ Error calificando el bracket de {season}: {exc}")
        return

    if phase == "semis":
        caz = await db.teams.find_one({"short_name": "CAZ"})
        gdl = await db.teams.find_one({"short_name": "GDL"})
        pum = await db.teams.find_one({"short_name": "PUM"})
        pac = await db.teams.find_one({"short_name": "PAC"})

        async def get_series_winner(team_a_id, team_b_id):
            partidos = await db.matches.find({
                "jornada_id": jornada_id,
                "$or": [
                    {"home_team_id": team_a_id, "away_team_id": team_b_id},
                    {"home_team_id": team_b_id, "away_team_id": team_a_id},
                ]
            }).to_list(2)
            goles_a = goles_b = 0
            for p in partidos:
                if p.get("home_team_id") == team_a_id:
                    goles_a += p.get("home_score") or 0
                    goles_b += p.get("away_score") or 0
                else:
                    goles_b += p.get("home_score") or 0
                    goles_a += p.get("away_score") or 0
            return team_a_id if goles_a >= goles_b else team_b_id

        if caz and gdl and pum and pac:
            winner_right_id = await get_series_winner(caz["_id"], gdl["_id"])
            winner_right = caz if winner_right_id == caz["_id"] else gdl
            winner_left_id = await get_series_winner(pum["_id"], pac["_id"])
            winner_left = pum if winner_left_id == pum["_id"] else pac

            logger.info(f"🏆 Finalistas: {winner_left['name']} vs {winner_right['name']}")

            final_jornada = await db.jornadas.find_one(
                {"$and": [{"type": "liguilla", "phase": "final"}, season_query(LEGACY_LIGUILLA_SEASON)]}
            )
            if final_jornada:
                await db.jornadas.update_one(
                    {"_id": final_jornada["_id"]},
                    {"$set": {
                        "active_teams": [winner_left["name"], winner_right["name"]],
                        "title": f"Liguilla Clausura 2026 — Final: {winner_left['name']} vs {winner_right['name']}",
                        "is_active": True,
                        "status": "upcoming",
                    }}
                )
                if await db.matches.count_documents({"jornada_id": final_jornada["_id"]}) == 0:
                    await db.matches.insert_many([
                        {
                            "jornada_id": final_jornada["_id"],
                            "home_team_id": winner_right["_id"],
                            "away_team_id": winner_left["_id"],
                            "home_score": None, "away_score": None,
                            "status": "scheduled", "leg": "ida",
                            "start_at": datetime(2026, 5, 22, 21, 0),
                            "created_at": datetime.utcnow(),
                        },
                        {
                            "jornada_id": final_jornada["_id"],
                            "home_team_id": winner_left["_id"],
                            "away_team_id": winner_right["_id"],
                            "home_score": None, "away_score": None,
                            "status": "scheduled", "leg": "vuelta",
                            "start_at": datetime(2026, 5, 25, 21, 0),
                            "created_at": datetime.utcnow(),
                        },
                    ])
                logger.info(f"✅ Final activada: {winner_left['name']} vs {winner_right['name']}")

    elif phase == "final":
        logger.info("🎉 ¡Liguilla Clausura 2026 finalizada!")


# ── Auto cierre/apertura de jornadas ───────────────────────────────────────────

async def _tidy_active_jornadas(competition: str):
    """Saneo de estados (antes lo hacía GET /jornadas/current): si hay varias jornadas activas de
    la temporada en curso se queda la de start_date más reciente, y la activa que ya empezó pasa
    de "upcoming" a "in_progress"."""
    active = await list_active_jornadas(db, competition)
    if len(active) > 1:
        await db.jornadas.update_many({"_id": {"$in": [j["_id"] for j in active[1:]]}}, {"$set": {"is_active": False}})
        logger.warning(
            f"Múltiples jornadas activas para competition={competition}: "
            f"week_numbers={[j.get('week_number') for j in active]}. "
            f"Se mantuvo week_number={active[0].get('week_number')}, resto desactivado.")
    if active:
        top, now = active[0], datetime.utcnow()
        start = top.get("start_date")
        if top.get("status") == "upcoming" and isinstance(start, datetime) and start <= now:
            await db.jornadas.update_one({"_id": top["_id"]}, {"$set": {"status": "in_progress"}})


async def _auto_close_and_advance_jornada():
    """
    Revisa la jornada activa de temporada regular (excluye liguilla — esa
    tiene su propio flujo en _process_liguilla_phase) y, si TODOS sus
    partidos ya están "finished", la cierra y activa la siguiente de
    inmediato (misma lógica que /admin/quiniela/cerrar-jornada, sin
    importar el start_date de la siguiente). Si no hay ninguna jornada
    activa pero sí una "upcoming" con partidos ya cargados, activa la de
    week_number más bajo — nunca debe quedar un hueco sin jornada activa.

    Se llama en cada iteración del loop principal, ANTES del fetch de
    partidos "de hoy" — el cierre se decide con nuestros propios datos en
    Mongo, no con ese feed externo, porque en días sin partidos programados
    ese fetch viene vacío y el resto del loop se salta por completo.
    """
    competition = await get_active_competition()
    await _tidy_active_jornadas(competition)
    jornada = await select_active_jornada(
        db, competition, extra={"type": {"$ne": "liguilla"}}
    )

    if jornada:
        if await is_superseded(db, jornada, competition):
            logger.warning(
                f"Jornada {jornada['_id']} (week {jornada.get('week_number')}) reemplazada por una "
                f"terminada más reciente; se cierra sin procesar ni avanzar."
            )
            await db.jornadas.update_one(
                {"_id": jornada["_id"]}, {"$set": {"is_active": False, "status": "finished", "superseded": True}}
            )
            return
        matches = await db.matches.find({"jornada_id": jornada["_id"]}).to_list(100)
        # Guard adicional a apply_jornada_close_adjustments (que ya bloquea
        # esto): si el start_date de la jornada ni siquiera llegó, "todos
        # finished" son matches huérfanos de otra temporada — no una
        # jornada real ya jugada. Causa raíz de J3-J12 penalizadas por
        # error cuando el auto-cierre las cerró en cascada antes de que
        # deep-clean-jornadas les quitara esos matches viejos.
        # Además de "todos terminaron", cierra los vencidos con partidos pospuestos/cancelados
        # o que pasaron el margen de 3 días (antes lo hacía GET /jornadas/current).
        if jornada_ready_to_close(jornada, matches):
            result = await close_and_advance_jornada(jornada["_id"])
            if result.get("skipped") or result.get("error"):
                logger.info(f"⏭️ Cierre aplazado: {result}")
                return
            next_info = result.get("next_jornada")
            if next_info:
                logger.info(
                    f"🔁 Auto-scheduler: jornada {result['closed_week']} cerrada, "
                    f"jornada {next_info['week_number']} activada automáticamente"
                )
                try:
                    await notify_jornada_open(next_info["week_number"])
                except Exception as exc:
                    logger.error(f"❌ Error notificando apertura de jornada: {exc}")
            else:
                logger.info(f"🔁 Auto-scheduler: jornada {result['closed_week']} cerrada. Temporada terminada.")
        return

    # Si hay otra jornada activa (p. ej. liguilla) no se abre ninguna nueva.
    if await select_active_jornada(db, competition):
        return

    upcoming_filter = {"status": "upcoming", "competition": competition, "type": {"$ne": "liguilla"}}
    if competition == "liga_mx":
        upcoming_filter = {"$and": [upcoming_filter, season_query(config.CURRENT_SEASON)]}
        last_week = await last_finished_week(db, competition, config.CURRENT_SEASON)
        if last_week is not None:
            upcoming_filter["$and"].append({"week_number": {"$gt": last_week}})
    upcoming = await db.jornadas.find(upcoming_filter).sort("week_number", 1).to_list(50)
    for candidate in upcoming:
        match_count = await db.matches.count_documents({"jornada_id": candidate["_id"]})
        if match_count == 0:
            continue
        await db.jornadas.update_one(
            {"_id": candidate["_id"]}, {"$set": {"status": "in_progress", "is_active": True}}
        )
        await db.matches.update_many({"jornada_id": candidate["_id"]}, {"$set": {"locked": False}})
        logger.info(
            f"🔁 Auto-scheduler: no había jornada activa — jornada "
            f"{candidate['week_number']} activada automáticamente"
        )
        break


async def _check_reminder(active_competition: str, now: datetime):
    """Envía el recordatorio de picks de la jornada activa seleccionada, una sola vez."""
    jornada_reminder = await select_active_jornada(db, active_competition)
    if not jornada_reminder or jornada_reminder.get("notified_reminder") is True:
        return
    first_match = await db.matches.find_one(
        {"jornada_id": jornada_reminder["_id"], "status": "scheduled"},
        sort=[("start_at", 1)],
    )
    if first_match and first_match.get("start_at"):
        reminder_hours = jornada_reminder.get("reminder_hours", 2)
        reminder_time = first_match["start_at"] - timedelta(hours=reminder_hours)
        if now >= reminder_time:
            week = jornada_reminder.get("week_number", "?")
            await notify_jornada_reminder(jornada_reminder["_id"], week, reminder_hours)
            await db.jornadas.update_one(
                {"_id": jornada_reminder["_id"]},
                {"$set": {"notified_reminder": True}},
            )
            logger.info(f"✅ Recordatorio enviado para jornada {week}")


async def _sync_started_matches(competition: str) -> bool:
    """Actualiza los resultados de la jornada activa mientras tenga partidos que ya
    debieron empezar y no han terminado. Se decide con nuestros propios partidos,
    no con el feed de "hoy" (UTC): un partido que quedara fuera de ese día nunca
    llegaba a "finished" y la jornada no avanzaba.

    Una fase de liguilla se cierra aquí cuando terminan todos sus partidos; la
    jornada regular la cierra _auto_close_and_advance_jornada.
    Retorna True si quedan resultados por esperar.
    """
    jornada = await select_active_jornada(db, competition)
    if not jornada:
        return False
    query = {"jornada_id": jornada["_id"]}
    matches = await db.matches.find(query).to_list(100)
    if any(awaiting_result(m) for m in matches):
        try:
            result = await _svc_get_match_results(str(jornada["_id"]), db)
            if result.get("matches_updated", 0) > 0:
                logger.info(f"✅ Scheduler: {result['matches_updated']} partidos actualizados "
                            f"en jornada {jornada.get('week_number')}")
        except Exception as exc:
            logger.error(f"❌ Scheduler scores error: {exc}")
        matches = await db.matches.find(query).to_list(100)
    waiting = any(awaiting_result(m) for m in matches)

    if jornada.get("type") != "liguilla":
        return waiting
    if jornada.get("processed") is True:
        # Procesada a mano (/admin/process-jornada) pero aún activa: solo falta cerrarla.
        if matches and all(m.get("status") == "finished" for m in matches):
            await db.jornadas.update_one(
                {"_id": jornada["_id"]},
                {"$set": {"is_active": False, "status": "finished"}, "$unset": {"closing_at": ""}},
            )
        return waiting
    if await is_superseded(db, jornada, competition):
        logger.warning(f"Jornada {jornada['_id']} (week {jornada.get('week_number')}) reemplazada "
                       f"por una terminada más reciente; se cierra sin procesar.")
        await db.jornadas.update_one(
            {"_id": jornada["_id"]}, {"$set": {"is_active": False, "status": "finished", "superseded": True}}
        )
        return False
    if matches and all(m.get("status") == "finished" for m in matches):
        start = jornada.get("start_date")
        if jornada.get("status") == "upcoming" and isinstance(start, datetime) and start <= datetime.utcnow():
            await db.jornadas.update_one({"_id": jornada["_id"]}, {"$set": {"status": "in_progress"}})
        try:
            await _process_liguilla_phase(jornada)
        except Exception as exc:
            logger.error(f"❌ Error procesando liguilla {jornada.get('phase')}: {exc}")
    return waiting


# ── Main loop ─────────────────────────────────────────────────────────────────

async def _auto_update_scores():
    """
    Corre en background continuamente.
    - Partidos live → actualiza scores cada 45 s.
    - Partidos programados hoy → revisa cada 120 s.
    - Sin partidos hoy → duerme 10 min.
    - Resultados, cierre y avance se deciden con los partidos de la jornada activa.
    """
    logger.info("🤖 Auto-scheduler iniciado")

    while True:
        try:
            now = datetime.utcnow()
            active_competition = await get_active_competition()

            # ── Cambio de temporada automático (archiva y reinicia puntos) ────────
            try:
                from season_rollover import ensure_current_season
                await ensure_current_season(now)
            except Exception as exc:
                logger.error(f"❌ Error en el cambio de temporada: {exc}")
            # ──────────────────────────────────────────────────────────────────────

            # ── Recordatorio de picks (se evalúa en cada ciclo) ───────────────────
            try:
                await _check_reminder(active_competition, now)
            except Exception as exc:
                logger.error(f"❌ Error en check de recordatorio: {exc}")
            # ──────────────────────────────────────────────────────────────────────

            # ── Resultados pendientes de la jornada activa (cada ciclo) ───────────
            waiting = False
            try:
                waiting = await _sync_started_matches(active_competition)
            except Exception as exc:
                logger.error(f"❌ Error actualizando resultados pendientes: {exc}")
            # ──────────────────────────────────────────────────────────────────────

            # ── Cierre/apertura automática de jornadas (se evalúa en cada ciclo,
            # independiente de si hay partidos "hoy" según el feed externo) ───────
            try:
                await _auto_close_and_advance_jornada()
            except Exception as exc:
                logger.error(f"❌ Error en auto cierre/apertura de jornada: {exc}")
            # ──────────────────────────────────────────────────────────────────────

            # ── Resultados de torneo: campeón conocido, penales de la final, bracket ──
            try:
                from season_results import apply_known_results, auto_resolve_champion
                await apply_known_results(now)
                await auto_resolve_champion()
            except Exception as exc:
                logger.error(f"❌ Error cerrando resultados de torneo: {exc}")
            # ──────────────────────────────────────────────────────────────────────

            # ── Liguilla: horarios de la fase activa y carga de la siguiente ──────
            try:
                await run_liguilla_automation(active_competition, now)
            except Exception as exc:
                logger.error(f"❌ Error en la liguilla automática: {exc}")
            # ──────────────────────────────────────────────────────────────────────

            # ── Planteles desde 365Scores (una vez al día, sin partidos en juego) ─
            try:
                from roster_sync import auto_sync_daily
                await auto_sync_daily(now)
            except Exception as exc:
                logger.error(f"❌ Error sincronizando planteles: {exc}")
            # ──────────────────────────────────────────────────────────────────────

            # ── Marcadores: se vuelven a revisar los partidos ya terminados ───────
            try:
                from score_recheck import recheck_scores
                await recheck_scores(now)
            except Exception as exc:
                logger.error(f"❌ Error repasando marcadores: {exc}")
            # ──────────────────────────────────────────────────────────────────────

            # ── Once: segunda pasada de estadísticas de jornadas procesadas ───────
            try:
                await recheck_once_stats(now)
            except Exception as exc:
                logger.error(f"❌ Error repasando estadísticas del Once: {exc}")
            # ──────────────────────────────────────────────────────────────────────

            games = await games_of_mx_today(_fetch_365scores, now)

            if not games:
                logger.debug("📅 Sin partidos hoy. Próxima revisión en 10 min.")
                await asyncio.sleep(120 if waiting else 600)
                continue

            live_games      = [g for g in games if _STATUS_MAP.get(g.get("statusGroup", 1)) == "live"]
            finished_games  = [g for g in games if _STATUS_MAP.get(g.get("statusGroup", 1)) == "finished"]
            scheduled_games = [g for g in games if _STATUS_MAP.get(g.get("statusGroup", 1)) == "scheduled"]

            logger.info(
                f"⚽ Partidos hoy: {len(games)} total | "
                f"{len(live_games)} live | {len(finished_games)} terminados | {len(scheduled_games)} pendientes"
            )

            # ── World Cup auto-processing ──────────────────────────────────────
            try:
                if active_competition == "world_cup_2026":
                    wc_games = await games_of_mx_today(
                        _fetch_365scores, now, competition_id=5930
                    )
                    ended_wc = [
                        g for g in wc_games
                        if g.get("statusText") == "Ended"
                    ]
                    for game in ended_wc:
                        game_id = game.get("id")
                        if not game_id:
                            continue
                        already = await db.player_match_stats.find_one(
                            {"game_id": game_id, "competition": "world_cup_2026"}
                        )
                        if already:
                            continue
                        wc_jornada = await db.jornadas.find_one(
                            {"competition": "world_cup_2026", "is_active": True}
                        )
                        if not wc_jornada:
                            logger.warning(
                                f"⚠️ WC game {game_id}: no hay jornada activa world_cup_2026"
                            )
                            continue
                        jornada_id = str(wc_jornada["_id"])
                        try:
                            stats_result = await get_wc_match_stats(game_id, db)
                            if "error" not in stats_result:
                                await calculate_fantasy_points(jornada_id)
                                logger.info(
                                    f"✅ WC game {game_id} procesado: "
                                    f"{stats_result.get('players_processed', 0)} jugadores | "
                                    f"{stats_result.get('home')} {stats_result.get('score')} "
                                    f"{stats_result.get('away')}"
                                )
                            else:
                                logger.warning(
                                    f"⚠️ WC game {game_id} error: {stats_result['error']}"
                                )
                        except Exception as exc:
                            logger.error(f"❌ Error procesando WC game {game_id}: {exc}")
            except Exception as exc:
                logger.error(f"❌ Error en WC auto-processing: {exc}")
            # ──────────────────────────────────────────────────────────────────

            sleep_secs = 45 if live_games else (120 if (scheduled_games or waiting) else 300)
            logger.debug(f"⏱ Próxima actualización en {sleep_secs}s")
            await asyncio.sleep(sleep_secs)

        except asyncio.CancelledError:
            logger.info("🛑 Auto-scheduler cancelado")
            break
        except Exception as e:
            logger.error(f"❌ Error inesperado en scheduler: {e}")
            await asyncio.sleep(60)


# ── Lifecycle hooks (registrar en app con @app.on_event) ──────────────────────

async def start_scheduler():
    global _scheduler_task
    _scheduler_task = asyncio.create_task(_auto_update_scores())
    logger.info("🚀 Auto-scheduler registrado en startup")


async def shutdown_app():
    global _scheduler_task
    if _scheduler_task:
        _scheduler_task.cancel()
        try:
            await _scheduler_task
        except asyncio.CancelledError:
            pass
    logger.info("🛑 Auto-scheduler detenido")
    client.close()
    logger.info("🛑 MongoDB connection closed")
