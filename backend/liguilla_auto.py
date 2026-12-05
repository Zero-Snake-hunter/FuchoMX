"""Liguilla automática de la temporada en curso (cuartos -> semis -> final).

- Con una fase activa: refresca sus horarios desde 365Scores.
- Con la fase anterior ya procesada y sin jornada activa: carga la siguiente en
  cuanto 365Scores la publica completa.

Usa la misma carga que /admin/liguilla/load-phase y solo escribe si su dry_run
sale limpio. Los cuartos se siguen cargando a mano.
"""
import logging
from datetime import datetime, timedelta

from fastapi import HTTPException

import config
from config import LEGACY_LIGUILLA_SEASON
from database import db
from models import LiguillaLoadPhaseRequest
from routers import liguilla
from seasons import season_query, select_active_jornada

logger = logging.getLogger(__name__)

NEXT_PHASE = {"cuartos": "semis", "semis": "final"}
INTERVAL = timedelta(minutes=30)
SEARCH_DAYS = 20
PROBLEMS = ("unmatched", "conflicts", "invalid", "incomplete_ties")

_last_run: datetime | None = None


async def run_liguilla_automation(competition: str, now: datetime | None = None) -> str | None:
    """Corre como máximo una vez cada INTERVAL. Retorna "refreshed", "loaded" o None."""
    global _last_run
    now = now or datetime.utcnow()
    if competition != "liga_mx" or config.CURRENT_SEASON == LEGACY_LIGUILLA_SEASON:
        return None
    if _last_run and now - _last_run < INTERVAL:
        return None
    _last_run = now

    active = await select_active_jornada(db, competition)
    if active:
        if active.get("type") == "liguilla" and active.get("processed") is not True:
            return await _refresh_schedule(active)
        return None
    return await _load_next_phase(competition, now)


async def _stage_of(jornada: dict) -> int | None:
    """stageNum de 365Scores de una fase: el guardado, o el de sus propios partidos."""
    if jornada.get("stage_num"):
        return jornada["stage_num"]
    start = jornada.get("start_date")
    if not isinstance(start, datetime):
        return None
    ids = {m.get("ext_id_365") async for m in db.matches.find({"jornada_id": jornada["_id"]})}
    day = datetime.combine(start.date(), datetime.min.time())
    for game in await liguilla._fetch_365scores(day - timedelta(days=1), day + timedelta(days=10)):
        if game.get("id") in ids:
            return game.get("stageNum")
    return None


async def _load(phase: str, stage: int, desde, hasta, dry_run: bool) -> dict | None:
    request = LiguillaLoadPhaseRequest(
        season=config.CURRENT_SEASON, stage_num=stage, phase=phase,
        desde=desde, hasta=hasta, dry_run=dry_run,
    )
    try:
        return await liguilla.load_liguilla_phase(request, current_user=None)
    except HTTPException as exc:
        if exc.status_code != 404:  # 404: 365Scores aún no publica la fase
            logger.warning(f"Liguilla automática: no se cargó {phase}: {exc.detail}")
        return None


def _problems(plan: dict) -> dict:
    return {key: plan[key] for key in PROBLEMS if plan[key]}


async def _refresh_schedule(jornada: dict) -> str | None:
    phase, start, end = jornada.get("phase"), jornada.get("start_date"), jornada.get("end_date")
    stage = await _stage_of(jornada)
    if stage is None or not isinstance(start, datetime) or not isinstance(end, datetime):
        return None
    desde = start.date() - timedelta(days=1)
    hasta = min(desde + timedelta(days=31), end.date() + timedelta(days=10))
    plan = await _load(phase, stage, desde, hasta, dry_run=True)
    if plan is None or str(plan["jornada"]["id"]) != str(jornada["_id"]):
        return None
    actions = [m["action"] for m in plan["matches"]]
    total = await db.matches.count_documents({"jornada_id": jornada["_id"]})
    # Solo horarios y resultados de los partidos que ya están: nada de altas ni
    # de respuestas incompletas del feed.
    if _problems(plan) or "create" in actions or len(actions) != total:
        logger.warning(f"Liguilla automática: {phase} no se refrescó "
                       f"(problemas={_problems(plan)}, acciones={actions}, en base={total})")
        return None
    if "update" not in actions and jornada.get("stage_num"):
        return None
    if await _load(phase, stage, desde, hasta, dry_run=False) is None:
        return None
    logger.info(f"Liguilla automática: horarios de {phase} actualizados")
    return "refreshed"


async def _load_next_phase(competition: str, now: datetime) -> str | None:
    season = config.CURRENT_SEASON
    base = {"$and": [{"competition": competition, "type": "liguilla"}, season_query(season)]}
    done = await db.jornadas.find({"$and": [base, {"processed": True}]}).sort("week_number", -1).to_list(1)
    if not done or done[0].get("phase") not in NEXT_PHASE:
        return None
    previous, phase = done[0], NEXT_PHASE[done[0]["phase"]]
    if await db.jornadas.find_one({"$and": [base, {"phase": phase}]}):
        return None
    stage = await _stage_of(previous)
    if stage is None:
        return None
    desde, hasta = now.date(), now.date() + timedelta(days=SEARCH_DAYS)
    plan = await _load(phase, stage + 1, desde, hasta, dry_run=True)
    if plan is None:
        return None
    teams = set(plan["jornada"]["active_teams"])
    expected = {"semis": 4, "final": 2}[phase]  # equipos (y partidos: ida y vuelta)
    if (_problems(plan) or len(teams) != expected or len(plan["matches"]) != expected
            or not teams <= set(previous.get("active_teams") or [])):
        logger.warning(f"Liguilla automática: {phase} publicada pero no cuadra "
                       f"(problemas={_problems(plan)}, equipos={sorted(teams)})")
        return None
    if await _load(phase, stage + 1, desde, hasta, dry_run=False) is None:
        return None
    logger.info(f"Liguilla automática: {phase} de {season} cargada")
    return "loaded"
