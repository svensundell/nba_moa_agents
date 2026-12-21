"""Une question Genie par MCP. Vérification de sa pièce jointe via l'API en lecture seule."""

import asyncio
import json
import re

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .portable import QUESTION, verify


def conversation(result):
    if result.is_error:
        raise ValueError("Échec du serveur MCP Genie")
    ids = set()
    parts = [result.structured_content] + [getattr(c, "text", None) for c in result.content]
    for part in parts:
        if isinstance(part, str):
            try:
                part = json.loads(part)
            except ValueError:
                ids.update(re.findall(r"(?i)conversation[_ ]id[\s\x22:*=]+([a-f0-9]{32})\b", part))
        if isinstance(part, dict) and "conversation_id" in part:
            ids.add(part["conversation_id"])
    (cid,) = ids
    if not re.fullmatch("[a-f0-9]{32}", cid):
        raise ValueError("Conversation inattendue")
    return cid


async def attachment(client, space, cid):
    base = f"/api/2.0/genie/spaces/{space}/conversations/{cid}/messages"
    body = (await client.get(base)).raise_for_status().json()
    (msg,) = body["messages"]
    if body.get("next_page_token") or msg["status"] != "COMPLETED" or msg["content"] != QUESTION:
        raise ValueError("Conversation non vérifiable")
    (query,) = [a for a in msg["attachments"] if "query" in a]
    mid, aid = msg["message_id"], query["attachment_id"]
    if not all(re.fullmatch("[a-f0-9]{32}", i) for i in [mid, aid]):
        raise ValueError("Preuve invalide")
    r = await client.get(f"{base}/{mid}/attachments/{aid}/query-result")
    return verify(r.raise_for_status().json()["statement_response"])


async def managed(ws, space):
    if not re.fullmatch("[a-f0-9]{32}", space):
        raise ValueError("Espace Genie invalide")
    host = ws.config.host.rstrip("/")
    url = f"{host}/api/2.0/mcp/genie/{space}"
    tool = "query_space_" + space
    async with (
        asyncio.timeout(48),
        httpx.AsyncClient(base_url=host, headers=ws.config.authenticate(), timeout=45) as c,
    ):
        async with (
            streamable_http_client(url, http_client=c) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            (spec,) = [t for t in (await session.list_tools()).tools if t.name == tool]
            (arg,) = [
                k for k in spec.input_schema["properties"] if k in ("question", "query", "prompt")
            ]
            result = await session.call_tool(tool, {arg: QUESTION})
            cid = conversation(result)
        return await attachment(c, space, cid)
