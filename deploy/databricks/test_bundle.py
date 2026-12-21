"""Vérifie que l'espace exporté contient bien les références testées en CI."""

import json
import unittest
from pathlib import Path

import yaml
from genie_benchmarks import with_benchmarks
from history import DESCRIPTION, TITLE, definition

BUNDLE = Path(__file__).parent / "bundle"


class TestGenieBundle(unittest.TestCase):
    def test_history_space(self):
        config = yaml.safe_load((BUNDLE / "databricks.yml").read_text())
        resources = config["resources"]
        self.assertEqual(list(resources), ["genie_spaces"])
        self.assertEqual(list(resources["genie_spaces"]), ["nba_history"])
        space = resources["genie_spaces"]["nba_history"]
        self.assertEqual(space["title"], TITLE)
        self.assertEqual(space["description"], DESCRIPTION)
        self.assertEqual(space["warehouse_id"], "${var.warehouse_id}")

        actual = json.loads((BUNDLE / space["file_path"]).read_text())
        expected = with_benchmarks(definition())
        # L'import initial attribue un UUID à la consigne de chaque nouvel espace.
        for doc in (actual, expected):
            doc["instructions"]["text_instructions"][0].pop("id")
        # La CLI découpe le SQL en lignes et l'API peut inverser l'ordre des questions.
        questions = actual["benchmarks"]["questions"]
        questions.sort(key=lambda q: q["id"])
        for question in questions:
            answer = question["answer"][0]
            answer["content"] = ["".join(answer["content"])]
        self.assertEqual(actual, expected)
