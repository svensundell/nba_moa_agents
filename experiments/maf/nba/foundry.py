"""Deux chemins Azure distincts. Aucune création de ressource."""

import asyncio
import json
import os
from contextlib import AsyncExitStack, asynccontextmanager
from time import perf_counter

from agent_framework import Agent
from agent_framework.exceptions import ChatClientException
from agent_framework.foundry import FoundryAgent, FoundryChatClient
from openai import APIStatusError

from .failures import Temporary

INSTRUCTIONS = "Réponds uniquement OK si chaque affirmation du brouillon correspond aux preuves citées, sinon NON. Pour select, renvoie uniquement le nom de l'outil pertinent dans tools."


class Foundry:
    def __init__(self, agent, name):
        self.agent = agent
        self.name = name
        self.usage = []

    async def complete(self, task, payload, tokens):
        if task not in ("review", "select") or not 1 <= tokens <= 128:
            raise ValueError
        message = json.dumps({"task": task, **payload}, ensure_ascii=False)
        if len(message.encode()) > 2048:
            raise ValueError
        started = perf_counter()
        record = {"task": task, "status": "failed", "input_tokens": None, "output_tokens": None}
        self.usage.append(record)
        try:
            stream = self.agent.run(
                message, stream=True, options={"max_tokens": tokens, "store": False}
            )
            try:
                async for update in stream:
                    if getattr(update, "model_id", None):
                        record["model"] = update.model_id
                    if update.text and "first_token_ms" not in record:
                        record["first_token_ms"] = round((perf_counter() - started) * 1000, 3)
                answer = await stream.get_final_response()
                usage = answer.usage_details or {}
                record.update(
                    status="ok",
                    input_tokens=usage.get("input_token_count"),
                    output_tokens=usage.get("output_token_count"),
                    response_id=answer.response_id,
                )
                return answer.text.strip()
            finally:
                await stream.close()
        except asyncio.CancelledError:
            record["status"] = "cancelled"
            raise
        except (ChatClientException, APIStatusError) as error:
            exc = error.__cause__ if isinstance(error, ChatClientException) else error
            if not isinstance(exc, APIStatusError):
                raise RuntimeError("Échec du transport Foundry") from None
            record["status"] = exc.status_code
            if exc.status_code in (401, 403):
                raise PermissionError from None
            if exc.status_code == 429:
                delay = exc.response.headers.get("retry-after", "1")
                if delay.isdigit():
                    raise Temporary(int(delay)) from None
            code = str(exc.code)
            if not code.replace("_", "").isalnum() or len(code) > 40:
                code = "unknown"
            raise RuntimeError(f"Échec Foundry HTTP {exc.status_code} ({code})") from None
        finally:
            record["ms"] = round((perf_counter() - started) * 1000, 3)


@asynccontextmanager
async def connect(mode, *, approved=False):
    if not approved or mode not in ("model", "service"):
        raise PermissionError("Accord explicite requis")
    from .microsoft import identity, project

    endpoint = project()
    async with AsyncExitStack() as stack:
        credential = await stack.enter_async_context(identity())
        options = dict(project_endpoint=endpoint, credential=credential, timeout=20)
        if mode == "model":
            name = os.environ["FOUNDRY_MODEL"]
            client = FoundryChatClient(**options, model=name)
            stack.push_async_callback(client.close)
            agent = Agent(client=client, instructions=INSTRUCTIONS)
        else:
            # Foundry renseigne FOUNDRY_AGENT_* avec l'identité du graphe lui-même.
            prefix = "NBA_REVIEW" if os.getenv("NBA_HOSTED") == "1" else "FOUNDRY_AGENT"
            name = os.environ[prefix + "_NAME"]
            version = os.environ[prefix + "_VERSION"]
            if not version.isdecimal():
                raise ValueError("Version numérique obligatoire")
            agent = FoundryAgent(**options, agent_name=name, agent_version=version)
            name += f"@{version}"
            client = agent.client
            stack.push_async_callback(client.close)
        stack.push_async_callback(agent.close)
        client.client.max_retries = 0
        yield Foundry(agent, mode + "/" + name)


def prompt_definition(deployment):
    """Sérialisation hors ligne de la définition à versionner dans Agent Service."""
    from azure.ai.projects.models import PromptAgentDefinition

    return PromptAgentDefinition(model=deployment, instructions=INSTRUCTIONS).as_dict()
