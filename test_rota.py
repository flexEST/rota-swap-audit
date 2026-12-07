import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from rota_swap_audit import audit

BASE = Path(__file__).resolve().parent


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.plan = json.loads((BASE / "examples" / "weekend.json").read_text())

    def test_blackout_rejects_and_handoffs_visible(self):
        report = audit(self.plan)
        self.assertFalse(report["ok"])
        self.assertEqual(report["baseline_issues"], [])
        self.assertEqual([x["code"] for x in report["proposed_issues"]], ["blackout"])
        self.assertEqual(report["proposed_issues"][0]["end"], "2026-12-12T20:00:00Z")
        self.assertEqual(report["changed_handoffs"][0]["before"], ["Ari", "Bo"])
        self.assertEqual(report["changed_handoffs"][0]["after"], ["Bo", "Ari"])

    def test_accepts_blackout_at_exclusive_boundary(self):
        self.plan["blackouts"][0]["start"] = "2026-12-13T00:00Z"
        self.plan["blackouts"][0]["end"] = "2026-12-13T06:00Z"
        report = audit(self.plan)
        self.assertTrue(report["ok"])
        self.assertEqual(len(report["changed_assignments"]), 2)

    def test_cross_service_double_booking(self):
        self.plan["blackouts"] = []
        self.plan["slots"][2]["assignee"] = "Bo"
        report = audit(self.plan)
        doubled = [x for x in report["proposed_issues"] if x["code"] == "assignment_overlap"]
        self.assertEqual([(i["first"], i["next"]) for i in doubled], [("checkout-am", "payments-am")])

    def test_minimum_rest_does_not_round_up(self):
        self.plan["blackouts"] = []
        self.plan["coverage"][1]["end"] = "2026-12-12T13:59:59Z"
        self.plan["slots"][3].update(end="2026-12-12T13:59:59Z", assignee="Ari")
        self.plan["coverage"].append(dict(service="search", start="2026-12-12T15:59:58Z",
                                          end="2026-12-12T17:00Z"))
        self.plan["slots"].append(dict(id="search", service="search", assignee="Ari",
                                       start="2026-12-12T15:59:58Z", end="2026-12-12T17:00Z"))
        report = audit(self.plan)
        short = [x for x in report["baseline_issues"] if x["code"] == "minimum_rest"]
        self.assertEqual([x["gap_seconds"] for x in short], [0, 7199])

    def test_gap_measured_in_utc(self):
        self.plan["slots"][2]["end"] = "2026-12-12T15:59+04:00"
        report = audit(self.plan)
        gap = next(x for x in report["proposed_issues"] if x["code"] == "coverage_gap")
        self.assertEqual((gap["start"], gap["end"]), ("2026-12-12T11:59:00Z", "2026-12-12T12:00:00Z"))

    def test_coverage_overlap_even_with_different_owners(self):
        self.plan["slots"][2]["end"] = "2026-12-12T16:01+04:00"
        report = audit(self.plan)
        self.assertIn("coverage_overlap", [x["code"] for x in report["proposed_issues"]])

    def test_swap_reuse_rejected(self):
        self.plan["swaps"].append(dict(left="checkout-am", right="payments-am"))
        with self.assertRaisesRegex(ValueError, "at most once"):
            audit(self.plan)

    def test_naive_datetime_rejected(self):
        self.plan["slots"][0]["start"] = "2026-12-12T00:00"
        with self.assertRaisesRegex(ValueError, "explicit UTC offset"):
            audit(self.plan)

    def test_removed_handoff(self):
        self.plan["slots"][0]["assignee"] = "Cel"
        self.plan["swaps"] = [dict(left="checkout-pm", right="payments-am")]
        self.plan["minimum_rest_minutes"] = 0
        report = audit(self.plan)
        changed = next(x for x in report["changed_handoffs"] if x["service"] == "checkout")
        self.assertEqual(changed["before"], ["Cel", "Bo"])
        self.assertIsNone(changed["after"])

    def cli(self, path):
        return subprocess.run([sys.executable, str(BASE / "rota_swap_audit.py"), str(path)],
                              capture_output=True, text=True, check=False)

    def test_cli_returns_policy_failure(self):
        result = self.cli(BASE / "examples" / "weekend.json")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(json.loads(result.stdout)["ok"])

    def test_cli_rejects_duplicate_json_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dupe.json"
            path.write_text('{"slots":[],"slots":[]}', encoding="utf-8")
            result = self.cli(path)
        self.assertEqual(result.returncode, 2)
        self.assertIn("duplicate JSON field", result.stderr)


if __name__ == "__main__":
    unittest.main()
