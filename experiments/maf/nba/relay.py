"""Client privé du Hosted Agent depuis le processus isolé App Service."""

import asyncio
import json
import sys

import httpx

from .microsoft import identity, project


async def invoke(payload):
    url = project() + "/agents/nba-graph/endpoint/protocols/invocations"
    async with identity() as credential, httpx.AsyncClient(timeout=75) as client:
        token = await credential.get_token("https://ai.azure.com/.default")
        r = await client.post(
            url,
            params={"api-version": "v1"},
            headers={"Authorization": "Bearer " + token.token},
            json=payload,
        )
        result = r.raise_for_status().json()
        if result["request"] != payload or result["location"] != "Foundry Hosted Agent":
            raise ValueError("Corrélation invalide")
        return result


if __name__ == "__main__":
    print(json.dumps(asyncio.run(invoke(json.load(sys.stdin)))))
