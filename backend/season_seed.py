"""Alta NO destructiva de las jornadas y partidos de una temporada regular.

No borra nada: si la jornada (temporada + número) o el partido ya existen, los
deja como están. Las jornadas se crean en "upcoming"; el scheduler abre solo la
primera cuando no hay ninguna activa (ver _auto_close_and_advance_jornada).
"""
import logging
from datetime import datetime, timedelta

from database import db

logger = logging.getLogger(__name__)


def _week_windows(fixtures: list) -> dict:
    weeks: dict = {}
    for week, _h, _a, start, _tv in fixtures:
        weeks.setdefault(week, []).append(datetime.fromisoformat(start))
    return weeks


async def seed_regular_season(season: str, fixtures: list, competition: str = "liga_mx") -> dict:
    teams = {t["short_name"]: t["_id"] for t in await db.teams.find({"competition": competition}).to_list(None)}
    needed = {sn for _w, h, a, _s, _t in fixtures for sn in (h, a)}
    missing = sorted(needed - set(teams))
    if missing:
        # No se crea nada a medias: faltan equipos en la base (p. ej. Atlante).
        logger.error(f"Seed {season}: faltan equipos en la base: {missing}")
        return {"season": season, "created": False, "missing_teams": missing}

    windows = _week_windows(fixtures)
    jornadas_created = matches_created = 0
    for week in sorted(windows):
        kicks = sorted(windows[week])
        jornada = await db.jornadas.find_one({"competition": competition, "week_number": week, "season": season,
                                              "type": {"$ne": "liguilla"}})
        if not jornada:
            res = await db.jornadas.insert_one({
                "competition": competition, "season": season, "week_number": week, "type": "regular",
                "title": f"{season} — Jornada {week}",
                # Las picks abren cuando el scheduler activa la jornada; start_date
                # solo marca desde cuándo cuentan castigos y bonus.
                "start_date": kicks[0].replace(hour=6, minute=0) - timedelta(days=3),
                "end_date": kicks[-1].replace(hour=18, minute=0) + timedelta(days=1),
                "status": "upcoming", "is_active": False, "processed": False,
                "created_at": datetime.utcnow(),
            })
            jornada = {"_id": res.inserted_id}
            jornadas_created += 1
        for w, home, away, start, tv in fixtures:
            if w != week:
                continue
            exists = await db.matches.find_one({
                "jornada_id": jornada["_id"], "home_team_id": teams[home], "away_team_id": teams[away]})
            if exists:
                continue
            await db.matches.insert_one({
                "jornada_id": jornada["_id"], "home_team_id": teams[home], "away_team_id": teams[away],
                "home_score": None, "away_score": None, "status": "scheduled",
                "start_at": datetime.fromisoformat(start), "tv": tv, "locked": True,
                "created_at": datetime.utcnow(),
            })
            matches_created += 1
    logger.info(f"Seed {season}: {jornadas_created} jornadas y {matches_created} partidos creados")
    return {"season": season, "created": True, "jornadas": jornadas_created, "matches": matches_created}


async def ensure_season_fixtures(season: str) -> dict | None:
    """Carga el calendario de la temporada en curso si hay datos para ella."""
    if season == "Clausura 2027":
        from clausura_2027_data import FIXTURES
        return await seed_regular_season(season, FIXTURES)
    return None
