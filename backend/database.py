from pathlib import Path
from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient
import certifi
import os

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

mongo_url = os.environ['MONGO_URL']
# TLS validando el certificado del servidor contra las CA públicas de certifi
# (Atlas). Nunca volver a poner tlsAllowInvalidCertificates=True: permite MITM.
MONGO_CLIENT_KWARGS = {"tls": True, "tlsCAFile": certifi.where()}
client = AsyncIOMotorClient(mongo_url, **MONGO_CLIENT_KWARGS)
db = client[os.environ.get('DB_NAME', 'quiniela_db')]


async def get_active_competition() -> str:
    """Retorna la competición activa (liga_mx | world_cup_2026)."""
    config = await db.config.find_one({"key": "active_competition"})
    return config["value"] if config else "liga_mx"
