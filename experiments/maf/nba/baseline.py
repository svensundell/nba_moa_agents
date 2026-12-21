"""Lancé avec le Python du dépôt. Remplace les nœuds, garde le vrai câblage."""

import asyncio
import json
import socket
import sys
from importlib.metadata import version
from pathlib import Path
from time import perf_counter


def offline(*args, **kwargs):
    raise PermissionError("Réseau désactivé")


socket.socket.connect = offline
here = Path(__file__).resolve().parent
sys.path[:0] = [
    str(here.parents[2] / "packages"),
    str(here.parent),
    str(here.parents[2] / "backend"),
]
from app.api.schemas import RunResult
from app.moa import graph
from app.moa.state import AgentProposal, AgentRefinement, initial_state

from nba.domain import (
    READERS,
    ROLES,
    Claim,
    Evidence,
    LocalModel,
    Request,
    compose,
    ordered,
    refine,
    review_input,
    validate,
)


async def baseline(case):
    req = Request.model_validate(case["request"])
    single = "--single" in sys.argv
    result = None if single else RunResult.model_validate(case["result"])
    spans = []
    frozen = {e["role"]: Evidence.model_validate(e) for e in case["evidence"]}

    def sources(state):
        return ordered([Evidence.model_validate_json(p.raw) for p in state["proposals"]], ROLES, 0)

    def proposer(role):
        async def run(state):
            e = frozen[role]
            return {
                "proposals": [
                    AgentProposal(
                        agent=role, model="python", summary=e.status, raw=e.model_dump_json()
                    )
                ]
            }

        return run

    def reader(role):
        async def run(state):
            c = refine(role, sources(state))
            return {
                "refinements": [
                    AgentRefinement(agent=role, model="python", content=c.model_dump_json())
                ]
            }

        return run

    async def editor(state):
        draft = compose(
            sources(state), [Claim.model_validate_json(r.content) for r in state["refinements"]]
        )
        if draft.status != "abstain":
            validate(draft, req.day)
            if not single:
                assert await LocalModel().complete("review", review_input(draft), 128) == "OK"
        return {"final_brief": draft.model_dump_json()}

    def timed(role, fn):
        async def wrapper(state):
            start_ms = (perf_counter() - start) * 1000
            value = await fn(state)
            spans.append(
                dict(
                    role=role,
                    kind="node",
                    start_ms=start_ms,
                    end_ms=(perf_counter() - start) * 1000,
                    status="ok",
                )
            )
            return value

        return wrapper

    for r in ROLES:
        setattr(graph, r + "_agent", timed(r, proposer(r)))
    for r in READERS:
        setattr(graph, r + "_agent", timed(r, reader(r)))
    graph.editor_agent = timed("editor", editor)
    times = []
    for _ in range(5):
        state = initial_state("brief", req.question, str(req.anchor_date), req.language)
        start = perf_counter()
        out = await graph.build_graph().ainvoke(state)
        times.append(round(1000 * (perf_counter() - start), 3))
        draft = json.loads(out["final_brief"])
        if single:
            return {"draft": draft, "spans": spans}
        if draft != case["draft"] or draft["text"] != result.final_brief:
            raise RuntimeError("Écart A/B")
    return {"ms": times, "version": version("langgraph")}


async def main():
    if "--single" in sys.argv:
        print(json.dumps(await baseline(json.load(sys.stdin))))
        return
    print(json.dumps([await baseline(c) for c in json.load(sys.stdin)]))


if __name__ == "__main__":
    asyncio.run(main())
