import asyncio
import json
import subprocess
from collections import Counter
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from time import perf_counter, time

from .domain import DATA, GRAPH, PROMPT, READERS, ROLES, LocalModel, digest, evidence, spec
from .failures import Temporary as Temporary


def now():
    return datetime.now(UTC).isoformat()


class Exhausted(Exception):
    pass


class Runtime:
    def __init__(self, req, source, model=None, send=None, observer=None):
        self.observer = observer
        self.req = req
        self.source = source
        self.model = model or LocalModel()
        self.send = send
        self.count = Counter()
        self.events = []
        self.spans = []
        self.start = perf_counter()
        self.start_wall = time()
        self.started_at = now()
        self.first_ms = None
        self.denied = False
        self.save = False

    def ms(self):
        return round((perf_counter() - self.start) * 1000, 3)

    def frame(self, kind, **data):
        if self.first_ms is None:
            self.first_ms = self.ms()
        if self.send:
            self.send({"kind": kind, **data})

    def event(self, role, kind, content):
        layer = (
            "proposer"
            if role in ROLES
            else "refiner"
            if role in READERS
            else "aggregator"
            if role == "editor"
            else "system"
        )
        ev = dict(agent=role, layer=layer, type=kind, content=content, timestamp=now())
        self.events.append(ev)
        self.frame("event", event=ev)
        if kind == "done":
            self.frame("node_done", node=role)

    @contextmanager
    def span(self, role, kind, turn=0):
        entry = dict(role=role, kind=kind, turn=turn, start_ms=self.ms(), status="ok")
        if kind == "tools" and role in ROLES:
            entry["tool"] = spec(role, self.req.day)[1]
        self.spans.append(entry)
        try:
            with self.observer(role, kind, turn) if self.observer else nullcontext() as remote:
                yield entry
                if remote is not None:
                    remote.set_outputs({"status": entry["status"]})
        except BaseException as exc:
            entry["status"] = type(exc).__name__
            raise
        finally:
            entry["end_ms"] = self.ms()

    async def invoke(self, role, kind, fn, turn=0):
        # Dans la boucle asyncio du run, la réservation ne contient aucun await.
        for attempt in range(2):
            if self.denied:
                raise PermissionError
            if self.count[kind] >= getattr(self.req.budget, kind):
                raise Exhausted
            self.count[kind] += 1
            try:
                with self.span(role, kind, turn):
                    return await fn()
            except PermissionError:
                self.denied = True
                raise
            except Temporary as exc:
                if attempt or self.count[kind] >= getattr(self.req.budget, kind):
                    raise
                await asyncio.sleep(exc.retry_after)

    async def collect(self, role, turn=0):
        with self.span(role, "role", turn) as span:
            self.event(role, "start", f"tour {turn}")
            tool = spec(role, self.req.day)[1]
            self.event(role, "tool", tool)
            try:
                result = await self.invoke(
                    role, "tools", lambda: self.source.fetch(role, self.req.day, turn), turn
                )
            except (
                Exhausted,
                PermissionError,
                TimeoutError,
                ConnectionError,
                Temporary,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
            ) as err:
                status = {
                    Exhausted: "budget",
                    PermissionError: "denied",
                    TimeoutError: "timeout",
                    ConnectionError: "unavailable",
                    Temporary: "unavailable",
                }.get(type(err), "invalid")
                result = evidence(role, self.req.day, turn, status)
            span.update(status=result.status, evidence_id=result.evidence_id, facts=result.facts)
            self.event(role, "done", f"{result.status} {result.facts}")
            return result

    async def complete(self, task, payload, turn=0):
        return await self.invoke(
            task, "models", lambda: self.model.complete(task, payload, self.req.budget.tokens), turn
        )

    def result(self, draft):
        ev = draft.evidence
        return dict(
            mode="brief",
            date=self.req.anchor_date.isoformat(),
            query=self.req.question,
            final_brief=draft.text,
            started_at=self.started_at,
            finished_at=now(),
            duration_seconds=self.ms() / 1000,
            events=self.events,
            proposals=[
                dict(
                    agent=e.role,
                    model="python",
                    summary=e.status + " " + json.dumps(e.facts),
                    sources=[e.url] if e.url else [],
                )
                for e in ev
            ],
            refinements=[dict(agent=c.role, model="python", content=c.text) for c in draft.claims],
            source_citations=[
                dict(
                    id=e.evidence_id,
                    provider=e.source,
                    tool=e.tool,
                    agent=e.role,
                    retrieved_at=e.observed_at.isoformat(),
                    url=e.url,
                    excerpt=json.dumps(e.facts),
                )
                for e in ev
                if e.status == "ok"
            ],
        )

    def trace(self, status):
        elapsed = self.ms()
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip()
        code = {f.name: f.read_text() for f in Path(__file__).parent.glob("*.py")}
        return dict(
            code_hash=digest(code),
            trace_id=self.req.trace_id,
            run_id=self.req.run_id,
            graph=GRAPH,
            commit=commit,
            anchor_date=self.req.anchor_date.isoformat(),
            language=self.req.language,
            timezone="America/New_York",
            permissions="fixture-only",
            budget=self.req.budget.model_dump(),
            dataset=DATA["version"],
            dataset_hash=digest(DATA),
            prompt=PROMPT,
            location="local",
            sdk={p: version(p) for p in ("agent-framework-core", "agent-framework-foundry", "mcp")},
            model=self.model.name,
            status=status,
            first_event_ms=self.first_ms,
            active_ms=elapsed,
            calls=dict(self.count),
            spans=self.spans,
            price_per_1k_eur=None,
            usage=getattr(self.model, "usage", []),
            cost_eur=0 if self.model.name == "simulated" else None,
            infrastructure_eur=None,
        )
