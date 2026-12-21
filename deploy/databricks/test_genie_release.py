import os
import unittest
from unittest.mock import patch

from genie_release import RESOURCE, check_plan, evaluate, verify_live


class TestDeployment(unittest.TestCase):
    def setUp(self):
        self.summary = {
            "resources": {
                "genie_spaces": {"nba_history": {"id": "space", "warehouse_id": "wh"}}
            }
        }
        self.item = {
            "action": "update",
            "remote_state": {"warehouse_id": "wh", "etag": "current"},
            "changes": {"etag": {"old": "current", "action": "skip"}},
        }

    def check(self):
        return check_plan(self.summary, {RESOURCE: self.item}, "space", "wh")

    def test_only_update_or_skip(self):
        for action in ("update", "skip"):
            self.item["action"] = action
            self.assertEqual(self.check(), action)
        for action in ("delete", "create", "recreate"):
            self.item["action"] = action
            with self.assertRaises(ValueError):
                self.check()

    def test_reject_drift_and_wrong_target(self):
        self.item["remote_state"]["etag"] = "new"
        with self.assertRaises(ValueError):
            self.check()
        self.item["remote_state"]["etag"] = "current"
        self.summary["resources"]["genie_spaces"]["nba_history"]["id"] = "other"
        with self.assertRaises(ValueError):
            self.check()

    def test_extra_resource(self):
        with self.assertRaises(ValueError):
            check_plan(self.summary, {RESOURCE: self.item, "other": {}}, "space", "wh")

    @patch("genie_release.read")
    def test_no_remote_run_if_wrong_warehouse(self, read):
        read.return_value = {"space_id": "space", "warehouse_id": "other"}
        with self.assertRaises(ValueError):
            verify_live("space", "wh")
        read.assert_called_once()

    @patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""})
    @patch("genie_release.report")
    @patch("genie_release.verify_live", return_value=list("abcdef"))
    @patch("genie_release.read")
    def test_score_and_shutdown(self, read, live, report):
        wh = {
            "name": "nba-finals-2xs",
            "state": "STOPPED",
            "enable_serverless_compute": True,
            "cluster_size": "2X-Small",
            "auto_stop_mins": 1,
            "max_num_clusters": 1,
        }
        for score in [6, 5]:
            read.side_effect = [
                wh,
                {"eval_run_id": "run"},
                {
                    "eval_run_status": "DONE",
                    "num_questions": 6,
                    "num_done": 6,
                    "num_correct": score,
                },
                wh,
            ]
            if score == 6:
                evaluate("space", "wh")
            else:
                with self.assertRaises(RuntimeError):
                    evaluate("space", "wh")
            report.assert_called_with("Arrêt du SQL Warehouse confirmé.")
            self.assertEqual(read.call_count, 4)
            read.reset_mock()
