import hashlib
import hmac
import json
import time
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import architectures as routes


def test_operator_scope(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(routes.router)
    monkeypatch.setattr(routes, "PRIVATE", tmp_path)

    async def worker(version, run, settings):
        return {"run": run}

    monkeypatch.setattr(routes, "worker", worker)
    config = {
        "digest": hashlib.sha256(b"test").hexdigest(),
        "enabled": ["v2"],
        "expires": time.time() + 500,
    }
    (tmp_path / "config.json").write_text(json.dumps(config))
    with TestClient(app, base_url=routes.ORIGIN) as client:
        body = {"date": "2025-06-22", "dataset": "finals-v1", "run": uuid4().hex}
        assert client.get("/architectures/session").json() == {"mode": "replay"}
        assert client.post("/architectures/v2", json=body).status_code == 403
        assert client.post("/architectures/v2", json={**body, "model": "other"}).status_code == 422
        expiry = str(int(time.time() + 60))
        sig = hmac.digest(
            bytes.fromhex(config["digest"]), ("nba-lab:" + expiry).encode(), "sha256"
        ).hex()
        headers = {"Origin": routes.ORIGIN, "X-NBA-Ticket": expiry + "." + sig}
        assert client.post("/architectures/session", headers=headers).status_code == 200
        assert client.get("/architectures/session").json() == {"mode": "online"}
        assert (
            client.post(
                "/architectures/v2", json=body, headers={"Origin": "https://evil.invalid"}
            ).status_code
            == 403
        )
        assert client.post("/architectures/v3", json=body, headers=headers).status_code == 503
        for _ in range(5):
            body["run"] = uuid4().hex
            assert client.post("/architectures/v2", json=body, headers=headers).status_code == 200
        assert client.post("/architectures/v2", json=body, headers=headers).status_code == 429
        config["expires"] = 0
        (tmp_path / "config.json").write_text(json.dumps(config))
        assert client.post("/architectures/v2", json=body, headers=headers).status_code == 403
