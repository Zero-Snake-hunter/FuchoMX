"""Sincroniza los planteles de `db.players` con 365Scores, sin borrar nada.

- Empareja por `player_365_id`; si no lo tiene, por nombre normalizado exacto dentro
  del equipo. Los parecidos (apodos, nombres truncados) NO se vinculan solos: salen en
  `review` para decidir a mano (mejor sin vincular que dar puntos a otra persona).
- Quien ya no aparece en el plantel se marca `in_squad: False` (no se borra: las
  alineaciones y el historial lo referencian). `/players` oculta a esos jugadores.
- Jugadores nuevos se crean con `competition: "liga_mx"` y `in_squad: True`.
- Por defecto solo informa (dry_run); aplicar exige que no haya jornada activa.
"""
import logging
from datetime import datetime, timedelta

from database import db
from services.liga_mx_stats_service import _canon_tokens, _normalize_player_name
from services.roster_365_service import TEAM_365_TO_SHORT, fetch_squad

logger = logging.getLogger(__name__)

# Si un plantel trae mucho menos que esto, se sospecha de la fuente y no se aplica.
MIN_SQUAD_SIZE = 15


async def plan_team(team: dict, squad: list, existing: list) -> dict:
    by_365 = {p["player_365_id"]: p for p in existing if p.get("player_365_id") is not None}
    by_name: dict = {}
    for p in existing:
        by_name.setdefault(_normalize_player_name(p.get("name", "")), []).append(p)

    plan = {"team": team["short_name"], "squad_size": len(squad), "link": [], "update": [],
            "create": [], "review": [], "missing": []}
    seen = set()
    for incoming in squad:
        current = by_365.get(incoming["player_365_id"])
        if current is None:
            candidates = [c for c in by_name.get(_normalize_player_name(incoming["name"]), [])
                          if c["_id"] not in seen and c.get("player_365_id") is None]
            current = candidates[0] if len(candidates) == 1 else None
            if current is None and len(candidates) > 1:
                plan["review"].append({"incoming": incoming["name"], "reason": "nombre repetido en el equipo"})
                continue
            if current is not None:
                plan["link"].append({"player": current["name"], "player_365_id": incoming["player_365_id"]})
        if current is None:
            tokens = _canon_tokens(incoming["name"])
            near = [p["name"] for p in existing if p["_id"] not in seen and tokens
                    and (_canon_tokens(p["name"]) <= tokens or tokens <= _canon_tokens(p["name"]))
                    and p.get("player_365_id") is None]
            if near:
                plan["review"].append({"incoming": incoming["name"], "similar_in_db": near})
                continue
            plan["create"].append(incoming)
            continue
        seen.add(current["_id"])
        changes = {}
        for field in ("number", "position"):
            if incoming.get(field) is not None and current.get(field) != incoming[field]:
                changes[field] = {"from": current.get(field), "to": incoming[field]}
        if changes or current.get("in_squad") is False:
            plan["update"].append({"player": current["name"], "changes": changes})
    plan["missing"] = [p["name"] for p in existing
                       if p["_id"] not in seen and p.get("in_squad") is not False
                       and not any(r.get("similar_in_db") and p["name"] in r["similar_in_db"] for r in plan["review"])]
    return plan


async def sync_rosters(apply: bool = False, only: str | None = None) -> dict:
    teams = {t["short_name"]: t for t in await db.teams.find({"competition": "liga_mx"}).to_list(None)}
    report = {"applied": apply, "teams": [], "errors": []}
    if apply and await db.jornadas.find_one({"is_active": True}):
        return {**report, "error": "Hay una jornada activa: no se sincronizan planteles mientras se juega"}

    for competitor_id, short in TEAM_365_TO_SHORT.items():
        if only and short != only:
            continue
        team = teams.get(short)
        if not team:
            report["errors"].append(f"{short}: no existe en la base")
            continue
        squad = await fetch_squad(competitor_id)
        if squad is None or len(squad) < MIN_SQUAD_SIZE:
            report["errors"].append(f"{short}: plantel de 365Scores no disponible o incompleto ({None if squad is None else len(squad)})")
            continue
        existing = await db.players.find({"team_id": team["_id"], "competition": {"$in": ["liga_mx", None]}}).to_list(None)
        plan = await plan_team(team, squad, existing)
        if apply:
            await _apply_plan(team, plan, squad, existing)
        report["teams"].append({k: (len(v) if isinstance(v, list) and k != "review" else v) for k, v in plan.items()})
        report.setdefault("details", {})[short] = {"review": plan["review"], "missing": plan["missing"][:30],
                                                   "update": plan["update"][:30]}
    return report


async def _apply_plan(team: dict, plan: dict, squad: list, existing: list) -> None:
    now = datetime.utcnow()
    by_id = {s["player_365_id"]: s for s in squad}
    by_name = {_normalize_player_name(s["name"]): s for s in squad}
    names = [_normalize_player_name(p.get("name", "")) for p in existing]
    repeated = {n for n in names if names.count(n) > 1}  # ambiguos: se revisan a mano
    for p in existing:
        if p.get("player_365_id") is None and _normalize_player_name(p.get("name", "")) in repeated:
            continue
        incoming = by_id.get(p.get("player_365_id")) or (
            by_name.get(_normalize_player_name(p.get("name", ""))) if p.get("player_365_id") is None else None)
        reviewed = any(r.get("similar_in_db") and p["name"] in r["similar_in_db"] for r in plan["review"])
        if incoming and not reviewed:
            await db.players.update_one({"_id": p["_id"]}, {"$set": {
                "player_365_id": incoming["player_365_id"], "number": incoming.get("number") or p.get("number"),
                "position": incoming["position"], "in_squad": True, "birthdate": incoming.get("birthdate"),
                "height": incoming.get("height"), "roster_synced_at": now}})
        elif not reviewed and p.get("in_squad") is not False:
            await db.players.update_one({"_id": p["_id"]}, {"$set": {"in_squad": False, "roster_synced_at": now}})
    for new in plan["create"]:
        await db.players.insert_one({
            **new, "team_id": team["_id"], "team_name": team.get("name"), "competition": "liga_mx",
            "in_squad": True, "created_at": now, "roster_synced_at": now,
            "stats": {"minutes_played": 0, "goals": 0, "assists": 0, "saves": 0, "clean_sheets": 0,
                      "defensive_actions": 0, "yellow_cards": 0, "red_cards": 0},
        })


AUTO_KEY = "roster_sync_clausura_2027"
AUTO_RETRY = timedelta(hours=1)


async def auto_sync_once(now: datetime | None = None) -> dict | None:
    """Sincroniza los planteles solo, una vez, sin que nadie tenga que pedirlo.

    Corre en el ciclo del scheduler mientras no haya jornada activa (hoy y hasta el
    cambio de temporada). Si algún equipo falla se reintenta cada hora, y lo ya
    aplicado no se repite (es idempotente). Los nombres dudosos quedan sin vincular.
    """
    now = now or datetime.utcnow()
    state = await db.config.find_one({"_id": AUTO_KEY}) or {}
    if state.get("done"):
        return None
    if state.get("last_try") and now - state["last_try"] < AUTO_RETRY:
        return None
    if await db.jornadas.find_one({"is_active": True}):
        return None  # se reintenta en el siguiente ciclo
    report = await sync_rosters(apply=True)
    ok = not report.get("error") and not report.get("errors")
    summary = {"teams": len(report.get("teams", [])), "errors": report.get("errors", [])[:5]}
    await db.config.update_one({"_id": AUTO_KEY}, {"$set": {"done": ok, "last_try": now, "summary": summary}}, upsert=True)
    if ok:
        logger.info(f"🧢 Planteles sincronizados con 365Scores: {summary}")
    else:
        logger.warning(f"⚠️ Sincronización de planteles incompleta, se reintenta en 1 h: {summary}")
    return report
