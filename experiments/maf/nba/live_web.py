"""Page locale de démonstration. Pas de clé, de session cloud ni de relecture LLM."""

import asyncio
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .live import Query, run, yesterday

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
busy = asyncio.Lock()


@app.get("/")
def index():
    content = (
        Path(__file__)
        .with_name("live.html")
        .read_text()
        .replace("DAY_DEFAULT", yesterday().isoformat())
    )
    return HTMLResponse(content, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"})


@app.post("/scores")
async def scores(body: Query, request: Request):
    if request.headers.get("origin") != "http://127.0.0.1:8774":
        raise HTTPException(403)
    if busy.locked():
        raise HTTPException(429)
    async with busy:
        result = await run(body)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def serve():
    uvicorn.run(app, host="127.0.0.1", port=8774)
