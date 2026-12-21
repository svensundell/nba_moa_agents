import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from nba.databricks_app import app
from nba.domain import uid
from nba.match import execute
from nba.portable import genie, reference


async def test_same_fixture_all():
    rid = uid()
    results = await asyncio.gather(*(execute(v, rid) for v in ("v1", "v2", "v3")))
    assert all(r["run"] == rid and r["exact"] and not r["tokens"] for r in results)
    assert len({r["dataset"] for r in results}) == len({r["text"] for r in results}) == 1
    assert [r["mcp"] for r in results] == [5, 5, 0]
    assert len({r["trace"] for r in results}) == 3


def test_dbx_api(monkeypatch):
    monkeypatch.setenv("NBA_INTERNAL", "x" * 32)
    monkeypatch.delenv("GENIE_SPACE_ID", raising=False)
    with TestClient(app) as client:
        body = {"date": "2025-06-22", "dataset": "finals-v1", "run": uid()}
        assert client.post("/api/brief", json=body).status_code == 403
        headers = {"X-NBA-Internal": "x" * 32}
        assert (
            client.post("/api/brief", json={**body, "sql": "SELECT 1"}, headers=headers).status_code
            == 422
        )
        r = client.post("/api/brief", json=body, headers=headers)
        assert r.status_code == 200 and r.json()["exact"] and r.json()["location"] == "local"


@pytest.mark.parametrize("valid", [True, False])
async def test_genie(valid):
    def respond(req):
        if req.url.path.endswith("start-conversation"):
            return httpx.Response(200, json={"conversation_id": "c", "message_id": "m"})
        if req.url.path.endswith("messages/m"):
            return httpx.Response(
                200,
                json={"status": "COMPLETED", "attachments": [{"attachment_id": "a", "query": {}}]},
            )
        assert req.url.path.endswith("messages/m/attachments/a/query-result")
        row = list(map(str, reference()[0]))
        if not valid:
            row[3] = "13"
        return httpx.Response(
            200,
            json={
                "statement_response": {
                    "manifest": {
                        "total_row_count": 1,
                        "schema": {
                            "columns": [
                                {"name": k}
                                for k in (
                                    "team_id",
                                    "points_for",
                                    "points_against",
                                    "margin",
                                    "game_id",
                                )
                            ]
                        },
                    },
                    "result": {"data_array": [row]},
                }
            },
        )

    async with httpx.AsyncClient(
        base_url="https://example.invalid", transport=httpx.MockTransport(respond)
    ) as client:
        if valid:
            assert await genie(client, "s") == {"OKC": 103, "IND": 91}
        else:
            with pytest.raises(ValueError):
                await genie(client, "s")


async def test_genie_metering_is_unknown(monkeypatch):
    from nba.portable import Portable

    original = Portable.fetch

    async def fixture(self, role, day, turn):
        # Exercer la sérialisation sans utiliser de jeton ou de service Databricks.
        return await original(Portable(), role, day, turn)

    monkeypatch.setattr(Portable, "fetch", fixture)
    result = await execute("v3", uid(), space="mock")
    assert result["method"] == "Genie" and result["exact"]
    assert result["cost"] is result["currency"] is result["tokens"] is None
