"""Contrôles hors ligne avant d'accorder une identité au job de publication."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import yaml

from check_brief import REQUEST, SCORE, check

sys.path.insert(0, str(Path(__file__).parent / "databricks/brief"))
import release


class Delivery(unittest.TestCase):
    def test_existing_apps_only(self):
        plan = {
            f"resources.apps.{k}": {"action": "skip", "remote_state": {"name": n}}
            for k, n in release.APPS.items()
        }
        release.guard(plan)
        for action in ("create", "delete", "update", "recreate"):
            plan["resources.apps.finals"]["action"] = action
            with self.assertRaises(ValueError):
                release.guard(plan)
        with self.assertRaises(ValueError):
            release.guard({})

    def test_separate_apps(self):
        with TemporaryDirectory() as tmp:
            dst = Path(tmp)
            release.package(dst, dict.fromkeys(release.CONFIG, "test"))
            env = yaml.safe_load((dst / "finals/app.yaml").read_text())["env"]
            self.assertIn({"name": "NBA_INTERNAL", "valueFrom": "nba-internal"}, env)
            self.assertTrue((dst / "sports/sports_sources.py").exists())
            self.assertTrue((dst / "finals/nba/sports.py").exists())
            self.assertFalse((dst / "sports/nba").exists())
            self.assertFalse(list(dst.rglob(".env")))

    def test_contract(self):
        calls = [
            {"tool": "nba___" + r, "status": "ok"}
            for r in "schedule scores news stats injuries social".split()
        ]
        result = dict(
            status="verified",
            request=REQUEST,
            calls=calls,
            margin=12,
            totals=SCORE,
            scores=SCORE,
        )
        check(dict(result, toolbox="nba-scores v2", review="OK"), "foundry")
        with self.assertRaises(ValueError):
            check(dict(result, toolbox="nba-scores v2", review="NON"), "foundry")
        g = dict(
            rows=25, batch="sample", sql="SELECT ...", totals=SCORE, transport="mcp"
        )
        result["calls"] = [
            dict(c, tool=c["tool"].replace("nba___", "get_")) for c in calls
        ]
        check(dict(result, genie=g, mlflow_trace="example"), "databricks")
        with self.assertRaises(ValueError):
            check(
                dict(result, genie=dict(g, rows=24), mlflow_trace="example"),
                "databricks",
            )


if __name__ == "__main__":
    unittest.main()
