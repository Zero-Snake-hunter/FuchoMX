from pathlib import Path
from dotenv import load_dotenv
import os

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# API-Football
API_FOOTBALL_KEY = os.environ.get('API_FOOTBALL_KEY')
API_FOOTBALL_BASE = 'https://v3.football.api-sports.io'
API_FOOTBALL_LIGA_MX_ID = 262
API_FOOTBALL_SEASON = 2025  # Temporada Clausura 2026 = season 2025

# JWT: el secreto es obligatorio; sin él la app no arranca.
_JWT_SECRET_PLACEHOLDER = "your-secret-key-change-in-production"
SECRET_KEY = os.environ.get('JWT_SECRET', '')
if not SECRET_KEY.strip() or SECRET_KEY == _JWT_SECRET_PLACEHOLDER:
    raise RuntimeError("JWT_SECRET no está configurado: define la variable de entorno antes de arrancar.")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7  # 7 días (antes 30)

# Vistas previas de Cloudflare Pages permitidas por CORS: solo las del proyecto propio, no cualquier *.pages.dev.
# El nombre del proyecto puede cambiarse con la variable CORS_PAGES_PROJECT (el dominio fucho.com.mx ya está permitido aparte).
import re as _re
CORS_PAGES_PROJECT = _re.sub(r"[^a-z0-9-]", "", os.environ.get("CORS_PAGES_PROJECT", "fuchomx").lower()) or "fuchomx"
CORS_PAGES_REGEX = rf"https://([a-z0-9-]+\.)?{_re.escape(CORS_PAGES_PROJECT)}\.pages\.dev"

ADMIN_EMAIL = "contacto@distrito.digital"

# Nombre mostrado en rankings/listas de miembros en vez del display_name real
# del admin — el admin sigue contando en puntos, penalizaciones, bonus y
# conteos de miembros; solo se le cambia el nombre visible en pantallas
# públicas (ver routers/leagues.py, routers/quiniela.py, routers/fantasy.py).
ADMIN_DISPLAY_NAME = "Staff FuchoMX"

# Habilita los endpoints de migración/seed de un solo uso (routers/
# admin_migrations.py) — apagado por default para que no puedan dispararse
# por accidente en producción normal. Ver ese archivo para el detalle.
ENABLE_MIGRATIONS = os.environ.get('ENABLE_MIGRATIONS', 'false').lower() == 'true'

ENABLE_API_DOCS = os.environ.get('ENABLE_API_DOCS', 'false').lower() == 'true'

# Email (Resend)
RESEND_API_KEY = os.environ.get('RESEND_API_KEY', '')
FRONTEND_URL = os.environ.get('FRONTEND_URL', 'https://fucho.com.mx')

# Temporada en curso.
CURRENT_SEASON = "Apertura 2026"
# Jornadas sin campo "season": liguilla -> LEGACY_LIGUILLA_SEASON; regular ->
# LEGACY_REGULAR_SEASON. Son valores fijos: no cambiarlos al cambiar de
# temporada; las jornadas nuevas deben llevar "season" explícito.
LEGACY_LIGUILLA_SEASON = "Clausura 2026"
LEGACY_REGULAR_SEASON = "Apertura 2026"
