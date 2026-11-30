from config import LEGACY_LIGUILLA_SEASON, LEGACY_REGULAR_SEASON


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
