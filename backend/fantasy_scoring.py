import logging
from datetime import datetime

from bson import ObjectId

from database import db

logger = logging.getLogger(__name__)

# ── Sistema de puntuación ─────────────────────────────────────────────────────

FANTASY_SCORING = {
    "minutes_played": {
        "threshold_60": 2,  # >= 60 minutos
        "under_60": 1       # < 60 minutos
    },
    "goals": {
        "POR": 6,
        "DEF": 6,
        "MED": 5,
        "DEL": 4
    },
    "assists": 3,
    "clean_sheet": {  # Portería a cero
        "POR": 5,
        "DEF": 4
    },
    "goals_conceded": {  # Por cada 2 goles recibidos (solo POR y DEF)
        "POR": -1,
        "DEF": -1
    },
    "yellow_card": -1,
    "red_card": -3,
    "penalty_saved": 5,
    "penalty_missed": -3,
    "own_goal": -3,
    "bonuses": {
        "man_of_the_match": 2,
        "brace": 1,          # 2 goles
        "hat_trick": 2,      # 3+ goles
        "keeper_4_saves": 1  # Portero con 4+ atajadas
    },
    "dt": {
        "team_win": 2,
        "team_draw": 1,
        "team_loss": 0
    }
}


_STAT_ALIASES = {
    "yellow_card": ("yellow_card", "yellow_cards"),
    "red_card": ("red_card", "red_cards"),
    "own_goal": ("own_goal", "own_goals"),
    "man_of_the_match": ("man_of_the_match", "is_mvp"),
}


def normalize_player_stats(stats: dict) -> dict:
    """Unifica los nombres de campo de las distintas fuentes (365Scores, ESPN,
    Mundial). Antes la ruta automática de ESPN guardaba plurales/is_mvp y el
    cálculo leía singulares, por lo que tarjetas, autogoles y MVP valían 0."""
    out = dict(stats)
    for canonical, names in _STAT_ALIASES.items():
        value = 0
        for n in names:
            v = stats.get(n)
            if v:
                value = v
                break
        out[canonical] = value
    return out


def derive_clean_sheet_fields(stats: dict, match: dict, team_id) -> dict:
    """Si la fuente no trae portería a cero / goles recibidos (ESPN), se
    derivan del marcador final y del equipo del jugador."""
    if (not match or team_id is None or match.get("status") != "finished"
            or match.get("home_score") is None or match.get("away_score") is None):
        return stats
    if "clean_sheet" in stats and "goals_conceded" in stats:
        return stats
    if team_id == match.get("home_team_id"):
        conceded = match.get("away_score") or 0
    elif team_id == match.get("away_team_id"):
        conceded = match.get("home_score") or 0
    else:
        return stats
    out = dict(stats)
    # Un suplente que jugó pocos minutos no carga con todos los goles del partido.
    if (stats.get("minutes") or 0) < 60:
        conceded = 0
        out.setdefault("goals_conceded", 0)
        out.setdefault("clean_sheet", False)
        return out
    out.setdefault("goals_conceded", conceded)
    out.setdefault("clean_sheet", conceded == 0)
    return out


def calculate_player_points(player_stats: dict, position: str) -> dict:
    """Calcula puntos fantasy de un jugador según sus estadísticas."""
    player_stats = normalize_player_stats(player_stats)
    points = 0
    breakdown = {}

    # Minutos jugados
    minutes = player_stats.get("minutes", 0)
    if minutes >= 60:
        points += FANTASY_SCORING["minutes_played"]["threshold_60"]
        breakdown["minutes"] = {"value": minutes, "points": 2, "label": "Minutos (≥60)"}
    elif minutes > 0:
        points += FANTASY_SCORING["minutes_played"]["under_60"]
        breakdown["minutes"] = {"value": minutes, "points": 1, "label": "Minutos (<60)"}

    # Goles
    goals = player_stats.get("goals", 0)
    if goals > 0:
        goal_points = goals * FANTASY_SCORING["goals"].get(position, 4)
        points += goal_points
        breakdown["goals"] = {"value": goals, "points": goal_points, "label": f"Goles ({position})"}
        if goals == 2:
            points += FANTASY_SCORING["bonuses"]["brace"]
            breakdown["brace"] = {"value": 1, "points": 1, "label": "Doblete"}
        elif goals >= 3:
            points += FANTASY_SCORING["bonuses"]["hat_trick"]
            breakdown["hat_trick"] = {"value": 1, "points": 2, "label": "Hat-trick"}

    # Asistencias
    assists = player_stats.get("assists", 0)
    if assists > 0:
        assist_points = assists * FANTASY_SCORING["assists"]
        points += assist_points
        breakdown["assists"] = {"value": assists, "points": assist_points, "label": "Asistencias"}

    # Portería a cero (solo POR y DEF)
    if position in ["POR", "DEF"]:
        clean_sheet = player_stats.get("clean_sheet", False)
        if clean_sheet and minutes >= 60:
            cs_points = FANTASY_SCORING["clean_sheet"].get(position, 0)
            points += cs_points
            breakdown["clean_sheet"] = {"value": 1, "points": cs_points, "label": "Portería a cero"}

        goals_conceded = player_stats.get("goals_conceded", 0)
        if goals_conceded >= 2:
            gc_penalty = (goals_conceded // 2) * FANTASY_SCORING["goals_conceded"].get(position, -1)
            points += gc_penalty
            breakdown["goals_conceded"] = {"value": goals_conceded, "points": gc_penalty, "label": "Goles recibidos"}

    # Portero — atajadas
    if position == "POR":
        saves = player_stats.get("saves", 0)
        if saves >= 4:
            points += FANTASY_SCORING["bonuses"]["keeper_4_saves"]
            breakdown["saves"] = {"value": saves, "points": 1, "label": "4+ Atajadas"}

        penalty_saved = player_stats.get("penalty_saved", 0)
        if penalty_saved > 0:
            ps_points = penalty_saved * FANTASY_SCORING["penalty_saved"]
            points += ps_points
            breakdown["penalty_saved"] = {"value": penalty_saved, "points": ps_points, "label": "Penalti atajado"}

    # Tarjetas
    yellow = player_stats.get("yellow_card", 0)
    if yellow > 0:
        yellow_points = yellow * FANTASY_SCORING["yellow_card"]
        points += yellow_points
        breakdown["yellow_card"] = {"value": yellow, "points": yellow_points, "label": "Tarjeta amarilla"}

    red = player_stats.get("red_card", 0)
    if red > 0:
        red_points = red * FANTASY_SCORING["red_card"]
        points += red_points
        breakdown["red_card"] = {"value": red, "points": red_points, "label": "Tarjeta roja"}

    penalty_missed = player_stats.get("penalty_missed", 0)
    if penalty_missed > 0:
        pm_points = penalty_missed * FANTASY_SCORING["penalty_missed"]
        points += pm_points
        breakdown["penalty_missed"] = {"value": penalty_missed, "points": pm_points, "label": "Penalti fallado"}

    own_goal = player_stats.get("own_goal", 0)
    if own_goal > 0:
        og_points = own_goal * FANTASY_SCORING["own_goal"]
        points += og_points
        breakdown["own_goal"] = {"value": own_goal, "points": og_points, "label": "Autogol"}

    if player_stats.get("man_of_the_match", False):
        points += FANTASY_SCORING["bonuses"]["man_of_the_match"]
        breakdown["motm"] = {"value": 1, "points": 2, "label": "⭐ Jugador del partido"}

    return {"total_points": points, "breakdown": breakdown}


async def playable_player_stats(jornada_obj_id, database) -> list:
    """Stats de la jornada que cuentan para Once: se excluyen los partidos que
    se cargaron ya empezados (closed_on_load), porque se conocía su resultado."""
    closed = await database.matches.find(
        {"jornada_id": jornada_obj_id, "closed_on_load": True}, {"_id": 1}
    ).to_list(100)
    closed_ids = {m["_id"] for m in closed}
    stats = await database.player_match_stats.find({"jornada_id": jornada_obj_id}).to_list(None)
    stats = [s for s in stats if s.get("match_id") not in closed_ids]
    # Si la jornada ya tiene filas de 365Scores, las del proveedor anterior (que
    # podían asignarse a otro jugador) no se suman.
    stats = [s for s in stats if "player_365_id" in s] or stats
    # Una sola fila por jugador y partido.
    unique = {(s.get("player_id"), s.get("match_id")): s for s in stats}
    return list(unique.values())


def score_player_matches(rows: list, position: str) -> dict:
    """Puntos de un jugador sumando cada partido de la jornada por separado
    (en liguilla una fase tiene ida y vuelta)."""
    total = 0
    breakdown: dict = {}
    for row in rows:
        result = calculate_player_points(row, position)
        total += result["total_points"]
        for key, entry in result["breakdown"].items():
            if key in breakdown:
                breakdown[key]["value"] += entry["value"]
                breakdown[key]["points"] += entry["points"]
            else:
                breakdown[key] = dict(entry)
    return {"total_points": total, "breakdown": breakdown}


def dt_points_for(matches: list, dt_team_id) -> int:
    """Puntos del DT sumando cada partido terminado de su equipo que cuente."""
    total = 0
    for match in matches:
        if match.get("closed_on_load") or match.get("status") != "finished":
            continue
        home, away = match.get("home_score") or 0, match.get("away_score") or 0
        if match.get("home_team_id") == dt_team_id:
            own, rival = home, away
        elif match.get("away_team_id") == dt_team_id:
            own, rival = away, home
        else:
            continue
        outcome = "team_win" if own > rival else ("team_draw" if own == rival else "team_loss")
        total += FANTASY_SCORING["dt"][outcome]
    return total


def group_stats_by_player(stats: list) -> dict:
    grouped: dict = {}
    for stat in stats:
        grouped.setdefault(stat["player_id"], []).append(stat)
    return grouped


async def calculate_fantasy_points(jornada_id: str) -> dict:
    """Calcula puntos fantasy para todos los equipos de una jornada."""
    jornada_obj_id = ObjectId(jornada_id)

    all_lineups = await db.fantasy_lineups.find({"jornada_id": jornada_obj_id}).to_list(None)

    team_lineups: dict = {}
    for lineup in all_lineups:
        team_id = lineup["fantasy_team_id"]
        team_lineups.setdefault(team_id, []).append(lineup)

    matches = await db.matches.find({"jornada_id": jornada_obj_id}).to_list(None)
    match_by_id = {m["_id"]: m for m in matches}
    player_team_cache: dict = {}
    stats_rows = []
    for stat in await playable_player_stats(jornada_obj_id, db):
        pid = stat.get("player_id")
        if pid is None:
            continue
        if pid not in player_team_cache:
            pdoc = await db.players.find_one({"_id": pid}, {"team_id": 1})
            player_team_cache[pid] = pdoc.get("team_id") if pdoc else None
        stat = derive_clean_sheet_fields(stat, match_by_id.get(stat.get("match_id")), player_team_cache[pid])
        stats_rows.append(stat)
    player_stats_map = group_stats_by_player(stats_rows)

    team_results = []

    for fantasy_team_id, lineup_items in team_lineups.items():
        fantasy_team = await db.fantasy_teams.find_one({"_id": fantasy_team_id})
        if not fantasy_team:
            continue
        user = await db.users.find_one({"_id": fantasy_team["user_id"]})
        if not user:
            continue

        team_total_points = 0
        players_breakdown = []
        dt_points = 0

        seen_players: set = set()
        dt_counted = False
        for item in lineup_items:
            if item.get("is_dt"):
                if dt_counted:
                    continue  # nunca más de un DT por equipo
                dt_counted = True
                dt_team_id = item.get("dt_team_id")
                if dt_team_id:
                    dt_points = dt_points_for(matches, dt_team_id)
                    team_total_points += dt_points
            else:
                player_id = item.get("player_id")
                if player_id in seen_players:
                    continue  # un jugador repetido no puntúa dos veces
                if player_id:
                    seen_players.add(player_id)
                if player_id and player_id in player_stats_map:
                    rows = player_stats_map[player_id]
                    position = rows[0].get("position", "MED")
                    result = score_player_matches(rows, position)
                    team_total_points += result["total_points"]
                    player = await db.players.find_one({"_id": player_id})
                    players_breakdown.append({
                        "player_id": str(player_id),
                        "player_name": player.get("name", "Unknown") if player else "Unknown",
                        "position": position,
                        "position_slot": item.get("position_slot"),
                        "points": result["total_points"],
                        "breakdown": result["breakdown"]
                    })

        # Guardar en fantasy_points_log
        previous = await db.fantasy_points_log.find({
            "fantasy_team_id": fantasy_team_id,
            "jornada_id": jornada_obj_id
        }).to_list(100)
        previous_points = sum(p.get("total_points", 0) for p in previous)
        await db.fantasy_points_log.delete_many({
            "fantasy_team_id": fantasy_team_id,
            "jornada_id": jornada_obj_id
        })
        await db.fantasy_points_log.insert_one({
            "fantasy_team_id": fantasy_team_id,
            "user_id": fantasy_team["user_id"],
            "jornada_id": jornada_obj_id,
            "total_points": team_total_points,
            "dt_points": dt_points,
            "players_breakdown": players_breakdown,
            "created_at": datetime.utcnow()
        })
        await db.users.update_one(
            {"_id": fantasy_team["user_id"]},
            # Solo la diferencia: reprocesar la jornada no suma dos veces.
            {"$inc": {"fantasy_total_points": team_total_points - previous_points}}
        )

        team_results.append({
            "fantasy_team_id": str(fantasy_team_id),
            "team_name": fantasy_team.get("name", "Unknown"),
            "user_name": user.get("display_name", "Unknown"),
            "user_email": user.get("email"),
            "total_points": team_total_points,
            "dt_points": dt_points,
            "players_count": len(players_breakdown),
            "players_breakdown": players_breakdown
        })

    team_results.sort(key=lambda x: x["total_points"], reverse=True)
    for idx, result in enumerate(team_results):
        result["rank"] = idx + 1

    return {"teams_processed": len(team_results), "rankings": team_results}
