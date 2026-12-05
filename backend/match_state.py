"""Cuándo un partido deja de admitir picks y alineaciones."""
from datetime import datetime

CLOSED_STATUSES = ("live", "finished")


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
