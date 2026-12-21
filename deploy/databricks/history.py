"""Espace privé indépendant du brief. Le fichier public reste sur le poste pendant l'import."""

import argparse
import csv
import hashlib
import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from databricks.sdk import WorkspaceClient
from databricks.sdk.service import sql

SOURCE = "https://github.com/fivethirtyeight/data/tree/master/nba-elo"
DIGEST = "d46ed3540ee8d9eca31b3e94cc8c777e0be5156173d814ebf65b8195e8d616bc"
CATALOG = "nba_dbx_7c7104581e"
TABLE = CATALOG + ".nba_history.team_games"
TITLE = "NBA · 25 saisons en questions"
DESCRIPTION = (
    "Résultats NBA de 1990–91 à 2014–15. Une ligne par équipe et par match. "
    "Source FiveThirtyEight, Historical NBA Elo (Basketball Reference), CC BY 4.0. "
    "Saisons filtrées et colonnes adaptées. " + SOURCE
)
COLUMNS = {
    "game_id": (
        "STRING",
        "Identifiant du match chez FiveThirtyEight, commun aux deux équipes.",
    ),
    "season": ("INT", "Année de fin de saison. 1996 correspond à 1995–96."),
    "game_date": ("DATE", "Date du match."),
    "playoffs": ("BOOLEAN", "TRUE pour les playoffs, FALSE pour la saison régulière."),
    "team": ("STRING", "Code de l’équipe à cette date, par exemple CHI, GSW ou OKC."),
    "opponent": ("STRING", "Code de l’adversaire à cette date."),
    "venue": ("STRING", "H à domicile, A à l’extérieur, N sur terrain neutre."),
    "points": ("INT", "Points marqués par team."),
    "opponent_points": ("INT", "Points encaissés par team."),
}
QUESTIONS = [
    "Quelles équipes ont gagné le plus de matchs en saison régulière en 1995–96 ? Donne le top 5.",
    "En playoffs 2012, quel était le bilan du Thunder (OKC) par adversaire ?",
    "Quelle équipe a eu le meilleur écart moyen de points à l’extérieur en saison régulière 2014–15 ?",
]
EXAMPLES = [
    (
        "Combien de rencontres en playoffs 2015 ?",
        f"SELECT COUNT(DISTINCT game_id) AS matchs FROM {TABLE} WHERE season=2015 AND playoffs",
    ),
    (
        "Quel est le bilan des Bulls (CHI) en saison régulière 1997 ?",
        (
            f"SELECT COUNT_IF(points > opponent_points) AS victoires, "
            f"COUNT_IF(points < opponent_points) AS defaites FROM {TABLE} "
            "WHERE season=1997 AND NOT playoffs AND team='CHI'"
        ),
    ),
]
RULES = (
    "Réponds en français. Données par équipe, sans statistiques individuelles, de la saison "
    "1990–91 à 2014–15 uniquement. Une saison se termine en season. 2012 signifie la saison "
    "2011–12, sauf demande explicite d’année civile. Précise la phase. Par défaut utilise la "
    "saison régulière (NOT playoffs). Chaque match a deux lignes. Compte les matchs de la ligue "
    "avec COUNT(DISTINCT game_id), ceux d’une équipe avec COUNT(*) filtré sur team. "
    "Victoire si points > opponent_points. Écart signé = points - opponent_points. "
    "Respecte les codes historiques. Seattle SEA et Oklahoma City OKC sont distincts. "
    "Chicago Bulls CHI, Golden State Warriors GSW, Indiana Pacers IND, San Antonio Spurs SAS, "
    "Miami Heat MIA, Lakers LAL, Boston Celtics BOS. Signale les demandes hors périmètre."
)


def load(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != DIGEST:
        raise ValueError("Version du fichier nbaallelo.csv à vérifier")
    rows = {}
    with path.open(newline="") as stream:
        for x in csv.DictReader(stream):
            season = int(x["year_id"])
            if x["lg_id"] != "NBA" or not 1991 <= season <= 2015:
                continue
            game, team = x["game_id"], x["team_id"]
            day = datetime.strptime(x["date_game"], "%m/%d/%Y").date().isoformat()  # noqa: DTZ007 - date civile du match
            if (game, team) in rows or x["game_location"] not in ("A", "H", "N"):
                raise ValueError("Équipe en double ou terrain inconnu")
            rows[game, team] = [
                game,
                season,
                day,
                x["is_playoffs"] == "1",
                team,
                x["opp_id"],
                x["game_location"],
                int(x["pts"]),
                int(x["opp_pts"]),
            ]
    if len(rows) != 62034 or len({game for game, _ in rows}) != 31017:
        raise ValueError("Historique incomplet")
    for row in rows.values():
        other = rows[row[0], row[5]]
        if other[:4] != row[:4] or other[5] != row[4] or other[7:] != row[7:][::-1]:
            raise ValueError("Feuilles incompatibles")
    return list(rows.values())


def definition():
    return {
        "version": 2,
        "config": {
            "sample_questions": [
                {"id": f"{i:032x}", "question": [q]} for i, q in enumerate(QUESTIONS, 1)
            ]
        },
        "data_sources": {
            "tables": [{"identifier": TABLE, "description": [DESCRIPTION]}]
        },
        "instructions": {
            "text_instructions": [{"id": uuid4().hex, "content": [RULES]}],
            "example_question_sqls": [
                {"id": f"{i:032x}", "question": [q], "sql": [s]}
                for i, (q, s) in enumerate(EXAMPLES, 100)
            ],
        },
    }


def publish(w, rows):
    (wh,) = [h for h in w.warehouses.list() if h.name == "nba-finals-2xs"]
    if (
        wh.cluster_size != "2X-Small"
        or wh.auto_stop_mins != 1
        or wh.max_num_clusters != 1
    ):
        raise ValueError("Configuration de calcul inattendue")
    if w.catalogs.get(CATALOG).name != CATALOG:
        raise ValueError("Catalogue inattendu")

    def execute(statement, data=None):
        params = (
            []
            if data is None
            else [
                sql.StatementParameterListItem(
                    name="data", value=json.dumps(data, separators=(",", ":"))
                )
            ]
        )
        x = w.statement_execution.execute_statement(
            warehouse_id=wh.id,
            statement=statement,
            parameters=params,
            wait_timeout="50s",
            on_wait_timeout=sql.ExecuteStatementRequestOnWaitTimeout.CANCEL,
        )
        if x.status.state.value != "SUCCEEDED":
            raise RuntimeError(str(x.status.error)[:450])
        return x.result.data_array if x.result else None

    execute(f"CREATE SCHEMA IF NOT EXISTS {CATALOG}.nba_history")
    cols = ", ".join(
        f"{n} {typ} NOT NULL COMMENT '{desc}'" for n, (typ, desc) in COLUMNS.items()
    )
    execute(
        f"CREATE TABLE IF NOT EXISTS {TABLE} ({cols}) USING DELTA COMMENT '{DESCRIPTION}'"
    )
    if w.tables.get(TABLE).comment != DESCRIPTION:
        raise ValueError("Table déjà utilisée")
    projection = ", ".join(
        f"CAST(r[{i}] AS {t}) AS {n}" for i, (n, (t, _)) in enumerate(COLUMNS.items())
    )
    # Un lot est rejouable sans doubler une équipe ou remplacer une ligne existante.
    for i in range(0, len(rows), 8000):
        execute(
            f"""MERGE INTO {TABLE} AS t USING (
          SELECT {projection} FROM (SELECT explode(from_json(:data, 'ARRAY<ARRAY<STRING>>')) AS r)
        ) AS s ON t.game_id=s.game_id AND t.team=s.team
        WHEN NOT MATCHED THEN INSERT *""",
            rows[i : i + 8000],
        )
        print("Équipes-matchs", min(i + 8000, len(rows)), flush=True)
    stats = execute(f"""SELECT COUNT(*), COUNT(DISTINCT game_id), COUNT(DISTINCT season),
                         SUM(points), SUM(opponent_points), COUNT_IF(playoffs) FROM {TABLE}""")
    if list(map(int, stats[0])) != [
        62034,
        31017,
        25,
        *[sum(r[i] for r in rows) for i in (7, 8, 3)],
    ]:
        raise ValueError("Historique incomplet après insertion")
    print("Contrôle", stats, flush=True)
    spaces = [s for s in w.genie.list_spaces().spaces if s.title == TITLE]
    if not spaces:
        room = w.genie.create_space(
            warehouse_id=wh.id,
            title=TITLE,
            description=DESCRIPTION,
            serialized_space=json.dumps(definition()),
        )
    else:
        (room,) = spaces
    print(room.space_id, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("csv", type=Path)
    parser.add_argument(
        "--publish", action="store_true", help="Utilise le SQL Warehouse"
    )
    args = parser.parse_args()
    records = load(args.csv)
    print(len(records), "lignes validées", flush=True)
    if args.publish:
        publish(WorkspaceClient(), records)
