"""365Scores llama "FC Juarez" al equipo que en la base es "Juárez"."""
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from mongomock_motor import AsyncMongoMockClient

from services import scores_service


@pytest.mark.asyncio
@pytest.mark.parametrize("feed_name", ["FC Juarez", "FC Juárez"])
async def test_partido_de_juarez_recibe_resultado(monkeypatch, feed_name):
    db = AsyncMongoMockClient()["t"]
    home = (await db.teams.insert_one({"name": "Monterrey"})).inserted_id
    away = (await db.teams.insert_one({"name": "Juárez"})).inserted_id
    jid = (await db.jornadas.insert_one({"week_number": 4})).inserted_id
    mid = (await db.matches.insert_one({
        "jornada_id": jid, "home_team_id": home, "away_team_id": away,
        "status": "scheduled", "start_at": datetime(2026, 8, 16, 1)})).inserted_id
    monkeypatch.setattr(scores_service, "_fetch_365scores", AsyncMock(return_value=[{
        "id": 1, "statusGroup": 4,
        "homeCompetitor": {"name": "Monterrey", "score": 6.0},
        "awayCompetitor": {"name": feed_name, "score": 1.0}}]))
    await scores_service.get_match_results(str(jid), db)
    match = await db.matches.find_one({"_id": mid})
    assert (match["status"], match["home_score"], match["away_score"]) == ("finished", 6, 1)
