import logging

from fastapi import FastAPI, APIRouter
from fastapi.responses import JSONResponse
from starlette.middleware.cors import CORSMiddleware

from config import CORS_PAGES_REGEX, ENABLE_API_DOCS, ENABLE_MIGRATIONS
from indexes import ensure_core_indexes
from season_rollover import startup_check
from founder_badge import startup_award
from database import db
from scheduler import shutdown_app, start_scheduler
from rate_limit import ensure_indexes as ensure_rate_limit_indexes
import http_security
import validation_errors

from routers import achievements as achievements_router
from routers import admin as admin_router
from routers import auth as auth_router
from routers import fantasy as fantasy_router
from routers import leagues as leagues_router
from routers import liguilla as liguilla_router
from routers import live as live_router
from routers import quiniela as quiniela_router
from routers import stats as stats_router
from routers import teams as teams_router

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

# /docs, /redoc y /openapi.json solo existen con ENABLE_API_DOCS=true (desarrollo).
app = FastAPI(
    title="Quiniela Liga MX API",
    docs_url="/docs" if ENABLE_API_DOCS else None,
    redoc_url="/redoc" if ENABLE_API_DOCS else None,
    openapi_url="/openapi.json" if ENABLE_API_DOCS else None,
)
validation_errors.install(app)

api_router = APIRouter(prefix="/api")
api_router.include_router(auth_router.router)
api_router.include_router(quiniela_router.router)
api_router.include_router(leagues_router.router)
api_router.include_router(fantasy_router.router)
api_router.include_router(teams_router.router)
api_router.include_router(live_router.router)
api_router.include_router(liguilla_router.router)
api_router.include_router(achievements_router.router)
api_router.include_router(stats_router.router)
api_router.include_router(admin_router.router)

# Endpoints de migración/seed de un solo uso — solo se registran (existen)
# si ENABLE_MIGRATIONS=true está en las variables de entorno. Por default
# no están montados: ni siquiera responden 403, directamente 404, así que
# no pueden dispararse por accidente en producción normal.
if ENABLE_MIGRATIONS:
    from routers import admin_migrations as admin_migrations_router
    api_router.include_router(admin_migrations_router.router)
    logging.getLogger(__name__).warning(
        "⚠️ ENABLE_MIGRATIONS=true — endpoints de migración de un solo uso están activos"
    )


@app.get("/")
async def health_check():
    return {"status": "ok", "app": "FuchoMX"}


@api_router.api_route("/ping", methods=["GET", "HEAD"])
async def ping():
    return {"status": "ok"}


@api_router.api_route("/health/db", methods=["GET", "HEAD"])
async def health_db():
    # Público: no debe revelar conteos, nombre de DB, URL ni mensajes de error.
    try:
        await db.command("ping")
        return {"status": "ok"}
    except Exception:
        logging.getLogger(__name__).exception("health_db: MongoDB no responde")
        return JSONResponse(status_code=503, content={"status": "error"})


@api_router.get("/")
async def root():
    return {
        "message": "Quiniela Liga MX API",
        "version": "1.0.0",
        "endpoints": {
            "auth": "/api/auth/*",
            "teams": "/api/teams",
            "jornadas": "/api/jornadas/*",
            "quiniela": "/api/quiniela/*",
            "fantasy": "/api/fantasy/*",
            "players": "/api/players",
            "admin": "/api/admin/*"
        }
    }


app.include_router(api_router)

# Antes que CORS: así CORS queda por fuera y también cubre los rechazos por tamaño.
http_security.install(app)
app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=["https://fucho.com.mx", "https://www.fucho.com.mx"],
    allow_origin_regex=CORS_PAGES_REGEX,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.on_event("startup")(startup_check)
app.on_event("startup")(start_scheduler)
app.on_event("startup")(ensure_rate_limit_indexes)
app.on_event("startup")(ensure_core_indexes)
app.on_event("startup")(startup_award)
app.on_event("shutdown")(shutdown_app)
