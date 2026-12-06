"""Tabla del Once por temporada: puntos por jornada más los castigos y ajustes visibles."""
from database import db
from seasons import season_query

# Solo cuentan los marcados `visible`: los anteriores a esta regla no se muestran.
ONCE_VISIBLE_SOURCES = ["ONCE_PENALIZACION", "ONCE_BONUS_NUEVO", "ONCE_INICIO"]


async def season_jornada_ids(competition: str, season: str) -> list:
    query = {"competition": competition}
    if competition == "liga_mx":
        query = {"$and": [query, season_query(season)]}
    return [j["_id"] for j in await db.jornadas.find(query, {"_id": 1}).to_list(1000)]


async def visible_adjustments(jornada_ids: list, sources: list = ONCE_VISIBLE_SOURCES) -> dict:
    entries = await db.points_log.find(
        {"jornada_id": {"$in": jornada_ids}, "source": {"$in": sources}, "visible": True}
    ).to_list(100000)
    totals: dict = {}
    for entry in entries:
        totals[entry["user_id"]] = totals.get(entry["user_id"], 0) + entry.get("points", 0)
    return totals


async def season_totals(jornada_ids: list) -> tuple[dict, dict]:
    """(puntos por usuario, jornadas jugadas por usuario)."""
    totals: dict = {}
    played: dict = {}
    for log in await db.fantasy_points_log.find({"jornada_id": {"$in": jornada_ids}}).to_list(100000):
        totals[log["user_id"]] = totals.get(log["user_id"], 0) + log.get("total_points", 0)
        played[log["user_id"]] = played.get(log["user_id"], 0) + 1
    for user_id, points in (await visible_adjustments(jornada_ids)).items():
        totals[user_id] = totals.get(user_id, 0) + points
    return totals, played
