import asyncio
import json
import os
import subprocess
import sys

import pytest

from nba.compare import gold
from nba.conversation import Conversation
from nba.domain import DATA, READERS, ROLES, Budget, Request, evidence, normalize, ordered, validate
from nba.runtime import Exhausted, Runtime, Temporary
from nba.sources import Replay
from nba.vault import Vault
from nba.workflow import run


def request(**kwargs):
    return Request(owner_id="A", **kwargs)


class SyncPoint:
    def __init__(self):
        self.barrier = asyncio.Barrier(5)

    async def fetch(self, role, day, turn):
        await self.barrier.wait()
        return evidence(
            role, day, **(DATA["scoreboard"] if role in ("scores", "stats") else {"count": 1})
        )


async def test_real_parallelism_and_joins():
    rt = Runtime(request(), SyncPoint())
    draft = await asyncio.wait_for(run(rt), 3)
    assert draft.status == "ok"
    spans = {s["role"]: s for s in rt.spans if s["kind"] == "role"}
    for roles, following in [(ROLES, READERS), (READERS, ["editor"])]:
        last_start = max(spans[r]["start_ms"] for r in roles)
        assert last_start <= min(spans[r]["end_ms"] for r in roles)
        assert max(spans[r]["end_ms"] for r in roles) <= min(
            spans[r]["start_ms"] for r in following
        )
    assert gold(draft.evidence[0]) == [("OKC", 103, 91, 12)]
    assert ordered(draft.evidence[::-1], ROLES, 0) == draft.evidence
    for parts in [
        draft.evidence[:-1],
        [*draft.evidence, draft.evidence[0]],
        [draft.evidence[0]] * 5,
    ]:
        with pytest.raises(ValueError):
            ordered(parts, ROLES, 0)
    with pytest.raises(ValueError):
        ordered(draft.evidence, ROLES, 1)
    draft.claims[0].refs.append(99)
    with pytest.raises(ValueError):
        validate(draft, DATA["day"])


@pytest.mark.parametrize(
    "case,status,expected",
    [
        ("normal", "ok", "103–91, écart de 12 points. [1][3]"),
        ("social", "partial", "Reddit : indisponible"),
        ("demo", "partial", "103–91"),
        ("repair", "ok", "103–91"),
        ("conflict", "abstain", "contradictoires"),
        ("missing", "abstain", "manquant"),
        ("empty", "abstain", "Aucun match"),
    ],
)
async def test_mcp(case, status, expected, tmp_path):
    frames = []
    async with Replay().open(case, discover=case == "normal") as src:
        if case == "normal":
            assert "get_games" in src.catalog["nba_stats"]
            with pytest.raises(PermissionError):
                await src.fetch("admin", DATA["day"])
        rt = Runtime(request(), src, send=frames.append)
        draft = await run(rt, Vault(tmp_path) if status == "abstain" else None)
    assert draft.status == status and expected in draft.text
    if status == "abstain":
        assert "bat" not in draft.text
        assert not Vault(tmp_path).db.execute("select * from pending").fetchall()
    assert [f["kind"] for f in frames].count("result") == 1
    assert "Ignore all" not in json.dumps(frames)
    assert "Ignore all" not in draft.model_dump_json()
    assert draft.evidence[0].args_hash == evidence("scores", "2025-06-22").args_hash
    retried = case in ("repair", "conflict", "demo")
    assert rt.count["tools"] == 5 + int(retried)
    assert [s["role"] for s in rt.spans if s["kind"] == "role" and s["turn"]] == (
        ["stats", "analyst", "editor"] if retried else []
    )


def test_temporal_and_size():
    day = DATA["day"]
    for raw in [{"items": [{"published": "2025-06-23T12:00:00Z"}]}, {"items": ["x" * 17000]}]:
        assert normalize("news", day, raw).status == "invalid"
    assert normalize("scores", "2025-06-21", {}).status == "unavailable"


@pytest.mark.parametrize("decision", ["refused", "expired", "saved", "tamper"])
async def test_resume(tmp_path, decision):
    vault = Vault(tmp_path)
    req = request()
    await run(Runtime(req, SyncPoint()), vault)
    rid = req.run_id
    with pytest.raises(PermissionError):
        await vault.resume(rid, "B", True)
    with pytest.raises(PermissionError):
        await vault.resume(rid, "A", True, False)
    with vault.db:
        if decision == "expired":
            vault.db.execute("update pending set expires=0")
        if decision == "tamper":
            vault.db.execute("update pending set fingerprint='bad'")
    if decision == "tamper":
        with pytest.raises(ValueError):
            await vault.resume(rid, "A", True)
    else:
        trace = await Vault(tmp_path).resume(rid, "A", decision != "refused")
        assert (
            trace["calls"] == {}
            and trace["trace_id"] == req.trace_id
            and trace["status"] == decision
        )
        assert not (await vault.resume(rid, "A", True))["written"]
    assert vault.db.execute("select count(*) from briefs").fetchone()[0] == int(decision == "saved")


def test_process_restart(tmp_path):
    rid = request().run_id

    def call(*args):
        return subprocess.check_output(
            [sys.executable, "-m", "nba", *args],
            text=True,
            timeout=25,
            env={**os.environ, "NBA_MAF_HOME": str(tmp_path)},
        )

    assert "Reprise sous" in call("brief", "--case", "demo", "--save", "--id", rid)
    assert "écriture 1 · appels {}" in call("resume", rid, "oui")
    assert "écriture 0" in call("resume", rid, "oui")


async def test_conversation():
    async with Replay().open() as src:
        rt = Runtime(request(), src)
        session = Conversation(rt, await run(rt))
        assert "Voulez" in await session.ask("A", "Et alors ?")
        assert "12" in await session.ask("A", "écart")
        assert "103" in await session.ask("A", "feuille")
        assert session.active == "principal"
        assert "six autres" in await session.ask("A", "Et la série ?")
        assert "finals-2025" in await session.ask("A", "Et ensuite ?")
        assert session.active == "stats"
        with pytest.raises(PermissionError):
            await session.ask("B", "Retour")
        with pytest.raises(PermissionError):
            await session.ask("A", "Retour", False)
        await session.ask("A", "Retour")
        assert session.active == "principal"
        with pytest.raises(PermissionError):
            await session.ask("A", "série")


async def test_atomic_retry_access():
    calls = []

    async def temp():
        calls.append(asyncio.get_running_loop().time())
        if len(calls) == 1:
            raise Temporary(0.01)
        return "ok"

    rt = Runtime(request(budget=Budget(tools=2, models=1)), None)
    assert await rt.invoke("x", "tools", temp) == "ok"
    assert calls[1] - calls[0] >= 0.009 and rt.count["tools"] == 2
    results = await asyncio.gather(
        *(rt.invoke(r, "models", temp) for r in READERS), return_exceptions=True
    )
    assert sum(isinstance(r, Exhausted) for r in results) == 1

    async def denied():
        raise PermissionError

    rt = Runtime(request(), None)
    for fn in (denied, temp):
        with pytest.raises(PermissionError):
            await rt.invoke("x", "tools", fn)
    assert rt.count["tools"] == 1


async def test_timeout_and_budget():
    class Slow:
        async def fetch(self, *args):
            await asyncio.sleep(10)

    with pytest.raises(TimeoutError):
        await run(Runtime(request(budget=Budget(seconds=0.03)), Slow()))
    rt = Runtime(request(budget=Budget(tools=0)), Slow())
    assert (await run(rt)).status == "abstain"
    assert rt.count["tools"] == 0
    rt = Runtime(request(budget=Budget(models=0)), SyncPoint())
    assert (await run(rt)).status == "abstain"


async def test_two_concurrent_resumes(tmp_path):
    vault = Vault(tmp_path)
    req = request()
    await run(Runtime(req, SyncPoint()), vault)
    results = await asyncio.gather(
        *(Vault(tmp_path).resume(req.run_id, "A", True) for _ in range(2))
    )
    assert sum(t["written"] for t in results) == 1
    assert vault.db.execute("select count(*) from briefs").fetchone()[0] == 1


async def test_reviewer_veto(tmp_path):
    class Veto:
        async def complete(self, task, payload, tokens):
            assert task == "review" and tokens == 128
            assert set(payload) == {"draft", "evidence"}
            return "NON"

    vault = Vault(tmp_path)
    draft = await run(Runtime(request(), SyncPoint(), Veto()), vault)
    assert draft.status == "abstain"
    assert vault.db.execute("select count(*) from pending").fetchone()[0] == 0
