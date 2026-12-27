"""
liga_mx_stats_service.py
Obtiene stats de jugadores de un partido de Liga MX desde 365Scores
(mismo endpoint que world_cup_stats_service.py) y las guarda en
db.player_match_stats con el schema que fantasy_scoring.calculate_fantasy_points
realmente espera (player_id, jornada_id, yellow_card/red_card en singular).

NOTA: world_cup_stats_service.get_wc_match_stats guarda "player_365_id" en vez
de "player_id" y nunca setea "jornada_id" — por eso las stats del Mundial
nunca llegaron a alimentar el cálculo de fantasy (bug preexistente, no se
tocó aquí porque el Mundial ya terminó y está fuera de alcance).

Los jugadores se emparejan por nombre normalizado contra el roster propio
(db.players, filtrado por team_id) — si un jugador de la alineación real no
existe en nuestro roster sembrado, se omite y se reporta en "unmatched".
"""
import json
import logging
import re
import unicodedata
import httpx
from datetime import datetime

from bson import ObjectId

from services.player_stats_service import get_player_stats

logger = logging.getLogger(__name__)

_365SCORES_GAME_URL = (
    "https://webws.365scores.com/web/game/?gameId={game_id}"
)
_365SCORES_HEADERS = {
    "Origin": "https://www.365scores.com",
    "Referer": "https://www.365scores.com/",
    "User-Agent": "Mozilla/5.0 (compatible; FuchoMX/1.0)",
}

_EVENT_GOAL        = 1
_EVENT_YELLOW_CARD = 2
_EVENT_RED_CARD    = 3

_EVENT_SUBSTITUTION = 1000
_EVENT_PENALTY_MISS = 6
_STAGE_SHOOTOUT     = 11   # tanda de penales: no puntúa

_STAT_MINUTES_PLAYED = 30
_STAT_SAVES          = 23
_STAT_GOALS_CONCEDED = 35  # solo viene en porteros
_STAT_PENALTIES_SAVED = 44  # "1" o "atajados/recibidos" ("0/1")

_STATUS_STARTER = 1
_STATUS_SUB     = 2


def _normalize_player_name(name: str) -> str:
    stripped = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z ]", "", stripped.lower()).strip()


# Apodos comunes en español que 365Scores y ESPN usan de forma inconsistente
# entre sí (uno reporta el apodo, el otro el nombre de pila) — verificado
# contra casos reales de J1/J2 (ej. "Danny Leyva" en 365Scores vs "Daniel
# Leyva" en el roster ESPN, "Nico Carrera" vs "Nicolás Carrera").
_NICKNAMES = {
    "tony": "antonio", "tono": "antonio",
    "nico": "nicolas", "nacho": "ignacio",
    "danny": "daniel", "dani": "daniel",
    "alex": "alejandro", "ale": "alejandro",
    "pepe": "jose",
    "chuy": "jesus",
    "memo": "guillermo", "willy": "guillermo",
    "beto": "alberto", "tito": "alberto",
    "lalo": "eduardo", "edu": "eduardo",
    "kike": "enrique", "quique": "enrique",
    "chicho": "francisco", "paco": "francisco", "pancho": "francisco",
    "lucho": "luis", "luisito": "luis",
    "fer": "fernando", "checo": "sergio", "vico": "victor",
    "fran": "francisco",
}


def _canon_tokens(name: str) -> frozenset:
    tokens = _normalize_player_name(name).split()
    return frozenset(_NICKNAMES.get(t, t) for t in tokens)


def _fuzzy_match_player(name: str, fuzzy_roster: list) -> tuple | None:
    """
    Fallback para cuando el nombre normalizado no matchea exacto contra el
    roster propio. Solo resuelve el caso de nombre truncado/con apodo donde
    el conjunto de tokens (con apodos canonizados) de una de las dos fuentes
    es subconjunto del de la otra — ej. "Frank Boya" (365Scores) ⊆ "Frank
    Thierry Boya" (ESPN), o "Tony Leone" -> {antonio, leone} == "Antonio
    Leone" -> {antonio, leone}.

    NO incluye fallback por apellido solo: se probó contra casos reales de
    J1/J2 y producía falsos positivos (ej. "Carlos Rotondi" emparejaba con
    "Rodolfo Rotondi", "Daniel Gonzalez" con "José González" — nombres de
    pila distintos, casi seguro personas distintas). Preferimos reportar
    unmatched a asignar stats al jugador equivocado.
    """
    incoming_tokens = _canon_tokens(name)
    if not incoming_tokens:
        return None

    candidates = [
        (pid, pos) for (tokens, pid, pos, _name) in fuzzy_roster
        if tokens and (tokens <= incoming_tokens or incoming_tokens <= tokens)
    ]
    if len(candidates) == 1:
        return candidates[0]
    return None  # sin match único (0 o ambiguo) -> se reporta unmatched


def _parse_minutes(raw) -> int:
    if not raw:
        return 0
    try:
        clean = str(raw).replace("'", "").strip()
        if "+" in clean:
            parts = clean.split("+")
            return int(parts[0]) + int(parts[1])
        return int(clean)
    except (ValueError, IndexError):
        return 0


def _first_number(raw) -> int:
    try:
        return int(str(raw).split("/")[0].strip())
    except (ValueError, TypeError):
        return 0


def _event_time(event: dict) -> tuple:
    return (event.get("gameTime") or 0, event.get("addedTime") or 0)


def _pitch_intervals(events: list) -> tuple[dict, dict]:
    """Momento en que cada jugador entró y salió (cambios y expulsiones)."""
    entered, left = {}, {}
    for ev in events:
        etype = ev.get("eventType", {}).get("id")
        if etype == _EVENT_SUBSTITUTION:
            if ev.get("playerId"):
                entered[ev["playerId"]] = _event_time(ev)
            for extra in ev.get("extraPlayers") or []:
                out = extra.get("playerId") if isinstance(extra, dict) else extra
                if out:
                    left[out] = _event_time(ev)
        elif etype == _EVENT_RED_CARD and ev.get("playerId"):
            left[ev["playerId"]] = _event_time(ev)
    return entered, left


def _best_rated(lineup_members: list) -> set:
    """Jugador(es) del partido: la calificación más alta de 365Scores."""
    rated = [(m.get("ranking") or 0, m.get("id")) for m in lineup_members]
    best = max((r for r, _ in rated), default=0)
    return {pid for r, pid in rated if r == best} if best > 0 else set()


async def get_jornada_stats(jornada_id: str, db) -> dict:
    """Stats de todos los partidos terminados de una jornada que cuentan para el
    Once. `missing` son los partidos que se quedaron sin estadísticas."""
    jornada = await db.jornadas.find_one({"_id": ObjectId(jornada_id)})
    if not jornada:
        return {"error": "Jornada no encontrada", "players_saved": 0, "missing": []}
    if jornada.get("competition", "liga_mx") != "liga_mx":
        return await get_player_stats(jornada_id, db)

    matches = await db.matches.find({
        "jornada_id": jornada["_id"], "status": "finished", "closed_on_load": {"$ne": True},
    }).to_list(50)
    saved, missing = 0, []
    for match in matches:
        try:
            result = await sync_match_stats_365(match, db)
        except Exception as exc:
            result = {"error": str(exc)}
        matched = result.get("players_matched", 0)
        saved += matched
        if "error" in result or not matched:
            missing.append(str(match["_id"]))
            logger.warning(f"Once sin estadísticas en partido {match['_id']}: {result.get('error', 'sin jugadores')}")
    return {"jornada_id": jornada_id, "players_saved": saved, "missing": missing}


async def sync_match_stats_365(match: dict, db) -> dict:
    """
    Obtiene stats de un partido de Liga MX desde 365Scores usando el
    game_id guardado en match["ext_id_365"], empareja jugadores contra
    db.players (por team_id + nombre normalizado) y guarda en
    db.player_match_stats. Retorna resumen (incluye jugadores sin match).
    """
    game_id = match.get("ext_id_365")
    if not game_id:
        return {"error": "match sin ext_id_365", "match_id": str(match["_id"])}

    try:
        url = _365SCORES_GAME_URL.format(game_id=game_id)
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, headers=_365SCORES_HEADERS)
        if resp.status_code != 200:
            return {"error": f"HTTP {resp.status_code}", "game_id": game_id}
        # 365Scores no siempre declara charset en el Content-Type, y la
        # detección automática de httpx a veces decodifica como Latin-1
        # ("í" -> "Ã­"), rompiendo el match por nombre. Forzamos UTF-8 explícito.
        data = json.loads(resp.content.decode("utf-8"))
    except Exception as exc:
        logger.error(f"365Scores fetch error (game {game_id}): {exc}")
        return {"error": str(exc), "game_id": game_id}

    game = data.get("game", {})
    if not game:
        return {"error": "game not found in response", "game_id": game_id}

    home = game.get("homeCompetitor", {})
    away = game.get("awayCompetitor", {})
    home_score = home.get("score", 0) or 0
    away_score = away.get("score", 0) or 0

    members_index: dict[int, str] = {
        m.get("id"): m.get("name", "") for m in game.get("members", []) if m.get("id") is not None
    }

    goals_map: dict[int, int] = {}
    assists_map: dict[int, int] = {}
    yellow_map: dict[int, int] = {}
    red_map: dict[int, int] = {}
    own_goal_map: dict[int, int] = {}
    penalty_missed_map: dict[int, int] = {}
    goal_times: list = []  # (equipo que anota, momento)

    events = [e for e in game.get("events", []) if e.get("stageId") != _STAGE_SHOOTOUT]
    had_shootout = len(events) != len(game.get("events", []))
    for ev in events:
        etype = ev.get("eventType", {}).get("id")
        pid = ev.get("playerId")
        if etype == _EVENT_GOAL:
            # En un autogol, competitorId es el equipo beneficiado.
            goal_times.append((ev.get("competitorId"), _event_time(ev)))
            if ev.get("eventType", {}).get("subTypeName") == "Own Goal":
                if pid:
                    own_goal_map[pid] = own_goal_map.get(pid, 0) + 1
                continue
            if pid:
                goals_map[pid] = goals_map.get(pid, 0) + 1
            extra = ev.get("extraPlayers", [])
            if extra:
                assist_pid = extra[0].get("playerId") if isinstance(extra[0], dict) else extra[0]
                if assist_pid:
                    assists_map[assist_pid] = assists_map.get(assist_pid, 0) + 1
        elif etype == _EVENT_YELLOW_CARD:
            if pid:
                yellow_map[pid] = yellow_map.get(pid, 0) + 1
        elif etype == _EVENT_RED_CARD:
            if pid:
                red_map[pid] = red_map.get(pid, 0) + 1
        elif etype == _EVENT_PENALTY_MISS:
            if pid:
                penalty_missed_map[pid] = penalty_missed_map.get(pid, 0) + 1

    entered, left = _pitch_intervals(events)
    motm = _best_rated(
        home.get("lineups", {}).get("members", []) + away.get("lineups", {}).get("members", [])
    )

    jornada_id = match["jornada_id"]
    team_lookup = {
        home.get("id"): match["home_team_id"],
        away.get("id"): match["away_team_id"],
    }

    # Índice de roster propio por equipo: exacto (nombre normalizado) +
    # fuzzy (tokens canonizados, para el fallback de _fuzzy_match_player).
    roster_index: dict = {}
    id_index: dict = {}  # id de 365Scores -> jugador (lo llena roster_sync)
    roster_fuzzy_index: dict = {}
    for team_id in (match["home_team_id"], match["away_team_id"]):
        players = await db.players.find({"team_id": team_id}).to_list(None)
        roster_index[team_id] = {
            _normalize_player_name(p["name"]): (p["_id"], p.get("position", "MED"))
            for p in players
        }
        id_index[team_id] = {
            p["player_365_id"]: (p["_id"], p.get("position", "MED"))
            for p in players if p.get("player_365_id") is not None
        }
        roster_fuzzy_index[team_id] = [
            (_canon_tokens(p["name"]), p["_id"], p.get("position", "MED"), p["name"])
            for p in players
        ]

    # Fichas por id de 365Scores en cualquier equipo: quien cambió de equipo (antes o
    # después del partido) sigue siendo la misma persona.
    lineup_ids = [m.get("id") for c in (home, away) for m in c.get("lineups", {}).get("members", []) if m.get("id")]
    anywhere = {}
    for p in await db.players.find({"player_365_id": {"$in": lineup_ids}}).to_list(None):
        if p["player_365_id"] not in anywhere or p.get("in_squad") is not False:
            anywhere[p["player_365_id"]] = (p["_id"], p.get("position", "MED"))

    player_docs = []
    unmatched = []

    for competitor in (home, away):
        comp_id = competitor.get("id")
        team_id = team_lookup.get(comp_id)
        if team_id is None:
            continue
        roster = roster_index.get(team_id, {})

        for member in competitor.get("lineups", {}).get("members", []):
            status = member.get("status")
            if status == _STATUS_STARTER:
                pass
            elif status == _STATUS_SUB:
                if not member.get("substitution"):
                    continue
            else:
                continue

            pid = member.get("id")
            name = members_index.get(pid) or member.get("name", "")
            if not name:
                continue

            match_entry = (id_index.get(team_id, {}).get(pid) or roster.get(_normalize_player_name(name))
                           or anywhere.get(pid))
            if not match_entry:
                match_entry = _fuzzy_match_player(name, roster_fuzzy_index.get(team_id, []))
            if not match_entry:
                unmatched.append(name)
                continue
            player_id, position = match_entry

            minutes = 0
            saves = 0
            conceded_stat = None
            penalty_saved = 0
            for stat in member.get("stats", []):
                stat_type = stat.get("type")
                if stat_type == _STAT_MINUTES_PLAYED:
                    minutes = _parse_minutes(stat.get("value", 0))
                elif stat_type == _STAT_SAVES:
                    try:
                        saves = int(stat.get("value", 0))
                    except (ValueError, TypeError):
                        saves = 0
                elif stat_type == _STAT_GOALS_CONCEDED:
                    conceded_stat = _first_number(stat.get("value"))
                elif stat_type == _STAT_PENALTIES_SAVED:
                    penalty_saved = _first_number(stat.get("value"))

            if minutes == 0:
                if status == _STATUS_STARTER:
                    sub_data = member.get("substitution", {})
                    out_min = _parse_minutes(sub_data.get("minute")) if sub_data else 0
                    minutes = out_min if out_min > 0 else 90
                elif status == _STATUS_SUB:
                    sub_data = member.get("substitution", {})
                    in_min = _parse_minutes(sub_data.get("minute")) if sub_data else 0
                    minutes = max(0, 90 - in_min)

            # Goles que recibió su equipo mientras estaba en la cancha.
            start, end = entered.get(pid, (-1, 0)), left.get(pid, (999, 0))
            conceded = sum(1 for team, when in goal_times if team != comp_id and start < when <= end)
            # Con tanda de penales, la cifra del proveedor suma también los de la tanda.
            if conceded_stat is not None and not had_shootout:
                conceded = conceded_stat
            clean_sheet = (conceded == 0) and (minutes >= 60)

            player_docs.append({
                "jornada_id":     jornada_id,
                "match_id":       match["_id"],
                "game_id":        game_id,
                "competition":    "liga_mx",
                "player_id":      player_id,
                "player_365_id":  pid,
                "player_name":    name,
                "team_id":        team_id,
                "position":       position,
                "minutes":        minutes,
                "goals":          goals_map.get(pid, 0),
                "assists":        assists_map.get(pid, 0),
                "yellow_card":    yellow_map.get(pid, 0),
                "red_card":       red_map.get(pid, 0),
                "clean_sheet":    clean_sheet if position in ("POR", "DEF") else False,
                "goals_conceded": conceded if position in ("POR", "DEF") else 0,
                "saves":          saves,
                "penalty_saved":  penalty_saved,
                "penalty_missed": penalty_missed_map.get(pid, 0),
                "own_goal":       own_goal_map.get(pid, 0),
                "man_of_the_match": pid in motm,
                "created_at":     datetime.utcnow(),
            })

    if player_docs or unmatched:
        await db.player_match_stats.delete_many({"match_id": match["_id"]})
    if player_docs:
        await db.player_match_stats.insert_many(player_docs)

    logger.info(
        f"sync_match_stats_365 game {game_id}: {len(player_docs)} emparejados, "
        f"{len(unmatched)} sin match ({home.get('name','?')} {home_score}-{away_score} {away.get('name','?')})"
    )

    return {
        "match_id":          str(match["_id"]),
        "game_id":           game_id,
        "home":              home.get("name", "?"),
        "away":              away.get("name", "?"),
        "score":             f"{home_score}-{away_score}",
        "players_matched":   len(player_docs),
        "players_unmatched": len(unmatched),
        "unmatched_names":   unmatched,
    }
