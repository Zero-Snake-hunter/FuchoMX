import logging
from datetime import datetime

import config
from config import LEGACY_LIGUILLA_SEASON, LEGACY_REGULAR_SEASON

logger = logging.getLogger(__name__)


def jornada_season(jornada: dict) -> str:
    """Temporada de una jornada; si no tiene el campo, se deduce por su tipo."""
    if jornada.get("season"):
        return jornada["season"]
    if jornada.get("type") == "liguilla":
        return LEGACY_LIGUILLA_SEASON
    return LEGACY_REGULAR_SEASON


def season_query(season: str) -> dict:
    """Filtro de Mongo equivalente a jornada_season(j) == season.

    Devuelve un `$or` en la raíz del filtro. Si el llamador ya usa su propio
    `$or`, debe combinarlos con `{"$and": [filtro, season_query(...)]}`; dos
    claves `$or` en el mismo dict se sobrescriben.
    """
    clauses = [{"season": season}]
    missing = {"$or": [{"season": {"$exists": False}}, {"season": None}, {"season": ""}]}
    if season == LEGACY_LIGUILLA_SEASON:
        clauses.append({"$and": [missing, {"type": "liguilla"}]})
    if season == LEGACY_REGULAR_SEASON:
        clauses.append({"$and": [missing, {"type": {"$ne": "liguilla"}}]})
    return {"$or": clauses}


async def list_active_jornadas(db, competition: str, *, extra: dict | None = None,
                               season: str | None = None, limit: int = 20) -> list:
    """Jornadas activas de la competición (en liga_mx, solo de la temporada indicada
    o CURRENT_SEASON), ordenadas por start_date desc y luego _id desc."""
    conditions = [{"is_active": True, "competition": competition}]
    if competition == "liga_mx":
        conditions.append(season_query(season or config.CURRENT_SEASON))
    if extra:
        conditions.append(extra)
    return await (
        db.jornadas.find({"$and": conditions})
        .sort([("start_date", -1), ("_id", -1)])
        .limit(limit)
        .to_list(limit)
    )


async def select_active_jornada(db, competition: str, *, extra: dict | None = None, season: str | None = None):
    """Jornada activa de la competición elegida de forma determinista.

    En liga_mx solo considera la temporada indicada (por defecto CURRENT_SEASON);
    entre varias activas gana la de start_date más reciente y, a igualdad, la de
    _id más reciente (sin start_date queda al final; un start_date futuro gana
    a los pasados). Si hay más de una candidata se registra un warning. Otras
    competiciones no se filtran por temporada.
    """
    found = await list_active_jornadas(db, competition, extra=extra, season=season, limit=2)
    if len(found) > 1:
        logger.warning(
            "Varias jornadas activas en %s: %s",
            competition,
            [(str(j["_id"]), j.get("week_number")) for j in found],
        )
    return found[0] if found else None


def next_week_query(jornada: dict, competition: str) -> dict:
    """Filtro de la jornada siguiente (week_number + 1) en la misma temporada.

    Si week_number no es un entero devuelve un filtro que no coincide con nada.
    """
    week = jornada.get("week_number")
    if not isinstance(week, int) or isinstance(week, bool):
        return {"_id": None}
    return {"$and": [
        {"week_number": week + 1, "competition": competition},
        {"status": {"$ne": "finished"}},
        {"processed": {"$ne": True}},
        {"hidden": {"$ne": True}},
        season_query(jornada_season(jornada)),
    ]}


async def last_finished_week(db, competition: str, season: str):
    """Mayor week_number numérico con status finished de la temporada, o None."""
    last = await db.jornadas.find_one(
        {"$and": [
            {"competition": competition, "status": "finished", "week_number": {"$type": "number"},
             "superseded": {"$ne": True}, "hidden": {"$ne": True}},
            season_query(season),
        ]},
        sort=[("week_number", -1)],
    )
    if last and isinstance(last.get("week_number"), int):
        return last["week_number"]
    return None


async def is_superseded(db, jornada: dict, competition: str, now: datetime | None = None) -> bool:
    """True si la jornada ya venció y fue reemplazada por una más reciente ya cerrada.

    Requiere que la jornada tenga start_date y end_date, que end_date ya haya
    pasado y que no haya sido activada manualmente. La jornada que la reemplaza
    debe ser de la misma competición y temporada, estar finished y processed,
    haber empezado ya (start_date posterior al de esta y <= now) y no estar
    marcada como superseded.
    """
    now = now or datetime.utcnow()
    start, end = jornada.get("start_date"), jornada.get("end_date")
    if not isinstance(start, datetime) or not isinstance(end, datetime) or end >= now:
        return False
    if jornada.get("manual_activation") is True:
        return False
    newer = await db.jornadas.find_one({"$and": [
        {"competition": competition, "status": "finished", "processed": True,
         "_id": {"$ne": jornada["_id"]}, "superseded": {"$ne": True}, "hidden": {"$ne": True},
         "start_date": {"$gt": start, "$lte": now}},
        season_query(jornada_season(jornada)),
    ]})
    return newer is not None
