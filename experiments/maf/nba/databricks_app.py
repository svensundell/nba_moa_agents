"""Exécute le graphe complet dans le processus Databricks Apps."""

import json
import os
import secrets

import uvicorn
from fastapi import FastAPI, HTTPException, Request

from .lab import Match
from .match import execute

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.post("/api/brief")
async def brief(body: Match, request: Request):
    secret = os.getenv("NBA_INTERNAL", "")
    if len(secret) < 32 or not secrets.compare_digest(
        secret.encode(), request.headers.get("x-nba-internal", "").encode()
    ):
        raise HTTPException(403)
    space = os.environ.get("GENIE_SPACE_ID")
    if os.getenv("DATABRICKS_APP_NAME") and not space:
        raise HTTPException(503)
    if os.getenv("DATABRICKS_APP_NAME") and os.getenv("MLFLOW_EXPERIMENT_ID"):
        from .observe import measured

        result = await measured(execute, body, space)
    else:
        result = await execute(
            "v3",
            body.run,
            location="Databricks Apps" if os.environ.get("DATABRICKS_APP_NAME") else "local",
            space=space,
        )
    # Corrélation avec le navigateur sans journaliser les en-têtes ou le brief.
    print(
        json.dumps({k: result[k] for k in ("run", "trace", "method", "status", "elapsed_ms")}),
        flush=True,
    )
    return result


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("DATABRICKS_APP_PORT", "8000")),
        access_log=False,
    )
