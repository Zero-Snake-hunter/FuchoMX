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


# Marcadores que la fuente automática dejó mal y que ya se verificaron en la prensa.
# Vuelta de la final del Apertura 2026 (13-dic, Estadio Akron): Chivas 2-1 Cruz Azul en los
# 90 minutos; global 3-3 y Cruz Azul campeón 5-4 en penales. La base tenía 1-1.
KNOWN_SCORE_FIXES = [
    {"season": "Apertura 2026", "phase": "final", "leg": "vuelta", "home": "GDL", "away": "CAZ",
     "home_score": 2, "away_score": 1,
     "source": "Diario Extra / Excélsior / UnoTV, 13-dic-2026"},
]


def _result(home: int, away: int) -> str:
    return "HOME" if home > away else ("AWAY" if away > home else "DRAW")


async def apply_score_corrections() -> list:
    """Corrige marcadores verificados y ajusta los puntos ya dados. Idempotente (una vez
    por partido). Hay que correrla ANTES de archivar y reiniciar los puntos de la temporada.

    Quiniela: +3 a quien acierta con el marcador correcto y -3 a quien solo acertaba con
    el equivocado. Once: se recalcula la jornada (el DT y los jugadores, solo la diferencia).
    """
    from seasons import season_query
    done = []
    for fix in KNOWN_SCORE_FIXES:
        teams = {t["short_name"]: t["_id"] async for t in db.teams.find({"short_name": {"$in": [fix["home"], fix["away"]]}})}
        if len(teams) < 2:
            continue
        jornada = await db.jornadas.find_one({"$and": [{"type": "liguilla", "phase": fix["phase"]}, season_query(fix["season"])]})
        if not jornada:
            continue
        match = await db.matches.find_one({
            "jornada_id": jornada["_id"], "leg": fix["leg"],
            "home_team_id": teams[fix["home"]], "away_team_id": teams[fix["away"]]})
        if not match:
            continue
        key = f"score_fix:{match['_id']}"
        if await db.config.find_one({"_id": key}):
            continue
        old = _result(match.get("home_score") or 0, match.get("away_score") or 0)
        new = _result(fix["home_score"], fix["away_score"])
        changes = []
        if old != new:
            async for sel in db.quiniela_selections.find({"match_id": match["_id"]}):
                delta = (3 if sel.get("selection") == new else 0) - (3 if sel.get("selection") == old else 0)
                if not delta:
                    continue
                logged = await db.points_log.find_one(
                    {"user_id": sel["user_id"], "jornada_id": jornada["_id"], "source": "QUINIELA"})
                if logged:
                    await db.points_log.update_one({"_id": logged["_id"]}, {"$inc": {"points": delta}})
                elif delta > 0:
                    await db.points_log.insert_one({"user_id": sel["user_id"], "jornada_id": jornada["_id"],
                                                    "source": "QUINIELA", "points": delta,
                                                    "created_at": datetime.utcnow()})
                await db.users.update_one({"_id": sel["user_id"]}, {"$inc": {"total_points": delta}})
                changes.append({"user_id": str(sel["user_id"]), "delta": delta})
        before = {"home_score": match.get("home_score"), "away_score": match.get("away_score")}
        await db.matches.update_one({"_id": match["_id"]},
                                    {"$set": {"home_score": fix["home_score"], "away_score": fix["away_score"]}})
        from fantasy_scoring import calculate_fantasy_points
        await calculate_fantasy_points(str(jornada["_id"]))
        await db.config.insert_one({"_id": key, "applied_at": datetime.utcnow(), "before": before,
                                    "after": {"home_score": fix["home_score"], "away_score": fix["away_score"]},
                                    "quiniela_changes": changes, "source": fix["source"]})
        logger.info(f"🛠️ Marcador corregido {fix['home']}-{fix['away']} ({fix['leg']}): {before} → "
                    f"{fix['home_score']}-{fix['away_score']}; quiniela ajustada a {len(changes)} usuarios")
        done.append(key)
    return done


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
