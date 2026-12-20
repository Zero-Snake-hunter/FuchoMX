"""Puntos del bracket de Liguilla (cuartos 5, semis 10, campeón 25).

Antes la app prometía estos puntos pero nada los calculaba. Se califican solos
cuando cierra cada fase de la liguilla (y de nuevo con la final); es idempotente:
cada (usuario, temporada, etapa) se abona una sola vez.
"""
import logging
from datetime import datetime

import config
from database import db, get_active_competition

logger = logging.getLogger(__name__)

POINTS = {"cuartos": 5, "semis": 10, "campeon": 25}
# Equipos que avanzan en cada etapa: una etapa solo se abona cuando está completa,
# para que los aciertos que se definen después no se pierdan.
STAGE_SIZE = {"cuartos": 4, "semis": 2, "campeon": 1}


def actual_results(rounds: dict) -> dict:
    """Ids de equipos que ya se sabe que avanzaron, a partir del cuadro."""
    def winners(ties):
        return {t["winner_id"] for t in ties if t and t.get("winner_id")}

    champion = rounds.get("champion")
    return {
        "cuartos": winners(rounds.get("cuartos") or []),
        "semis": winners(rounds.get("semis") or []),
        "campeon": {champion["id"]} if champion else set(),
    }


def score_prediction(pred: dict, actual: dict) -> dict:
    """Puntos por etapa. Se compara por conjuntos: no importa en qué casilla
    del cuadro puso el usuario cada equipo, sino si ese equipo avanzó."""
    def first_unique(values, limit):
        out: list = []
        for x in values or []:
            if str(x) not in out:
                out.append(str(x))
        return set(out[:limit])  # nunca más picks de los que tiene la etapa

    picks = {
        "cuartos": first_unique(pred.get("cuartos_picks"), STAGE_SIZE["cuartos"]),
        "semis": first_unique(pred.get("semis_picks"), STAGE_SIZE["semis"]),
        "campeon": {str(pred["champion"])} if pred.get("champion") else set(),
    }
    return {stage: len(picks[stage] & {str(i) for i in actual[stage]}) * POINTS[stage] for stage in POINTS}


async def grade_bracket(season: str | None = None) -> dict:
    from liguilla_bracket import build_rounds
    from routers import liguilla

    season = season or config.CURRENT_SEASON
    competition = await get_active_competition()
    teams = await liguilla._bracket_teams(competition)
    matches = await liguilla._season_liguilla(season, teams)
    results = await db.liguilla_results.find_one({"temporada": season})
    rounds = build_rounds(matches, teams, results.get("champion") if results else None)
    actual = actual_results(rounds)

    awarded = users = 0
    async for pred in db.bracket_predictions.find({"temporada": season}):
        users += 1
        scored = score_prediction(pred, actual)
        for stage, points in scored.items():
            if points <= 0 or len(actual[stage]) < STAGE_SIZE[stage]:
                continue
            key = {"user_id": pred["user_id"], "source": "BRACKET", "temporada": season, "stage": stage}
            if await db.points_log.find_one(key):
                continue
            await db.points_log.insert_one({**key, "points": points, "created_at": datetime.utcnow()})
            if season == config.CURRENT_SEASON:
                await db.users.update_one({"_id": pred["user_id"]}, {"$inc": {"total_points": points}})
            else:
                # Temporada ya cerrada: sus puntos viven en el archivo, no en los
                # totales de la temporada nueva (que arrancó en 0).
                await db.season_archives.update_one(
                    {"season": season, "user_id": pred["user_id"]},
                    {"$inc": {"quiniela_points": points}, "$setOnInsert": {"archived_at": datetime.utcnow()}},
                    upsert=True,
                )
            awarded += 1

    pending_champion = bool(rounds.get("final")) and not rounds.get("champion") and bool(rounds["final"].get("complete"))
    if pending_champion:
        logger.warning(f"Bracket {season}: final terminada sin campeón definido (empate global); "
                       "falta el ganador de penales (POST /admin/bracket/update)")
    return {"season": season, "predictions": users, "awards": awarded, "champion_pending": pending_champion,
            "champion": (rounds.get("champion") or {}).get("short_name")}
