import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from nba import hosted
from nba.live import Query, workflow
from nba.live_web import app

day = "2025-01-05"
start = day + "T21:15Z"
query = Query(mode="espn", day=day, team="NY")
meta = {"url": "https://example.org/", "retrieved_at": start}


class Fake:
    def __init__(self):
        self.game = {
            "event": "124",
            "start": start,
            "final": True,
            "teams": [{"team": "NY", "points": "86"}, {"team": "BOS", "points": "92"}],
        }
        self.games = [self.game]
        self.sheet = {
            "event": "124",
            "start": start,
            "teams": [
                {
                    "team": "BOS",
                    "players": [{"id": "11", "points": "40"}, {"id": "12", "points": "52"}],
                },
                {"team": "NY", "players": [{"id": "20", "points": "86"}]},
            ],
        }

    async def call_tool(self, name, **args):
        if name == "nba_scoreboard":
            assert args == {"day": day}
            obj = {"games": self.games}
        else:
            assert name == "nba_boxscore" and args == {"event": "124"}
            obj = self.sheet
        return [SimpleNamespace(text=json.dumps({**obj, **meta}))]


async def test_dynamic():
    calls = []
    result = await workflow(Fake(), query, calls)
    assert result["winner"] == "BOS" and result["margin"] == 6
    assert result["totals"] == result["scores"] == {"BOS": 92, "NY": 86}
    assert [c["tool"] for c in calls] == ["nba_scoreboard", "nba_boxscore"]


@pytest.mark.parametrize("case", ["no_game", "unfinished", "choose_team"])
async def test_stop_before_player_lookup(case):
    source = Fake()
    if case == "no_game":
        source.games = []
    if case == "unfinished":
        source.game.update(final=False, state="In Progress")
    if case == "choose_team":
        source.games.append({**source.game, "event": "456"})
    calls = []
    result = await workflow(source, query, calls)
    assert result["status"] == case and "winner" not in result and len(calls) == 1


@pytest.mark.parametrize("case", ["points", "duplicate", "event", "start", "invalid"])
async def test_no_result_on_disagreement(case):
    f = Fake()
    player = f.sheet["teams"][0]["players"][0]
    if case == "points":
        player["points"] = "41"
    if case == "duplicate":
        player["id"] = "12"
    if case == "event":
        f.sheet["event"] = "123"
    if case == "start":
        f.sheet["start"] = day + "T21:16Z"
    if case == "invalid":
        player["points"] = True
    with pytest.raises(ValueError):
        await workflow(f, query, [])


def test_private_only(monkeypatch):
    monkeypatch.delenv("NBA_HOSTED", raising=False)
    req = query.model_dump(mode="json")
    with TestClient(hosted.app) as c:
        assert c.post("/invocations", json=req).status_code == 503
        assert c.post("/invocations", json={**req, "score": 15}).status_code == 422
    with TestClient(app, base_url="http://127.0.0.1:8774") as c:
        assert c.post("/scores", json=req).status_code == 403
