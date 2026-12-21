import asyncio
import json
import sqlite3
import statistics
import subprocess
from pathlib import Path

from .domain import DATA, ROLES, Request
from .runtime import Runtime
from .sources import ROOT, Replay
from .vault import Vault
from .workflow import run


class Frozen:
    def __init__(self, ev):
        self.by_role = {e.role: e for e in ev}

    async def fetch(self, role, day, turn):
        return self.by_role[role]


def gold(score):
    with sqlite3.connect(":memory:") as db:
        db.execute("""CREATE TABLE team_games(game_id,game_date,series_id,team_id,opponent_id,
                    points_for,points_against,is_final,evidence_id,PRIMARY KEY(game_id,team_id))""")
        for home, other in (("OKC", "IND"), ("IND", "OKC")):
            db.execute(
                "INSERT INTO team_games VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    score.game_id,
                    DATA["day"],
                    DATA["series"],
                    home,
                    other,
                    score.facts[home],
                    score.facts[other],
                    True,
                    score.evidence_id,
                ),
            )
        return db.execute(
            """SELECT team_id,points_for,points_against,points_for-points_against AS margin
            FROM team_games WHERE game_date=? AND is_final AND team_id=?""",
            (DATA["day"], "OKC"),
        ).fetchall()


async def compare():
    cases = []
    measurements = []
    for name in ("normal", "social", "missing", "empty"):
        req = Request(owner_id="benchmark")
        async with Replay().open(name) as src:
            collector = Runtime(req, src)
            ev = await asyncio.gather(*(collector.collect(r) for r in ROLES))
        if name == "normal":
            if gold(ev[0]) != [("OKC", 103, 91, 12)]:
                raise RuntimeError("Oracle SQL")
        samples = []
        for _ in range(5):
            rt = Runtime(req, Frozen(ev))
            draft = await run(rt)
            samples.append(rt.ms())
        cases.append(
            dict(
                request=req.model_dump(mode="json"),
                evidence=[e.model_dump(mode="json") for e in ev],
                result=rt.result(draft),
                draft=draft.model_dump(mode="json"),
            )
        )
        trace = rt.trace(draft.status)
        trace["evidence"] = cases[-1]["evidence"]
        measurements.append(dict(case=name, maf=samples, trace=trace))
    proc = subprocess.run(
        [ROOT / ".venv/bin/python", "-I", Path(__file__).with_name("baseline.py")],
        env={"OTEL_SDK_DISABLED": "true", "LANGSMITH_TRACING": "false"},
        input=json.dumps(cases),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode:
        raise RuntimeError(proc.stderr[-1400:])
    vault = Vault()
    for item, reference in zip(measurements, json.loads(proc.stdout), strict=True):
        trace = item.pop("trace")
        item["langgraph"] = reference["ms"]
        trace.update(comparison=item, langgraph_version=reference["version"])
        vault.trace(trace)
        print(item["case"], "· parité du brouillon, RunResult valide")
        for engine in ("langgraph", "maf"):
            times = item[engine]
            print(f"  {engine:10} n={len(times)} · médiane {statistics.median(times)} ms · {times}")
