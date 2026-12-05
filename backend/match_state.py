"""Cuándo un partido deja de admitir picks y alineaciones."""
from datetime import datetime

CLOSED_STATUSES = ("live", "finished")
# Estados con los que un partido ya no detiene el cierre de su jornada.
SETTLED_STATUSES = ("finished", "cancelled", "postponed")


def all_settled(matches: list) -> bool:
    return all(m.get("status") in SETTLED_STATUSES for m in matches)


def awaiting_result(match: dict, now: datetime | None = None) -> bool:
    """Ya debió empezar y todavía no tiene resultado final: hay que consultarlo."""
    if match.get("status") in ("finished", "cancelled"):
        return False
    if match.get("status") == "live":
        return True
    start_at = match.get("start_at")
    return isinstance(start_at, datetime) and start_at <= (now or datetime.utcnow())


def has_started(match: dict, now: datetime | None = None) -> bool:
    """En vivo o terminado, o programado cuya hora (UTC) ya llegó: el estado
    tarda unos minutos en actualizarse y no puede ser el único cierre. Un
    partido pospuesto o cancelado no cuenta como empezado."""
    status = match.get("status")
    if status in CLOSED_STATUSES:
        return True
    start_at = match.get("start_at")
    if status in ("postponed", "cancelled") or not isinstance(start_at, datetime):
        return False
    return start_at <= (now or datetime.utcnow())
