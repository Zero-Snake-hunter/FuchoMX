"""Cuándo un partido deja de admitir picks y alineaciones."""
from datetime import datetime, timedelta

CLOSED_STATUSES = ("live", "finished")
# Estados con los que un partido ya no detiene el cierre de su jornada.
SETTLED_STATUSES = ("finished", "cancelled", "postponed")


# Margen tras end_date durante el que una jornada con partidos pendientes no se cierra.
PENDING_GRACE = timedelta(days=3)


def jornada_ready_to_close(jornada: dict, matches: list, now: datetime | None = None) -> bool:
    """Una jornada regular ya empezada se cierra cuando:
    - todos sus partidos terminaron, o
    - pasó su fecha de fin y los que faltan están pospuestos/cancelados, o
    - pasó el margen (PENDING_GRACE) tras la fecha de fin: lo pendiente se da por perdido.
    Sin haber empezado, nunca (serían partidos huérfanos de otra temporada); sin partidos, solo si ya venció."""
    now = now or datetime.utcnow()
    start = jornada.get("start_date")
    if not (isinstance(start, datetime) and start <= now):
        return False
    if matches and all(m.get("status") == "finished" for m in matches):
        return True
    end = jornada.get("end_date")
    if not isinstance(end, datetime) or end >= now:
        return False
    return not matches or all_settled(matches) or now - end >= PENDING_GRACE


def all_settled(matches: list) -> bool:
    return all(m.get("status") in SETTLED_STATUSES for m in matches)


def awaiting_result(match: dict, now: datetime | None = None) -> bool:
    """Ya debió empezar y todavía no tiene resultado final: hay que consultarlo."""
    if match.get("status") in SETTLED_STATUSES:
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
