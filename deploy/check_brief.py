"""Contrat du test en ligne. Ces valeurs attendues ne sont jamais livrées aux agents."""

REQUEST = {"mode": "sports", "day": "2025-06-22", "team": "OKC"}
SCORE = {"IND": 91, "OKC": 103}


def check(result, cloud):
    calls = result.get("calls", [])
    prefix = {"databricks": "get_", "foundry": "nba___"}[cloud]
    tools = {c["tool"].removeprefix(prefix) for c in calls if c["status"] == "ok"}
    if (
        result.get("request") != REQUEST
        or result.get("status") != "verified"
        or result.get("scores") != SCORE
        or result.get("totals") != SCORE
        or result.get("margin") != 12
        or len(calls) != 6
        or tools != {"schedule", "scores", "stats", "news", "injuries", "social"}
    ):
        raise ValueError(f"Brief incomplet. Outils réussis {sorted(tools)}")
    if cloud == "databricks":
        g = result["genie"]
        if not (
            g["rows"] == 25
            and g["batch"]
            and g["sql"]
            and g["transport"] == "mcp"
            and g["totals"] == SCORE
            and result["mlflow_trace"]
        ):
            raise ValueError("Contrôle Genie ou MLflow incomplet")
        print("Genie MCP · 25 lignes · lot, SQL et identifiant de trace MLflow reçus")
    elif (
        cloud != "foundry"
        or result.get("review") != "OK"
        or result.get("toolbox") != "nba-scores v2"
    ):
        raise ValueError("Contrôle Foundry incomplet")
    else:
        print("Toolbox v2 · relecture OK")
    print("6 appels MCP réussis · Oklahoma City 103 – Indiana 91 · écart 12")
