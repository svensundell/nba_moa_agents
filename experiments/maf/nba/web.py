"""Vue de lecture locale, sans route de stockage ni sélection de fournisseur."""

import asyncio
import logging
import secrets
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

from .domain import SCENARIOS, Request
from .runtime import Runtime
from .sources import Replay
from .workflow import run

ORIGIN = "http://127.0.0.1:8765"


def create_app(token):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/")
    def page():
        return FileResponse(
            Path(__file__).with_name("index.html"),
            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"},
        )

    @app.websocket("/api/ws/run")
    async def stream(ws: WebSocket):
        if ws.headers.get("origin") != ORIGIN:
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            async with asyncio.timeout(5):
                data = await ws.receive_json()
            if (
                not isinstance(data, dict)
                or set(data) != {"token", "case"}
                or not isinstance(data["token"], str)
                or not secrets.compare_digest(token.encode(), data["token"].encode())
                or data["case"] not in SCENARIOS
            ):
                logging.warning("Accès ou option refusé · NBA local")
                await ws.close(code=1008)
                return
            queue = asyncio.Queue()

            async def produce():
                try:
                    async with Replay().open(data["case"]) as src:
                        rt = Runtime(Request(owner_id="local-web"), src, send=queue.put_nowait)
                        await run(rt)
                except Exception:
                    queue.put_nowait({"kind": "error", "message": "Exécution locale interrompue"})

            async def consume():
                while True:
                    frame = await queue.get()
                    await ws.send_json(frame)
                    if frame["kind"] in ("result", "error"):
                        break

            async with asyncio.TaskGroup() as group:
                job = group.create_task(produce())
                writer = group.create_task(consume())
                closed = group.create_task(ws.receive())
                await asyncio.wait([writer, closed], return_when=asyncio.FIRST_COMPLETED)
                if closed.done():
                    job.cancel()
                    writer.cancel()
                else:
                    closed.cancel()
            if closed.cancelled():
                await ws.close()
        except (WebSocketDisconnect, ValueError, TimeoutError):
            return

    return app


async def serve():
    token = secrets.token_urlsafe(32)
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(token), host="127.0.0.1", port=8765, access_log=False, ws_max_size=1024
        )
    )

    async def launch():
        while not server.started:
            await asyncio.sleep(0.1)
        webbrowser.open(ORIGIN + "/#" + token)

    async with asyncio.TaskGroup() as group:
        browser = group.create_task(launch())
        await server.serve()
        browser.cancel()
