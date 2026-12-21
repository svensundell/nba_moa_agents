import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from nba.dbx_tools import SportsAPI
from nba.genie_live import query_genie
from nba.sports import ROLES

deploy = Path(__file__).resolve().parents[3] / "deploy"


def module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


async def test_real_mcp_sports(monkeypatch):
    sources = module(deploy.parent / "backend/app/sports_sources.py")
    monkeypatch.setitem(sys.modules, "sports_sources", sources)
    sports = module(deploy / "databricks/sports_mcp/server.py")
    app = sports.build()
    seen = []
    state = {"type": {"completed": True, "state": "post", "description": "Final"}}
    start = "2025-06-23T00:00Z"

    async def fetch(url, **params):
        seen.append((url, params))
        if url == sources.ESPN + "/scoreboard":
            match = {"competitors": [{"team": {"abbreviation": "OKC"}, "score": "103"}]}
            return {"events": [{"date": start, "id": "1234", "status": state,
                                "competitions": [match]}]}, url
        assert url == sources.ESPN + "/summary"
        await asyncio.sleep(.05)
        game = {"id": "1234", "status": state, "date": start}
        return {"header": {"id": "1234", "competitions": [game]},
                "article": {"headline": "Final"}, "boxscore": {"players": []}}, url

    monkeypatch.setattr(sources, "fetch", fetch)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http,
        streamable_http_client("http://test/api/mcp", http_client=http) as streams,
        ClientSession(*streams) as client,
    ):
        await client.initialize()
        api = SportsAPI(client, ROLES)
        await api.verify_contract()
        args = {"day": "2025-06-22", "event": "1234"}
        scores = json.loads(await api.call_tool("get_scores", **args))
        assert scores["data"]["teams"][0]["points"] == "103"
        assert seen == [(sources.ESPN + "/scoreboard", {"dates": "20250622"})]
        for params in [dict(args, event="bad"), dict(args, day="20250622"),
                       dict(args, day="2025-02-31")]:
            assert (await client.call_tool("get_scores", params)).is_error
        assert len(seen) == 1
        # Le SDK peut ignorer les arguments inconnus. La destination reste fixe.
        await client.call_tool("get_scores", dict(args, url="https://invalid.example"))
        assert all(item == seen[0] for item in seen)
        seen.clear()
        news, injuries = await asyncio.gather(
            api.call_tool("get_news", **args), api.call_tool("get_injuries", **args)
        )
        assert json.loads(news)["data"]["headline"] == "Final"
        assert json.loads(injuries)["status"] == "empty"
        assert seen == [(sources.ESPN + "/summary", {"event": "1234"})]
        await api.call_tool("get_stats", **args)
        assert len(seen) == 2  # Nouvelle lecture après la fin des deux appels simultanés.


@pytest.mark.parametrize("mismatch", [True, False])
async def test_genie_one_question_and_poll(mismatch, monkeypatch):
    monkeypatch.setattr("nba.genie_live.asyncio.sleep", AsyncMock())
    s = "a" * 32
    c = AsyncMock()
    c.list_tools.return_value = SimpleNamespace(
        tools=[SimpleNamespace(name=p + s) for p in ["query_space_", "poll_response_"]]
    )
    attachment = {"query": "SELECT ..."}

    def msg(status, mid):
        return SimpleNamespace(
            is_error=False,
            structured_content=dict(
                status=status,
                conversationId="b" * 32,
                messageId=mid,
                content={"queryAttachments": [attachment]},
            ),
        )

    c.call_tool.side_effect = [
        msg("EXECUTING_QUERY", "c" * 32),
        msg("COMPLETED", ("d" if mismatch else "c") * 32),
    ]
    if mismatch:
        with pytest.raises(ValueError):
            await query_genie(c, s, "points")
    else:
        assert await query_genie(c, s, "points") == attachment
    assert [a.args[0] for a in c.call_tool.await_args_list] == [
        "query_space_" + s,
        "poll_response_" + s,
    ]


def test_genie_typed_cells():
    from nba.genie_live import check

    batch = "a" * 32
    scores = {"OKC": 103, "IND": 91}
    fields = ["match_id", "team_code", "batch_id", "total_points"]
    rows = [
        {"values": [{"string_value": v} for v in ("123", t, batch, str(n))]}
        for t, n in scores.items()
    ]
    statement = {
        "status": {"state": "SUCCEEDED"},
        "manifest": {"total_row_count": 2, "schema": {"columns": [{"name": n} for n in fields]}},
        "result": {"data_array": rows},
    }
    assert check(statement, batch, "123", scores) == scores
    for cell in (
        {"string_value": "102"},
        {"null_value": True},
        {"string_value": "103", "other": "102"},
    ):
        rows[0]["values"][-1] = cell
        with pytest.raises(ValueError):
            check(statement, batch, "123", scores)
