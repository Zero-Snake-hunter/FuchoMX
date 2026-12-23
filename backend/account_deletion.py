"""Borrado definitivo de una cuenta y de todo lo que la identifica."""
import re

from database import db

USER_COLLECTIONS = (
    "quiniela_selections", "points_log", "fantasy_points_log", "bracket_predictions",
    "user_achievements", "user_streaks", "season_archives", "league_members",
)


async def delete_account(user: dict) -> None:
    """El documento del usuario se borra al final: si algo falla a medias, puede reintentarlo."""
    uid = user["_id"]

    # Sus ligas pasan al miembro más antiguo; si no hay nadie más, se borran.
    for league in await db.private_leagues.find({"owner_id": uid}).to_list(None):
        heir = await db.league_members.find_one(
            {"league_id": league["_id"], "user_id": {"$ne": uid}}, sort=[("joined_at", 1)])
        if heir:
            await db.private_leagues.update_one({"_id": league["_id"]}, {"$set": {"owner_id": heir["user_id"]}})
        else:
            await db.league_members.delete_many({"league_id": league["_id"]})
            await db.private_leagues.delete_one({"_id": league["_id"]})

    team_ids = [t["_id"] for t in await db.fantasy_teams.find({"user_id": uid}).to_list(None)]
    if team_ids:
        await db.fantasy_lineups.delete_many({"fantasy_team_id": {"$in": team_ids}})
        await db.fantasy_points_log.delete_many({"fantasy_team_id": {"$in": team_ids}})
    await db.fantasy_teams.delete_many({"user_id": uid})
    for name in USER_COLLECTIONS:
        await db[name].delete_many({"user_id": uid})
    await db.auth_rate_limits.delete_many(
        {"key": {"$regex": "^(login|recover):" + re.escape(user["email"].lower()) + r"(\||$)"}})
    await db.users.delete_one({"_id": uid})
