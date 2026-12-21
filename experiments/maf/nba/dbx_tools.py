"""Clients MCP distants de la Databricks App nba-finals."""

import json
import re
from contextlib import asynccontextmanager

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


@asynccontextmanager
async def session(url, headers):
    async with (
        httpx2.AsyncClient(headers=headers, timeout=70) as http,
        streamable_http_client(url, http_client=http) as streams,
        ClientSession(*streams, read_timeout_seconds=70) as client,
    ):
        await client.initialize()
        yield client


def unpack(reply):
    if reply.is_error:
        raise ValueError("Échec du MCP sportif")
    if reply.structured_content is not None:
        return reply.structured_content
    (part,) = reply.content
    return json.loads(part.text)


class SportsAPI:
    tool_prefix = "get_"

    def __init__(self, client, roles):
        self.client = client
        self.names = {self.tool_prefix + r for r in ("schedule", *roles)}

    async def verify_contract(self):
        names = {t.name for t in (await self.client.list_tools()).tools}
        if names != self.names:
            raise PermissionError("Outils MCP inattendus")

    async def call_tool(self, name, **args):
        if name not in self.names:
            raise ValueError("Outil inconnu")
        reply = await self.client.call_tool(name, args)
        return json.dumps(unpack(reply))


@asynccontextmanager
async def sports_api(ws, origin, roles):
    if not re.fullmatch(r"https://nba-sports-mcp-[0-9]+\.[0-9]+\.azure\.databricksapps\.com", origin):
        raise ValueError("App sportive inattendue")
    async with session(origin + "/api/mcp", ws.config.authenticate()) as client:
        api = SportsAPI(client, roles)
        await api.verify_contract()
        yield api
