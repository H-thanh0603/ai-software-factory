import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import measure


def attempt(phase, cost, outcome="completed"):
    return {"phase": phase, "outcome": outcome, "cost_usd": cost}


def run(pair, cohort, accepted, *, active=30, wall=50, attempts=None, passed=None, executed=9):
    return {
        "pair_id": pair, "cohort": cohort, "task_sha256": "a" * 64,
        "base_commit": "c" * 40, "model": "codex/demo-v1", "evaluator_sha256": "b" * 64, "accepted": accepted,
        "checks_expected": 9, "checks_executed": executed,
        "checks_passed": (9 if accepted else 3) if passed is None else passed,
        "human_active_seconds": active, "wall_seconds": wall,
        "attempts": attempts if attempts is not None else [attempt("build", "0"),
                                                           attempt("review", "0")],
    }


def document(runs, label="fixture"):
    return {"schema_version": 1, "evidence_kind": label, "runs": runs}


class Measurement(unittest.TestCase):
    def test_all_attempts_count_and_active_time_is_not_wall_time(self):
        runs = [
            run("first", "manual", True, active=45, wall=55,
                attempts=[attempt("build", "0.4"), attempt("review", "0.2")]),
            run("first", "factory", True, active=8, wall=45,
                attempts=[attempt("build", "0.1"), attempt("review", "0.2", "failed"),
                          attempt("rework", "0.3"), attempt("review", "0.1")]),
            run("second", "manual", True, active=44, wall=49,
                attempts=[attempt("build", "0.4"), attempt("review", "0.2")]),
            run("second", "factory", False, active=7, wall=70, passed=0, executed=0,
                attempts=[attempt("build", "0.3", "blocked")]),
        ]
        report = measure.compare(document(runs))
        manual, factory = [report["cohorts"][cohort] for cohort in ("manual", "factory")]
        self.assertEqual(report["matched_pairs"], 2)
        self.assertEqual(manual["cost"]["usd_per_accepted_run"], "0.6")
        self.assertEqual(factory["cost"]["usd_per_accepted_run"], "1")
        self.assertEqual(factory["cost"]["attempts_by_outcome"],
                         {"blocked": 1, "completed": 3, "failed": 1})
        self.assertEqual(factory["cost"]["attempts_by_phase"], {"build": 2, "review": 2, "rework": 1})
        self.assertEqual(factory["case_counts"], {"expected": 18, "executed": 9, "passed": 9,
                                                  "executed_not_passed": 0, "not_executed": 9})
        self.assertEqual(report["factory_minus_manual"], {
            "accepted_runs": -1, "checks_passed": -9, "human_active_seconds_total": -74,
            "wall_seconds_total": 11, "usd_per_accepted_run": "0.4"})

    def test_unknown_cost_attached_to_failure_blocks_attribution(self):
        m = run("a", "manual", True)
        f = run("a", "factory", True, attempts=[attempt("build", 0),
                attempt("review", None, "failed"), attempt("rework", 0), attempt("review", 0)])
        out = measure.compare(document([m, f]))
        m_cost, f_cost = [out["cohorts"][side]["cost"] for side in ("manual", "factory")]
        self.assertEqual(m_cost["total_usd"], "0")
        self.assertTrue(m_cost["complete"])
        self.assertFalse(f_cost["complete"])
        self.assertEqual(m_cost["usd_per_accepted_run"], "0")
        self.assertIsNone(f_cost["total_usd"])
        self.assertIsNone(f_cost["usd_per_accepted_run"])
        self.assertEqual(f_cost["known_cost_usd_subtotal"], "0")
        self.assertEqual(f_cost["unknown_cost_attempts"], 1)
        self.assertIsNone(out["factory_minus_manual"]["usd_per_accepted_run"])

    def test_zero_accepted_is_not_zero_cost_per_accepted(self):
        f = run("a", "factory", False, attempts=[attempt("build", "0.25", "failed")])
        out = measure.compare(document([run("a", "manual", True), f]))
        cost = out["cohorts"]["factory"]["cost"]
        self.assertEqual(cost["total_usd"], "0.25")
        self.assertIsNone(cost["usd_per_accepted_run"])

    def test_incomplete_duplicate_or_unfair_pairs_fail_closed(self):
        m, f = run("a", "manual", True), run("a", "factory", True)
        for other in [f | {"pair_id": "b"}, m, f | {"model": "another/model"},
                      f | {"task_sha256": "d" * 64}, f | {"evaluator_sha256": "e" * 64},
                      f | {"base_commit": "e" * 40},
                      f | {"checks_expected": 10, "accepted": False}]:
            with self.assertRaises(measure.MeasureError):
                measure.compare(document([m, other]))
        with self.assertRaises(measure.MeasureError):
            measure.compare(document([m]))

    def test_invalid_unreconciled_receipts_fail_closed(self):
        m, f = run("a", "manual", True), run("a", "factory", True)
        for changes in [{"human_active_seconds": 51}, {"wall_seconds": float("nan")},
                        {"checks_passed": 8}, {"checks_executed": 1}, {"checks_expected": True},
                        {"base_commit": "abbrev"},
                        {"attempts": []}, {"attempts": [attempt("build", False)]},
                        {"attempts": [attempt("build", "1e-12")]},
                        {"attempts": [attempt("build", "9e999999999999999999")]},
                        {"attempts": [attempt("build", "0")]},
                        {"attempts": [attempt("build", 0), {"phase": "review", "outcome": "completed"}]}]:
            with self.subTest(changes=changes), self.assertRaises(measure.MeasureError):
                measure.compare(document([m, f | changes]))

    def test_fixture_and_local_cannot_masquerade_as_live(self):
        runs = [run("a", "manual", True), run("a", "factory", True)]
        for label in ("fixture", "local"):
            with self.assertRaises(measure.MeasureError):
                measure.compare(document(runs, label), require_live=True)
            self.assertTrue(measure.compare(document(runs, label))["non_live_cannot_support_live_roi"])
        live = measure.compare(document(runs, "live"), require_live=True)
        self.assertTrue(live["evidence_operator_reported"])
        self.assertIn("not a general ROI claim", live["comparison_scope"])

    def test_cli_json_and_duplicate_fields(self):
        doc = document([run("a", "manual", True), run("a", "factory", True)])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipts.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            argv = [sys.executable, str(Path(measure.__file__)), str(path)]
            ok = subprocess.run(argv, text=True, capture_output=True, timeout=5)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(json.loads(ok.stdout)["matched_pairs"], 1)
            blocked = subprocess.run([*argv, "--require-live"], text=True, capture_output=True, timeout=5)
            self.assertEqual(blocked.returncode, 2)
            self.assertIn("live ROI", blocked.stderr)
            self.assertFalse(blocked.stdout)
            path.write_text('{"schema_version":1,' + path.read_text()[1:], encoding="utf-8")
            duplicate = subprocess.run(argv, text=True, capture_output=True, timeout=5)
            self.assertEqual(duplicate.returncode, 2)
            self.assertIn("Duplicate JSON", duplicate.stderr)


if __name__ == "__main__":
    unittest.main()
