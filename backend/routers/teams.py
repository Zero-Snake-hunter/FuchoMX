import logging
from datetime import datetime

from bson import ObjectId
from fastapi import APIRouter, Depends

import config
from database import db, get_active_competition
from dependencies import get_current_user
from seasons import is_superseded, last_finished_week, list_active_jornadas, season_query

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


@router.get("/jornadas/current")
async def get_current_jornada():
    """Jornada vigente, SOLO LECTURA. Cerrar, procesar, activar la siguiente y sanear estados
    es trabajo del scheduler (scheduler.py): una petición pública no debe disparar escrituras."""
    now = datetime.utcnow()
    competition = await get_active_competition()

    # Solo jornadas de la temporada en curso; entre varias activas gana la de start_date más
    # reciente (mismo criterio que el scheduler, que además desactiva las sobrantes).
    active_jornadas = await list_active_jornadas(db, competition)
    jornada = active_jornadas[0] if active_jornadas else None

    if jornada and jornada.get("end_date") and jornada["end_date"] < now and await is_superseded(db, jornada, competition):
        jornada = None  # ya reemplazada por una terminada más reciente: el scheduler la cierra

    if not jornada:
        # Entre jornadas: se muestra la próxima de la temporada (sin activarla; la activa el scheduler).
        fallback_filter = {"$and": [
            {"status": {"$in": ["upcoming", "in_progress"]}, "competition": competition},
            {"$or": [{"end_date": {"$exists": False}}, {"end_date": None}, {"end_date": {"$gte": now}}]},
        ]}
        if competition == "liga_mx":
            fallback_filter["$and"].append(season_query(config.CURRENT_SEASON))
            last_week = await last_finished_week(db, competition, config.CURRENT_SEASON)
            if last_week is not None:
                fallback_filter["$and"].append({"week_number": {"$gt": last_week}})
        jornada = await db.jornadas.find_one(fallback_filter, sort=[("week_number", 1), ("start_date", -1)])

    if not jornada:
        logger.info(f"Sin jornada activa/próxima para competition={competition}. Entre jornadas.")
        return {
            "jornada": None,
            "status": "between_jornadas",
            "message": "No hay jornada activa en este momento. Vuelve pronto.",
        }

    # El estado que ve la app ya refleja las fechas, aunque el scheduler lo guarde en su siguiente ciclo.
    if jornada.get("start_date") and jornada["start_date"] <= now and jornada.get("status") == "upcoming":
        jornada["status"] = "in_progress"

    matches = await db.matches.find({"jornada_id": jornada["_id"]}).to_list(100)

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
