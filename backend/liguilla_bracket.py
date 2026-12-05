"""Cuadro de liguilla de una temporada, calculado desde los partidos guardados.

Cada llave se resuelve con ida y vuelta; no hay captura manual de ganadores.
"""
from datetime import datetime

from seasons import season_query

PHASES = ("cuartos", "semis", "final")

# Cuartos que se jugaron antes de que la fase pudiera cargarse en la base.
# Solo se usan si la temporada no tiene jornada de cuartos. Fuente: 365Scores
# (stageNum 3), consultado el 2026-12-04. Horas en UTC.
HISTORICAL_PHASES = {
    ("Apertura 2026", "cuartos"): [
        ("ida",    "2026-11-26T01:00:00", "Toluca",       2, 0, "Atlas"),
        ("ida",    "2026-11-26T03:10:00", "Monterrey",    0, 0, "Club América"),
        ("ida",    "2026-11-27T01:00:00", "Pachuca",      2, 1, "Guadalajara"),
        ("ida",    "2026-11-27T03:10:00", "León",         0, 4, "Cruz Azul"),
        ("vuelta", "2026-11-29T01:00:00", "Atlas",        2, 2, "Toluca"),
        ("vuelta", "2026-11-29T03:10:00", "Club América", 0, 2, "Monterrey"),
        ("vuelta", "2026-11-30T01:07:00", "Guadalajara",  4, 1, "Pachuca"),
        ("vuelta", "2026-11-30T03:00:00", "Cruz Azul",    2, 2, "León"),
    ],
}

_UNSEEDED = 99
# Posición en el cuadro (izq 1, izq 2, der 1, der 2) según el mejor sembrado de la llave.
_DEFAULT_SLOT = {1: 0, 4: 1, 2: 2, 3: 3}


async def season_matches(db, season: str, teams_by_name: dict) -> dict:
    """Partidos de liguilla de la temporada, por fase."""
    found = {phase: [] for phase in PHASES}
    jornadas = await db.jornadas.find({"$and": [
        {"competition": "liga_mx", "type": "liguilla", "superseded": {"$ne": True}},
        season_query(season),
    ]}).to_list(20)
    loaded = set()
    for jornada in jornadas:
        phase = jornada.get("phase")
        if phase not in found:
            continue
        matches = await db.matches.find({"jornada_id": jornada["_id"]}).to_list(20)
        if matches:
            loaded.add(phase)
            found[phase].extend(matches)

    for (hist_season, phase), rows in HISTORICAL_PHASES.items():
        if hist_season != season or phase in loaded:
            continue
        for leg, start, home, home_score, away_score, away in rows:
            if home in teams_by_name and away in teams_by_name:
                found[phase].append({
                    "leg": leg, "start_at": datetime.fromisoformat(start), "status": "finished",
                    "home_team_id": teams_by_name[home], "away_team_id": teams_by_name[away],
                    "home_score": home_score, "away_score": away_score,
                })
    return found


def has_started(matches_by_phase: dict, now: datetime) -> bool:
    for matches in matches_by_phase.values():
        for m in matches:
            if m.get("status") in ("live", "finished"):
                return True
            if isinstance(m.get("start_at"), datetime) and m["start_at"] <= now:
                return True
    return False


def _ties(matches: list, teams: dict) -> list:
    """Agrupa partidos por par de equipos; el primer equipo de la llave es el mejor sembrado."""
    grouped = {}
    for m in matches:
        pair = frozenset((str(m.get("home_team_id")), str(m.get("away_team_id"))))
        if len(pair) == 2 and all(team_id in teams for team_id in pair):
            grouped.setdefault(pair, []).append(m)

    ties = []
    for pair, games in grouped.items():
        ids = sorted(pair, key=lambda i: (teams[i].get("position") or _UNSEEDED, teams[i]["name"]))
        games.sort(key=lambda g: (g.get("leg") == "vuelta", g.get("start_at") or datetime.max))
        legs, totals, finished = [], {i: 0 for i in ids}, 0
        for g in games:
            home, away = str(g["home_team_id"]), str(g["away_team_id"])
            scored = g.get("home_score") is not None and g.get("away_score") is not None
            if scored and g.get("status") in ("live", "finished"):
                totals[home] += g["home_score"]
                totals[away] += g["away_score"]
            if scored and g.get("status") == "finished":
                finished += 1
            start = g.get("start_at")
            legs.append({
                "leg": g.get("leg"), "status": g.get("status", "scheduled"),
                "home_id": home, "away_id": away,
                "home_score": g.get("home_score"), "away_score": g.get("away_score"),
                "start_at": start.isoformat() if isinstance(start, datetime) else None,
            })
        started = any(leg["status"] in ("live", "finished") for leg in legs)
        ties.append({
            "teams": [teams[i] for i in ids],
            "legs": legs,
            "aggregate": [totals[i] for i in ids] if started else None,
            "complete": finished >= 2,
            "winner_id": None,
            "decided_by": None,
        })
    ties.sort(key=lambda t: t["teams"][0].get("position") or _UNSEEDED)
    return ties


def _resolve(tie: dict, next_ids: set, by_position: bool) -> None:
    first, second = tie["teams"]
    advanced = [t for t in (first, second) if t["id"] in next_ids]
    if len(advanced) == 1:
        tie["winner_id"], tie["decided_by"] = advanced[0]["id"], "siguiente_fase"
        return
    if not tie["complete"]:
        return
    a, b = tie["aggregate"]
    if a != b:
        tie["winner_id"], tie["decided_by"] = (first if a > b else second)["id"], "global"
    elif by_position and first.get("position") and second.get("position"):
        # Empate global en cuartos y semifinales: avanza el mejor sembrado.
        tie["winner_id"], tie["decided_by"] = first["id"], "posicion"


def _team_ids(ties: list) -> set:
    return {t["id"] for tie in ties for t in tie["teams"]}


def _pad(items: list, size: int) -> list:
    return (items + [None] * size)[:size]


def _order_cuartos(cuartos: list, semis: list) -> list:
    """Coloca cada llave de cuartos junto a la semifinal que alimenta."""
    slots = [None] * 4
    pending = list(cuartos)
    for side, semi in enumerate(semis):
        if not semi:
            continue
        for index, team in enumerate(semi["teams"]):
            source = next((t for t in pending if team["id"] in _team_ids([t])), None)
            if source:
                slots[side * 2 + index] = source
                pending.remove(source)
    for tie in list(pending):
        slot = _DEFAULT_SLOT.get(tie["teams"][0].get("position"))
        if slot is not None and slots[slot] is None:
            slots[slot] = tie
            pending.remove(tie)
    for i in range(4):
        if slots[i] is None and pending:
            slots[i] = pending.pop(0)
    return slots


def build_rounds(matches_by_phase: dict, teams: dict, champion_override: str | None = None) -> dict:
    """teams: {id: {id, name, short_name, shield_url, position}}.

    champion_override es el short_name capturado por un admin: hace falta cuando
    la final termina empatada en el global (se define en penales).
    """
    cuartos = _ties(matches_by_phase.get("cuartos", []), teams)[:4]
    semis = _ties(matches_by_phase.get("semis", []), teams)[:2]
    finals = _ties(matches_by_phase.get("final", []), teams)[:1]

    for tie in cuartos:
        _resolve(tie, _team_ids(semis), by_position=True)
    for tie in semis:
        _resolve(tie, _team_ids(finals), by_position=True)

    champion = None
    for tie in finals:
        _resolve(tie, set(), by_position=False)
        override = next((t for t in tie["teams"] if t["short_name"] == champion_override), None)
        if override:
            tie["winner_id"], tie["decided_by"] = override["id"], "manual"
        champion = next((t for t in tie["teams"] if t["id"] == tie["winner_id"]), None)

    semis = _pad(semis, 2)
    final = finals[0] if finals else None
    # El finalista de la izquierda es el que viene de la semifinal izquierda.
    if final and semis[0] and final["teams"][1]["id"] in _team_ids([semis[0]]):
        final["teams"].reverse()
        if final["aggregate"]:
            final["aggregate"].reverse()

    return {"cuartos": _order_cuartos(cuartos, semis), "semis": semis, "final": final, "champion": champion}
