"""Six outils NBA en lecture seule. L’App Databricks contrôle OAuth et CAN_USE."""

import asyncio
import os
import re
from datetime import date

import sports_sources as sources
import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.responses import JSONResponse


def build():
    server = MCPServer("nba-sports")
    pending = {}

    async def summary(url, *, event):
        # Partager la lecture ESPN en cours entre les branches concurrentes.
        # Aucun résultat conservé quand la requête est terminée.
        if event not in pending or pending[event].done():
            async def load():
                try:
                    return await sources.fetch(url, event=event)
                finally:
                    pending.pop(event, None)

            pending[event] = asyncio.create_task(load())
        return await asyncio.shield(pending[event])

    async def collect(role, day, event=None):
        when = date.fromisoformat(day)
        if when.isoformat() != day:
            raise ValueError("Date invalide")
        if role != "schedule" and not re.fullmatch(r"[0-9]{1,14}", event or ""):
            raise ValueError("Identifiant de match invalide")
        return await sources.read(role, when, event, fetch_summary=summary)

    @server.tool()
    async def get_schedule(day: str) -> dict:
        """Liste les matchs du jour à New York, sans les points."""
        return await collect("schedule", day)

    @server.tool()
    async def get_scores(day: str, event: str) -> dict:
        """Lit le score final du match sur ESPN."""
        return await collect("scores", day, event)

    @server.tool()
    async def get_stats(day: str, event: str) -> dict:
        """Lit les points individuels sur la feuille de match ESPN."""
        return await collect("stats", day, event)

    @server.tool()
    async def get_injuries(day: str, event: str) -> dict:
        """Lit les absences déclarées sur la feuille, hors choix du coach."""
        return await collect("injuries", day, event)

    @server.tool()
    async def get_news(day: str, event: str) -> dict:
        """Retrouve le titre du compte rendu ESPN."""
        return await collect("news", day, event)

    @server.tool()
    async def get_social(day: str, event: str) -> dict:
        """Recherche le fil r/nba du match dans les archives Arctic Shift."""
        return await collect("social", day, event)

    app = server.streamable_http_app(
        streamable_http_path="/api/mcp", json_response=True, stateless_http=True, host="0.0.0.0"
    )

    async def health(request):
        return JSONResponse({"ok": True})

    app.add_route("/", health)
    return app


if __name__ == "__main__":
    uvicorn.run(build(), host="0.0.0.0", port=int(os.environ["DATABRICKS_APP_PORT"]), access_log=False)
