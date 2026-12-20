"""Planteles de Liga MX desde 365Scores (la misma fuente que ya usan marcadores y stats).

Endpoint público y no oficial: `web/squads/?competitors=<id>`. Se verificó (20-dic-2026)
con los 18 equipos del Clausura 2027: 493 jugadores con id, nombre, dorsal, posición,
fecha de nacimiento y estatura. Faltan dorsales en ~1 de cada 20 y 24 personas sin
posición (se omiten). No trae tarjetas ni minutos: eso sale de cada partido
(`liga_mx_stats_service.sync_match_stats_365`).
"""
import json
import logging

import httpx

logger = logging.getLogger(__name__)

SQUADS_URL = (
    "https://webws.365scores.com/web/squads/"
    "?appTypeId=5&langId=14&timezoneName=America/Mexico_City&userCountryId=31&competitors={competitor_id}"
)
HEADERS = {
    "Origin": "https://www.365scores.com",
    "Referer": "https://www.365scores.com/",
    "User-Agent": "Mozilla/5.0",
}

# id de equipo en 365Scores -> short_name en nuestra base (Clausura 2027, 18 equipos)
TEAM_365_TO_SHORT = {
    2087: "ATE", 1258: "ATL", 1260: "ASL", 1255: "AME", 1261: "CAZ", 1259: "GDL",
    25149: "JUA", 9339: "LEO", 1257: "MTY", 1263: "NEC", 1250: "PAC", 1252: "PUE",
    1249: "PUM", 5994: "QRO", 1254: "SAN", 1264: "TIG", 8508: "TIJ", 2078: "TOL",
}

POSITION_BY_ID = {1: "POR", 2: "DEF", 3: "MED", 4: "DEL"}


def normalize_squad(payload: dict) -> list:
    """Lista de jugadores normalizados; descarta a quien no tiene posición (id 0)."""
    squads = (payload or {}).get("squads") or []
    athletes = squads[0].get("athletes", []) if squads else []
    players = []
    for a in athletes:
        position = POSITION_BY_ID.get((a.get("position") or {}).get("id"))
        if not position or a.get("id") is None or not a.get("name"):
            continue
        players.append({
            "player_365_id": a["id"],
            "name": a["name"].strip(),
            "position": position,
            "number": a.get("jerseyNum"),
            "birthdate": a.get("birthdate"),
            "height": a.get("height"),
        })
    return players


async def fetch_squad(competitor_id: int) -> list | None:
    """None si la fuente falló (no es lo mismo que un plantel vacío)."""
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(SQUADS_URL.format(competitor_id=competitor_id), headers=HEADERS)
        if resp.status_code != 200:
            logger.warning(f"365Scores squads {competitor_id} → HTTP {resp.status_code}")
            return None
        return normalize_squad(json.loads(resp.content.decode("utf-8")))
    except Exception as exc:
        logger.error(f"365Scores squads {competitor_id} falló: {exc}")
        return None
