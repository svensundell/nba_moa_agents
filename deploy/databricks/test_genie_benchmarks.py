"""Contrôles du jeu de tests et de la mise à jour, sans accès au workspace."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from genie_benchmarks import CASES, TITLE, install, with_benchmarks
from history import definition


class TestGenieBenchmarks(unittest.TestCase):
    def test_questions_are_held_out(self):
        config = definition()
        ids = [case.native()["id"] for case in CASES]
        self.assertEqual(len(set(ids)), 6)
        self.assertEqual(len({case.question for case in CASES}), 6)
        self.assertEqual(CASES[0].sql, CASES[1].sql)
        for case in CASES:
            self.assertNotIn(case.question, json.dumps(config, ensure_ascii=False))
            self.assertTrue(case.sql.startswith("SELECT "))

    def test_preserve_manual_tests_and_instructions(self):
        config = definition()
        extra = {"id": "a" * 32, "question": ["Question historique"]}
        config["benchmarks"] = {"questions": [extra]}
        after = with_benchmarks(config)
        self.assertEqual(with_benchmarks(after), after)
        self.assertEqual(after["instructions"], config["instructions"])
        self.assertIn(extra, after["benchmarks"]["questions"])
        self.assertEqual(len(after["benchmarks"]["questions"]), 7)
        self.assertEqual(config["benchmarks"]["questions"], [extra])

    def test_api_can_return_questions_in_reverse_order(self):
        config = with_benchmarks(definition())
        config["benchmarks"]["questions"].reverse()
        self.assertEqual(with_benchmarks(config), config)

    def test_refuse_overwrite_and_wrong_table(self):
        config = with_benchmarks(definition())
        config["benchmarks"]["questions"][0]["answer"][0]["content"] = ["SELECT 42"]
        with self.assertRaises(ValueError):
            with_benchmarks(config)
        other = definition()
        other["data_sources"]["tables"][0]["identifier"] = "nba_live.player_points"
        with self.assertRaises(ValueError):
            with_benchmarks(other)

    @patch("genie_benchmarks.SPACE", "test-space")
    def test_install_checks_etag_and_never_starts_run(self):
        w = Mock()
        config = definition()
        updated = with_benchmarks(config)
        w.genie.get_space.side_effect = [
            SimpleNamespace(title=TITLE, etag="v1", serialized_space=json.dumps(c))
            for c in (config, updated, updated, updated)
        ]
        install(w)
        install(w)
        w.genie.update_space.assert_called_once_with(
            "test-space", etag="v1", serialized_space=json.dumps(updated)
        )
        w.genie.genie_create_eval_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
