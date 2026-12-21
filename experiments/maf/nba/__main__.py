"""Entrée privée. Les seuls chemins réseau Azure exigent une commande distincte."""

import argparse
import asyncio
import json
import subprocess
import sys
from time import perf_counter

from .conversation import Conversation
from .domain import GRAPH, SCENARIOS, Draft, Request, uid
from .runtime import Runtime
from .sources import Replay
from .vault import Vault, owner
from .workflow import run


def display(frame):
    if frame["kind"] == "event":
        e = frame["event"]
        if e["type"] != "tool":
            print(
                f"{e['timestamp'][11:23]}  {e['agent']:12} {e['type']:6} {e['content']}", flush=True
            )


async def brief(args):
    req = Request(owner_id=owner(), run_id=args.id)
    vault = Vault()
    start = perf_counter()
    async with Replay().open(args.case) as source:
        cold = round((perf_counter() - start) * 1000, 3)
        rt = Runtime(req, source, send=display)
        print(f"MAF local · MCP stdio · données figées · relecteur simulé · {req.anchor_date}")
        try:
            draft = await run(rt, vault if args.save else None)
        except Exception as exc:
            vault.trace(rt.trace(type(exc).__name__))
            raise
        trace = rt.trace("pending" if args.save and draft.status != "abstain" else draft.status)
        trace.update(
            case=args.case,
            cold_mcp_ms=cold,
            evidence=[e.model_dump(mode="json") for e in draft.evidence],
        )
        vault.trace(trace)
        print(f"\n{draft.status} · {draft.text}")
        print("Preuve [1] ·", draft.evidence[0].model_dump_json())
        print(
            f"Trace {vault.path}/{req.trace_id}.jsonl · {trace['active_ms']} ms · {trace['calls']}"
        )
        if trace["status"] == "pending":
            print(
                f"Reprise sous 15 min · uv run --offline --locked python -m nba resume {req.run_id} oui   (ou non)"
            )


async def resume(rid, approve):
    vault = Vault()
    trace = await vault.resume(rid, owner(), approve)
    vault.trace(trace)
    print(
        f"Reprise · {trace['status']} · écriture {int(trace['written'])} · appels {trace['calls']} · trace {trace['trace_id']}"
    )
    return trace["written"]


async def chat(rid):
    vault = Vault()
    row = vault.db.execute(
        "SELECT draft FROM briefs WHERE id=? AND version=? AND owner=?", (rid, GRAPH, owner())
    ).fetchone()
    if not row:
        raise PermissionError
    async with Replay().open() as source:
        rt = Runtime(Request(owner_id=owner()), source)
        session = Conversation(rt, Draft.model_validate_json(row[0]))
        for q in [
            "Calcule l’écart et intègre-le à mon résumé.",
            "Et sur l’ensemble de la série ?",
            "Il manque quoi ?",
            "Retour",
        ]:
            answer = await session.ask(owner(), q)
            print(f"\n› {q}\n{session.active} · {answer}")
        vault.trace(rt.trace("conversation"))


async def trial(args):
    from .foundry import connect

    if not args.approved:
        raise PermissionError("Accord explicite requis avant l'essai")
    vault = Vault()
    async with Replay().open() as source, connect(args.mode, approved=True) as model:
        # Un appel maximum, y compris les tentatives.
        from .domain import Budget

        rt = Runtime(Request(owner_id=owner(), budget=Budget(models=1)), source, model)
        status = "error"
        try:
            if args.stats:
                if args.mode != "model":
                    raise ValueError("Le Prompt Agent est réservé à la relecture")
                local = await run(Runtime(Request(owner_id=owner()), source))
                session = Conversation(rt, local)
                print(
                    await session.ask(
                        owner(),
                        "Calcule l’écart" if args.stats == "score" else "Vérifie la feuille",
                    )
                )
                status = "stats"
            else:
                draft = await run(rt)
                status = draft.status
                print(draft.text)
        finally:
            trace = rt.trace(status)
            vault.trace(trace)
            print(trace["trace_id"], status, trace["usage"])


async def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("brief")
    b.add_argument("--case", choices=SCENARIOS, default="normal")
    b.add_argument("--save", action="store_true")
    b.add_argument("--id", default=uid())
    r = sub.add_parser("resume")
    r.add_argument("id")
    r.add_argument("answer", choices=["oui", "non"])
    sub.add_parser("demo")
    sub.add_parser("discover")
    sub.add_parser("compare")
    sub.add_parser("web")
    sub.add_parser("definition")
    a = sub.add_parser("trial")
    a.add_argument("mode", choices=["model", "service"])
    a.add_argument("--stats", choices=["score", "box"])
    a.add_argument("--approved", action="store_true")
    args = parser.parse_args()
    if args.cmd == "demo":
        rid = uid()
        subprocess.run(
            [sys.executable, "-m", "nba", "brief", "--save", "--case", "demo", "--id", rid],
            check=True,
        )
        print("\nProcessus du graphe arrêté.")
        if not sys.stdin.isatty():
            print("Validation interactive requise. Utilisez la commande de reprise affichée.")
            return
        answer = (
            input("Enregistrer ce brief dans l’espace privé ? [oui/non, Entrée = suspendre] ")
            .strip()
            .lower()
        )
        if answer in ("oui", "non") and await resume(rid, answer == "oui"):
            await chat(rid)
    elif args.cmd == "brief":
        await brief(args)
    elif args.cmd == "resume":
        await resume(args.id, args.answer == "oui")
    elif args.cmd == "discover":
        async with Replay().open(discover=True):
            pass
    elif args.cmd == "compare":
        from .compare import compare

        await compare()
    elif args.cmd == "definition":
        from .foundry import prompt_definition

        print(json.dumps(prompt_definition("DEPLOYMENT"), ensure_ascii=False, indent=2))
    elif args.cmd == "web":
        from .web import serve

        await serve()
    else:
        try:
            await trial(args)
        except Exception as exc:
            sys.exit("Essai interrompu · " + type(exc).__name__)


if __name__ == "__main__":
    asyncio.run(main())
