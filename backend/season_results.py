"""Cierre automático de resultados de torneo: campeón y calificación del bracket.

1) KNOWN_RESULTS: resultados ya jugados y verificados en la prensa. Se aplican solos
   al arrancar (sin que nadie los capture) y se califica el bracket una sola vez.
2) auto_resolve_champion: para finales futuras que terminen empatadas en el global,
   busca la tanda de penales en el feed (365Scores) y define al campeón solo.
   OJO: los nombres de campo de penales del feed NO están verificados contra una
   final real; el lector es tolerante y, si no encuentra nada, deja un aviso en el log.
"""
import logging
from datetime import datetime, timedelta

import config
from database import db

logger = logging.getLogger(__name__)

# Fuente: AFP / Excélsior / Diario de México, 13-dic-2026: Cruz Azul venció 5-4 en
# penales a Chivas (global 3-3) en la vuelta de la final del Apertura 2026.
KNOWN_RESULTS = {
    "Apertura 2026": {"champion": "CAZ", "detail": "Cruz Azul 5-4 en penales vs Chivas (global 3-3), 13-dic-2026"},
}


def shootout_scores(game: dict) -> tuple | None:
    """(penales_local, penales_visita) si el partido del feed trae tanda de penales."""
    home, away = game.get("homeCompetitor") or {}, game.get("awayCompetitor") or {}
    for key in ("penaltyScore", "penaltiesScore", "penalties", "shootoutScore", "penScore", "scorePenalty"):
        h, a = home.get(key), away.get(key)
        if isinstance(h, (int, float)) and isinstance(a, (int, float)) and h >= 0 and a >= 0 and h != a:
            return int(h), int(a)
    for key in ("penaltyScore", "penalties", "shootoutScore", "scorePenalty"):  # a nivel partido: [h, a]
        pair = game.get(key)
        if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0] != pair[1]:
            return int(pair[0]), int(pair[1])
    return None


async def apply_known_results(now: datetime | None = None) -> list:
    """Idempotente. Define el campeón conocido y califica el bracket de esa temporada una vez."""
    from bracket_points import grade_bracket
    done = []
    for season, info in KNOWN_RESULTS.items():
        res = await db.liguilla_results.find_one({"temporada": season}) or {}
        if not res.get("champion"):
            await db.liguilla_results.update_one(
                {"temporada": season},
                {"$set": {"champion": info["champion"], "champion_source": "known_results",
                          "updated_at": datetime.utcnow()}},
                upsert=True,
            )
            logger.info(f"🏆 Campeón {season} definido automáticamente: {info['champion']} ({info['detail']})")
        elif res["champion"] != info["champion"]:
            # Un campeón capturado a mano que no coincide con el resultado verificado:
            # no se califica con un valor dudoso (podría premiar a quien no acertó).
            logger.warning(f"⚠️ {season}: el campeón guardado ({res['champion']!r}) no coincide con el "
                           f"verificado ({info['champion']!r}); no se califica el bracket. Revisar en admin.")
            continue
        if not res.get("graded_at"):
            result = await grade_bracket(season)
            if result.get("champion") != info["champion"]:
                logger.warning(f"⚠️ Bracket {season} no se marcó como calificado: el cuadro no reconoce al "
                               f"campeón {info['champion']!r} ({result}). Se reintenta en el siguiente ciclo.")
                continue
            await db.liguilla_results.update_one({"temporada": season}, {"$set": {"graded_at": datetime.utcnow()}})
            logger.info(f"🏆 Bracket {season} calificado: {result}")
            done.append((season, result))
    return done


async def auto_resolve_champion(season: str | None = None) -> str | None:
    """Final terminada con global empatado y sin campeón: lo toma de la tanda de penales del feed."""
    from liguilla_bracket import build_rounds
    from routers import liguilla
    from bracket_points import grade_bracket
    from services.scores_service import _fetch_365scores

    season = season or config.CURRENT_SEASON
    results = await db.liguilla_results.find_one({"temporada": season}) or {}
    if results.get("champion"):
        return None
    teams = await liguilla._bracket_teams("liga_mx")
    matches = await liguilla._season_liguilla(season, teams)
    rounds = build_rounds(matches, teams, None)
    final = rounds.get("final")
    if not final or not final.get("complete") or rounds.get("champion"):
        return None
    ids = {m.get("ext_id_365") for m in matches.get("final", []) if m.get("ext_id_365")}
    starts = [m["start_at"] for m in matches.get("final", []) if isinstance(m.get("start_at"), datetime)]
    if not ids or not starts:
        return None
    games = await _fetch_365scores(min(starts) - timedelta(days=1), max(starts) + timedelta(days=2))
    short_by_id = {t["id"]: t["short_name"] for t in teams.values()}
    tally: dict = {}
    for g in games:
        if g.get("id") not in ids:
            continue
        pens = shootout_scores(g)
        if not pens:
            continue
        match = next((m for m in matches["final"] if m.get("ext_id_365") == g["id"]), None)
        if not match:
            continue
        home, away = short_by_id.get(str(match["home_team_id"])), short_by_id.get(str(match["away_team_id"]))
        winner = home if pens[0] > pens[1] else away
        tally[winner] = tally.get(winner, 0) + 1
    if len(tally) != 1:
        logger.warning(f"Final {season} empatada y sin tanda de penales legible en el feed: {tally or 'sin datos'}")
        return None
    champion = next(iter(tally))
    await db.liguilla_results.update_one(
        {"temporada": season},
        {"$set": {"champion": champion, "champion_source": "feed_penales", "updated_at": datetime.utcnow()}},
        upsert=True,
    )
    logger.info(f"🏆 Campeón {season} por penales (feed): {champion}")
    result = await grade_bracket(season)
    if result.get("champion") == champion:
        await db.liguilla_results.update_one({"temporada": season}, {"$set": {"graded_at": datetime.utcnow()}})
    return champion
