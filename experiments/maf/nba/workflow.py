import asyncio

from agent_framework import (
    Executor,
    FileCheckpointStorage,
    WorkflowBuilder,
    WorkflowContext,
    executor,
    handler,
    response_handler,
)

from .domain import (
    GRAPH,
    READERS,
    ROLES,
    Claim,
    Contract,
    Draft,
    Evidence,
    compose,
    conflict,
    ordered,
    refine,
    review_input,
    validate,
)
from .runtime import Exhausted, Temporary


class Reading(Contract):
    evidence: list[Evidence]
    claim: Claim


class Approval(Executor):
    def __init__(self, runtime):
        super().__init__(id="approval")
        self.rt = runtime

    @handler
    async def ask(self, draft: Draft, ctx: WorkflowContext[None, str]):
        if not self.rt.save or draft.status == "abstain":
            await ctx.yield_output(draft.model_dump_json())
        else:
            await ctx.request_info(draft.model_dump_json(), bool, request_id=self.rt.req.run_id)

    @response_handler
    async def receive(self, original_request: str, response: bool, ctx: WorkflowContext[None, str]):
        await ctx.yield_output(original_request if response else "refused")


def storage(path):
    return FileCheckpointStorage(
        path,
        allowed_checkpoint_types=[
            f"{t.__module__}:{t.__qualname__}" for t in (Evidence, Claim, Draft, Reading)
        ]
        + ["pydantic_core._pydantic_core:TzInfo"],
    )


def graph(rt, store=None):
    @executor(id="kickoff")
    async def kickoff(day: str, ctx: WorkflowContext[str]):
        await ctx.send_message(day)

    def collector(role):
        @executor(id=role)
        async def collect(day: str, ctx: WorkflowContext[Evidence]):
            await ctx.send_message(await rt.collect(role))

        return collect

    @executor(id="join_sources")
    async def join(parts: list[Evidence], ctx: WorkflowContext[list[Evidence]]):
        await ctx.send_message(ordered(parts, ROLES, 0))

    async def read(role, ev):
        with rt.span(role, "role", ev[2].turn):
            rt.event(role, "start", f"tour {ev[2].turn}")
            await asyncio.sleep(0)
            claim = refine(role, ev)
            rt.event(role, "done", claim.text)
            return claim

    def reader(role):
        @executor(id=role)
        async def process(ev: list[Evidence], ctx: WorkflowContext[Reading]):
            await ctx.send_message(Reading(evidence=ev, claim=await read(role, ev)))

        return process

    def edit(ev, claims):
        with rt.span("editor", "role", ev[2].turn):
            rt.event("editor", "start", f"tour {ev[2].turn}")
            draft = compose(ev, claims)
            rt.event("editor", "done", draft.status)
            return draft

    @executor(id="editor")
    async def editor(parts: list[Reading], ctx: WorkflowContext[Draft]):
        if len(parts) != 2 or parts[0].evidence != parts[1].evidence:
            raise ValueError("Versions différentes")
        await ctx.send_message(edit(parts[0].evidence, [p.claim for p in parts]))

    @executor(id="review")
    async def review(draft: Draft, ctx: WorkflowContext[Draft]):
        with rt.span("review", "validation") as span:
            ev = draft.evidence
            if conflict(ev):
                rt.event("review", "error", "Contradiction [1] / [3] → relance stats seule")
                ev = list(ev)
                ev[2] = await rt.collect("stats", 1)
                # La synthèse de contexte ne dépend pas de la feuille de match.
                narrative = draft.claims[1].model_copy(update={"turn": 1})
                draft = edit(ev, [await read("analyst", ev), narrative])
            if draft.status != "abstain":
                try:
                    validate(draft, rt.req.day)
                    if await rt.complete("review", review_input(draft), draft.turn) != "OK":
                        raise ValueError
                except (ValueError, Exhausted, PermissionError, Temporary, TimeoutError):
                    draft = draft.model_copy(
                        update={"status": "abstain", "text": "Validation impossible."}
                    )
            span["status"] = draft.status
            rt.event("review", "done", draft.status)
            await ctx.send_message(draft)

    sources = [collector(r) for r in ROLES]
    readers = [reader(r) for r in READERS]
    return (
        WorkflowBuilder(start_executor=kickoff, name=GRAPH, checkpoint_storage=store)
        .add_fan_out_edges(kickoff, sources)
        .add_fan_in_edges(sources, join)
        .add_fan_out_edges(join, readers)
        .add_fan_in_edges(readers, editor)
        .add_edge(editor, review)
        .add_edge(review, Approval(rt))
        .build()
    )


async def run(rt, vault=None):
    rt.save = vault is not None
    rt.frame("started", at=rt.started_at, mode="brief")
    store = storage(vault.path / rt.req.run_id) if vault else None
    wf = graph(rt, store)
    async with asyncio.timeout(rt.req.budget.seconds):
        result = await wf.run(rt.req.day)
    if pending := result.get_request_info_events():
        (event,) = pending
        draft = Draft.model_validate_json(event.data)
        checkpoint = await store.load(wf.get_last_checkpoint_id())
        if not checkpoint or event.request_id not in checkpoint.pending_request_info_events:
            raise ValueError("Checkpoint de suspension absent")
        vault.suspend(rt.req, draft, wf.get_last_checkpoint_id(), event.request_id)
        rt.event("approval", "start", "En attente de validation humaine")
    else:
        (output,) = result.get_outputs()
        draft = Draft.model_validate_json(output)
    rt.frame("result", result=rt.result(draft))
    return draft
