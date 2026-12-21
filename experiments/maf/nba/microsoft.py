"""Entrée V2 privée. La Toolbox versionnée ne peut lire qu'un score public."""

import json
import os
import re
from contextlib import asynccontextmanager

import httpx
from agent_framework.foundry import FoundryToolbox
from azure.identity.aio import AzureCliCredential, DefaultAzureCredential, ManagedIdentityCredential


def project():
    endpoint = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    if not re.fullmatch(
        r"https://[a-zA-Z0-9-]+\.services\.ai\.azure\.com/api/projects/[a-zA-Z0-9_-]+", endpoint
    ):
        raise ValueError("Endpoint de projet invalide")
    return endpoint


def identity():
    if os.getenv("NBA_HOSTED") == "1":
        return DefaultAzureCredential()
    return (
        ManagedIdentityCredential() if "IDENTITY_ENDPOINT" in os.environ else AzureCliCredential()
    )


def score(value):
    from .domain import DATA

    if isinstance(value, list):
        (part,) = value
        value = part.text
    data = json.loads(value)
    expected = dict(
        dataset=DATA["version"], date=DATA["day"], game=DATA["game"], scoreboard=DATA["scoreboard"]
    )
    if data != expected or not all(type(v) is int for v in data["scoreboard"].values()):
        raise ValueError("Score ou lot inattendu")
    return data["scoreboard"]


class Scores:
    stats = "Foundry Toolbox + MCP stdio"
    tool = "nba___getFinalScore"

    def __init__(self, base, box, hosted):
        self.base, self.box = base, box
        self.invalid = False
        if hosted:
            self.stats = "Foundry Toolbox + SQLite"

    async def fetch(self, role, day, turn):
        from .domain import DATA, evidence

        if role != "scores":
            return await self.base.fetch(role, day, turn)
        if day != DATA["day"]:
            raise PermissionError
        try:
            facts = score(await self.box.call_tool(self.tool))
        except Exception:
            self.invalid = True
            raise ValueError("Toolbox indisponible") from None
        return evidence(role, day, turn, **facts)


@asynccontextmanager
async def toolbox(base, version, hosted):
    if not re.fullmatch("[0-9]+", version):
        raise ValueError("Version de Toolbox invalide")
    url = f"{project()}/toolboxes/nba-scores/versions/{version}/mcp?api-version=v1"
    async with (
        identity() as credential,
        FoundryToolbox(credential=credential, url=url, timeout=18) as box,
    ):
        if [t.name for t in box.functions] != [Scores.tool]:
            raise PermissionError("Catalogue inattendu")
        yield Scores(base, box, hosted)


async def remote(run):
    from .domain import DATA
    url = project() + "/agents/nba-graph/endpoint/protocols/invocations"
    async with identity() as credential, httpx.AsyncClient(timeout=75) as client:
        token = await credential.get_token("https://ai.azure.com/.default")
        r = await client.post(
            url,
            params={"api-version": "v1"},
            headers={"Authorization": "Bearer " + token.token},
            json=dict(run=run, date=DATA["day"], dataset=DATA["version"]),
        )
        result = r.raise_for_status().json()
        if (
            result["version"] != "v2"
            or result["run"] != run
            or result["location"] != "Foundry Hosted Agent"
        ):
            raise ValueError("Corrélation invalide")
        return result
