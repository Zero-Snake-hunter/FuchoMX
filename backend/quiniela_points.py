"""Abono idempotente de puntos de quiniela y recuperación de los que faltan."""
from datetime import datetime, timedelta

import config
from database import db
from seasons import season_query


def match_result(match: dict) -> str:
    home, away = match["home_score"], match["away_score"]
    return "HOME" if home > away else ("AWAY" if away > home else "DRAW")


async def logged_points(user_id, jornada_id) -> list:
    return await db.points_log.find(
        {"user_id": user_id, "jornada_id": jornada_id, "source": "QUINIELA"}
    ).to_list(100)


async def add_missing_points(user_id, jornada_id, points: int) -> int:
    """Deja al usuario con al menos `points` de quiniela en la jornada. Retorna lo
    abonado: nunca duplica ni resta puntos ya dados."""
    logged = await logged_points(user_id, jornada_id)
    missing = points - sum(e.get("points", 0) for e in logged)
    if missing <= 0:
        return 0
    if logged:
        await db.points_log.update_one({"_id": logged[0]["_id"]}, {"$inc": {"points": missing}})
    else:
        await db.points_log.insert_one({
            "user_id": user_id, "jornada_id": jornada_id, "source": "QUINIELA",
            "points": missing, "created_at": datetime.utcnow(),
        })
    await db.users.update_one({"_id": user_id}, {"$inc": {"total_points": missing}})
    return missing


async def recover_quiniela_points(dry_run: bool = True) -> dict:
    """Revisa las jornadas regulares terminadas de la temporada en curso y abona
    los aciertos que no se sumaron. No aplica castigos ni bonus.

    Solo cuentan partidos terminados cuya hora cae dentro de su jornada y picks
    enviados antes de que el partido empezara.
    """
    now = datetime.utcnow()
    jornadas = await db.jornadas.find({"$and": [
        # superseded: cerrada a propósito sin procesar, sus puntos no se abonan.
        {"competition": "liga_mx", "status": "finished", "type": {"$ne": "liguilla"},
         "superseded": {"$ne": True}},
        season_query(config.CURRENT_SEASON),
    ]}).sort("week_number", 1).to_list(100)
    report, totals = [], {}
    for j in jornadas:
        start, end = j.get("start_date"), j.get("end_date")
        if not isinstance(start, datetime) or not isinstance(end, datetime) or start > now:
            continue
        matches = await db.matches.find({"jornada_id": j["_id"]}).to_list(100)
        valid, no_result = {}, 0
        for m in matches:
            kickoff = m.get("start_at")
            if (m.get("status") == "finished" and m.get("home_score") is not None
                    and m.get("away_score") is not None and isinstance(kickoff, datetime)
                    and start - timedelta(days=2) <= kickoff <= min(now, end + timedelta(days=7))):
                valid[m["_id"]] = m
            else:
                no_result += 1
        earned, late = {}, 0
        async for pick in db.quiniela_selections.find({"jornada_id": j["_id"]}):
            m = valid.get(pick.get("match_id"))
            if not m:
                continue
            sent = pick.get("submitted_at")
            if not isinstance(sent, datetime) or sent >= m["start_at"]:
                late += 1
                continue
            earned.setdefault(pick["user_id"], 0)
            if pick.get("selection") == match_result(m):
                earned[pick["user_id"]] += 3
        users = []
        for user_id, points in earned.items():
            had = sum(e.get("points", 0) for e in await logged_points(user_id, j["_id"]))
            missing = points - had
            if missing <= 0:
                continue
            if not dry_run:
                missing = await add_missing_points(user_id, j["_id"], points)
            user = await db.users.find_one({"_id": user_id}) or {}
            name = user.get("display_name") or str(user_id)
            users.append({"user_id": str(user_id), "display_name": name, "points": missing})
            totals[name] = totals.get(name, 0) + missing
        report.append({
            "week_number": j.get("week_number"), "matches": len(matches),
            "matches_counted": len(valid), "matches_without_result": no_result,
            "late_picks_ignored": late, "users": users,
        })
    return {"dry_run": dry_run, "jornadas": report, "totals": totals}
