import logging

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


async def select_active_jornada(db, competition: str, *, extra: dict | None = None, season: str | None = None):
    """Jornada activa de la competición elegida de forma determinista.

    En liga_mx solo considera la temporada indicada (por defecto CURRENT_SEASON);
    entre varias activas gana la de start_date más reciente y, a igualdad, la de
    _id más reciente (sin start_date queda al final; un start_date futuro gana
    a los pasados). Si hay más de una candidata se registra un warning. Otras
    competiciones no se filtran por temporada.
    """
    conditions = [{"is_active": True, "competition": competition}]
    if competition == "liga_mx":
        conditions.append(season_query(season or config.CURRENT_SEASON))
    if extra:
        conditions.append(extra)
    found = await (
        db.jornadas.find({"$and": conditions})
        .sort([("start_date", -1), ("_id", -1)])
        .limit(2)
        .to_list(2)
    )
    if len(found) > 1:
        logger.warning(
            "Varias jornadas activas en %s: %s",
            competition,
            [(str(j["_id"]), j.get("week_number")) for j in found],
        )
    return found[0] if found else None
