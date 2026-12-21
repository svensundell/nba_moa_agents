"""Espace privé de démonstration. L'identité CLI est celle de l'OS."""

import asyncio
import json
import os
import sqlite3
import time
from pathlib import Path

from .domain import DATA, GRAPH, Draft, Request, digest, validate
from .runtime import Runtime
from .workflow import graph, storage


def owner():
    return f"uid-{os.getuid()}"


def state_dir():
    return Path(os.getenv("NBA_MAF_HOME", Path.home() / ".local/state/nba-maf"))


class Vault:
    def __init__(self, path=None):
        self.path = path or state_dir()
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.stat().st_mode & 0o077:
            raise PermissionError("Répertoire privé requis (0700)")
        self.db = sqlite3.connect(self.path / "private.sqlite")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS pending(
            id TEXT PRIMARY KEY, owner TEXT, version TEXT, request TEXT, checkpoint TEXT,
            fingerprint TEXT, created REAL, expires REAL, status TEXT);
        CREATE TABLE IF NOT EXISTS briefs(
            id TEXT, version TEXT, owner TEXT, draft TEXT, PRIMARY KEY(id, version));
        """)

    def suspend(self, req, draft, checkpoint, request_id):
        if request_id != req.run_id or not checkpoint:
            raise ValueError("Suspension incohérente")
        validate(draft, req.day)
        t = time.time()
        with self.db:
            self.db.execute(
                "INSERT INTO pending VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    request_id,
                    req.owner_id,
                    GRAPH,
                    req.model_dump_json(),
                    checkpoint,
                    digest([DATA, draft.model_dump(mode="json")]),
                    t,
                    t + 900,
                    "pending",
                ),
            )

    async def resume(self, rid, actor, approve, can_write=True):
        if not can_write:
            raise PermissionError
        row = self.db.execute(
            "SELECT * FROM pending WHERE id=? AND owner=? AND version=?", (rid, actor, GRAPH)
        ).fetchone()
        if not row:
            raise PermissionError
        req = Request.model_validate_json(row["request"])
        if req.owner_id != actor or req.run_id != rid:
            raise PermissionError
        rt = Runtime(req, None)
        draft = None
        if row["status"] == "pending" and row["expires"] > time.time():
            with rt.span("approval", "resume"):
                wf = graph(rt, storage(self.path / rid))
                async with asyncio.timeout(req.budget.seconds):
                    result = await wf.run(checkpoint_id=row["checkpoint"], responses={rid: approve})
                (output,) = result.get_outputs()
                if approve:
                    draft = Draft.model_validate_json(output)
                    if digest([DATA, draft.model_dump(mode="json")]) != row["fingerprint"]:
                        raise ValueError("Brouillon modifié")
                    validate(draft, req.day)
                elif output != "refused":
                    raise ValueError("Réponse inattendue")
        if rt.count:
            raise RuntimeError("Rejeu amont")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            status = (
                "expired" if time.time() >= row["expires"] else "saved" if approve else "refused"
            )
            changed = self.db.execute(
                "UPDATE pending SET status=? WHERE id=? AND owner=? AND status='pending'",
                (status, rid, actor),
            ).rowcount
            if changed and status == "saved":
                self.db.execute(
                    "INSERT INTO briefs VALUES (?,?,?,?)",
                    (rid, GRAPH, actor, draft.model_dump_json()),
                )
            status = self.db.execute(
                "SELECT status FROM pending WHERE id=? AND owner=?", (rid, actor)
            ).fetchone()[0]
        trace = rt.trace(status)
        trace.update(
            human_wait_s=round(rt.start_wall - row["created"], 3),
            written=bool(changed and status == "saved"),
        )
        return trace

    def trace(self, record):
        with (self.path / (record["trace_id"] + ".jsonl")).open("a") as out:
            print(json.dumps(record, ensure_ascii=False), file=out)
