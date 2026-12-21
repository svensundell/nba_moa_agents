"""Publier les sources à froid. Une étape manuelle distincte déploie les Apps."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
APPS = {"sports": "nba-sports-mcp", "finals": "nba-finals"}
CONFIG = {
    "GENIE_SPACE_ID",
    "SPORTS_ORIGIN",
    "WAREHOUSE_ID",
    "LIVE_TABLE",
    "MLFLOW_EXPERIMENT_ID",
}


def package(dst, values):
    if set(values) != CONFIG or not all(
        isinstance(v, str) and v for v in values.values()
    ):
        raise ValueError("Configuration de la V3 incomplète")
    sports = dst / "sports"
    sports.mkdir(parents=True)
    for name in ("app.yaml", "requirements.txt", "server.py"):
        shutil.copyfile(HERE.parent / "sports_mcp" / name, sports / name)
    shutil.copyfile(
        ROOT / "backend/app/sports_sources.py", sports / "sports_sources.py"
    )
    finals = dst / "finals"
    subprocess.run(["bash", HERE.parent / "package-live.sh", finals], check=True)
    path = finals / "app.yaml"
    doc = yaml.safe_load(path.read_text())
    doc["env"].extend({"name": k, "value": v} for k, v in values.items())
    path.write_text(yaml.safe_dump(doc, sort_keys=False))


def cli(*args, timeout=120):
    return subprocess.run(
        ["databricks", *args],
        cwd=HERE,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    ).stdout


def guard(plan):
    if set(plan) != {f"resources.apps.{name}" for name in APPS}:
        raise ValueError("Ressources inattendues")
    for key, name in APPS.items():
        item = plan[f"resources.apps.{key}"]
        if item["action"] != "skip" or item["remote_state"]["name"] != name:
            raise ValueError("Modification de ressource ou App non liée")


def deploy():
    package(HERE / "src", json.loads(os.environ["BRIEF_CONFIG"]))
    cli("bundle", "validate", "--strict")
    plan = cli("bundle", "plan", "-o", "json")
    guard(json.loads(plan)["plan"])
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        path.write_text(plan)
        cli("bundle", "deploy", "--plan", str(path), "--auto-approve")
    for key in APPS:
        cli("workspace", "get-status", source(key) + "/app.yaml")
    print("Deux Apps liées · sources publiées dans le workspace")


def source(key):
    return f"/Workspace/Users/{os.environ['BUNDLE_VAR_owner']}/.bundle/nba-brief/nba/files/src/{key}"


def test():
    from databricks.sdk import WorkspaceClient
    import requests
    from check_brief import REQUEST, check

    w = WorkspaceClient()
    wh = json.loads(os.environ["BRIEF_CONFIG"])["WAREHOUSE_ID"]

    def stopped():
        return w.warehouses.get(wh).state.value == "STOPPED"

    warehouse = w.warehouses.get(wh)
    if (
        warehouse.name != "nba-finals-2xs"
        or warehouse.auto_stop_mins != 1
        or warehouse.cluster_size.upper() not in ("2X-SMALL", "2XSMALL", "2XS")
        or not stopped()
        or any(
            w.apps.get(n).compute_status.state.value != "STOPPED" for n in APPS.values()
        )
    ):
        raise RuntimeError("État initial ou taille du calcul inattendus")
    Path(os.environ["RUNNER_TEMP"], "brief-started").touch()
    try:
        for key, name in APPS.items():
            print("Déploiement", name, flush=True)
            before = w.apps.get(name).active_deployment.deployment_id
            cli("bundle", "run", key, timeout=360)
            for _ in range(24):
                app = w.apps.get(name)
                active = app.active_deployment
                if (
                    active
                    and active.deployment_id != before
                    and active.source_code_path == source(key)
                    and app.app_status
                    and app.app_status.state.value == "RUNNING"
                ):
                    print(name, "· nouvelle version en service", flush=True)
                    break
                time.sleep(5)
            else:
                raise RuntimeError("Version de l’App non confirmée")
        secret = w.secrets.get_secret("nba-finals", "nba-internal").value
        import base64

        response = requests.post(
            app.url + "/api/live",
            json=REQUEST,
            timeout=160,
            allow_redirects=False,
            headers={
                **w.config.authenticate(),
                "X-NBA-Internal": base64.b64decode(secret).decode(),
            },
        )
        if response.status_code != 200:
            raise RuntimeError(f"App HTTP {response.status_code}")
        check(response.json(), "databricks")
    finally:
        stop()
        for _ in range(50):
            if stopped() and all(
                w.apps.get(n).compute_status.state.value == "STOPPED"
                for n in APPS.values()
            ):
                print("Deux Apps et SQL Warehouse arrêtés")
                break
            time.sleep(5)
        else:
            raise RuntimeError("Arrêt à vérifier")


def stop():
    if Path(os.environ["RUNNER_TEMP"], "brief-started").exists():
        for name in reversed(APPS.values()):
            subprocess.run(
                ["databricks", "apps", "stop", name, "--no-wait"],
                capture_output=True,
                timeout=40,
            )


if __name__ == "__main__":
    {"deploy": deploy, "test": test, "stop": stop}[sys.argv[1]]()
