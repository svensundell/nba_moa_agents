"""Entrée autonome pour Databricks Apps. Aucun processus ou fichier du Mac."""

import asyncio
import os
import sqlite3

import httpx

from .domain import DATA, evidence

QUESTION = (
    "Pour OKC le 22 juin 2025, match final uniquement, retourne une seule ligne "
    "team_id, points_for, points_against, margin, game_id de team_games en ordre indiqué."
)


def rows():
    return [
        (
            DATA["game"],
            DATA["day"],
            DATA["series"],
            team,
            other,
            sum(DATA["box"][team]),
            sum(DATA["box"][other]),
            1,
            3,
        )
        for team, other in (("OKC", "IND"), ("IND", "OKC"))
    ]


def reference():
    with sqlite3.connect(":memory:") as db:
        db.execute("""CREATE TABLE team_games(game_id,game_date,series_id,team_id,opponent_id,
                    points_for,points_against,is_final,evidence_id,PRIMARY KEY(game_id,team_id))""")
        db.executemany("INSERT INTO team_games VALUES(?,?,?,?,?,?,?,?,?)", rows())
        return db.execute(
            """SELECT team_id,points_for,points_against,points_for-points_against AS margin,game_id
               FROM team_games WHERE team_id=? AND game_date=? AND is_final""",
            ("OKC", DATA["day"]),
        ).fetchall()


def verify(result):
    cols = result["manifest"]["schema"]["columns"]
    if [c["name"].lower() for c in cols] != [
        "team_id",
        "points_for",
        "points_against",
        "margin",
        "game_id",
    ]:
        raise ValueError("Colonnes inattendues")
    if result["manifest"].get("truncated") or result["manifest"].get("total_row_count") != 1:
        raise ValueError("Résultat incomplet")
    (row,) = result["result"]["data_array"]
    (expected,) = reference()
    if row != list(map(str, expected)):
        raise ValueError("Désaccord SQL / Genie")
    return {"OKC": int(row[1]), "IND": int(row[2])}


async def genie(client, space):
    base = f"/api/2.0/genie/spaces/{space}"
    async with asyncio.timeout(45):
        response = await client.post(base + "/start-conversation", json={"content": QUESTION})
        data = response.raise_for_status().json()
        path = f"{base}/conversations/{data['conversation_id']}/messages/{data['message_id']}"
        while True:
            msg = (await client.get(path)).raise_for_status().json()
            if msg["status"] == "COMPLETED":
                (query,) = [a for a in msg["attachments"] if "query" in a]
                result = await client.get(
                    f"{path}/attachments/{query['attachment_id']}/query-result"
                )
                return verify(result.raise_for_status().json()["statement_response"])
            if msg["status"] not in (
                "SUBMITTED",
                "FETCHING_METADATA",
                "FILTERING_CONTEXT",
                "ASKING_AI",
                "EXECUTING_QUERY",
                "PENDING_WAREHOUSE",
                "IN_PROGRESS",
            ):
                raise ValueError("Genie sans résultat")
            await asyncio.sleep(1)


class Portable:
    def __init__(self, space=None):
        self.space = space
        self.stats = "Genie" if space else "SQLite"
        if space:
            transport = os.environ.get("GENIE_TRANSPORT", "rest")
            if transport not in ("rest", "mcp"):
                raise ValueError("Transport Genie inconnu")
            if transport == "mcp":
                self.stats = "Genie MCP"
        self.invalid = False

    async def fetch(self, role, day, turn):
        await asyncio.sleep(0)
        if day != DATA["day"]:
            raise PermissionError
        if role == "scores":
            facts = DATA["scoreboard"]
        elif role == "stats":
            if self.space:
                from databricks.sdk import WorkspaceClient

                try:
                    ws = WorkspaceClient()
                    if self.stats == "Genie MCP":
                        from .genie_mcp import managed

                        facts = await managed(ws, self.space)
                    else:
                        async with httpx.AsyncClient(
                            base_url=ws.config.host, headers=ws.config.authenticate(), timeout=12
                        ) as client:
                            facts = await genie(client, self.space)
                except Exception:
                    self.invalid = True
                    raise ValueError("Genie indisponible") from None
            else:
                team, points, against, _, _ = reference()[0]
                facts = {team: points, "IND": against}
        else:
            facts = {
                "count": {"news": len(DATA["news"]), "social": len(DATA["posts"]), "injuries": 0}[
                    role
                ]
            }
        return evidence(role, day, turn, **facts)
