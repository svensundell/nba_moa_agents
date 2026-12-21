"""Delta ne reçoit que les lignes individuelles du match consulté. Genie effectue le SUM."""

import asyncio
import json
import re
from uuid import uuid4

import httpx

from .dbx_tools import session
from .live import points

FIELDS = ["batch_id", "match_id", "team_code", "total_points"]


def question(batch, event):
    if not re.fullmatch("[a-f0-9]{32}", batch) or not re.fullmatch("[0-9]{1,14}", event):
        raise ValueError("Identifiants incorrects")
    return (
        f"Dans player_points, pour batch_id = '{batch}' et match_id = '{event}', "
        "calcule SUM(points) AS total_points par équipe. Retourne exactement quatre colonnes "
        "batch_id, match_id, team_code, total_points, une ligne par équipe. "
        "Groupe par batch_id, match_id, team_code. Sans autre filtre."
    )


def check(statement, batch, event, reference):
    if "status" in statement and statement["status"].get("state") != "SUCCEEDED":
        raise ValueError("Échec du calcul SQL")
    manifest = statement["manifest"]
    cols = [c["name"].lower() for c in manifest["schema"]["columns"]]
    if (
        len(cols) != 4
        or set(cols) != set(FIELDS)
        or manifest.get("truncated")
        or manifest["total_row_count"] != 2
        or len(statement["result"]["data_array"]) != 2
    ):
        raise ValueError("Schéma ou cardinalité inattendus")
    totals = {}
    for values in statement["result"]["data_array"]:
        # Le MCP Genie encode chaque cellule dans un objet typé.
        if isinstance(values, dict):
            cells = values["values"]
            if any(set(cell) != {"string_value"} for cell in cells):
                raise ValueError("Cellule Genie ambiguë")
            values = [cell["string_value"] for cell in cells]
        row = dict(zip(cols, values, strict=True))
        if row["batch_id"] != batch or row["match_id"] != event:
            raise ValueError("Mauvaise exécution")
        totals[row["team_code"]] = points(row["total_points"])
    if totals != reference or len(totals) != 2:
        raise ValueError("Totaux divergents")
    return totals


def message(reply):
    if reply.is_error:
        raise ValueError("Échec du MCP Genie")
    if reply.structured_content:
        return reply.structured_content
    (part,) = reply.content
    return json.loads(part.text)


async def query_genie(client, space, prompt):
    ask = "query_space_" + space
    poll = "poll_response_" + space
    names = {t.name for t in (await client.list_tools()).tools}
    if not {ask, poll} <= names:
        raise ValueError("Outils Genie indisponibles")
    answer = message(await client.call_tool(ask, {"query": prompt}))
    cid, mid = answer["conversationId"], answer["messageId"]
    if not all(re.fullmatch(r"[a-f0-9]{32}", value) for value in (cid, mid)):
        raise ValueError("Identifiants Genie incorrects")
    while answer["status"] != "COMPLETED":
        if answer["status"] in ("CANCELLED", "FAILED", "QUERY_RESULT_EXPIRED"):
            raise ValueError("Genie indisponible")
        await asyncio.sleep(1)
        answer = message(await client.call_tool(poll, {
            "conversation_id": cid, "message_id": mid,
        }))
        if (answer["conversationId"], answer["messageId"]) != (cid, mid):
            raise ValueError("Réponse Genie étrangère")
    (attachment,) = answer["content"]["queryAttachments"]
    return attachment


async def compute(c, settings, result, batch):
    event = result["event"]
    prompt = question(batch, event)
    table = settings["LIVE_TABLE"]
    if not re.fullmatch(r"nba_dbx_[a-z0-9_]+\.nba_live\.player_points", table):
        raise ValueError("Table inattendue")
    rows = [
        dict(team_code=t["team"], player_id=str(p["id"]), points=points(p["points"]))
        for t in result["players"]
        for p in t["players"]
    ]
    sql = f"""INSERT INTO {table} (batch_id, match_id, team_code, player_id, points)
SELECT :batch, :event, p.team_code, p.player_id, p.points
FROM (SELECT explode(from_json(:roster,
'ARRAY<STRUCT<team_code:STRING,player_id:STRING,points:INT>>')) AS p)"""
    params = {"batch": batch, "event": event, "roster": json.dumps(rows)}
    write = await c.post(
        "/api/2.0/sql/statements",
        json={
            "warehouse_id": settings["WAREHOUSE_ID"],
            "statement": sql,
            "parameters": [{"name": k, "value": v} for k, v in params.items()],
            "wait_timeout": "40s",
            "on_wait_timeout": "CANCEL",
        },
    )
    if write.raise_for_status().json()["status"]["state"] != "SUCCEEDED":
        raise RuntimeError("Écriture Delta impossible")
    space = settings["GENIE_SPACE_ID"]
    if not re.fullmatch("[a-f0-9]{32}", space):
        raise ValueError("Espace Genie incorrect")
    url = str(c.base_url).rstrip("/") + "/api/2.0/mcp/genie/" + space
    async with session(url, {"Authorization": c.headers["Authorization"]}) as client:
        attachment = await query_genie(client, space, prompt)
    sql = attachment["query"]
    if (
        not re.search(r"(?i)\bsum\s*\(", sql)
        or "player_points" not in sql.lower()
        or batch not in sql
    ):
        raise ValueError("Agrégation non vérifiable")
    totals = check(attachment["statement_response"], batch, event, result["scores"])
    result["genie"] = dict(transport="mcp", batch=batch, question=prompt, sql=sql, totals=totals, rows=len(rows))
    result["totals"] = totals
    win, lose = sorted(totals, key=totals.get, reverse=True)
    margin = totals[win] - totals[lose]
    result.update(
        winner=win,
        margin=margin,
        text=f"{win} bat {lose} {totals[win]}–{totals[lose]} (+{margin}).",
    )
    return result


async def statistics(ws, settings, result):
    batch = uuid4().hex
    try:
        async with (
            asyncio.timeout(78),
            httpx.AsyncClient(
                base_url=ws.config.host, headers=ws.config.authenticate(), timeout=44
            ) as c,
        ):
            return await compute(c, settings, result, batch)
    except Exception as exc:
        # Aucune substitution par le calcul de contrôle local.
        return dict(status="unavailable", stage="genie", batch=batch, error=type(exc).__name__)
