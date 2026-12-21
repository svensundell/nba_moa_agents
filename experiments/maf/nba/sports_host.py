"""Entrée privée Foundry du graphe dynamique, sans dépendance au comparateur."""

import os

import uvicorn
from fastapi import FastAPI, HTTPException

from .sports import Sports, run_sports

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/readiness")
def ready():
    return {"ok": True}


@app.post("/invocations")
async def invoke(body: Sports):
    if os.getenv("NBA_HOSTED") != "1" or not os.getenv("NBA_SPORTS_VERSION"):
        raise HTTPException(503)
    return await run_sports(body, hosted=True)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8088, access_log=False)
