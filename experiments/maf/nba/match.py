"""Adaptateurs de la comparaison. Une demande fixe, une seule inférence de contrôle."""

import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from time import perf_counter

import httpx

from .domain import DATA, ROLES, Budget, Draft, Request, digest, review_input, validate
from .portable import Portable
from .runtime import Runtime
from .sources import HERE, ROOT, Replay
from .workflow import run


def pack(req, rt, draft, version, location, model, method, elapsed):
    if draft.status != "abstain":
        validate(draft, req.day)
    usage = getattr(rt.model, "usage", [])
    info = usage[-1] if usage else {}
    tokens_in, tokens_out = info.get("input_tokens"), info.get("output_tokens")
    tokens = (
        tokens_in + tokens_out
        if isinstance(tokens_in, int) and isinstance(tokens_out, int)
        else None
    )
    cost = unit = None
    # Genie ne retourne pas de compteur de jetons ni de prix par question.
    if model == "simulated" and not method.startswith("Genie"):
        cost, unit, tokens = 0, "EUR", 0
    elif version == "v2" and tokens is not None:
        cost, unit = round((tokens_in * 0.0004 + tokens_out * 0.0015) / 1000, 8), "EUR"
    elif version == "v1" and "cost" in info:
        cost, unit = info["cost"], "USD"
    return dict(
        version=version,
        location=location,
        method=method,
        model=info.get("model") or model,
        trace=req.trace_id,
        run=req.run_id,
        dataset=digest(DATA),
        date=req.day,
        question=req.question,
        status=draft.status,
        text=draft.text,
        exact=draft.status == "ok"
        and "103–91" in draft.text
        and "12 points" in draft.text
        and draft.claims[0].refs == [1, 3],
        evidence=[
            dict(
                id=e.evidence_id,
                role=e.role,
                status=e.status,
                facts=e.facts,
                url=e.url,
                tool=next(
                    (x["tool"] for x in rt.spans if x["kind"] == "tools" and x["role"] == e.role),
                    e.tool,
                ),
            )
            for e in draft.evidence
        ],
        spans=rt.spans,
        elapsed_ms=round(elapsed, 2),
        tokens=tokens,
        input_tokens=tokens_in,
        output_tokens=tokens_out,
        cost=cost,
        currency=unit,
        mcp=int(method == "Genie MCP")
        if version == "v3"
        else 1
        if location == "Foundry Hosted Agent"
        else rt.count["tools"],
        review=rt.model.name,
    )


class Router:
    name = "openai/gpt-4.1-mini"

    def __init__(self):
        self.usage = []

    async def complete(self, task, payload, tokens):
        from .foundry import INSTRUCTIONS

        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": "Bearer " + os.environ["DEMO_OPENROUTER_KEY"]},
                json={
                    "model": self.name,
                    "max_tokens": tokens,
                    "messages": [
                        {"role": "system", "content": INSTRUCTIONS},
                        {
                            "role": "user",
                            "content": json.dumps({"task": task, **payload}, ensure_ascii=False),
                        },
                    ],
                },
            )
            body = response.raise_for_status().json()
        usage = body["usage"]
        self.usage.append(
            dict(
                input_tokens=usage["prompt_tokens"],
                output_tokens=usage["completion_tokens"],
                model=body["model"],
                cost=usage.get("cost"),
            )
        )
        return body["choices"][0]["message"]["content"].strip()


async def langgraph(rt):
    ev = await asyncio.gather(*(rt.collect(r) for r in ROLES))
    payload = json.dumps(
        {
            "request": rt.req.model_dump(mode="json"),
            "evidence": [e.model_dump(mode="json") for e in ev],
        }
    )
    python = ROOT / ".venv/bin/python"
    proc = await asyncio.create_subprocess_exec(
        str(python) if python.exists() else sys.executable,
        "-I",
        str(HERE / "baseline.py"),
        "--single",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"OTEL_SDK_DISABLED": "true"},
    )
    try:
        start = rt.ms()
        data, _ = await proc.communicate(payload.encode())
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise RuntimeError("LangGraph")
    parsed = json.loads(data)
    for s in parsed["spans"]:
        rt.spans.append({**s, "start_ms": start + s["start_ms"], "end_ms": start + s["end_ms"]})
    draft = Draft.model_validate(parsed["draft"])
    if draft.status != "abstain":
        validate(draft, rt.req.day)
        if await rt.complete("review", review_input(draft)) != "OK":
            raise ValueError("Relecture refusée")
    return draft


async def execute(version, rid, live=False, location="local", space=None, observer=None):
    if version not in ("v1", "v2", "v3"):
        raise ValueError
    hosted = live and version == "v2" and os.getenv("NBA_HOSTED") == "1"
    if live and version == "v2" and os.getenv("NBA_REMOTE") == "1":
        from .microsoft import remote

        return await remote(rid)
    req = Request(owner_id="benchmark", run_id=rid, budget=Budget(models=1))
    start = perf_counter()
    async with asyncio.timeout(80), AsyncExitStack() as stack:
        src = (
            Portable(space)
            if version == "v3" or hosted
            else await stack.enter_async_context(Replay().open())
        )
        model = None
        if live and version == "v1":
            model = Router()
        if live and version == "v2":
            from .foundry import connect

            if box_version := os.getenv("NBA_TOOLBOX_VERSION"):
                from .microsoft import toolbox

                src = await stack.enter_async_context(toolbox(src, box_version, hosted))
            mode = "service" if hosted or os.getenv("FOUNDRY_AGENT_VERSION") else "model"
            model = await stack.enter_async_context(connect(mode, approved=True))
        rt = Runtime(req, src, model, observer=observer)
        draft = await langgraph(rt) if version == "v1" else await run(rt)
        if version == "v3":
            if src.invalid:
                raise RuntimeError("Genie")
            for span in rt.spans:
                if span["kind"] == "tools":
                    span["tool"] = src.stats if span["role"] == "stats" else "finals.json"
        if version == "v2" and hasattr(src, "box"):
            if src.invalid:
                raise RuntimeError("Toolbox")
            for span in rt.spans:
                if span["kind"] == "tools":
                    if span["role"] == "scores":
                        span["tool"] = src.tool
                    elif hosted:
                        span["tool"] = "SQLite" if span["role"] == "stats" else "finals.json"
        return pack(
            req,
            rt,
            draft,
            version,
            location,
            rt.model.name,
            getattr(src, "stats", "MCP"),
            (perf_counter() - start) * 1000,
        )


if __name__ == "__main__":
    print(
        json.dumps(
            asyncio.run(execute(sys.argv[1], sys.argv[2], live=True, location="App Service"))
        )
    )
