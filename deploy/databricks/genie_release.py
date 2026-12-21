"""Déploiement contrôlé et évaluation à la demande. Authentification via la CLI."""

import argparse
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

BUNDLE = Path(__file__).resolve().parent / "bundle"
RESOURCE = "resources.genie_spaces.nba_history"


def cli(*args):
    return subprocess.run(
        ["databricks", *args],
        cwd=BUNDLE,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=100,
    ).stdout


def read(*args):
    return json.loads(cli(*args, "-o", "json"))


def check_plan(summary, plan, space, warehouse):
    room = summary["resources"]["genie_spaces"]["nba_history"]
    if not space or room.get("id") != space or set(plan) != {RESOURCE}:
        raise ValueError("Rattachement absent, mauvais espace ou ressource inattendue")
    item = plan[RESOURCE]
    remote = item["remote_state"]
    if (
        not warehouse
        or remote["warehouse_id"] != warehouse
        or room["warehouse_id"] != warehouse
    ):
        raise ValueError("Changement de Warehouse interdit")
    if item["action"] not in ("skip", "update"):
        raise ValueError("Création, remplacement ou suppression interdite")
    for field, change in item["changes"].items():
        if change["action"] != "skip" and field not in (
            "serialized_space",
            "description",
            "title",
        ):
            raise ValueError(f"Modification inattendue de {field}")
    etag = item["changes"].get("etag", {})
    if not remote.get("etag") or etag.get("old") != remote["etag"]:
        raise ValueError("Version modifiée dans le portail. Revoir avant de publier.")
    return item["action"]


def verify_live(space, warehouse):
    room = read("genie", "get-space", space, "--include-serialized-space")
    if room["space_id"] != space or room["warehouse_id"] != warehouse:
        raise ValueError("Mauvaise cible")
    live = json.loads(room["serialized_space"])
    desired = json.loads((BUNDLE / "src/nba_history.geniespace.json").read_text())
    for doc in (live, desired):
        questions = doc["benchmarks"]["questions"]
        questions.sort(key=lambda q: q["id"])
        for q in questions:
            answer = q["answer"][0]
            answer["content"] = ["".join(answer["content"])]
    if live != desired:
        raise ValueError("Le contenu de Genie diffère de la version Git")
    ids = [q["id"] for q in live["benchmarks"]["questions"]]
    if len(ids) != 6 or len(set(ids)) != 6:
        raise ValueError("Six questions distinctes requises")
    return ids


def deploy(space, warehouse):
    cli("bundle", "validate", "-t", "nba", "--strict")
    summary = read("bundle", "summary", "-t", "nba")
    saved = cli("bundle", "plan", "-t", "nba", "-o", "json")
    action = check_plan(summary, json.loads(saved)["plan"], space, warehouse)
    print(f"Plan validé pour nba_history · {action}", flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        path.write_text(saved)
        cli("bundle", "deploy", "-t", "nba", "--plan", str(path), "--auto-approve")
    verify_live(space, warehouse)
    print("Déploiement terminé, contenu de l’espace vérifié.")


def report(message):
    print(message, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            print(message, file=out)


def evaluate(space, warehouse):
    ids = verify_live(space, warehouse)
    wh = read("warehouses", "get", warehouse)
    if not (
        wh["name"] == "nba-finals-2xs"
        and wh["state"] == "STOPPED"
        and wh["enable_serverless_compute"]
        and wh["cluster_size"] == "2X-Small"
        and wh["auto_stop_mins"] == 1
        and wh["max_num_clusters"] == 1
    ):
        raise ValueError("Warehouse actif ou configuration inattendue")
    start = time.monotonic()
    try:
        run = read(
            "genie",
            "genie-create-eval-run",
            space,
            "--json",
            json.dumps({"benchmark_question_ids": ids}),
        )
        while time.monotonic() - start < 600:
            result = read("genie", "genie-get-eval-run", space, run["eval_run_id"])
            status = result["eval_run_status"]
            if status not in ("RUNNING", "NOT_STARTED"):
                break
            time.sleep(10)
        else:
            raise TimeoutError("Évaluation inachevée après 10 minutes")
        score = result.get("num_correct", 0)
        report(f"Genie NBA · {status} · {score}/6 correctes · seuil 6/6")
        if (
            status != "DONE"
            or not (result.get("num_questions") == result.get("num_done") == score == 6)
            or result.get("num_needs_review", 0)
        ):
            raise RuntimeError("Vérifier la campagne dans Genie → Benchmark")
    finally:
        # CAN_USE uniquement. Le Warehouse s'arrête après une minute sans activité.
        while time.monotonic() - start < 780:
            if read("warehouses", "get", warehouse)["state"] == "STOPPED":
                report("Arrêt du SQL Warehouse confirmé.")
                break
            time.sleep(12)
        else:
            raise TimeoutError(
                "Arrêt non confirmé, vérifier le Warehouse immédiatement"
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["deploy", "evaluate"])
    args = parser.parse_args()
    task = deploy if args.command == "deploy" else evaluate
    task(os.environ["GENIE_SPACE_ID"], os.environ["BUNDLE_VAR_warehouse_id"])
