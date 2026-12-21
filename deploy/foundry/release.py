"""Une publication privée suivie d’un unique brief de contrôle."""

import asyncio
import os
from pathlib import Path
import sys
import time

from azure.ai.projects import AIProjectClient
from azure.identity import AzureCliCredential
from check_brief import REQUEST, check
from manage import NAME, deploy, stop
from nba.relay import invoke


def wait(client, expected):
    for _ in range(60):
        agent = client.agents.get(NAME)
        if agent.state == expected:
            return agent
        time.sleep(3)
    raise TimeoutError(expected)


def shutdown(client):
    try:
        if client.agents.get(NAME).configuration_state != "disabled":
            stop(client)
    finally:
        if client.agents.get(NAME).configuration_state != "disabled":
            client.agents.disable(agent_name=NAME)
    wait(client, "disabled")
    if any(s.status == "active" for s in client.agents.list_sessions(agent_name=NAME)):
        raise RuntimeError("Session encore active")
    print("Agent désactivé · aucune session active", flush=True)


def run(client, marker):
    previous = client.agents.get(NAME)
    if previous.state != "disabled" or previous.configuration_state != "disabled":
        raise RuntimeError("Une session pourrait déjà être en cours")
    marker.touch()
    try:
        deploy(client, os.environ["FOUNDRY_PROJECT_ENDPOINT"])
        current = client.agents.get(NAME)
        if int(current.versions.latest.version) <= int(
            previous.versions.latest.version
        ):
            raise RuntimeError("Version non confirmée")
        if current.configuration_state == "disabled":
            client.agents.enable(agent_name=NAME)
        wait(client, "enabled")
        check(asyncio.run(invoke(REQUEST)), "foundry")
    finally:
        shutdown(client)


if __name__ == "__main__":
    marker = Path(os.environ["RUNNER_TEMP"], "foundry-started")
    with AIProjectClient(
        credential=AzureCliCredential(), endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    ) as client:
        if sys.argv[1] == "test":
            run(client, marker)
        elif sys.argv[1] == "stop" and marker.exists():
            shutdown(client)
