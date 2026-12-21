"""Interpréteur du dépôt. Remplace les transports HTTP avant de démarrer FastMCP."""

import importlib.util
import json
import logging
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[2] / "packages"))
data = json.loads((here / "finals.json").read_text())
server, scenario = sys.argv[1:]
assert server in ("espn", "reddit", "nba_stats")
spec = importlib.util.spec_from_file_location(
    "server", here.parents[2] / "mcp_servers" / server / "server.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


async def offline(*args, **kwargs):
    raise RuntimeError("HTTP désactivé")


module.httpx.AsyncClient.request = offline
box_calls = 0


async def espn(path, params, **kwargs):
    global box_calls
    if path == "/scoreboard":
        if scenario == "missing":
            return {"error": "missing"}
        if scenario == "empty":
            return {"events": []}
        teams = [
            {"team": {"abbreviation": team}, "score": str(n)}
            for team, n in data["scoreboard"].items()
        ]
        return {
            "events": [
                {
                    "id": data["game"],
                    "date": data["start"],
                    "status": {"type": {"completed": True}},
                    "competitions": [{"competitors": teams}],
                }
            ]
        }
    assert path == "/summary"
    if scenario == "empty":
        return {"error": "missing"}
    box_calls += 1
    bad = scenario == "conflict" or (scenario in ("demo", "repair") and box_calls == 1)
    players = []
    for team, points in data["box"].items():
        athletes = [
            {"stats": [str(n + int(bad and team == "OKC" and i == 0))]}
            for i, n in enumerate(points)
        ]
        players.append(
            {
                "team": {"abbreviation": team},
                "statistics": [{"keys": ["points"], "athletes": athletes}],
            }
        )
    return {
        "header": {"competitions": [{"status": {"type": {"description": "Final"}}}]},
        "boxscore": {"players": players},
    }


async def feed():
    return data["news"]


async def reddit(*args, **kwargs):
    if scenario in ("social", "demo"):
        raise ConnectionError("Reddit indisponible")
    return {"data": {"children": [{"data": p} for p in data["posts"]]}}


module._espn_get = espn
module._fetch_feed = feed
module._reddit_get = reddit
logging.disable(logging.CRITICAL)
module.mcp.run()
