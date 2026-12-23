"""Nombres visibles: nadie puede hacerse pasar por el equipo de FuchoMX."""
import unicodedata

_LOOKALIKES = str.maketrans("013457", "oieast")
_RESERVED_PREFIXES = ("staff", "admin", "soporte", "moderador", "oficial")


def is_reserved(name: str) -> bool:
    plain = unicodedata.normalize("NFKD", name).casefold().translate(_LOOKALIKES)
    plain = "".join(c for c in plain if c.isalnum())
    return "fuchomx" in plain or plain.startswith(_RESERVED_PREFIXES)


def has_hidden_controls(name: str) -> bool:
    """Saltos de línea y marcas que invierten el texto en pantalla."""
    return any(unicodedata.category(c) == "Cc" or "\u202a" <= c <= "\u202e" or "\u2066" <= c <= "\u2069"
               for c in name)
