"""Los goles de la tanda de penales no cuentan como recibidos por el portero."""
import json

import pytest
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient

from services import liga_mx_stats_service as stats


def _goal(team, minute, stage=9):
    return {"eventType": {"id": 1, "subTypeName": "Field Goal"}, "competitorId": team, "gameTime": minute, "stageId": stage}


async def _portero(monkeypatch, events, conceded_stat):
    db = AsyncMongoMockClient()["t"]
    home, away = ObjectId(), ObjectId()
    await db.players.insert_one({"name": "Raul Rangel", "player_365_id": 1, "team_id": home, "position": "POR"})
    game = {"game": {
        "homeCompetitor": {"id": 10, "name": "A", "score": 2, "lineups": {"members": [
            {"id": 1, "status": 1, "stats": [{"type": 30, "value": "120"}, {"type": 35, "value": conceded_stat}]}]}},
        "awayCompetitor": {"id": 20, "name": "B", "score": 1, "lineups": {"members": []}},
        "members": [{"id": 1, "name": "Raul Rangel"}], "events": events}}

    class Client:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False
        async def get(self, *_a, **_k):
            return type("R", (), {"status_code": 200, "content": json.dumps(game).encode()})()
    monkeypatch.setattr(stats.httpx, "AsyncClient", Client)
    await stats.sync_match_stats_365({"_id": ObjectId(), "jornada_id": ObjectId(), "ext_id_365": 9,
                                      "home_team_id": home, "away_team_id": away}, db)
    return await db.player_match_stats.find_one({})


@pytest.mark.asyncio
async def test_la_tanda_no_suma_goles_recibidos(monkeypatch):
    tanda = [_goal(20, 121 + i, stage=11) for i in range(5)]
    row = await _portero(monkeypatch, [_goal(20, 93)] + tanda, "6")  # final del Apertura 2026
    assert row["goals_conceded"] == 1 and row["clean_sheet"] is False
    row = await _portero(monkeypatch, tanda, "5")                       # 0 goles en el partido
    assert row["goals_conceded"] == 0 and row["clean_sheet"] is True


@pytest.mark.asyncio
async def test_sin_tanda_se_respeta_la_cifra_del_proveedor(monkeypatch):
    row = await _portero(monkeypatch, [_goal(20, 50)], "2")
    assert row["goals_conceded"] == 2
