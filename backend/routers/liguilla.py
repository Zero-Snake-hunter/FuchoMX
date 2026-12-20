import logging
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException

import config
from config import LEGACY_LIGUILLA_SEASON
from database import db, get_active_competition
from dependencies import get_admin_user, get_current_user, get_optional_user
from liguilla_bracket import build_rounds, has_started, season_matches
from models import BracketUpdateRequest, LiguillaLoadPhaseRequest
from routers.teams import compute_standings
from seasons import list_active_jornadas, season_query
from services.scores_service import _STATUS_MAP, _fetch_365scores, _normalize_name, _sanitize_score

logger = logging.getLogger(__name__)

router = APIRouter()


# ── Datos liguilla ────────────────────────────────────────────────────────────
LIGUILLA_CUARTOS_MATCHES = [
    {"home": "Pumas UNAM",  "away": "Club América",  "home_score": 3, "away_score": 3, "leg": "ida",    "date": "2026-05-08"},
    {"home": "Pachuca",     "away": "Toluca",         "home_score": 1, "away_score": 0, "leg": "ida",    "date": "2026-05-08"},
    {"home": "Guadalajara", "away": "Tigres UANL",   "home_score": 1, "away_score": 3, "leg": "ida",    "date": "2026-05-09"},
    {"home": "Cruz Azul",   "away": "Atlas",          "home_score": 3, "away_score": 2, "leg": "ida",    "date": "2026-05-09"},
    {"home": "Club América",  "away": "Pumas UNAM",  "home_score": 3, "away_score": 3, "leg": "vuelta", "date": "2026-05-12"},
    {"home": "Toluca",        "away": "Pachuca",      "home_score": 0, "away_score": 2, "leg": "vuelta", "date": "2026-05-12"},
    {"home": "Tigres UANL",  "away": "Guadalajara",  "home_score": 0, "away_score": 2, "leg": "vuelta", "date": "2026-05-13"},
    {"home": "Atlas",         "away": "Cruz Azul",    "home_score": 0, "away_score": 1, "leg": "vuelta", "date": "2026-05-13"},
]

LIGUILLA_SEMIS_MATCHES = [
    {"home": "Cruz Azul",   "away": "Guadalajara",  "home_score": 2, "away_score": 2,    "leg": "ida",    "date": "2026-05-14"},
    {"home": "Pumas UNAM",  "away": "Pachuca",       "home_score": 0, "away_score": 1,    "leg": "ida",    "date": "2026-05-15"},
    {"home": "Guadalajara", "away": "Cruz Azul",    "home_score": 1, "away_score": 2,    "leg": "vuelta", "date": "2026-05-16"},
    {"home": "Pachuca",     "away": "Pumas UNAM",   "home_score": None, "away_score": None, "leg": "vuelta", "date": "2026-05-17"},
]


# ── User-facing bracket ───────────────────────────────────────────────────────

def _prediction_filter(user_id, season: str) -> dict:
    """Predicción de un usuario en una temporada. Las guardadas antes de registrar
    la temporada son de LEGACY_LIGUILLA_SEASON."""
    value = {"$in": [season, None]} if season == LEGACY_LIGUILLA_SEASON else season
    return {"user_id": user_id, "temporada": value}


async def _bracket_teams(competition: str) -> dict:
    standings = await compute_standings(competition)
    return {
        row["id"]: {k: row[k] for k in ("position", "id", "name", "short_name", "shield_url")}
        for row in standings
    }


async def _season_liguilla(season: str, teams: dict) -> dict:
    by_name = {t["name"]: ObjectId(t["id"]) for t in teams.values()}
    return await season_matches(db, season, by_name)


@router.get("/liguilla/bracket")
async def get_liguilla_bracket(current_user: dict = Depends(get_optional_user)):
    competition = await get_active_competition()
    season = config.CURRENT_SEASON

    teams = await _bracket_teams(competition)
    teams_data = sorted(teams.values(), key=lambda t: t["position"])[:8]
    matches = await _season_liguilla(season, teams)
    results = await db.liguilla_results.find_one({"temporada": season})
    rounds = build_rounds(matches, teams, results.get("champion") if results else None)
    started = has_started(matches, _kickoff_now())

    # Provisional hasta que J17 (última jornada de temporada regular) termine —
    # antes de eso, los 8 clasificados de nuestra propia tabla pueden cambiar.
    j17 = await db.jornadas.find_one({"$and": [
        {"competition": competition, "week_number": 17, "type": {"$ne": "liguilla"}},
        season_query(season),
    ]})
    is_provisional = not (started or (j17 and j17.get("status") == "finished"))

    by_pos = {t["position"]: t for t in teams_data}

    def winner_of(tie):
        if not tie:
            return None
        return next((t for t in tie["teams"] if t["id"] == tie["winner_id"]), None)

    def short(team):
        return team["short_name"] if team else None

    cuartos_winners = [winner_of(tie) for tie in rounds["cuartos"]]
    semis_winners = [winner_of(tie) for tie in rounds["semis"]]

    if rounds["champion"]:
        bracket_status = "finalizado"
    elif rounds["final"]:
        bracket_status = "final"
    elif any(rounds["semis"]):
        bracket_status = "semifinales"
    else:
        bracket_status = "cuartos"

    # Cruces por sembrado, para capturar predicciones antes de que empiece la liguilla.
    seeds = [(1, "left", 1, 8), (2, "left", 4, 5), (3, "right", 2, 7), (4, "right", 3, 6)]
    bracket = {
        "temporada":        season,
        "status":           bracket_status,
        "is_provisional":   is_provisional,
        "predictions_open": not started,
        "teams":            teams_data,
        "rounds":           rounds,
        "cuartos": [
            {"match": n, "side": side, "home": by_pos.get(h), "away": by_pos.get(a),
             "winner": short(cuartos_winners[n - 1])}
            for n, side, h, a in seeds
        ],
        "semifinales": {
            side: {"home": cuartos_winners[i * 2], "away": cuartos_winners[i * 2 + 1],
                   "winner": short(semis_winners[i])}
            for i, side in enumerate(("left", "right"))
        },
        "final": {"home": semis_winners[0], "away": semis_winners[1], "champion": rounds["champion"]},
        "scoring": {"cuartos": 5, "semis": 10, "campeon": 25},
        "my_prediction": None,
    }

    if current_user:
        pred = await db.bracket_predictions.find_one(_prediction_filter(current_user["_id"], season))
        if pred:
            bracket["my_prediction"] = {
                "cuartos_picks": pred.get("cuartos_picks", []),
                "semis_picks":   pred.get("semis_picks", []),
                "champion":      pred.get("champion"),
            }

    return bracket


def _validate_bracket_picks(prediction: dict, teams: dict) -> tuple:
    """Máximo 4 equipos en cuartos y 2 en semis, sin repetir y de la liguilla; el
    campeón debe ser uno de los finalistas elegidos. Sin esto, mandar los 18
    equipos aseguraba los puntos máximos."""
    def clean(key, limit):
        raw = prediction.get(key) or []
        if not isinstance(raw, list):
            raise HTTPException(status_code=400, detail=f"{key} inválido")
        ids = [str(x) for x in raw]
        if len(set(ids)) != len(ids) or len(ids) > limit:
            raise HTTPException(status_code=400, detail=f"{key}: máximo {limit} equipos distintos")
        if any(i not in teams for i in ids):
            raise HTTPException(status_code=400, detail=f"{key}: equipo no válido")
        return ids

    cuartos, semis = clean("cuartos_picks", 4), clean("semis_picks", 2)
    champion = prediction.get("champion")
    if champion is not None:
        champion = str(champion)
        if semis and champion not in semis:
            raise HTTPException(status_code=400, detail="El campeón debe ser uno de tus finalistas")
    return cuartos, semis, champion


@router.post("/liguilla/bracket/submit")
async def submit_bracket_prediction(
    prediction: dict,
    current_user: dict = Depends(get_current_user),
):
    season = config.CURRENT_SEASON
    teams = await _bracket_teams(await get_active_competition())
    if has_started(await _season_liguilla(season, teams), _kickoff_now()):
        raise HTTPException(status_code=409, detail=f"La liguilla {season} ya empezó: no se admiten predicciones")
    cuartos, semis, champion = _validate_bracket_picks(prediction, teams)
    await db.bracket_predictions.update_one(
        _prediction_filter(current_user["_id"], season),
        {"$set": {
            "user_id":       current_user["_id"],
            "temporada":     season,
            "cuartos_picks": cuartos,
            "semis_picks":   semis,
            "champion":      champion,
            "updated_at":    datetime.utcnow(),
        }},
        upsert=True,
    )
    return {"message": "✅ Bracket guardado exitosamente"}


@router.get("/liguilla/results")
async def get_liguilla_results():
    season = config.CURRENT_SEASON
    results = await db.liguilla_results.find_one({"temporada": season})
    if not results:
        return {
            "temporada": season,
            "cuartos_winners": [],
            "semis_left_winner": None,
            "semis_right_winner": None,
            "champion": None
        }
    results["_id"] = str(results["_id"])
    return results


# ── Admin bracket update ──────────────────────────────────────────────────────

@router.post("/admin/bracket/update")
async def update_bracket_results(
    data: BracketUpdateRequest,
    current_user: dict = Depends(get_admin_user)
):
    """Captura manual para la temporada en curso. El cuadro solo usa `champion`
    (final empatada en el global, definida en penales)."""
    update_doc: dict = {"updated_at": datetime.utcnow()}
    if data.cuartos_winners:
        update_doc["cuartos_winners"] = data.cuartos_winners
    if data.semis_left_winner:
        update_doc["semis_left_winner"] = data.semis_left_winner
    if data.semis_right_winner:
        update_doc["semis_right_winner"] = data.semis_right_winner
    if data.champion:
        update_doc["champion"] = data.champion

    temporada = data.temporada or config.CURRENT_SEASON
    if data.champion:
        # Debe ser el short_name de un finalista (ej. "CAZ"): un texto distinto
        # nunca calificaría el campeón o premiaría a quien no acertó.
        from liguilla_bracket import build_rounds
        teams = await _bracket_teams(await get_active_competition())
        rounds = build_rounds(await _season_liguilla(temporada, teams), teams, None)
        final = rounds.get("final")
        if final:
            finalists = {t["short_name"] for t in final["teams"]}
            if data.champion not in finalists:
                raise HTTPException(
                    status_code=400,
                    detail=f"Campeón inválido: debe ser uno de {sorted(finalists)}")
    await db.liguilla_results.update_one(
        {"temporada": temporada},
        {"$set": update_doc},
        upsert=True
    )
    return {"message": "Bracket actualizado", "temporada": temporada, "data": update_doc}


@router.post("/admin/bracket/grade")
async def grade_bracket_endpoint(temporada: str, current_user: dict = Depends(get_admin_user)):
    """Califica (una sola vez por usuario y etapa) los brackets de una temporada.
    Sirve para cerrar a mano una temporada que terminó antes de existir la
    calificación automática (p. ej. Apertura 2026): primero captura el campeón
    con /admin/bracket/update indicando `temporada`."""
    from bracket_points import grade_bracket
    return await grade_bracket(temporada)


# ── Admin liguilla jornadas ───────────────────────────────────────────────────

@router.post("/admin/create-liguilla-jornadas")
async def create_liguilla_jornadas(current_user: dict = Depends(get_admin_user)):
    created = []
    teams = await db.teams.find().to_list(100)
    team_map = {t["name"]: t["_id"] for t in teams}

    # Cuartos
    if not await db.jornadas.find_one({"$and": [{"type": "liguilla", "phase": "cuartos"}, season_query(LEGACY_LIGUILLA_SEASON)]}):
        cuartos_id = (await db.jornadas.insert_one({
            "week_number": 18, "type": "liguilla", "phase": "cuartos",
            "season": LEGACY_LIGUILLA_SEASON,
            "title": "Liguilla Clausura 2026 — Cuartos",
            "active_teams": ["Pumas UNAM", "Guadalajara", "Cruz Azul", "Pachuca",
                             "Toluca", "Atlas", "Tigres UANL", "Club América"],
            "start_date": datetime(2026, 5, 8), "end_date": datetime(2026, 5, 13, 23, 59),
            "status": "finished", "is_active": False, "processed": True,
            "created_at": datetime.utcnow(),
        })).inserted_id
        for m in LIGUILLA_CUARTOS_MATCHES:
            home_id, away_id = team_map.get(m["home"]), team_map.get(m["away"])
            if home_id and away_id:
                await db.matches.insert_one({
                    "jornada_id": cuartos_id, "home_team_id": home_id, "away_team_id": away_id,
                    "home_score": m["home_score"], "away_score": m["away_score"],
                    "status": "finished", "leg": m["leg"],
                    "start_at": datetime.fromisoformat(m["date"]), "created_at": datetime.utcnow(),
                })
        created.append("cuartos")

    # Semis
    if not await db.jornadas.find_one({"$and": [{"type": "liguilla", "phase": "semis"}, season_query(LEGACY_LIGUILLA_SEASON)]}):
        semis_id = (await db.jornadas.insert_one({
            "week_number": 19, "type": "liguilla", "phase": "semis",
            "season": LEGACY_LIGUILLA_SEASON,
            "title": "Liguilla Clausura 2026 — Semifinales",
            "active_teams": ["Pumas UNAM", "Guadalajara", "Cruz Azul", "Pachuca"],
            "start_date": datetime(2026, 5, 14), "end_date": datetime(2026, 5, 17, 23, 59),
            "status": "in_progress", "is_active": True, "processed": False,
            "created_at": datetime.utcnow(),
        })).inserted_id
        for m in LIGUILLA_SEMIS_MATCHES:
            home_id, away_id = team_map.get(m["home"]), team_map.get(m["away"])
            if home_id and away_id:
                await db.matches.insert_one({
                    "jornada_id": semis_id, "home_team_id": home_id, "away_team_id": away_id,
                    "home_score": m["home_score"], "away_score": m["away_score"],
                    "status": "finished" if m["home_score"] is not None else "scheduled",
                    "leg": m["leg"], "start_at": datetime.fromisoformat(m["date"]),
                    "created_at": datetime.utcnow(),
                })
        created.append("semis")

    # Final
    if not await db.jornadas.find_one({"$and": [{"type": "liguilla", "phase": "final"}, season_query(LEGACY_LIGUILLA_SEASON)]}):
        await db.jornadas.insert_one({
            "week_number": 20, "type": "liguilla", "phase": "final",
            "season": LEGACY_LIGUILLA_SEASON,
            "title": "Liguilla Clausura 2026 — Final",
            "active_teams": ["Cruz Azul"],
            "start_date": datetime(2026, 5, 22), "end_date": datetime(2026, 5, 25, 23, 59),
            "status": "upcoming", "is_active": False, "processed": False,
            "created_at": datetime.utcnow(),
        })
        created.append("final (pendiente finalista)")

    return {
        "message": f"Jornadas de liguilla creadas: {', '.join(created) if created else 'ya existían'}",
        "created": created,
    }


# ── Carga de una fase de liguilla desde 365Scores ─────────────────────────────
LIGUILLA_PHASE_WEEK = {"cuartos": 18, "semis": 19, "final": 20}
LIGUILLA_PHASE_TITLE = {"cuartos": "Cuartos de final", "semis": "Semifinales", "final": "Final"}
LIGUILLA_LEG = {1: "ida", 2: "vuelta"}
MATCH_PLAN_FIELDS = ("start_at", "leg", "home_team_id", "away_team_id")
# Estados que ya no admiten picks (ver routers/quiniela.py).
CLOSED_STATUSES = ("live", "finished")


def _utc_naive(value: str) -> datetime:
    """ISO de 365Scores -> datetime UTC sin tzinfo."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _iso(dt):
    return dt.isoformat() if isinstance(dt, datetime) else dt


def _kickoff_now() -> datetime:
    """Hora UTC contra la que se decide si un partido ya debió empezar."""
    return datetime.utcnow()


def _result_fields(game: dict) -> dict:
    """Estado y marcador de un partido ya empezado; no pisa un marcador con vacío."""
    fields = {"status": game["status"]}
    fields.update({k: game[k] for k in ("home_score", "away_score") if game[k] is not None})
    return fields


@router.post("/admin/liguilla/load-phase")
async def load_liguilla_phase(body: LiguillaLoadPhaseRequest, current_user: dict = Depends(get_admin_user)):
    """Crea o actualiza la jornada y los partidos de una fase de liguilla de la
    temporada en curso a partir de 365Scores. Con dry_run solo devuelve el plan."""
    season, phase = body.season, body.phase
    if season == LEGACY_LIGUILLA_SEASON:
        raise HTTPException(status_code=400, detail=f"La temporada {season} se gestiona con sus endpoints propios")
    if season != config.CURRENT_SEASON:
        raise HTTPException(
            status_code=400,
            detail=f"Solo se puede cargar la liguilla de la temporada en curso ({config.CURRENT_SEASON})",
        )

    games = await _fetch_365scores(
        datetime.combine(body.desde, datetime.min.time()),
        datetime.combine(body.hasta, datetime.min.time()),
    )
    games = [g for g in games if g.get("stageNum") == body.stage_num]
    if not games:
        raise HTTPException(
            status_code=404,
            detail=(f"No se obtuvieron partidos de 365Scores para stageNum {body.stage_num} en el rango "
                    f"(sin datos o error de consulta)"),
        )

    # Equipos de la temporada en curso, por nombre exacto.
    teams = await db.teams.find({"competition": "liga_mx"}).to_list(100)
    team_ids = {t["name"]: t["_id"] for t in teams if t.get("name")}

    unmatched, seen_unmatched, invalid = [], set(), []
    planned_games = []
    for g in games:
        if g.get("id") is None:
            invalid.append({"id": None, "reason": "sin id"})
            continue
        try:
            start_at = _utc_naive(g["startTime"])
        except (KeyError, TypeError, ValueError, AttributeError):
            invalid.append({"id": g.get("id"), "reason": "startTime ausente o inválido"})
            continue
        sides = {}
        for side in ("homeCompetitor", "awayCompetitor"):
            raw = (g.get(side) or {}).get("name") or ""
            norm = _normalize_name(raw)
            if norm not in team_ids and raw not in seen_unmatched:
                seen_unmatched.add(raw)
                unmatched.append({"name_365": raw, "normalized": norm})
            sides[side] = norm
        status = _STATUS_MAP.get(g.get("statusGroup", 1), "scheduled")
        scores = {}
        for key, side in (("home_score", "homeCompetitor"), ("away_score", "awayCompetitor")):
            scores[key] = _sanitize_score((g.get(side) or {}).get("score")) if status in CLOSED_STATUSES else None
        if status == "finished" and None in scores.values():
            invalid.append({"id": g["id"], "reason": "terminado sin marcador"})
        planned_games.append({
            "status": status, **scores,
            "ext_id_365": g["id"],
            "home": sides["homeCompetitor"],
            "away": sides["awayCompetitor"],
            "home_team_id": team_ids.get(sides["homeCompetitor"]),
            "away_team_id": team_ids.get(sides["awayCompetitor"]),
            "start_at": start_at,
            "leg": LIGUILLA_LEG.get(g.get("legNum")),
        })

    # Jornada
    week_number = LIGUILLA_PHASE_WEEK[phase]
    existing = await db.jornadas.find_one(
        {"competition": "liga_mx", "type": "liguilla", "phase": phase, "season": season}
    )
    if existing and existing.get("processed") is True:
        raise HTTPException(status_code=409, detail=f"La fase {phase} de {season} ya fue procesada")
    jornada_id = existing["_id"] if existing else None
    # Una fase que se carga ya empezada deja muy poco tiempo para jugarla: sin castigos.
    if existing:
        sin_castigos = existing.get("sin_castigos") is True
    else:
        sin_castigos = any(pg["status"] in CLOSED_STATUSES for pg in planned_games)
    kickoffs = [pg["start_at"] for pg in planned_games]
    start_date = min(kickoffs) if kickoffs else None
    end_date = max(kickoffs) + timedelta(days=1) if kickoffs else None
    title = f"Liguilla {season} — {LIGUILLA_PHASE_TITLE[phase]}"
    active_teams = sorted({n for pg in planned_games for n in (pg["home"], pg["away"]) if n in team_ids})

    # Partidos, identificados por ext_id_365
    conflicts, match_plan = [], []
    for pg in planned_games:
        current = await db.matches.find_one({"ext_id_365": pg["ext_id_365"]})
        if current and (jornada_id is None or current.get("jornada_id") != jornada_id):
            action = "conflict"
            conflicts.append({
                "ext_id_365": pg["ext_id_365"],
                "match_id": str(current["_id"]),
                "jornada_id": str(current["jornada_id"]) if current.get("jornada_id") else None,
            })
        elif pg["home_team_id"] is None or pg["away_team_id"] is None:
            action = "unmatched"
        elif current:
            fields = MATCH_PLAN_FIELDS
            if pg["status"] in CLOSED_STATUSES:
                fields += tuple(_result_fields(pg))
            changed = current.get("status") != "finished" and any(
                current.get(k) != pg[k] for k in fields
            )
            action = "update" if changed else "unchanged"
        else:
            action = "create"
            if pg["status"] == "scheduled" and pg["start_at"] <= _kickoff_now():
                invalid.append({"id": pg["ext_id_365"],
                                "reason": "su hora ya pasó pero 365Scores no lo marca en vivo ni terminado"})
        match_plan.append({**pg, "action": action, "_id": current["_id"] if current else None})

    # Una fase nueva sin ningún partido abierto se cerraría sin que nadie pudiera jugarla.
    if not existing and planned_games and all(pg["status"] in CLOSED_STATUSES for pg in planned_games):
        invalid.append({"id": None, "reason": "todos los partidos de la fase ya empezaron o terminaron"})

    # Cada llave (par de equipos) debe traer exactamente ida y vuelta.
    ties = {}
    for pg in planned_games:
        if pg["home_team_id"] is not None and pg["away_team_id"] is not None:
            pair = tuple(sorted((pg["home"], pg["away"])))
            ties[pair] = ties.get(pair, 0) + 1
    incomplete_ties = [{"teams": list(pair), "games": n} for pair, n in sorted(ties.items()) if n != 2]

    # Partidos ya en la jornada que 365Scores no devolvió (solo informativo).
    stale_matches = []
    if existing:
        fetched_ids = {pg["ext_id_365"] for pg in planned_games}
        async for m in db.matches.find({"jornada_id": jornada_id}):
            if m.get("ext_id_365") not in fetched_ids:
                stale_matches.append({"id": str(m["_id"]), "ext_id_365": m.get("ext_id_365"),
                                      "status": m.get("status")})

    # Otras jornadas activas de la misma temporada. Bloquea la de una jornada sin
    # procesar que ya empezó (forzable con force_deactivate) o que tiene partidos
    # terminados (no forzable: hay que procesarla antes).
    now = datetime.utcnow()
    others = await list_active_jornadas(db, "liga_mx", season=season, limit=100)
    deactivate = []
    for j in others:
        if j["_id"] == jornada_id:
            continue
        unprocessed = j.get("processed") is not True
        started = isinstance(j.get("start_date"), datetime) and j["start_date"] <= now
        has_finished = await db.matches.find_one({"jornada_id": j["_id"], "status": "finished"}) is not None
        deactivate.append({"id": str(j["_id"]), "week_number": j.get("week_number"), "phase": j.get("phase"),
                           "type": j.get("type"), "processed": j.get("processed"),
                           "blocking": unprocessed and (started or has_finished),
                           "forceable": not (unprocessed and has_finished)})
    blocking = [d for d in deactivate if d["blocking"]]
    not_forceable = [d for d in blocking if not d["forceable"]]

    def _response(written: bool, jid):
        return {
            "dry_run": body.dry_run, "season": season, "phase": phase, "stage_num": body.stage_num,
            "week_number": week_number,
            "jornada": {
                "action": "update" if existing else "create",
                "id": str(jid) if jid else None,
                "start_date": _iso(start_date), "end_date": _iso(end_date),
                "title": title, "active_teams": active_teams, "sin_castigos": sin_castigos,
            },
            "matches": [
                {"ext_id_365": m["ext_id_365"], "home": m["home"], "away": m["away"],
                 "start_at": _iso(m["start_at"]), "leg": m["leg"], "status": m["status"],
                 "home_score": m["home_score"], "away_score": m["away_score"], "action": m["action"]}
                for m in match_plan
            ],
            "unmatched": unmatched, "conflicts": conflicts, "invalid": invalid,
            "incomplete_ties": incomplete_ties, "stale_matches": stale_matches, "deactivate": deactivate,
            "written": written,
        }

    if body.dry_run:
        return _response(False, jornada_id)
    if unmatched or conflicts or invalid or incomplete_ties:
        raise HTTPException(status_code=422, detail={
            "message": "No se escribió nada: hay equipos sin coincidencia, partidos inválidos, "
                       "llaves incompletas o partidos asignados a otra jornada",
            "unmatched": unmatched, "conflicts": conflicts, "invalid": invalid,
            "incomplete_ties": incomplete_ties,
        })
    if not_forceable:
        raise HTTPException(status_code=409, detail={
            "message": "No se escribió nada: hay jornadas activas sin procesar con partidos terminados; "
                       "procésalas primero",
            "blocking": not_forceable,
        })
    if blocking and not body.force_deactivate:
        raise HTTPException(status_code=409, detail={
            "message": "No se escribió nada: hay jornadas activas sin procesar que ya empezaron o tienen "
                       "partidos terminados; usa force_deactivate para desactivarlas",
            "blocking": blocking,
        })

    jornada_fields = {"start_date": start_date, "end_date": end_date, "title": title,
                      "active_teams": active_teams, "is_active": True, "stage_num": body.stage_num}
    if existing:
        # La fase pudo cerrarse mientras se consultaba el feed: no se reactiva.
        updated = await db.jornadas.update_one(
            {"_id": jornada_id, "processed": {"$ne": True}}, {"$set": jornada_fields})
        if updated.matched_count == 0:
            raise HTTPException(status_code=409, detail=f"La fase {phase} de {season} ya fue procesada")
    else:
        jornada_id = (await db.jornadas.insert_one({
            **jornada_fields, "competition": "liga_mx", "season": season, "type": "liguilla",
            "phase": phase, "week_number": week_number, "status": "upcoming",
            "processed": False, "notified_reminder": False, "reminder_hours": 2, "created_at": now,
            "sin_castigos": sin_castigos,
        })).inserted_id

    for m in match_plan:
        fields = {k: m[k] for k in MATCH_PLAN_FIELDS}
        closed = m["status"] in CLOSED_STATUSES
        if m["action"] == "create":
            doc = {
                "jornada_id": jornada_id, **fields, "home_score": None, "away_score": None,
                "status": "scheduled", "locked": False, "ext_id_365": m["ext_id_365"], "created_at": now,
            }
            if closed:
                # Nunca estuvo abierto a picks: el cierre no lo castiga (scoring_penalties).
                doc.update(_result_fields(m), closed_on_load=True)
            await db.matches.insert_one(doc)
        elif m["action"] == "update":
            if closed:
                fields.update(_result_fields(m))
            await db.matches.update_one({"_id": m["_id"]}, {"$set": fields})

    for d in deactivate:
        await db.jornadas.update_one({"_id": ObjectId(d["id"])}, {"$set": {"is_active": False}})
    await db.matches.update_many({"jornada_id": jornada_id}, {"$set": {"locked": False}})

    logger.info("Liguilla %s %s cargada: jornada %s, %d partidos", season, phase, jornada_id, len(match_plan))
    return _response(True, jornada_id)


@router.post("/admin/activate-liguilla-final")
async def activate_liguilla_final(
    finalist: str,
    current_user: dict = Depends(get_admin_user)
):
    await db.jornadas.update_one(
        {"$and": [{"type": "liguilla", "phase": "semis"}, season_query(LEGACY_LIGUILLA_SEASON)]},
        {"$set": {"is_active": False, "status": "finished", "processed": True}}
    )

    team_map = {"PUM": "Pumas UNAM", "PAC": "Pachuca"}
    finalist_name = team_map.get(finalist, finalist)

    await db.jornadas.update_one(
        {"$and": [{"type": "liguilla", "phase": "final"}, season_query(LEGACY_LIGUILLA_SEASON)]},
        {"$set": {
            "active_teams": ["Cruz Azul", finalist_name],
            "is_active": True, "status": "upcoming",
            "title": f"Liguilla Clausura 2026 — Final: Cruz Azul vs {finalist_name}",
        }}
    )

    teams = await db.teams.find({"name": {"$in": ["Cruz Azul", finalist_name]}}).to_list(2)
    final_jornada = await db.jornadas.find_one({"$and": [{"type": "liguilla", "phase": "final"}, season_query(LEGACY_LIGUILLA_SEASON)]})

    if len(teams) == 2 and final_jornada:
        caz = next((t for t in teams if t["name"] == "Cruz Azul"), None)
        fin = next((t for t in teams if t["name"] == finalist_name), None)
        if caz and fin:
            await db.matches.insert_one({
                "jornada_id": final_jornada["_id"],
                "home_team_id": caz["_id"], "away_team_id": fin["_id"],
                "home_score": None, "away_score": None, "status": "scheduled",
                "leg": "ida", "start_at": datetime(2026, 5, 22, 21, 0),
                "created_at": datetime.utcnow(),
            })
            await db.matches.insert_one({
                "jornada_id": final_jornada["_id"],
                "home_team_id": fin["_id"], "away_team_id": caz["_id"],
                "home_score": None, "away_score": None, "status": "scheduled",
                "leg": "vuelta", "start_at": datetime(2026, 5, 25, 21, 0),
                "created_at": datetime.utcnow(),
            })

    return {"message": f"Final activada: Cruz Azul vs {finalist_name}", "finalist": finalist_name}


@router.post("/admin/seed-final-players")
async def seed_final_players(current_user: dict = Depends(get_admin_user)):
    CRUZ_AZUL = [
        {"name": "Andrés Gudiño", "number": 1, "position": "POR", "nationality": "México", "age": 29, "appearances": 13, "goals": 0, "assists": 0, "yellow_cards": 3, "red_cards": 0},
        {"name": "Kevin Mier", "number": 23, "position": "POR", "nationality": "Colombia", "age": 26, "appearances": 8, "goals": 0, "assists": 0, "yellow_cards": 0, "red_cards": 0},
        {"name": "Jesús Orozco", "number": 2, "position": "DEF", "nationality": "México", "age": 24, "appearances": 1, "goals": 0, "assists": 0, "yellow_cards": 0, "red_cards": 0},
        {"name": "Omar Campos", "number": 3, "position": "DEF", "nationality": "México", "age": 23, "appearances": 19, "goals": 1, "assists": 2, "yellow_cards": 3, "red_cards": 0},
        {"name": "Willer Ditta", "number": 4, "position": "DEF", "nationality": "Colombia", "age": 29, "appearances": 20, "goals": 0, "assists": 2, "yellow_cards": 6, "red_cards": 0},
        {"name": "Jorge Rodarte", "number": 22, "position": "DEF", "nationality": "México", "age": 22, "appearances": 13, "goals": 0, "assists": 1, "yellow_cards": 2, "red_cards": 0},
        {"name": "Gonzalo Piovi", "number": 33, "position": "DEF", "nationality": "Argentina", "age": 31, "appearances": 20, "goals": 0, "assists": 0, "yellow_cards": 6, "red_cards": 0},
        {"name": "Erik Lira", "number": 6, "position": "MED", "nationality": "México", "age": 26, "appearances": 17, "goals": 0, "assists": 0, "yellow_cards": 4, "red_cards": 0},
        {"name": "Agustín Palavecino", "number": 8, "position": "MED", "nationality": "Argentina", "age": 29, "appearances": 20, "goals": 6, "assists": 3, "yellow_cards": 7, "red_cards": 0},
        {"name": "Andres Montaño", "number": 10, "position": "MED", "nationality": "México", "age": 23, "appearances": 12, "goals": 2, "assists": 0, "yellow_cards": 1, "red_cards": 0},
        {"name": "Ángel Márquez", "number": 16, "position": "MED", "nationality": "México", "age": 25, "appearances": 20, "goals": 3, "assists": 0, "yellow_cards": 1, "red_cards": 0},
        {"name": "Amaury García", "number": 17, "position": "MED", "nationality": "México", "age": 24, "appearances": 16, "goals": 0, "assists": 0, "yellow_cards": 2, "red_cards": 0},
        {"name": "Carlos Rodríguez", "number": 19, "position": "MED", "nationality": "México", "age": 29, "appearances": 21, "goals": 4, "assists": 1, "yellow_cards": 1, "red_cards": 0},
        {"name": "Amaury Morales", "number": 31, "position": "MED", "nationality": "México", "age": 20, "appearances": 15, "goals": 0, "assists": 1, "yellow_cards": 0, "red_cards": 0},
        {"name": "Nicolás Ibáñez", "number": 7, "position": "DEL", "nationality": "Argentina", "age": 31, "appearances": 12, "goals": 2, "assists": 1, "yellow_cards": 2, "red_cards": 0},
        {"name": "Osinachi Ebere", "number": 11, "position": "DEL", "nationality": "Nigeria", "age": 28, "appearances": 14, "goals": 4, "assists": 1, "yellow_cards": 1, "red_cards": 0},
        {"name": "Luka Romero", "number": 18, "position": "DEL", "nationality": "Argentina", "age": 21, "appearances": 18, "goals": 1, "assists": 0, "yellow_cards": 2, "red_cards": 0},
        {"name": "José Paradela", "number": 20, "position": "DEL", "nationality": "Argentina", "age": 27, "appearances": 21, "goals": 7, "assists": 5, "yellow_cards": 3, "red_cards": 0},
        {"name": "Gabriel Fernández", "number": 21, "position": "DEL", "nationality": "Uruguay", "age": 32, "appearances": 17, "goals": 5, "assists": 4, "yellow_cards": 0, "red_cards": 1},
        {"name": "Rodolfo Rotondi", "number": 29, "position": "DEL", "nationality": "Argentina", "age": 29, "appearances": 19, "goals": 3, "assists": 4, "yellow_cards": 2, "red_cards": 0},
    ]
    PUMAS = [
        {"name": "Keylor Navas", "number": 1, "position": "POR", "nationality": "Costa Rica", "age": 39, "appearances": 20, "goals": 0, "assists": 0, "yellow_cards": 5, "red_cards": 0},
        {"name": "Pablo Lara", "number": 35, "position": "POR", "nationality": "México", "age": 20, "appearances": 1, "goals": 0, "assists": 0, "yellow_cards": 0, "red_cards": 0},
        {"name": "Pablo Bennevendo", "number": 2, "position": "DEF", "nationality": "México", "age": 26, "appearances": 13, "goals": 0, "assists": 0, "yellow_cards": 1, "red_cards": 0},
        {"name": "Rubén Duarte", "number": 5, "position": "DEF", "nationality": "España", "age": 30, "appearances": 16, "goals": 1, "assists": 0, "yellow_cards": 3, "red_cards": 0},
        {"name": "Nathan Silva", "number": 6, "position": "DEF", "nationality": "Brasil", "age": 29, "appearances": 20, "goals": 1, "assists": 1, "yellow_cards": 4, "red_cards": 1},
        {"name": "Álvaro Angulo", "number": 77, "position": "DEF", "nationality": "Colombia", "age": 29, "appearances": 20, "goals": 3, "assists": 0, "yellow_cards": 3, "red_cards": 1},
        {"name": "Angel Azuaje", "number": 215, "position": "DEF", "nationality": "Venezuela", "age": 21, "appearances": 11, "goals": 0, "assists": 0, "yellow_cards": 2, "red_cards": 0},
        {"name": "Rodrigo López", "number": 7, "position": "MED", "nationality": "México", "age": 24, "appearances": 21, "goals": 0, "assists": 1, "yellow_cards": 4, "red_cards": 0},
        {"name": "Cesar Garza", "number": 14, "position": "MED", "nationality": "México", "age": 20, "appearances": 15, "goals": 0, "assists": 0, "yellow_cards": 3, "red_cards": 0},
        {"name": "Alan Medina", "number": 22, "position": "MED", "nationality": "Uruguay", "age": 28, "appearances": 16, "goals": 1, "assists": 4, "yellow_cards": 3, "red_cards": 0},
        {"name": "Adalberto Carrasquilla", "number": 28, "position": "MED", "nationality": "Panamá", "age": 27, "appearances": 19, "goals": 2, "assists": 2, "yellow_cards": 6, "red_cards": 0},
        {"name": "Jordan Carrillo", "number": 33, "position": "MED", "nationality": "México", "age": 24, "appearances": 20, "goals": 6, "assists": 3, "yellow_cards": 3, "red_cards": 0},
        {"name": "Pedro Vite", "number": 45, "position": "MED", "nationality": "Ecuador", "age": 24, "appearances": 21, "goals": 1, "assists": 1, "yellow_cards": 2, "red_cards": 0},
        {"name": "Guillermo Martínez", "number": 9, "position": "DEL", "nationality": "México", "age": 31, "appearances": 15, "goals": 5, "assists": 0, "yellow_cards": 3, "red_cards": 0},
        {"name": "José Macías", "number": 11, "position": "DEL", "nationality": "México", "age": 26, "appearances": 11, "goals": 4, "assists": 2, "yellow_cards": 0, "red_cards": 0},
        {"name": "Uriel Antuna", "number": 21, "position": "DEL", "nationality": "México", "age": 28, "appearances": 21, "goals": 3, "assists": 3, "yellow_cards": 1, "red_cards": 0},
        {"name": "Juninho", "number": 23, "position": "DEL", "nationality": "Brasil", "age": 29, "appearances": 21, "goals": 8, "assists": 4, "yellow_cards": 1, "red_cards": 0},
        {"name": "Robert Morales", "number": 31, "position": "DEL", "nationality": "Paraguay", "age": 27, "appearances": 21, "goals": 8, "assists": 2, "yellow_cards": 1, "red_cards": 0},
    ]

    caz = await db.teams.find_one({"short_name": "CAZ"})
    pum = await db.teams.find_one({"short_name": "PUM"})
    if not caz or not pum:
        raise HTTPException(status_code=404, detail="No se encontraron los equipos")

    await db.players.delete_many({"team_id": {"$in": [caz["_id"], pum["_id"]]}})
    total = 0
    for p in CRUZ_AZUL:
        await db.players.insert_one({**p, "team_id": caz["_id"], "team_name": "Cruz Azul", "photo": "", "rating": "0", "season": "2025-26", "updated_at": datetime.utcnow()})
        total += 1
    for p in PUMAS:
        await db.players.insert_one({**p, "team_id": pum["_id"], "team_name": "Pumas UNAM", "photo": "", "rating": "0", "season": "2025-26", "updated_at": datetime.utcnow()})
        total += 1

    return {"message": f"✅ {total} jugadores de la Final cargados correctamente", "total": total}


# seed-world-cup, seed-world-cup-players: movidos a routers/admin_migrations.py
# (endpoints de migración de un solo uso — el torneo ya terminó, no deberían
# volver a correr en operación normal. Ver ese archivo para el detalle y el
# historial de cuándo se usaron por última vez).

@router.post("/admin/activate-competition")
async def activate_competition(body: dict, current_user: dict = Depends(get_admin_user)):
    competition = body.get("competition")
    if competition not in ["liga_mx", "world_cup_2026"]:
        raise HTTPException(status_code=400, detail="Competición inválida")
    await db.config.update_one(
        {"key": "active_competition"},
        {"$set": {"value": competition}},
        upsert=True
    )
    return {"message": f"✅ Competición activa: {competition}"}
