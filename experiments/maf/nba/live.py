"""Parcours MAF des scores à la demande. Aucune lecture des lots de comparaison."""

import argparse
import asyncio
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Literal
from zoneinfo import ZoneInfo

from agent_framework import MCPStdioTool, WorkflowBuilder, WorkflowContext, executor
from pydantic import BaseModel, ConfigDict, Field

NY = ZoneInfo("America/New_York")
TOOLS = {"nba_scoreboard", "nba_boxscore"}


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["espn"]
    day: date
    team: str | None = Field(default=None, pattern=r"^[A-Z0-9]{2,4}$")


def points(value):
    if type(value) not in (int, str) or not re.fullmatch(r"[0-9]{1,3}", str(value)):
        raise ValueError("Points absents ou invalides")
    return int(value)


def teams(rows):
    by_name = {r["team"]: r for r in rows}
    if (
        len(rows) != 2
        or len(by_name) != 2
        or not all(re.fullmatch(r"[A-Z0-9]{2,4}", k) for k in by_name)
    ):
        raise ValueError("Deux équipes distinctes attendues")
    return by_name


def choose(query, board):
    candidates = []
    for game in board["games"]:
        clubs = teams(game["teams"])
        if query.team and query.team not in clubs:
            continue
        if datetime.fromisoformat(game["start"]).astimezone(NY).date() != query.day:
            continue
        if not re.fullmatch("[0-9]{1,14}", game["event"]):
            raise ValueError("Identifiant de match invalide")
        candidates.append(game)
    if not candidates:
        return {"status": "no_game"}
    if len(candidates) > 1:
        return {"status": "choose_team", "games": [list(teams(x["teams"])) for x in candidates]}
    game = candidates[0]
    if game["final"] is not True:
        return {"status": "unfinished", "event": game["event"], "state": game["state"]}
    return {"status": "selected", "game": game}


def verify(game, box):
    if box["event"] != game["event"] or box["start"] != game["start"]:
        raise ValueError("Mauvais match")
    reported = {k: points(v["points"]) for k, v in teams(game["teams"]).items()}
    recalculated = {}
    seen = set()
    for club, team in teams(box["teams"]).items():
        if not team["players"]:
            raise ValueError("Feuille absente")
        total = 0
        for player in team["players"]:
            if not player["id"] or player["id"] in seen:
                raise ValueError("Identifiant joueur absent ou dupliqué")
            seen.add(player["id"])
            total += points(player["points"])
        recalculated[club] = total
    if reported != recalculated or len(set(reported.values())) != 2 or min(reported.values()) <= 0:
        raise ValueError("Totaux incohérents")
    winner, loser = sorted(reported, key=reported.get, reverse=True)
    margin = reported[winner] - reported[loser]
    return {
        "status": "verified",
        "event": game["event"],
        "scores": reported,
        "totals": recalculated,
        "winner": winner,
        "margin": margin,
        "players": box["teams"],
        "text": f"{winner} bat {loser} {reported[winner]}–{reported[loser]} (+{margin}).",
    }


async def workflow(client, query, trace):
    async def call(name, **args):
        start = perf_counter()
        entry = {"tool": name, "arguments": args, "status": "failed"}
        trace.append(entry)
        try:
            result = await client.call_tool(name, **args)
            if isinstance(result, list):
                (part,) = result
                result = part.text
            raw = json.loads(result)
            entry.update(url=raw["url"], retrieved_at=raw["retrieved_at"], status="ok")
            return raw
        finally:
            entry["elapsed_ms"] = round((perf_counter() - start) * 1000, 1)

    @executor(id="scores")
    async def scores(req: Query, ctx: WorkflowContext[dict]):
        board = await call("nba_scoreboard", day=req.day.isoformat())
        await ctx.send_message(choose(req, board))

    @executor(id="stats")
    async def stats(selection: dict, ctx: WorkflowContext[dict]):
        if selection["status"] == "selected":
            game = selection["game"]
            selection["box"] = await call("nba_boxscore", event=game["event"])
        await ctx.send_message(selection)

    @executor(id="check")
    async def check(data: dict, ctx: WorkflowContext[None, dict]):
        if data["status"] == "selected":
            data = verify(data["game"], data["box"])
        await ctx.yield_output(data)

    graph = (
        WorkflowBuilder(start_executor=scores, name="nba_espn")
        .add_edge(scores, stats)
        .add_edge(stats, check)
        .build()
    )
    (result,) = (await graph.run(query)).get_outputs()
    return result


async def run(query):
    trace = []
    try:
        async with (
            asyncio.timeout(35),
            MCPStdioTool(
                name="espn",
                command=sys.executable,
                args=["-I", str(Path(__file__).with_name("espn_live.py"))],
                load_prompts=False,
                allowed_tools=sorted(TOOLS),
                request_timeout=14,
            ) as client,
        ):
            if {tool.name for tool in client.functions} != TOOLS:
                raise ValueError("Catalogue incomplet")
            result = await workflow(client, query, trace)
    except Exception as exc:
        result = {"status": "unavailable", "error": type(exc).__name__}
    return {**result, "request": query.model_dump(mode="json"), "calls": trace, "mcp": len(trace)}


def yesterday():
    return datetime.now(NY).date() - timedelta(days=1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", type=date.fromisoformat, default=yesterday())
    parser.add_argument("--team", type=str.upper)
    parser.add_argument("--web", action="store_true")
    args = parser.parse_args()
    if args.web:
        from .live_web import serve

        serve()
    else:
        response = asyncio.run(run(Query(mode="espn", day=args.day, team=args.team)))
        print(json.dumps(response, ensure_ascii=False, indent=2))
        if response["status"] == "unavailable":
            sys.exit(1)
