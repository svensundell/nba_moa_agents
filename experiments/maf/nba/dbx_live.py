"""App privée. Clients MCP sportif et Genie, calcul sur SQL Warehouse."""

import asyncio
import os
import secrets

import uvicorn
from fastapi import FastAPI, HTTPException, Request

from .dbx_tools import sports_api
from .genie_live import statistics
from .sports import ROLES, Sports, pipeline

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/")
def ready():
    return {"ok": True}


@app.post("/api/live")
async def live(body: Sports, request: Request):
    secret = os.getenv("NBA_INTERNAL", "")
    if len(secret) < 32 or not secrets.compare_digest(
        secret.encode(), request.headers.get("x-nba-internal", "").encode()
    ):
        raise HTTPException(403)
    try:
        return await execute_live(body)
    except Exception as exc:
        # Diagnostic limité à la classe et au point de défaillance, jamais au contenu.
        import traceback

        frames = traceback.extract_tb(exc.__traceback__)
        safe = [f"{os.path.basename(f.filename)}:{f.lineno}" for f in frames[-6:]]
        raise HTTPException(502, {"type": type(exc).__name__, "at": safe}) from None


async def execute_live(body):
    import mlflow
    from databricks.sdk import WorkspaceClient

    ws = WorkspaceClient()
    trace = []

    async def genie(result):
        with mlflow.start_span(name="Delta et Genie", span_type="TOOL") as span:
            output = await statistics(ws, os.environ, result)
            span.set_outputs({"status": output["status"]})
            return output

    async with asyncio.timeout(97):
        with mlflow.start_span(name="nba.v3.live", span_type="CHAIN") as span:
            span.set_inputs(body.model_dump(mode="json"))
            async with sports_api(ws, os.environ["SPORTS_ORIGIN"], ROLES) as box:
                result = await pipeline(box, body, trace, statistics=genie)
            span.set_outputs(
                {
                    "status": result["status"],
                    "mcp": len(trace),
                    "batch": result.get("genie", {}).get("batch"),
                }
            )
            return {
                **result,
                "request": body.model_dump(mode="json"),
                "location": "Databricks Apps",
                "mcp": len(trace),
                "calls": trace,
                "mlflow_trace": span.trace_id,
            }


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("DATABRICKS_APP_PORT", "8000")),
        access_log=False,
    )
