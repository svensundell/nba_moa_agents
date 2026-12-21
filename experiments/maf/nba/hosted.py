"""Contrat HTTP Invocations de Foundry Agent Service, derrière Entra ID."""

import json
import os

import uvicorn
from fastapi import FastAPI, HTTPException

from .lab import Match
from .live import Query, run
from .match import execute

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/readiness")
def ready():
    return {"ok": True}


@app.post("/invocations")
async def invoke(body: Match | Query):
    if os.getenv("NBA_HOSTED") != "1":
        raise HTTPException(503)
    if isinstance(body, Query):
        result = await run(body)
        if result["status"] == "unavailable":
            raise HTTPException(502, "ESPN indisponible ou données incohérentes")
        return result
    if not os.getenv("NBA_TOOLBOX_VERSION"):
        raise HTTPException(503)
    result = await execute("v2", body.run, live=True, location="Foundry Hosted Agent")

    print(
        json.dumps(
            {k: result[k] for k in ("trace", "run", "status", "method", "elapsed_ms", "tokens")}
        ),
        flush=True,
    )
    return result


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8088, access_log=False)
