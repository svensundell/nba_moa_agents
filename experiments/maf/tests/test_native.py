import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from nba.domain import DATA, uid
from nba.genie_mcp import attachment, conversation
from nba.hosted import app
from nba.match import execute
from nba.microsoft import Scores, score
from nba.portable import QUESTION, Portable


def fixture():
    root = Path(__file__).resolve().parents[3]
    return (root / "frontend/public/examples/nba-score.json").read_text()


def test_single_read_only_operation():
    root = Path(__file__).resolve().parents[3]
    spec = json.loads((root / "deploy/foundry/score.openapi.json").read_text())
    assert list(spec["paths"]) == ["/examples/nba-score.json"]
    assert list(spec["paths"]["/examples/nba-score.json"]) == ["get"]
    assert score(fixture()) == DATA["scoreboard"]
    for invalid in [
        fixture().replace("103", "101"),
        fixture().replace("91", "91.0"),
        fixture().replace("06-22", "06-21"),
        "{}",
    ]:
        with pytest.raises(ValueError):
            score(invalid)


async def test_box_role_only():
    calls = []

    class Tool:
        async def call_tool(self, name):
            calls.append(name)
            return [SimpleNamespace(text=fixture())]

    src = Scores(Portable(), Tool(), True)
    for role in ["stats", "scores"]:
        assert (await src.fetch(role, DATA["day"], 0)).facts == DATA["scoreboard"]
    assert calls == ["nba___getFinalScore"]


def test_private_invoke(monkeypatch):
    monkeypatch.delenv("NBA_HOSTED", raising=False)
    body = {"date": DATA["day"], "run": uid(), "dataset": DATA["version"]}
    with TestClient(app) as c:
        assert c.get("/readiness").status_code == 200
        assert c.post("/invocations", json=body).status_code == 503
        assert c.post("/invocations", json={**body, "endpoint": "other"}).status_code == 422


async def test_trace_counts():
    stages = []

    @contextmanager
    def watch(role, kind, turn):
        stages.append((role, kind, turn))
        yield

    result = await execute("v3", uid(), observer=watch)
    assert result["exact"] and len(result["spans"]) == len(stages)
    assert ("stats", "tools", 0) in stages


def test_transport(monkeypatch):
    monkeypatch.setenv("GENIE_TRANSPORT", "mcp")
    assert Portable("demo").stats == "Genie MCP"
    assert Portable().stats == "SQLite"
    monkeypatch.setenv("GENIE_TRANSPORT", "other")
    with pytest.raises(ValueError):
        Portable("demo")


async def test_mcp_attachment():
    cid = uid()
    response = SimpleNamespace(
        is_error=False, structured_content={"conversation_id": cid}, content=[]
    )
    assert conversation(response) == cid
    response.structured_content["conversation_id"] = "../secret"
    with pytest.raises(ValueError):
        conversation(response)
    calls = []

    def handler(req):
        calls.append(req.method)
        if req.url.path.endswith("messages"):
            return httpx.Response(
                200,
                json={
                    "messages": [
                        {
                            "status": "COMPLETED",
                            "content": QUESTION,
                            "message_id": uid(),
                            "attachments": [{"query": {}, "attachment_id": uid()}],
                        }
                    ]
                },
            )
        cols = "team_id points_for points_against margin game_id".split()
        return httpx.Response(
            200,
            json={
                "statement_response": {
                    "manifest": {
                        "schema": {"columns": [{"name": k} for k in cols]},
                        "total_row_count": 1,
                    },
                    "result": {"data_array": [["OKC", "103", "91", "12", "fixture-7"]]},
                }
            },
        )

    async with httpx.AsyncClient(
        base_url="https://example.org", transport=httpx.MockTransport(handler)
    ) as client:
        assert await attachment(client, uid(), cid) == DATA["scoreboard"]
    assert calls == ["GET", "GET"]


def test_replays_are_independent():
    public = Path(__file__).resolve().parents[3] / "frontend/public/examples"
    runs = [
        json.loads((public / f"cloud-20261219-{variant}.json").read_text())
        for variant in ["app", "hosted", "gold"]
    ]
    assert len({r["run"] for r in runs}) == 3
    assert len({r["dataset"] for r in runs}) == 1
    assert [r["mcp"] for r in runs] == [5, 1, 0]
    assert all(r["exact"] and "mlflow_trace" not in r and len(r["spans"]) == 15 for r in runs)
    assert runs[-1]["tokens"] is None and runs[-1]["cost"] is None


async def test_hosted_calls_review_agent_instead_of_itself(monkeypatch):
    from azure.identity.aio import AzureCliCredential

    from nba import microsoft
    from nba.foundry import connect

    monkeypatch.setattr(microsoft, "identity", AzureCliCredential)
    monkeypatch.setenv(
        "FOUNDRY_PROJECT_ENDPOINT", "https://example.services.ai.azure.com/api/projects/test"
    )
    monkeypatch.setenv("NBA_HOSTED", "1")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "nba-graph")
    monkeypatch.setenv("FOUNDRY_AGENT_VERSION", "7")
    monkeypatch.setenv("NBA_REVIEW_NAME", "nba-referee")
    monkeypatch.setenv("NBA_REVIEW_VERSION", "1")
    async with connect("service", approved=True) as adapter:
        assert adapter.name == "service/nba-referee@1"


async def test_managed_transport_is_not_free(monkeypatch):
    from nba.domain import evidence

    original = Portable.fetch

    async def transport(self, role, day, turn):
        if role == "stats":
            return evidence(role, day, turn, OKC=103, IND=91)
        return await original(self, role, day, turn)

    monkeypatch.setenv("GENIE_TRANSPORT", "mcp")
    monkeypatch.setattr(Portable, "fetch", transport)
    result = await execute("v3", uid(), space=uid())
    assert result["exact"] and result["method"] == "Genie MCP"
    assert result["mcp"] == 1 and result["tokens"] is None and result["cost"] is None
