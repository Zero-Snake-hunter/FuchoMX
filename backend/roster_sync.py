"""Sincroniza los planteles de `db.players` con 365Scores, sin borrar nada.

- Empareja por `player_365_id`; si no lo tiene, por nombre normalizado exacto dentro
  del equipo. Los parecidos (apodos, nombres truncados) NO se vinculan solos: salen en
  `review` para decidir a mano (mejor sin vincular que dar puntos a otra persona).
- Quien ya no aparece en el plantel se marca `in_squad: False` (no se borra: las
  alineaciones y el historial lo referencian). `/players` oculta a esos jugadores.
- Jugadores nuevos se crean con `competition: "liga_mx"` y `in_squad: True`.
- Quien cambia de equipo dentro de la liga conserva su ficha (mismo `_id`): se mueve, no
  se duplica, para que siga puntuando en las alineaciones que ya lo tenían.
- Corre a diario, también con jornada activa, pero nunca con un partido en juego. Las
  posiciones no cambian si la jornada activa ya empezó (afectarían sus puntos).
- Por defecto solo informa (dry_run).
"""
import logging
from datetime import datetime, timedelta

from database import db
from match_state import has_started
from services.liga_mx_stats_service import _canon_tokens, _normalize_player_name
from services.roster_365_service import TEAM_365_TO_SHORT, fetch_squad

logger = logging.getLogger(__name__)

# Si un plantel trae mucho menos que esto, se sospecha de la fuente y no se aplica.
MIN_SQUAD_SIZE = 15
# Si de golpe "se va" más de esta parte del plantel ya vinculado, se sospecha de la fuente.
MAX_LEAVERS_SHARE = 0.4
# Ventana en la que un partido se considera en juego (con margen antes del inicio).
IN_PLAY_BEFORE = timedelta(hours=1)
IN_PLAY_AFTER = timedelta(hours=4)


async def _active_matches() -> list:
    ids = await db.jornadas.distinct("_id", {"is_active": True})
    return await db.matches.find({"jornada_id": {"$in": ids}}).to_list(None) if ids else []


def _in_play(match: dict, now: datetime) -> bool:
    if match.get("status") in ("finished", "postponed", "cancelled"):
        return False
    start = match.get("start_at")
    if not isinstance(start, datetime):
        return match.get("status") == "live"
    return start - IN_PLAY_BEFORE <= now <= start + IN_PLAY_AFTER


async def _find_transfers(team: dict, squad: list, existing: list, get_squad) -> tuple[dict, dict]:
    """Jugadores del plantel cuya ficha está en otro equipo: (se mueven, no confirmados).
    Solo se mueve a quien su equipo anterior ya no tiene; si no se puede confirmar, se deja igual."""
    known = {p.get("player_365_id") for p in existing}
    ids = [s["player_365_id"] for s in squad if s["player_365_id"] not in known]
    docs = await db.players.find({"player_365_id": {"$in": ids}, "team_id": {"$ne": team["_id"]},
                                  "competition": {"$in": ["liga_mx", None]}}).to_list(None)
    moves, unconfirmed = {}, {}
    short_to_365 = {short: cid for cid, short in TEAM_365_TO_SHORT.items()}
    # La ficha visible al final: si hubiera dos con el mismo id, gana ella.
    for doc in sorted(docs, key=lambda d: d.get("in_squad") is not False):
        pid = doc["player_365_id"]
        old_team = await db.teams.find_one({"_id": doc.get("team_id")}) or {}
        cid = short_to_365.get(old_team.get("short_name"))
        old_squad = await get_squad(cid) if cid else []
        if old_squad is None or (cid and len(old_squad) < MIN_SQUAD_SIZE):
            unconfirmed[pid] = "no se pudo consultar su equipo anterior"
        elif any(s["player_365_id"] == pid for s in old_squad):
            unconfirmed[pid] = "aparece en dos planteles"
        else:
            moves[pid] = {"doc": doc, "from": old_team.get("short_name")}
    return {k: v for k, v in moves.items() if k not in unconfirmed}, unconfirmed


async def plan_team(team: dict, squad: list, existing: list, moves: dict | None = None,
                    unconfirmed: dict | None = None) -> dict:
    moves, unconfirmed = moves or {}, unconfirmed or {}
    by_365 = {p["player_365_id"]: p for p in existing if p.get("player_365_id") is not None}
    by_name: dict = {}
    for p in existing:
        by_name.setdefault(_normalize_player_name(p.get("name", "")), []).append(p)

    plan = {"team": team["short_name"], "squad_size": len(squad), "link": [], "update": [],
            "move": [], "create": [], "review": [], "missing": []}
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
        if current is None and incoming["player_365_id"] in unconfirmed:
            plan["review"].append({"incoming": incoming["name"], "reason": unconfirmed[incoming["player_365_id"]]})
            continue
        if current is None and incoming["player_365_id"] in moves:
            move = moves[incoming["player_365_id"]]
            plan["move"].append({"player": move["doc"]["name"], "from": move["from"], "to": team["short_name"],
                                 "player_id": move["doc"]["_id"], "incoming": incoming})
            continue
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


async def sync_rosters(apply: bool = False, only: str | None = None, now: datetime | None = None) -> dict:
    now = now or datetime.utcnow()
    teams = {t["short_name"]: t for t in await db.teams.find({"competition": "liga_mx"}).to_list(None)}
    report = {"applied": apply, "teams": [], "errors": []}
    active = await _active_matches()
    if apply and any(_in_play(m, now) for m in active):
        return {**report, "error": "Hay un partido en juego: no se sincronizan planteles hasta que termine"}
    keep_positions = any(has_started(m, now) for m in active)
    squads: dict = {}

    async def get_squad(cid):
        if cid not in squads:
            squads[cid] = await fetch_squad(cid)
        return squads[cid]

    for competitor_id, short in TEAM_365_TO_SHORT.items():
        if only and short != only:
            continue
        team = teams.get(short)
        if not team:
            report["errors"].append(f"{short}: no existe en la base")
            continue
        squad = await get_squad(competitor_id)
        if squad is None or len(squad) < MIN_SQUAD_SIZE:
            report["errors"].append(f"{short}: plantel de 365Scores no disponible o incompleto ({None if squad is None else len(squad)})")
            continue
        existing = await db.players.find({"team_id": team["_id"], "competition": {"$in": ["liga_mx", None]}}).to_list(None)
        ids = {s["player_365_id"] for s in squad}
        linked = [p for p in existing if p.get("player_365_id") is not None and p.get("in_squad") is not False]
        leavers = [p for p in linked if p["player_365_id"] not in ids]
        if len(linked) >= MIN_SQUAD_SIZE and len(leavers) > len(linked) * MAX_LEAVERS_SHARE:
            report["errors"].append(f"{short}: se irían {len(leavers)} de {len(linked)} jugadores; plantel sospechoso, no se aplica")
            continue
        moves, unconfirmed = await _find_transfers(team, squad, existing, get_squad)
        plan = await plan_team(team, squad, existing, moves, unconfirmed)
        if apply:
            await _apply_plan(team, plan, squad, existing, keep_positions)
        report["teams"].append({k: (len(v) if isinstance(v, list) and k != "review" else v) for k, v in plan.items()})
        report.setdefault("details", {})[short] = {"review": plan["review"], "missing": plan["missing"][:30],
                                                   "move": [f"{m['player']}: {m['from']} → {m['to']}" for m in plan["move"]],
                                                   "create": [c["name"] for c in plan["create"]][:30],
                                                   "update": plan["update"][:30]}
    return report


async def _apply_plan(team: dict, plan: dict, squad: list, existing: list, keep_positions: bool = False) -> None:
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
                "position": (p.get("position") if keep_positions else None) or incoming["position"],
                "in_squad": True, "birthdate": incoming.get("birthdate"),
                "height": incoming.get("height"), "roster_synced_at": now}})
        elif not reviewed and p.get("in_squad") is not False:
            await db.players.update_one({"_id": p["_id"]}, {"$set": {"in_squad": False, "roster_synced_at": now}})
    for move in plan["move"]:
        new = move["incoming"]
        changes = {"team_id": team["_id"], "team_name": team.get("name"), "in_squad": True,
                   "previous_team": move["from"], "moved_at": now, "roster_synced_at": now}
        if new.get("number") is not None:
            changes["number"] = new["number"]
        if not keep_positions:
            changes["position"] = new["position"]
        await db.players.update_one({"_id": move["player_id"]}, {"$set": changes})
        logger.info(f"🔁 {move['player']} pasa de {move['from']} a {move['to']}")
    for new in plan["create"]:
        await db.players.insert_one({
            **new, "team_id": team["_id"], "team_name": team.get("name"), "competition": "liga_mx",
            "in_squad": True, "created_at": now, "roster_synced_at": now,
            "stats": {"minutes_played": 0, "goals": 0, "assists": 0, "saves": 0, "clean_sheets": 0,
                      "defensive_actions": 0, "yellow_cards": 0, "red_cards": 0},
        })


AUTO_KEY = "roster_sync_daily"
AUTO_EVERY = timedelta(hours=24)
AUTO_RETRY = timedelta(hours=1)


async def auto_sync_daily(now: datetime | None = None) -> dict | None:
    """Sincroniza los planteles solo, una vez al día, sin que nadie tenga que pedirlo.

    Con un partido en juego espera al siguiente ciclo. Si algún equipo falla se reintenta
    cada hora; lo ya aplicado no se repite (es idempotente). Los nombres dudosos quedan
    sin vincular y se listan en `config` (`review`).
    """
    now = now or datetime.utcnow()
    state = await db.config.find_one({"_id": AUTO_KEY}) or {}
    if state.get("last_ok") and now - state["last_ok"] < AUTO_EVERY:
        return None
    if state.get("last_try") and now - state["last_try"] < AUTO_RETRY:
        return None
    if any(_in_play(m, now) for m in await _active_matches()):
        return None  # se reintenta en el siguiente ciclo
    report = await sync_rosters(apply=True, now=now)
    ok = not report.get("error") and not report.get("errors")
    teams = report.get("teams", [])
    summary = {"teams": len(teams), "errors": report.get("errors", [])[:18],
               "moved": sum(t["move"] for t in teams), "created": sum(t["create"] for t in teams),
               "review": [{"team": t["team"], **r} for t in teams for r in t["review"]][:60]}
    changes = {"last_try": now, "summary": summary}
    if ok:
        changes["last_ok"] = now
    await db.config.update_one({"_id": AUTO_KEY}, {"$set": changes}, upsert=True)
    counts = {**summary, "review": len(summary["review"])}
    if ok:
        logger.info(f"🧢 Planteles sincronizados con 365Scores: {counts}")
    else:
        logger.warning(f"⚠️ Sincronización de planteles incompleta, se reintenta en 1 h: {counts}")
    return report
