"""Servir la même interface React en local ou relayer une session de démonstration privée."""

import asyncio
import hashlib
import hmac
import json
import sys
import time
import webbrowser
from pathlib import Path
from typing import Literal

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from .domain import Contract, uid
from .match import execute
from .sources import ROOT

HOST = "https://nba-moa-sven.azurewebsites.net"
ORIGIN = "http://127.0.0.1:8766"


class Match(Contract):
    run: str = Field(pattern="^[a-f0-9]{32}$")
    date: Literal["2025-06-22"]
    dataset: Literal["finals-v1"]


def create(operator=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])

    @app.get("/api/architectures/session")
    def mode():
        return {"mode": "online" if operator else "offline"}

    @app.post("/api/architectures/{version}")
    async def api(version: Literal["v1", "v2", "v3"], body: Match, request: Request):
        if request.headers.get("origin") != ORIGIN or request.headers.get("x-nba-lab") != "1":
            raise HTTPException(403)
        if not operator:
            return await execute(version, body.run)
        async with httpx.AsyncClient(timeout=100) as client:
            r = await client.post(
                f"{HOST}/api/architectures/{version}",
                json=body.model_dump(),
                headers={"X-NBA-Operator": operator},
            )
            if r.status_code != 200:
                raise HTTPException(r.status_code)
            return r.json()

    app.mount("/", StaticFiles(directory=ROOT / "frontend/dist", html=True))
    return app


async def export():
    rid = uid()
    results = await asyncio.gather(*(execute(v, rid) for v in ("v1", "v2", "v3")))
    for result in results:
        target = ROOT / "frontend/public/examples" / ("architecture-" + result["version"] + ".json")
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    if "--open" in sys.argv:
        token = (Path.home() / ".local/state/nba-maf/operator").read_text().strip()
        expiry = str(int(time.time()) + 600)
        sig = hmac.digest(
            hashlib.sha256(token.encode()).digest(), ("nba-lab:" + expiry).encode(), "sha256"
        ).hex()
        webbrowser.open(HOST + "/?view=architectures#lab=" + expiry + "." + sig)
    elif "--export" in sys.argv:
        asyncio.run(export())
    else:
        operator = (
            (Path.home() / ".local/state/nba-maf/operator").read_text().strip()
            if "--online" in sys.argv
            else None
        )
        print(ORIGIN + "/?view=architectures", flush=True)
        uvicorn.run(create(operator), host="127.0.0.1", port=8766, access_log=False)
