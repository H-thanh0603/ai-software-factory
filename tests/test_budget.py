import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from budget import Budget, BudgetError


class BudgetTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "owner" / "ledger.db"
        self.budget = Budget(self.path)

    def test_defaults_and_immutable_owner_limits(self):
        self.assertEqual(self.budget.open_run("alpha"), {"run_id": "alpha", "max_calls": 2, "max_seconds": 600})
        reopened = Budget(self.path)
        self.assertEqual(reopened.open_run("alpha"), self.budget.open_run("alpha"))
        with self.assertRaisesRegex(BudgetError, "pinned"):
            reopened.open_run("alpha", max_calls=4)
        with self.assertRaisesRegex(BudgetError, "pinned"):
            reopened.open_run("alpha", max_seconds=599)
        self.assertEqual(reopened.open_run("other", 1, 10)["max_calls"], 1)

    def test_calls_count_even_when_only_elapsed_is_zero(self):
        self.budget.open_run("alpha", 2, 5)
        for attempt in ("builder", "reviewer"):
            pending = self.budget.reserve("alpha", attempt, 5)
            self.assertEqual((pending["status"], pending["elapsed_s"], pending["charged_s"]), ("running", None, 5))
            self.budget.complete("alpha", attempt, 0)
        with self.assertRaisesRegex(BudgetError, "call budget"):
            self.budget.reserve("alpha", "third", 1)
        self.assertEqual(self.budget.summary("alpha")["elapsed_seconds_used"], 0)

    def test_actual_elapsed_is_rounded_up_releasing_only_the_unused_reservation(self):
        self.budget.open_run("alpha", 3, 10)
        self.budget.reserve("alpha", "alpha", 7)
        with self.assertRaisesRegex(BudgetError, "time budget"):
            self.budget.reserve("alpha", "beta", 4)
        done = self.budget.complete("alpha", "alpha", "1.0001", outcome="failed")
        self.assertEqual((done["status"], done["charged_s"], done["outcome"]), ("completed", 1.001, "failed"))
        with self.assertRaisesRegex(BudgetError, "time budget"):
            self.budget.reserve("alpha", "beta", 9)
        self.budget.reserve("alpha", "beta", 8)
        self.assertEqual(self.budget.summary("alpha")["elapsed_seconds_remaining"], 0.999)

    def test_report_overrun_and_fail_closed_for_later_attempt(self):
        self.budget.open_run("alpha", 4, 10)
        self.budget.reserve("alpha", "builder", 10)
        self.budget.complete("alpha", "builder", 11.7, outcome="timed_out")
        with self.assertRaisesRegex(BudgetError, "time budget"):
            self.budget.reserve("alpha", "reviewer", 1)
        report = self.budget.summary("alpha")
        self.assertEqual((report["elapsed_seconds_used"], report["elapsed_seconds_remaining"]), (11.7, 0))

    def test_process_exit_before_completion_keeps_reservation_and_prevents_duplicate(self):
        self.budget.open_run("alpha", 3, 8)
        child = subprocess.run([
            sys.executable, "-c", "import os,sys; from budget import Budget; Budget(sys.argv[1]).reserve('alpha', 'builder', 8); os._exit(9)",
            str(self.path),
        ], cwd=Path(__file__).resolve().parents[1], check=False, timeout=10)
        self.assertEqual(child.returncode, 9)
        reopened = Budget(self.path)
        interrupted = reopened.summary("alpha")["attempts"][0]
        self.assertEqual(interrupted["status"], "running")
        self.assertEqual(interrupted["charged_s"], 8)
        self.assertIsNone(interrupted["measured_cost_usd"])
        for count in range(2):
            if count == 1:
                receipt = reopened.mark_unknown("alpha", "builder")
                self.assertEqual((receipt["status"], receipt["charged_s"]), ("unknown", 8))
                self.assertEqual(receipt, reopened.mark_unknown("alpha", "builder"))
            with self.assertRaisesRegex(BudgetError, "Duplicate attempt"):
                reopened.reserve("alpha", "builder", 8)
            with self.assertRaisesRegex(BudgetError, "time budget"):
                reopened.reserve("alpha", "reviewer", 1)
        with self.assertRaisesRegex(BudgetError, "terminal"):
            reopened.complete("alpha", "builder", 1, 0)

    def test_cost_unknown_differs_from_verified_zero(self):
        self.budget.open_run("alpha", 3, 60)
        self.assertIsNone(self.budget.summary("alpha")["known_cost_usd"])
        self.budget.reserve("alpha", "builder", 4)
        self.budget.complete("alpha", "builder", 0.5)
        self.assertIsNone(self.budget.summary("alpha")["known_cost_usd"])
        self.budget.reserve("alpha", "reviewer", 4)
        verified = self.budget.complete("alpha", "reviewer", 0.5, 0)
        self.assertEqual(verified["measured_cost_usd"], 0)
        self.assertEqual(self.budget.summary("alpha")["known_cost_usd"], 0)
        self.budget.reserve("alpha", "referee", 4)
        self.budget.complete("alpha", "referee", 0.5, "0.000312345")
        report = self.budget.summary("alpha")
        self.assertEqual(report["known_cost_usd"], 0.000312345)
        self.assertEqual(report["unmeasured_calls"], 1)
        self.assertFalse(report["cost_cap_enforced"])

    def test_completion_is_idempotent_only_for_the_same_observation(self):
        self.budget.open_run("alpha")
        self.budget.reserve("alpha", "builder", 50)
        complete = self.budget.complete("alpha", "builder", 21, "0.03", outcome="succeeded")
        self.assertEqual(complete, Budget(self.path).complete("alpha", "builder", 21, "0.03", outcome="succeeded"))
        with self.assertRaisesRegex(BudgetError, "terminal"):
            self.budget.complete("alpha", "builder", 21, 0, outcome="succeeded")
        with self.assertRaisesRegex(BudgetError, "terminal"):
            self.budget.mark_unknown("alpha", "builder")
        with self.assertRaisesRegex(BudgetError, "Duplicate"):
            self.budget.reserve("alpha", "builder", 50)

    def _concurrent(self, attempt_ids, seconds):
        gate = threading.Barrier(len(attempt_ids), timeout=5)

        def run(attempt_id):
            budget = Budget(self.path)
            gate.wait()
            try:
                budget.reserve("alpha", attempt_id, seconds)
                return "reserved"
            except BudgetError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=len(attempt_ids)) as pool:
            return list(pool.map(run, attempt_ids))

    def test_concurrency_serializes_time_and_call_reservations(self):
        self.budget.open_run("alpha", 10, 5)
        out = self._concurrent([f"worker-{i}" for i in range(6)], 3)
        self.assertEqual(out.count("reserved"), 1)
        self.assertEqual(sum("time budget" in x for x in out), 5)
        self.assertEqual(self.budget.summary("alpha")["elapsed_seconds_used"], 3)

    def test_concurrency_does_not_reserve_the_same_id_twice(self):
        self.budget.open_run("alpha", 2, 600)
        out = self._concurrent(["builder"] * 4, 1)
        self.assertEqual(out.count("reserved"), 1)
        self.assertEqual(sum("Duplicate attempt" in x for x in out), 3)
        out = self._concurrent(["reviewer", "other-reviewer"], 1)
        self.assertEqual(out.count("reserved"), 1)
        self.assertEqual(sum("call budget" in x for x in out), 1)

    def test_rejects_invalid_numbers_and_paths_before_dispatch(self):
        with self.assertRaises(BudgetError):
            Budget(":memory:")
        for limits in ((0, 4), (True, 4), (1, 1.5), (1, 86401)):
            with self.subTest(limits=limits), self.assertRaises(BudgetError):
                self.budget.open_run("run", *limits)
        self.budget.open_run("run")
        for ident in (None, "../../escape", "a" * 65, "x y", "x\ny"):
            with self.subTest(ident=ident), self.assertRaises(BudgetError):
                self.budget.reserve("run", ident, 1)
        with self.assertRaises(BudgetError):
            self.budget.reserve("run", "ok", False)
        self.budget.reserve("run", "ok", 3)
        for number in (-1, float("inf"), float("nan"), True):
            with self.subTest(number=number), self.assertRaises(BudgetError):
                self.budget.complete("run", "ok", number)
        for cost in (-1, float("nan"), "0.00000000001", "1e-9999999"):
            with self.subTest(cost=cost), self.assertRaises(BudgetError):
                self.budget.complete("run", "ok", 1, cost)
        self.assertEqual(self.budget.summary("run")["attempts"][0]["status"], "running")


if __name__ == "__main__":
    unittest.main()
