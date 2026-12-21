"""Serveur MCP 2 autonome. Les deux seules destinations sont fixées côté serveur."""

import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path

# Le ZIP Foundry contient ses dépendances Linux dans packages/.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages"))

import httpx
from mcp.server.mcpserver import MCPServer

server = MCPServer("nba-espn")
API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"


async def get(resource, params):
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(f"{API}/{resource}", params=params)
        response.raise_for_status()
        return response.json(), {
            "url": str(response.url),
            "retrieved_at": datetime.now(UTC).isoformat(),
        }


@server.tool()
async def nba_scoreboard(day: str) -> dict:
    """Consulter les rencontres NBA d'une journée ESPN (AAAA-MM-JJ)."""
    target = date.fromisoformat(day)
    raw, meta = await get("scoreboard", {"dates": target.strftime("%Y%m%d")})
    games = []
    for event in raw["events"]:
        (match,) = event["competitions"]
        status = event["status"]["type"]
        games.append(
            {
                "event": event["id"],
                "start": event["date"],
                "state": status["description"],
                "final": status["completed"] is True and status["state"] == "post",
                "teams": [
                    {"team": t["team"]["abbreviation"], "points": t.get("score")}
                    for t in match["competitors"]
                ],
            }
        )
    return {**meta, "games": games}


@server.tool()
async def nba_boxscore(event: str) -> dict:
    """Lire les points individuels de la feuille de match à partir de l'identifiant ESPN."""
    if not re.fullmatch(r"[0-9]{1,14}", event):
        raise ValueError("Identifiant invalide")
    raw, meta = await get("summary", {"event": event})
    (match,) = raw["header"]["competitions"]
    status = match["status"]["type"]
    if (
        raw["header"]["id"] != event
        or match["id"] != event
        or status["completed"] is not True
        or status["state"] != "post"
    ):
        raise ValueError("Feuille non définitive ou mauvais match")
    teams = []
    for team in raw["boxscore"]["players"]:
        players = []
        for group in team["statistics"]:
            idx = group["keys"].index("points")
            for row in group["athletes"]:
                if row["didNotPlay"]:
                    continue
                athlete = row["athlete"]
                players.append(
                    {
                        "id": athlete["id"],
                        "name": athlete["displayName"],
                        "points": row["stats"][idx],
                    }
                )
        teams.append({"team": team["team"]["abbreviation"], "players": players})
    return {**meta, "event": event, "start": match["date"], "teams": teams}


if __name__ == "__main__":
    server.run()
