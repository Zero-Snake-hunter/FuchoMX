"""El "hoy" de la app es el día de la Ciudad de México, no el de UTC."""
from datetime import date, datetime, timedelta, timezone

# Fijo: México quitó el horario de verano en 2022.
MX_OFFSET = timedelta(hours=-6)


def mx_date(now_utc: datetime) -> date:
    """Fecha en México de un instante UTC sin tzinfo."""
    return (now_utc + MX_OFFSET).date()


def mx_midnight_utc(now_utc: datetime) -> datetime:
    """Instante UTC en que empezó el día en México."""
    return datetime.combine(mx_date(now_utc), datetime.min.time()) - MX_OFFSET


def _kickoff_utc(game: dict) -> datetime | None:
    try:
        start = datetime.fromisoformat(game["startTime"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if start.tzinfo is not None:
        start = start.astimezone(timezone.utc).replace(tzinfo=None)
    return start


async def games_of_mx_today(fetch, now_utc: datetime, **kwargs) -> list[dict]:
    """Partidos del feed que caen hoy en México. Pide un día de margen a cada lado
    porque el feed agrupa por fecha. Conserva los que vienen sin hora legible y los
    que empezaron ayer y siguen en vivo (statusGroup 3)."""
    today = datetime.combine(mx_date(now_utc), datetime.min.time())
    games = await fetch(today - timedelta(days=1), today + timedelta(days=1), **kwargs)
    kept = []
    for game in games:
        start = _kickoff_utc(game)
        if start is None or mx_date(start) == today.date() or (game.get("statusGroup") == 3 and start <= now_utc):
            kept.append(game)
    return kept
