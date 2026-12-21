"""Benchmarks natifs de l'espace historique. Contrôle local par défaut, sans calcul Azure."""

import argparse
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from history import COLUMNS, TABLE, TITLE, load

SPACE = os.getenv("GENIE_SPACE_ID")
# Garder les identifiants des six questions existantes à chaque déploiement.
QUESTION_IDS = {
    "league": "003402ef7eec58aa83e309b88448e43b",
    "rephrase": "234cea8adb845d25b52834c9bdc1118d",
    "away": "ff64a70816a35de9b7831ff9b01f1164",
    "margin": "96a35a9cea0d5c0a87b299504c088186",
    "ranking": "37c58099fb7c58789678ee03bc41ff52",
    "calendar": "1488fe047bbc5054adc6ab79ce3e816b",
}
LEAGUE = f"""SELECT COUNT(DISTINCT game_id) AS matchs
FROM {TABLE}
WHERE season = 2014 AND NOT playoffs"""


@dataclass(frozen=True)
class Case:
    key: str
    question: str
    sql: str
    expected: list[tuple]

    def native(self):
        return {
            "id": QUESTION_IDS[self.key],
            "question": [self.question],
            "answer": [{"format": "SQL", "content": [self.sql]}],
        }


CASES = [
    Case(
        "league",
        "Combien de matchs de saison régulière ont été joués en NBA en 2013-2014 ?",
        LEAGUE,
        [(1230,)],
    ),
    Case(
        "rephrase",
        "Sur toute la ligue, quel est le nombre de rencontres disputées sur la saison 2013-14, hors playoffs ?",
        LEAGUE,
        [(1230,)],
    ),
    Case(
        "away",
        "Quel est le bilan des Chicago Bulls à l’extérieur en saison régulière 1995-96 ? Donne les victoires et les défaites.",
        f"""SELECT SUM(CASE WHEN points > opponent_points THEN 1 ELSE 0 END) AS victoires,
       SUM(CASE WHEN points < opponent_points THEN 1 ELSE 0 END) AS defaites
FROM {TABLE}
WHERE season = 1996 AND NOT playoffs AND team = 'CHI' AND venue = 'A'""",
        [(33, 8)],
    ),
    Case(
        "margin",
        "En playoffs 2014 face aux Spurs, quel était l’écart moyen de points du Miami Heat, du point de vue de Miami ? Donne la marge signée.",
        f"""SELECT AVG(points - opponent_points) AS marge
FROM {TABLE}
WHERE season = 2014 AND playoffs AND team = 'MIA' AND opponent = 'SAS'""",
        [(-14.0,)],
    ),
    Case(
        "ranking",
        "En saison régulière 2007-08, quelles sont les trois équipes avec la meilleure marge moyenne à domicile ? Donne le code et la marge signée à deux décimales, par ordre décroissant.",
        f"""SELECT team, ROUND(AVG(points - opponent_points), 2) AS marge
FROM {TABLE}
WHERE season = 2008 AND NOT playoffs AND venue = 'H'
GROUP BY team
ORDER BY AVG(points - opponent_points) DESC, team
LIMIT 3""",
        [("UTA", 14.34), ("BOS", 12.49), ("DET", 11.59)],
    ),
    Case(
        "calendar",
        "Combien de matchs le Thunder (OKC) a-t-il joués pendant l’année civile 2012, saison régulière et playoffs compris ?",
        f"""SELECT COUNT(*) AS matchs
FROM {TABLE}
WHERE team = 'OKC' AND game_date >= '2012-01-01' AND game_date < '2013-01-01'""",
        [(111,)],
    ),
]


def validate(path):
    rows = load(path)  # Vérifie aussi les deux perspectives de chaque match.
    db = sqlite3.connect(":memory:")
    try:
        db.execute(f"CREATE TABLE team_games ({','.join(COLUMNS)})")
        db.executemany("INSERT INTO team_games VALUES (?,?,?,?,?,?,?,?,?)", rows)
        for case in CASES:
            result = db.execute(case.sql.replace(TABLE, "team_games")).fetchall()
            if result != case.expected:
                raise ValueError(f"{case.key} : référence inattendue {result}")
            print(case.key, result)
    finally:
        db.close()


def with_benchmarks(config):
    if config["version"] != 2 or [t["identifier"] for t in config["data_sources"]["tables"]] != [
        TABLE
    ]:
        raise ValueError("Source Genie inattendue")
    benchmarks = config.get("benchmarks", {})
    questions = list(benchmarks.get("questions", []))
    by_id = {q["id"]: q for q in questions}
    if len(questions) != len(by_id):
        raise ValueError("Identifiants de benchmark en double")
    for case in CASES:
        item = case.native()
        existing = by_id.get(item["id"])
        if existing:
            if (
                existing["question"] != item["question"]
                or len(existing["answer"]) != 1
                or existing["answer"][0]["format"] != "SQL"
                or "".join(existing["answer"][0]["content"]) != case.sql
            ):
                raise ValueError(f"Benchmark modifié dans le portail : {case.key}")
            continue
        if any(q["question"] == item["question"] for q in questions):
            raise ValueError(f"Benchmark déjà présent sous un autre identifiant : {case.key}")
        questions.append(item)
    # L'API peut restituer les identifiants en ordre inverse après l'écriture.
    if len(questions) == len(by_id):
        return config
    return {
        **config,
        "benchmarks": {**benchmarks, "questions": sorted(questions, key=lambda x: x["id"])},
    }


def install(w):
    if not SPACE:
        raise ValueError("Définir GENIE_SPACE_ID pour modifier un espace")
    space = w.genie.get_space(SPACE, include_serialized_space=True)
    if space.title != TITLE or not space.etag:
        raise ValueError("Espace ou version inattendus")
    old = json.loads(space.serialized_space)
    new = with_benchmarks(old)
    if old != new:
        w.genie.update_space(SPACE, etag=space.etag, serialized_space=json.dumps(new))
    current = json.loads(w.genie.get_space(SPACE, include_serialized_space=True).serialized_space)
    if with_benchmarks(current) != current or any(
        current[k] != old[k] for k in old if k != "benchmarks"
    ):
        raise ValueError("Vérifier la configuration dans Genie avant de lancer les tests")
    print("Questions vérifiées dans l’espace, sans lancement du benchmark.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("csv", type=Path)
    parser.add_argument(
        "--install", action="store_true", help="Ajoute les six questions à l’espace privé"
    )
    args = parser.parse_args()
    validate(args.csv)
    if args.install:
        from databricks.sdk import WorkspaceClient

        install(WorkspaceClient())
