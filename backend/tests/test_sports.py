import hashlib
from datetime import date

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import sports_sources
from app.api import sports


def test_private_fresh_read(tmp_path, monkeypatch):
    file = tmp_path / "digest"
    file.write_text(hashlib.sha256(b"private").hexdigest())
    monkeypatch.setattr(sports, "KEY_FILE", file)
    calls = []

    async def fetch(url, **params):
        calls.append((url, params))
        return {
            "events": [
                {
                    "id": "123",
                    "date": "2025-02-10T01:00Z",
                    "status": {
                        "type": {"description": "Final", "completed": True, "state": "post"}
                    },
                    "competitions": [
                        {
                            "competitors": [
                                {"team": {"abbreviation": "NY"}, "score": str(len(calls))}
                            ]
                        }
                    ],
                }
            ]
        }, url

    monkeypatch.setattr(sports_sources, "fetch", fetch)
    app = FastAPI()
    app.include_router(sports.router)
    with TestClient(app) as c:
        u = "/sports/schedule?day=2025-02-09"
        assert c.get(u).status_code == 403
        assert not calls
        c.headers.update({"x-nba-tools": "private"})
        assert c.get(u).json()["data"]["games"][0]["teams"] == [{"team": "NY"}]
        for total in ["2", "3"]:
            r = c.get("/sports/scores?day=2025-02-09&event=123")
            assert "no-store" in r.headers["cache-control"]
            assert r.json()["data"]["teams"][0]["points"] == total
        assert c.get("/sports/social?day=2025-02-09&event=https://bad").status_code == 422
        assert len(calls) == 3


def test_historical_absence_and_no_current_status():
    def inactive(reason):
        return dict(athlete={"displayName": "A"}, didNotPlay=True, reason=reason)

    sheet = {
        "injuries": [{"status": "Out"}],
        "boxscore": {
            "players": [
                {
                    "team": {"abbreviation": "NY"},
                    "statistics": [
                        {
                            "keys": ["points"],
                            "athletes": [inactive("COACH'S DECISION"), inactive("ANKLE")],
                        }
                    ],
                }
            ]
        },
    }
    assert sports_sources.sheet(sheet, "injuries") == {
        "absences": [{"team": "NY", "name": "A", "reason": "ANKLE"}]
    }


async def test_bad_match_is_unavailable(monkeypatch):
    async def fetch(url, **params):
        return {
            "header": {
                "id": "666",
                "competitions": [{"date": "2025-02-10T01:00Z", "status": {"type": {}}}],
            }
        }, url

    monkeypatch.setattr(sports_sources, "fetch", fetch)
    result = await sports_sources.read("stats", date(2025, 2, 9), "123")
    assert result["status"] == "unavailable" and not result["data"]


def test_private_live_routes(tmp_path, monkeypatch):
    import json
    import time

    from app.api import architectures as routes

    monkeypatch.setattr(routes, "PRIVATE", tmp_path)
    app = FastAPI()
    app.include_router(routes.router)
    config = dict(
        enabled=["v2", "v3"], digest=hashlib.sha256(b"owner").hexdigest(), expires=time.time() + 180
    )
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(config))

    async def worker(version, run, settings, *, sports):
        assert version == "v2"
        return json.loads(sports)

    monkeypatch.setattr(routes, "worker", worker)
    with TestClient(app) as c:
        data = dict(day="2025-06-19", mode="sports", team="IND")
        path = "/architectures/foundry/live"
        assert c.post(path, json=data).status_code == 403
        c.headers.update({"x-nba-operator": "owner"})
        assert c.post(path, json=data).status_code == 503
        cfg.write_text(json.dumps({**config, "sports_until_v2": time.time() + 30}))
        assert c.post("/architectures/databricks/live", json=data).status_code == 503
        assert c.post(path, json={**data, "day": "2025-02-31"}).status_code == 422
        assert c.post(path, json=data).json() == data
        assert len(list(tmp_path.glob("v2-*"))) == 1
