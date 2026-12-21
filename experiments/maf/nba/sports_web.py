"""Client local du véritable endpoint MCP de la Toolbox, sans appel au modèle."""
import asyncio
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .sports import Sports, run_sports

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
busy = asyncio.Lock()


@app.get("/")
def index():
    return FileResponse(
        Path(__file__).resolve().parents[3] / "frontend/public/nba-direct.html",
        headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"},
    )


@app.post("/scores")
async def scores(body: Sports, request: Request):
    if request.headers.get("origin") != "http://127.0.0.1:8775":
        raise HTTPException(403)
    if busy.locked():
        raise HTTPException(429)
    async with busy:
        try:
            return await run_sports(body)
        except Exception:
            raise HTTPException(502,"Service indisponible") from None


if __name__=="__main__":
    uvicorn.run(app,host="127.0.0.1",port=8775,access_log=False)
