"""Gestion explicite de la démo, scope du projet fourni par l'opérateur."""

import argparse
import hashlib
import io
import json
import os
import time
import zipfile
from datetime import timedelta
from pathlib import Path

from azure.ai.projects import AIProjectClient
from azure.ai.projects import models as m
from azure.identity import AzureCliCredential

HERE = Path(__file__).resolve().parent
MODULES = HERE.parents[1] / "experiments/maf/nba"
NAME = "nba-graph"


def bundle():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(HERE / "requirements.txt", "requirements.txt")
        if directory := os.getenv("NBA_LINUX_PACKAGES"):
            libs = Path(directory)
            if not (libs / "agent_framework/__init__.py").is_file():
                raise ValueError("Dépendances absentes")
            for f in libs.rglob("*"):
                if (
                    f.is_file()
                    and not f.is_symlink()
                    and not any(
                        x.startswith(".") or x == "__pycache__"
                        for x in f.relative_to(libs).parts
                    )
                ):
                    z.write(f, Path("packages") / f.relative_to(libs))
        # Le montage fuse-zip exige un vrai fichier régulier avec ses bits de mode.
        z.write(HERE / "main.py", "main.py")
        if os.getenv("NBA_SPORTS_VERSION"):
            modules = "__init__ sports sports_host microsoft foundry failures live"
        else:
            modules = "__init__ domain workflow match portable foundry failures microsoft runtime lab hosted sources live espn_live"
            z.write(MODULES / "finals.json", "nba/finals.json")
        for module in modules.split():
            z.write(MODULES / f"{module}.py", f"nba/{module}.py")
    return stream.getvalue()


def deploy(p, endpoint):
    data = bundle()
    definition = m.HostedAgentDefinition(
        cpu="1",
        memory="2Gi",
        code_configuration=m.CodeConfiguration(
            runtime="python_3_13",
            entry_point=["python", "main.py"],
            dependency_resolution="bundled"
            if os.getenv("NBA_LINUX_PACKAGES")
            else "remote_build",
        ),
        protocol_versions=[
            m.ProtocolVersionRecord(protocol="invocations", version="2.0.0")
        ],
        session_configuration=m.SessionConfiguration(
            idle_timeout_seconds=timedelta(minutes=5)
        ),
        environment_variables={
            "NBA_HOSTED": "1",
            "NBA_SPORTS_VERSION": os.environ.get("NBA_SPORTS_VERSION", ""),
            "NBA_REVIEW_NAME": "nba-referee",
            "NBA_REVIEW_VERSION": os.environ["FOUNDRY_AGENT_VERSION"],
            "NBA_TOOLBOX_VERSION": os.environ.get("NBA_TOOLBOX_VERSION", ""),
            "PYTHONNOUSERSITE": "1",
        },
    )
    version = p.agents.create_version_from_code(
        agent_name=NAME,
        definition=definition,
        code=("nba.zip", data, "application/zip"),
        code_zip_sha256=hashlib.sha256(data).hexdigest(),
    ).version
    print("Version", version, flush=True)
    for _ in range(90):
        v = p.agents.get_version(agent_name=NAME, agent_version=version)
        if v["status"] == "active":
            print("active")
            return
        if v["status"] == "failed":
            raise RuntimeError(v.get("error"))
        time.sleep(8)
    raise TimeoutError("Provisionnement")


def stop(p):
    for session in p.agents.list_sessions(agent_name=NAME):
        if session.status == "active":
            p.agents.stop_session(agent_name=NAME, session_id=session.agent_session_id)
    p.agents.disable(agent_name=NAME)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["agent", "sports", "toolbox", "deploy", "stop"]
    )
    parser.add_argument("--approved", required=True, action="store_true")
    args = parser.parse_args()
    from nba.microsoft import project

    endpoint = project()
    with (
        AzureCliCredential() as cred,
        AIProjectClient(endpoint=endpoint, credential=cred) as p,
    ):
        if args.action == "agent":
            from nba.foundry import INSTRUCTIONS

            print(
                p.agents.create_version(
                    agent_name="nba-referee",
                    definition=m.PromptAgentDefinition(
                        model="nba-review", instructions=INSTRUCTIONS
                    ),
                ).version
            )
        elif args.action == "sports":
            from sports_spec import definition

            scheme = m.OpenApiProjectConnectionSecurityScheme(
                project_connection_id=os.environ["NBA_SPORTS_CONNECTION_ID"]
            )
            tool = m.OpenApiToolboxTool(
                openapi=m.OpenApiFunctionDefinition(
                    name="nba",
                    description="NBA live tools",
                    spec=definition(),
                    auth=m.OpenApiProjectConnectionAuthDetails(security_scheme=scheme),
                )
            )
            print(p.toolboxes.create_version(name="nba-scores", tools=[tool]).version)
        elif args.action == "toolbox":
            tool = m.OpenApiToolboxTool(
                openapi=m.OpenApiFunctionDefinition(
                    name="nba",
                    description="NBA score",
                    spec=json.loads((HERE / "score.openapi.json").read_text()),
                    auth=m.OpenApiAnonymousAuthDetails(),
                )
            )
            print(p.toolboxes.create_version(name="nba-scores", tools=[tool]).version)
        elif args.action == "deploy":
            deploy(p, endpoint)
        else:
            stop(p)


if __name__ == "__main__":
    main()
