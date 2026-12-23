import asyncio
import logging
import re
from datetime import datetime
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, status

from achievements import award_achievement
import config
from config import ADMIN_EMAIL, ADMIN_DISPLAY_NAME
from database import db, get_active_competition
from dependencies import get_current_user, get_optional_user
from match_state import has_started
from fantasy_scoring import (
    dt_points_for, group_stats_by_player, playable_player_stats, score_player_matches,
)
from names import is_reserved
from models import FantasyLineupSubmit, FantasyTeamCreate
from once_ranking import season_jornada_ids, season_totals, visible_adjustments

logger = logging.getLogger(__name__)

router = APIRouter()


def _visible_user_name(user: dict) -> str:
    """Nombre de usuario a mostrar en rankings — ver leagues.py:_visible_display_name."""
    name = user.get("display_name", "Unknown") if user else "Unknown"
    if user and user.get("email") == ADMIN_EMAIL:
        return ADMIN_DISPLAY_NAME
    return name


# ── Rankings ──────────────────────────────────────────────────────────────────

async def _ranking_rows(user_ids: list) -> dict:
    """{user_id: (nombre de equipo, nombre visible)} en dos consultas."""
    users = await db.users.find({"_id": {"$in": user_ids}}).to_list(len(user_ids) or 1)
    teams = await db.fantasy_teams.find({"user_id": {"$in": user_ids}}).to_list(len(user_ids) or 1)
    team_names = {t["user_id"]: t.get("name", "Unknown") for t in teams}
    return {
        u["_id"]: (team_names.get(u["_id"]) or f"{_visible_user_name(u)} - FC", _visible_user_name(u))
        for u in users
    }


def _ranked(rows: list) -> list:
    rows.sort(key=lambda r: (-r["total_points"], r["team_name"]))
    for idx, row in enumerate(rows[:100], 1):
        row["rank"] = idx
    return rows[:100]


@router.get("/fantasy/rankings/jornada/{jornada_id}")
async def get_fantasy_jornada_rankings(jornada_id: str, current_user: Optional[dict] = Depends(get_optional_user)):
    own_id = current_user["_id"] if current_user else None
    try:
        jornada_obj_id = ObjectId(jornada_id)
    except Exception:
        raise HTTPException(status_code=400, detail="ID de jornada inválido")
    logs = await db.fantasy_points_log.find({"jornada_id": jornada_obj_id}).to_list(1000)
    by_user = {log["user_id"]: log for log in logs}
    # El punto de partida de un jugador nuevo no pertenece a una jornada.
    adjustments = await visible_adjustments([jornada_obj_id], ["ONCE_PENALIZACION", "ONCE_BONUS_NUEVO"])

    identities = await _ranking_rows(list({*by_user, *adjustments}))
    rankings = []
    for user_id, (team_name, user_name) in identities.items():
        log = by_user.get(user_id, {})
        adjustment = adjustments.get(user_id, 0)
        rankings.append({
            "user_id": str(user_id),
            "team_name": team_name,
            "user_name": user_name,
            "total_points": log.get("total_points", 0) + adjustment,
            "adjustment_points": adjustment,
            "dt_points": log.get("dt_points", 0),
            # La alineación de cada quien es privada: solo se devuelve la propia.
            "players_breakdown": log.get("players_breakdown", []) if user_id == own_id else []
        })

    return {"rankings": _ranked(rankings), "jornada_id": jornada_id}


@router.get("/fantasy/rankings/general")
async def get_fantasy_general_rankings():
    """Tabla del Once de la temporada en curso."""
    competition = await get_active_competition()
    totals, played = await season_totals(await season_jornada_ids(competition, config.CURRENT_SEASON))
    identities = await _ranking_rows(list(totals))
    rankings = [
        {
            "user_id": str(user_id),
            "team_name": team_name,
            "user_name": user_name,
            "total_points": totals[user_id],
            "jornadas_played": played.get(user_id, 0),
        }
        for user_id, (team_name, user_name) in identities.items()
    ]
    return {"rankings": _ranked(rankings)}


# ── Team & lineup ──────────────────────────────────────────────────────────────

@router.post("/fantasy/team")
async def create_or_update_fantasy_team(
    team_data: FantasyTeamCreate,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "admin" and is_reserved(team_data.name):
        raise HTTPException(status_code=400, detail="Ese nombre está reservado, elige otro")

    existing_team = await db.fantasy_teams.find_one({"user_id": current_user["_id"]})
    if existing_team:
        await db.fantasy_teams.update_one(
            {"_id": existing_team["_id"]},
            {"$set": {"name": team_data.name}}
        )
        return {
            "message": "Nombre de equipo actualizado",
            "team_id": str(existing_team["_id"]),
            "name": team_data.name
        }

    team_doc = {
        "user_id": current_user["_id"],
        "name": team_data.name,
        "created_at": datetime.utcnow()
    }
    result = await db.fantasy_teams.insert_one(team_doc)
    logger.info(f"User {current_user['_id']} created fantasy team: {team_data.name}")
    return {
        "message": "Equipo fantasy creado",
        "team_id": str(result.inserted_id),
        "name": team_data.name
    }


@router.get("/fantasy/my-team")
async def get_my_fantasy_team(current_user: dict = Depends(get_current_user)):
    team = await db.fantasy_teams.find_one({"user_id": current_user["_id"]})
    if not team:
        return {
            "exists": False,
            "default_name": f"{current_user['display_name']} - FC"
        }
    return {
        "exists": True,
        "team_id": str(team["_id"]),
        "name": team["name"],
        "created_at": team["created_at"]
    }


@router.get("/players")
async def get_players(
    position: Optional[str] = None,
    team_id: Optional[str] = None,
    team_name: Optional[str] = None
):
    competition = await get_active_competition()
    query: dict = {"competition": competition, "in_squad": {"$ne": False}}

    if position:
        query["position"] = position
    if team_id:
        try:
            query["team_id"] = ObjectId(team_id)
        except Exception:
            query["team_id"] = team_id
    if team_name:
        query["team_name"] = {"$regex": re.escape(team_name[:60]), "$options": "i"}

    players = await db.players.find(query).to_list(1000)

    formatted_players = []
    for player in players:
        try:
            team_id_val = player.get("team_id")
            team = None
            if team_id_val:
                if isinstance(team_id_val, ObjectId):
                    team = await db.teams.find_one({"_id": team_id_val})
                else:
                    try:
                        team = await db.teams.find_one({"_id": ObjectId(str(team_id_val))})
                    except Exception:
                        pass

            formatted_players.append({
                "id": str(player["_id"]),
                "name": player.get("name", ""),
                "number": player.get("number") or 0,
                "position": player.get("position", ""),
                "team_name": player.get("team_name", ""),
                "nationality": player.get("nationality", ""),
                "photo": player.get("photo", ""),
                "goals": player.get("goals", 0),
                "assists": player.get("assists", 0),
                "appearances": player.get("appearances", 0),
                "rating": player.get("rating", "0"),
                "team": {
                    "id": str(team["_id"]),
                    "name": team["name"],
                    "short_name": team.get("short_name", ""),
                    "shield_url": team.get("shield_url", "")
                } if team else None,
            })
        except Exception as e:
            logger.error(f"Error formatting player: {e}")
            continue

    return {"players": formatted_players, "total": len(formatted_players)}


# Formación 4-3-3: cada puesto solo admite un jugador de su posición.
LINEUP_SLOTS = {"POR_1", "DEF_1", "DEF_2", "DEF_3", "DEF_4",
                "MED_1", "MED_2", "MED_3", "DEL_1", "DEL_2", "DEL_3"}


def _object_id(value) -> ObjectId:
    try:
        return ObjectId(str(value)) if value else None
    except Exception:
        return None


async def _validate_lineup(lineup: FantasyLineupSubmit, jornada: dict, matches: list) -> tuple:
    def reject(detail: str):
        raise HTTPException(status_code=400, detail=detail)

    if len(lineup.players) != 11:
        reject("Debes seleccionar exactamente 11 jugadores")
    slots = [p.get("position_slot") for p in lineup.players]
    if not all(isinstance(s, str) for s in slots) or set(slots) != LINEUP_SLOTS:
        reject("La formación debe ser 4-3-3: 1 portero, 4 defensas, 3 medios y 3 delanteros")
    player_ids = [_object_id(p.get("player_id")) for p in lineup.players]
    if None in player_ids:
        reject("Jugador inválido")
    if len(set(player_ids)) != 11:
        reject("No puedes repetir jugadores")

    # En liguilla solo juegan los equipos de la ronda.
    alive = None
    if jornada.get("type") == "liguilla":
        alive = {m["home_team_id"] for m in matches} | {m["away_team_id"] for m in matches}

    players = await db.players.find({"_id": {"$in": player_ids}}).to_list(11)
    by_id = {p["_id"]: p for p in players}
    competition = jornada.get("competition", "liga_mx")
    for slot, player_id in zip(slots, player_ids):
        player = by_id.get(player_id)
        if not player or player.get("competition", competition) != competition:
            reject("Jugador no encontrado")
        if player.get("position") != slot.split("_")[0]:
            reject(f"{player.get('name', 'Jugador')} no juega en la posición {slot.split('_')[0]}")
        if alive is not None and player.get("team_id") not in alive:
            reject(f"{player.get('name', 'Jugador')}: su equipo no juega esta ronda de liguilla")

    dt_team_id = _object_id(lineup.dt_team_id)
    if dt_team_id is None or not await db.teams.find_one({"_id": dt_team_id}):
        reject("Debes seleccionar un Director Técnico")
    if alive is not None and dt_team_id not in alive:
        reject("El equipo de tu DT no juega esta ronda de liguilla")
    return player_ids, dt_team_id


# Un solo proceso: en serie, dos envíos simultáneos no guardan dos alineaciones.
_submit_lock = asyncio.Lock()


@router.post("/fantasy/lineup")
async def submit_fantasy_lineup(
    lineup: FantasyLineupSubmit,
    current_user: dict = Depends(get_current_user)
):
    async with _submit_lock:
        return await _save_lineup(lineup, current_user)


async def _save_lineup(lineup: FantasyLineupSubmit, current_user: dict):
    team = await db.fantasy_teams.find_one({"user_id": current_user["_id"]})
    if not team:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Primero debes crear tu equipo fantasy"
        )

    try:
        jornada_id = ObjectId(lineup.jornada_id)
    except Exception:
        raise HTTPException(status_code=400, detail="ID de jornada inválido")

    existing = await db.fantasy_lineups.find_one({
        "fantasy_team_id": team["_id"],
        "jornada_id": jornada_id
    })
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ya enviaste tu alineación para esta jornada"
        )

    # El once se cierra con el primer partido que cuenta; los que se cargaron
    # ya empezados (closed_on_load) no puntúan y no lo cierran.
    matches = await db.matches.find({"jornada_id": jornada_id}).to_list(100)
    if any(has_started(m) for m in matches if not m.get("closed_on_load")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La jornada ya comenzó — el once se cierra con el primer partido"
        )

    jornada = await db.jornadas.find_one({"_id": jornada_id})
    if not jornada:
        raise HTTPException(status_code=404, detail="Jornada no encontrada")
    if not jornada.get("is_active") or not matches or any(m.get("locked") for m in matches):
        raise HTTPException(status_code=400, detail="Esta jornada no está abierta para el once")

    player_ids, dt_team_id = await _validate_lineup(lineup, jornada, matches)

    lineup_docs = [
        {
            "fantasy_team_id": team["_id"],
            "jornada_id": jornada_id,
            "player_id": player_id,
            "position_slot": p["position_slot"],
            "is_dt": False,
            "created_at": datetime.utcnow()
        }
        for p, player_id in zip(lineup.players, player_ids)
    ]
    lineup_docs.append({
        "fantasy_team_id": team["_id"],
        "jornada_id": jornada_id,
        "dt_team_id": dt_team_id,
        "position_slot": "DT",
        "is_dt": True,
        "created_at": datetime.utcnow()
    })

    try:
        await db.fantasy_lineups.insert_many(lineup_docs)
    except Exception as exc:  # DuplicateKeyError por el índice único (carrera)
        if "duplicate" in str(exc).lower() or "E11000" in str(exc):
            await db.fantasy_lineups.delete_many({
                "fantasy_team_id": team["_id"], "jornada_id": jornada_id,
                "_id": {"$in": [d.get("_id") for d in lineup_docs if d.get("_id")]},
            })
            raise HTTPException(status_code=400, detail="Ya enviaste tu alineación para esta jornada")
        raise
    await award_achievement(current_user["_id"], "first_lineup")

    return {
        "message": "Alineación guardada exitosamente",
        "jornada_id": lineup.jornada_id,
        "players_count": len(lineup_docs)
    }


@router.get("/fantasy/lineup/{jornada_id}")
async def get_fantasy_lineup(
    jornada_id: str,
    current_user: dict = Depends(get_current_user)
):
    team = await db.fantasy_teams.find_one({"user_id": current_user["_id"]})
    if not team:
        return {"submitted": False, "lineup": []}

    try:
        jornada_obj_id = ObjectId(jornada_id)
    except Exception:
        raise HTTPException(status_code=400, detail="ID de jornada inválido")

    lineup = await db.fantasy_lineups.find({
        "fantasy_team_id": team["_id"],
        "jornada_id": jornada_obj_id
    }).to_list(100)

    if not lineup:
        return {"submitted": False, "lineup": []}

    formatted_lineup = []
    for item in lineup:
        if item.get("is_dt"):
            dt_team = await db.teams.find_one({"_id": item.get("dt_team_id")})
            formatted_lineup.append({
                "position_slot": "DT",
                "is_dt": True,
                "team": {
                    "id": str(dt_team["_id"]),
                    "name": dt_team["name"],
                    "short_name": dt_team["short_name"],
                    "shield_url": dt_team["shield_url"]
                } if dt_team else None
            })
        else:
            player = await db.players.find_one({"_id": item["player_id"]})
            if player:
                player_team = await db.teams.find_one({"_id": player["team_id"]})
                formatted_lineup.append({
                    "position_slot": item["position_slot"],
                    "is_dt": False,
                    "player": {
                        "id": str(player["_id"]),
                        "name": player["name"],
                        "number": player.get("number") or 0,
                        "position": player["position"],
                        "team": {
                            "id": str(player_team["_id"]),
                            "name": player_team["name"],
                            "short_name": player_team["short_name"],
                            "shield_url": player_team["shield_url"]
                        } if player_team else None
                    }
                })

    return {"submitted": True, "lineup": formatted_lineup}


@router.get("/fantasy/results/{jornada_id}")
async def get_fantasy_results(
    jornada_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Retorna la alineación del usuario con puntos desglosados.
    Usa fantasy_points_log si ya fue procesado, o calcula en tiempo real.
    """
    jornada_obj_id = ObjectId(jornada_id)
    team = await db.fantasy_teams.find_one({"user_id": current_user["_id"]})
    if not team:
        return {"has_lineup": False, "players": [], "total_points": 0}

    # 1. Buscar en fantasy_points_log (ya procesado)
    log = await db.fantasy_points_log.find_one({
        "fantasy_team_id": team["_id"],
        "jornada_id": jornada_obj_id,
    })
    if log:
        return {
            "has_lineup":   True,
            "team_name":    team.get("name", "Mi Equipo"),
            "total_points": log.get("total_points", 0),
            "dt_points":    log.get("dt_points", 0),
            "players":      log.get("players_breakdown", []),
            "processed":    True,
            "jornada_id":   jornada_id,
        }

    # 2. Calcular en tiempo real si no está procesado
    lineup_items = await db.fantasy_lineups.find({
        "fantasy_team_id": team["_id"],
        "jornada_id": jornada_obj_id,
    }).to_list(100)

    if not lineup_items:
        return {"has_lineup": False, "players": [], "total_points": 0}

    all_stats = await playable_player_stats(jornada_obj_id, db)
    stats_by_player_id = group_stats_by_player(all_stats)
    matches = await db.matches.find({"jornada_id": jornada_obj_id}).to_list(100)

    players_result = []
    total_pts = 0
    dt_points = 0

    for item in lineup_items:
        if item.get("is_dt"):
            dt_points = dt_points_for(matches, item.get("dt_team_id"))
            total_pts += dt_points
            continue

        player_id = item.get("player_id")
        player = await db.players.find_one({"_id": player_id}) if player_id else None
        if not player:
            continue

        player_team = await db.teams.find_one({"_id": player["team_id"]})
        position = player.get("position", "MED")
        rows = stats_by_player_id.get(player_id, [])
        result = score_player_matches(rows, position)
        total_pts += result["total_points"]

        players_result.append({
            "player_id":     str(player_id),
            "player_name":   player.get("name", "?"),
            "position":      position,
            "position_slot": item.get("position_slot"),
            "points":        result["total_points"],
            "breakdown":     result["breakdown"],
            "is_mvp":        any(r.get("man_of_the_match") for r in rows),
            "minutes":       sum(r.get("minutes", 0) for r in rows),
            "goals":         sum(r.get("goals", 0) for r in rows),
            "assists":       sum(r.get("assists", 0) for r in rows),
            "team_shield":   player_team.get("shield_url", "") if player_team else "",
            "team_name":     player_team.get("short_name", "") if player_team else "",
        })

    return {
        "has_lineup":   True,
        "team_name":    team.get("name", "Mi Equipo"),
        "total_points": total_pts,
        "dt_points":    dt_points,
        "players":      players_result,
        "processed":    len(all_stats) > 0,
        "jornada_id":   jornada_id,
    }
