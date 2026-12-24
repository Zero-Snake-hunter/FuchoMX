"""Fixtures de tests de auth: DB en memoria (mongomock) y cliente HTTP sobre la app.

Nunca toca MongoDB real ni Resend.
"""
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from mongomock_motor import AsyncMongoMockClient

# Módulos que hacen `from database import db` y deben usar la DB falsa.
DB_MODULES = ["dependencies", "routers.auth", "rate_limit", "account_deletion"]


@pytest.fixture
def mock_db(monkeypatch):
    fake = AsyncMongoMockClient()["fucho_test"]
    for mod in DB_MODULES:
        monkeypatch.setattr(f"{mod}.db", fake)
    return fake


@pytest.fixture
def sent_emails(monkeypatch):
    sent = MagicMock()
    monkeypatch.setattr("routers.auth.resend.Emails.send", sent)
    return sent


@pytest_asyncio.fixture
async def auth_client(mock_db, sent_emails, monkeypatch):
    from routers import auth

    monkeypatch.setattr(auth, "award_achievement", AsyncMock())
    app = FastAPI()
    app.include_router(auth.router, prefix="/api")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
