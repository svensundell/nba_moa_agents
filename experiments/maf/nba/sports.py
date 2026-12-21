"""Graphe partagé entre Foundry et Databricks. Seules les preuves de cette exécution sont assemblées."""

import asyncio
import json
import os
import re
from time import perf_counter
from typing import Literal

from agent_framework import WorkflowBuilder, WorkflowContext, executor

from .live import Query, choose, teams, verify

ROLES = ("scores", "news", "stats", "injuries", "social")


class Sports(Query):
    mode: Literal["sports"]


async def call(box, role, day, trace, start, game=None):
    args = {"day": day}
    if game:
        args["event"] = game["event"]
    tool = getattr(box, "tool_prefix", "nba___") + role
    t = perf_counter()
    span = dict(tool=tool, arguments=args, start_ms=round((t - start) * 1000), status="unavailable")
    trace.append(span)
    try:
        result = await box.call_tool(tool, **args)
        if isinstance(result, list):
            (item,) = result
            result = item.text
        row = json.loads(result)
        if (
            row["role"] != role
            or row["day"] != day
            or row["event"] != args.get("event")
            or row["status"] not in ("ok", "empty", "unavailable")
            or not isinstance(row["data"], dict)
            or (game and row["status"] != "unavailable" and row["data"]["start"] != game["start"])
        ):
            raise ValueError("Corrélation")
        span.update(status=row["status"], urls=row["urls"], retrieved_at=row["retrieved_at"])
        return row
    except Exception as exc:
        span["error"] = type(exc).__name__
        return dict(role=role, status="unavailable", data={})
    finally:
        span["elapsed_ms"] = round((perf_counter() - t) * 1000)


def analyze(ev, game):
    if any(ev[r]["status"] != "ok" for r in ("scores", "stats")):
        return {"status": "unavailable"}
    score = ev["scores"]["data"]
    try:
        if score["final"] is not True or set(teams(score["teams"])) != set(teams(game["teams"])):
            raise ValueError
        return verify(score, {**ev["stats"]["data"], "event": game["event"]})
    except (KeyError, TypeError, ValueError):
        return {"status": "conflict"}


async def referee(payload):
    from .foundry import connect

    async with connect("service", approved=True) as reviewer:
        return await reviewer.complete("review", payload, 16)


async def pipeline(box, req, trace, review=None, *, statistics=None):
    start = perf_counter()
    day = req.day.isoformat()
    board = await call(box, "schedule", day, trace, start)
    if board["status"] != "ok":
        return {"status": "unavailable"}
    selection = choose(req, board["data"])
    if selection["status"] != "selected":
        return selection
    game = selection["game"]

    @executor(id="kickoff")
    async def kickoff(match: dict, ctx: WorkflowContext[dict]):
        await ctx.send_message(match)

    def collector(role):
        @executor(id=role)
        async def collect(match: dict, ctx: WorkflowContext[dict]):
            row = await call(box, role, day, trace, start, match)
            await ctx.send_message(row)

        return collect

    @executor(id="join_sources")
    async def join(rows: list[dict], ctx: WorkflowContext[dict]):
        ev = {r["role"]: r for r in rows}
        if len(rows) != 5 or set(ev) != set(ROLES):
            raise ValueError("Collecte incomplète")
        await ctx.send_message(ev)

    @executor(id="analyst")
    async def analyst(ev: dict, ctx: WorkflowContext[dict]):
        result = analyze(ev, game)
        if result["status"] == "conflict":
            ev = {**ev, "stats": await call(box, "stats", day, trace, start, game)}
            result = analyze(ev, game)
        if result["status"] == "verified" and statistics:
            result = await statistics(result)
        await ctx.send_message({"analysis": result})

    @executor(id="context")
    async def context(ev: dict, ctx: WorkflowContext[dict]):
        notes = {
            role: ev[role]["data"]
            for role in ("news", "injuries", "social")
            if ev[role]["status"] == "ok"
        }
        await ctx.send_message({"context": notes})

    @executor(id="editor")
    async def editor(parts: list[dict], ctx: WorkflowContext[dict]):
        merged = {k: v for part in parts for k, v in part.items()}
        result = merged["analysis"]
        if result["status"] == "verified":
            result["context"] = merged["context"]
            result["draft"] = result["text"] + " [1, 3]"
        await ctx.send_message(result)

    @executor(id="review")
    async def validate(result: dict, ctx: WorkflowContext[None, dict]):
        result["review"] = "skipped"
        if result["status"] == "verified" and review:
            # Aucun titre ou texte de réseau social dans le prompt.
            payload = {
                "draft": result["draft"],
                "evidence": [
                    {"id": 1, "scores": result["scores"]},
                    {"id": 3, "player_totals": result["totals"]},
                ],
            }
            try:
                verdict = await review(payload)
                result["review"] = "OK" if verdict == "OK" else "rejected"
            except Exception:
                result["review"] = "unavailable"
            if result["review"] != "OK":
                result = {"status": "abstain", "review": result["review"]}
        await ctx.yield_output(result)

    sources = [collector(r) for r in ROLES]
    readers = [analyst, context]
    wf = (
        WorkflowBuilder(start_executor=kickoff, name="nba_sports")
        .add_fan_out_edges(kickoff, sources)
        .add_fan_in_edges(sources, join)
        .add_fan_out_edges(join, readers)
        .add_fan_in_edges(readers, editor)
        .add_edge(editor, validate)
        .build()
    )
    (result,) = (await wf.run(game)).get_outputs()
    return result


async def run_sports(req, *, hosted=False):
    from agent_framework.foundry import FoundryToolbox

    from .microsoft import identity, project

    version = os.environ["NBA_SPORTS_VERSION"]
    if not re.fullmatch("[0-9]+", version):
        raise ValueError("Version de Toolbox invalide")
    url = f"{project()}/toolboxes/nba-scores/versions/{version}/mcp?api-version=v1"
    trace = []
    async with (
        asyncio.timeout(65),
        identity() as credential,
        FoundryToolbox(credential=credential, url=url, timeout=22) as box,
    ):
        if sorted(t.name for t in box.functions) != sorted(
            "nba___" + r for r in ("schedule", *ROLES)
        ):
            raise PermissionError("Catalogue inattendu")
        result = await pipeline(box, req, trace, referee if hosted else None)
    return {
        **result,
        "request": req.model_dump(mode="json"),
        "calls": trace,
        "mcp": len(trace),
        "toolbox": "nba-scores v" + version,
        "location": "Foundry Hosted Agent" if hosted else "Mac · MAF",
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--day", required=True)
    parser.add_argument("--team", type=str.upper)
    args = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(run_sports(Sports(mode="sports", day=args.day, team=args.team))),
            ensure_ascii=False,
        )
    )
