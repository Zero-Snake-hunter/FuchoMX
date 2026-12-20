import logging
from datetime import datetime, timedelta

from bson import ObjectId
from fastapi import APIRouter, Depends

import config
from database import db, get_active_competition
from dependencies import get_current_user
from jornada_processor import _process_jornada_core, processing_busy
from match_state import SETTLED_STATUSES
from seasons import is_superseded, last_finished_week, list_active_jornadas, next_week_query, season_query

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/teams")
async def get_teams():
    competition = await get_active_competition()
    teams = await db.teams.find({"competition": competition}).sort(
        [("priority", 1), ("name", 1)]
    ).to_list(100)
    for team in teams:
        team["id"] = str(team.pop("_id"))
    return {"teams": teams}


async def compute_standings(competition: str) -> list[dict]:
    """
    Tabla general calculada desde partidos "finished" en nuestra propia DB
    (no depende de ESPN ni 365Scores en vivo) — PJ, PG, PE, PP, GF, GC, DG, PTS.
    Orden: puntos desc, luego diferencia de goles desc, luego goles a favor desc.
    Compartida entre /standings y el bracket de liguilla (routers/liguilla.py).
    """
    teams = await db.teams.find({"competition": competition}).to_list(30)

    import config as _config
    from seasons import season_query as _season_query
    jornadas = await db.jornadas.find({"$and": [
        {"competition": competition, "type": {"$ne": "liguilla"}},
        _season_query(_config.CURRENT_SEASON) if competition == "liga_mx" else {},
    ]}).to_list(None)
    jornada_ids = [j["_id"] for j in jornadas]

    matches = await db.matches.find({
        "jornada_id": {"$in": jornada_ids}, "status": "finished",
        "home_score": {"$ne": None}, "away_score": {"$ne": None},
    }).to_list(None)

    table = {
        t["_id"]: {
            "id": str(t["_id"]), "name": t["name"],
            "short_name": t.get("short_name", ""), "shield_url": t.get("shield_url", ""),
            "pj": 0, "pg": 0, "pe": 0, "pp": 0, "gf": 0, "gc": 0,
        }
        for t in teams
    }

    for m in matches:
        home_id, away_id = m["home_team_id"], m["away_team_id"]
        if home_id not in table or away_id not in table:
            continue
        home_score, away_score = m["home_score"], m["away_score"]
        h, a = table[home_id], table[away_id]

        h["pj"] += 1
        a["pj"] += 1
        h["gf"] += home_score
        h["gc"] += away_score
        a["gf"] += away_score
        a["gc"] += home_score

        if home_score > away_score:
            h["pg"] += 1
            a["pp"] += 1
        elif home_score < away_score:
            a["pg"] += 1
            h["pp"] += 1
        else:
            h["pe"] += 1
            a["pe"] += 1

    standings = []
    for row in table.values():
        dg = row["gf"] - row["gc"]
        pts = row["pg"] * 3 + row["pe"]
        standings.append({**row, "dg": dg, "pts": pts})

    standings.sort(key=lambda r: (-r["pts"], -r["dg"], -r["gf"]))
    for i, row in enumerate(standings):
        row["position"] = i + 1

    return standings


@router.get("/standings")
async def get_standings():
    competition = await get_active_competition()
    standings = await compute_standings(competition)
    return {"competition": competition, "standings": standings}


# Margen tras end_date durante el que una jornada con partidos pendientes no se cierra.
PENDING_GRACE = timedelta(days=3)


@router.get("/jornadas/current")
async def get_current_jornada():
    now = datetime.utcnow()
    competition = await get_active_competition()

    # Step 1: Find jornada with is_active = true
    # Nunca debería haber más de una jornada activa por competición, pero
    # datos legacy pueden dejar jornadas viejas marcadas is_active=true. Solo
    # se consideran las de la temporada en curso (en liga_mx); entre ellas gana
    # la de start_date más reciente (mismo criterio que el scheduler) y el
    # resto de esa misma temporada se desactiva. Las jornadas de otras
    # temporadas no se seleccionan ni se tocan.
    active_jornadas = await list_active_jornadas(db, competition)
    jornada = active_jornadas[0] if active_jornadas else None
    if len(active_jornadas) > 1:
        stray_ids = [j["_id"] for j in active_jornadas[1:]]
        await db.jornadas.update_many({"_id": {"$in": stray_ids}}, {"$set": {"is_active": False}})
        logger.warning(
            f"Múltiples jornadas activas para competition={competition}: "
            f"week_numbers={[j.get('week_number') for j in active_jornadas]}. "
            f"Se mantuvo week_number={jornada.get('week_number')} (start_date más reciente), resto desactivado."
        )

    # Step 2: If expired, auto-process and transition to next
    if jornada and jornada.get("end_date") and jornada["end_date"] < now and await is_superseded(db, jornada, competition):
        # Jornada vieja que ya fue reemplazada por una terminada más reciente:
        # se cierra sin procesar ni avanzar.
        logger.warning(
            f"Jornada {jornada['_id']} (week {jornada.get('week_number')}) reemplazada por una "
            f"terminada más reciente; se cierra sin procesar."
        )
        await db.jornadas.update_one(
            {"_id": jornada["_id"]}, {"$set": {"is_active": False, "status": "finished", "superseded": True}}
        )
        jornada = None
    elif jornada and jornada.get("end_date") and jornada["end_date"] < now and jornada.get("type") == "liguilla":
        # Las fases de liguilla solo se cierran con _process_liguilla_phase, igual
        # que en el scheduler: aquí no se procesa como jornada regular ni se avanza.
        # Sin partidos, con partidos pendientes, o si el cierre no ocurre o falla, la fase sigue
        # activa y se sigue sirviendo.
        pending = await db.matches.find_one({"jornada_id": jornada["_id"], "status": {"$ne": "finished"}})
        has_matches = await db.matches.count_documents({"jornada_id": jornada["_id"]}) > 0
        if pending is None and has_matches:
            import scheduler  # import diferido: scheduler no se carga al importar los routers

            start = jornada.get("start_date")
            if jornada.get("status") == "upcoming" and isinstance(start, datetime) and start <= now:
                await db.jornadas.update_one({"_id": jornada["_id"]}, {"$set": {"status": "in_progress"}})
                jornada["status"] = "in_progress"
            try:
                await scheduler._process_liguilla_phase(jornada)
            except Exception as exc:
                logger.error(f"Cierre de liguilla {jornada['_id']} falló: {exc}")
            else:
                fresh = await db.jornadas.find_one({"_id": jornada["_id"]})
                jornada = fresh if fresh and fresh.get("is_active") else None
    elif (jornada and jornada.get("end_date") and jornada["end_date"] < now
          and now - jornada["end_date"] < PENDING_GRACE
          and await db.matches.find_one(
              {"jornada_id": jornada["_id"], "status": {"$nin": list(SETTLED_STATUSES)}})):
        # El último partido suele acabar después de end_date (noche en México =
        # día siguiente en UTC): no se cierra con partidos pendientes.
        logger.info(f"Jornada {jornada.get('week_number')} vencida con partidos pendientes; se mantiene.")
    elif (jornada and jornada.get("end_date") and jornada["end_date"] < now
          and not await processing_busy(str(jornada["_id"]))):
        logger.info(f"Jornada {jornada['week_number']} expirada. Transitando...")
        proc_ok = True
        if not jornada.get("processed", False):
            try:
                proc_result = await _process_jornada_core(str(jornada["_id"]))
                if proc_result.get("skipped"):
                    proc_ok = False  # otra instancia la procesa: no se cierra sin puntos
                logger.info(
                    f"✅ Auto-proceso completado: "
                    f"scores={proc_result.get('scores_updated')}, "
                    f"quiniela={proc_result.get('quiniela_updated')} usuarios, "
                    f"fantasy={proc_result.get('fantasy_updated')} equipos, "
                    f"logros={proc_result.get('achievements_awarded')}"
                )
            except Exception as exc:
                proc_ok = False  # si falló, no se cierra: se reintenta en la siguiente petición
                logger.error(f"❌ Auto-proceso falló: {exc}")

        if proc_ok:
            await db.jornadas.update_one(
                {"_id": jornada["_id"]},
                {"$set": {"status": "finished", "is_active": False}}
            )
            next_jornada = await db.jornadas.find_one(
                next_week_query(jornada, competition), sort=[("start_date", -1)]
            )
            if next_jornada:
                await db.jornadas.update_one(
                    {"_id": next_jornada["_id"]},
                    {"$set": {"status": "upcoming", "is_active": True}}
                )
                await db.matches.update_many(
                    {"jornada_id": next_jornada["_id"]}, {"$set": {"locked": False}}
                )
                jornada = next_jornada
                jornada["status"] = "upcoming"
                jornada["is_active"] = True
                logger.info(f"Jornada {next_jornada['week_number']} activada automáticamente")
            else:
                jornada = None
                logger.info("No hay siguiente jornada disponible. Temporada terminada.")

    # Step 3: Fallback legacy status-based lookup
    if not jornada:
        fallback_filter = {"$and": [
            {"status": {"$in": ["upcoming", "in_progress"]}, "competition": competition},
            {"$or": [{"end_date": {"$exists": False}}, {"end_date": None}, {"end_date": {"$gte": now}}]},
        ]}
        if competition == "liga_mx":
            fallback_filter["$and"].append(season_query(config.CURRENT_SEASON))
            last_week = await last_finished_week(db, competition, config.CURRENT_SEASON)
            if last_week is not None:
                fallback_filter["$and"].append({"week_number": {"$gt": last_week}})
        jornada = await db.jornadas.find_one(
            fallback_filter, sort=[("week_number", 1), ("start_date", -1)]
        )
        if jornada:
            await db.jornadas.update_one(
                {"_id": jornada["_id"]}, {"$set": {"is_active": True}}
            )
            await db.matches.update_many(
                {"jornada_id": jornada["_id"]}, {"$set": {"locked": False}}
            )
            jornada["is_active"] = True
            logger.info(f"Jornada {jornada['week_number']} activada via fallback")

    if not jornada:
        logger.info(f"Sin jornada activa/próxima para competition={competition}. Entre jornadas.")
        return {
            "jornada": None,
            "status": "between_jornadas",
            "message": "No hay jornada activa en este momento. Vuelve pronto.",
        }

    # Step 4: Update status based on dates
    if jornada.get("start_date") and jornada["start_date"] <= now and jornada.get("status") == "upcoming":
        await db.jornadas.update_one(
            {"_id": jornada["_id"]}, {"$set": {"status": "in_progress"}}
        )
        jornada["status"] = "in_progress"

    # Step 5: Get matches
    matches = await db.matches.find({"jornada_id": jornada["_id"]}).to_list(100)

    # Step 5b: normalmente inalcanzable: Step 2 cierra las jornadas activas
    # vencidas y el fallback de Step 3 salta las vencidas. Se conserva por seguridad.
    # Auto-advance if ALL matches finished AND end_date passed
    if matches:
        finished_count = sum(1 for m in matches if m.get("status") == "finished")
        total_count = len(matches)
        end_date_passed = jornada.get("end_date") and jornada["end_date"] < now

        is_liguilla = jornada.get("type") == "liguilla"  # se cierra solo con _process_liguilla_phase
        if (total_count > 0 and finished_count == total_count and end_date_passed and not is_liguilla
                and not await processing_busy(str(jornada["_id"]))):
            logger.info(
                f"Jornada {jornada['week_number']}: todos {total_count} partidos finalizados "
                f"y fecha fin pasada. Avanzando automáticamente..."
            )
            proc_ok = True
            if not jornada.get("processed", False):
                try:
                    proc_result = await _process_jornada_core(str(jornada["_id"]))
                    if proc_result.get("skipped"):
                        proc_ok = False  # otra instancia la procesa: no se cierra sin puntos
                    logger.info(
                        f"✅ Auto-proceso: quiniela={proc_result.get('quiniela_updated')} usuarios, "
                        f"fantasy={proc_result.get('fantasy_updated')} equipos"
                    )
                except Exception as exc:
                    proc_ok = False  # si falló, no se cierra: se reintenta
                    logger.error(f"❌ Auto-proceso falló: {exc}")

            if proc_ok:
                await db.jornadas.update_one(
                    {"_id": jornada["_id"]},
                    {"$set": {"is_active": False, "status": "finished"}}
                )
                next_j = await db.jornadas.find_one(
                    next_week_query(jornada, competition), sort=[("start_date", -1)]
                )
                if next_j:
                    await db.jornadas.update_one(
                        {"_id": next_j["_id"]},
                        {"$set": {"is_active": True, "status": "upcoming"}}
                    )
                    await db.matches.update_many(
                        {"jornada_id": next_j["_id"]}, {"$set": {"locked": False}}
                    )
                    jornada = next_j
                    logger.info(
                        f"Jornada {next_j['week_number']} activada porque todos los partidos de "
                        f"Jornada {next_j['week_number'] - 1} terminaron"
                    )
                    matches = await db.matches.find({"jornada_id": jornada["_id"]}).to_list(100)
                else:
                    logger.info("No hay siguiente jornada — temporada completada.")

    # Get team details for each match
    for match in matches:
        home_team = await db.teams.find_one({"_id": match["home_team_id"]})
        away_team = await db.teams.find_one({"_id": match["away_team_id"]})

        match["id"] = str(match.pop("_id"))
        match["jornada_id"] = str(match["jornada_id"])

        match["home_team"] = {
            "id": str(home_team["_id"]),
            "name": home_team["name"],
            "short_name": home_team["short_name"],
            "shield_url": home_team["shield_url"]
        } if home_team else {
            "id": "unknown", "name": "Equipo Local",
            "short_name": "LOC", "shield_url": "https://via.placeholder.com/100"
        }
        match["away_team"] = {
            "id": str(away_team["_id"]),
            "name": away_team["name"],
            "short_name": away_team["short_name"],
            "shield_url": away_team["shield_url"]
        } if away_team else {
            "id": "unknown", "name": "Equipo Visitante",
            "short_name": "VIS", "shield_url": "https://via.placeholder.com/100"
        }

        match.pop("home_team_id", None)
        match.pop("away_team_id", None)

    jornada["id"] = str(jornada.pop("_id"))
    jornada["matches"] = matches
    return {"jornada": jornada}
