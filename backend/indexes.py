"""Índices únicos que cierran carreras (dos peticiones paralelas)."""
import logging

from database import db

logger = logging.getLogger(__name__)


async def ensure_core_indexes():
    specs = [
        # Una cuenta por correo
        ("users", [("email", 1)], {"unique": True}),
        # Un solo jugador/slot por alineación y jornada (evita duplicados por carrera)
        ("fantasy_lineups", [("fantasy_team_id", 1), ("jornada_id", 1), ("position_slot", 1)], {"unique": True}),
        # Un pick por usuario y partido
        ("quiniela_selections", [("user_id", 1), ("match_id", 1)], {"unique": True}),
        # Un solo registro de membresía por usuario y liga
        ("league_members", [("league_id", 1), ("user_id", 1)], {"unique": True}),
    ]
    for coll, keys, opts in specs:
        try:
            await db[coll].create_index(keys, **opts)
        except Exception as exc:  # datos viejos duplicados u opciones en conflicto
            logger.warning("No se pudo crear índice en %s (%s): %s", coll, keys, exc)
