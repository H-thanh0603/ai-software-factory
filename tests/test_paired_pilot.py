import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from factory import git
from measure import compare
from pilot import oracle, paired


ANSWERS = {
    "shipping": "0 if n >= 699000 else 30000",
    "warranty": "1 if n <= 24 else 0",
    "restock": "1 if n < 5 else 0",
    "bulk": "20 if n >= 50 else (10 if n >= 10 else 0)",
    "deposit": "n // 5 if n >= 500000 else 0",
}


class PairedPilot(unittest.TestCase):
    def test_oracle_rejects_scope_escapes_without_execution(self):
        for key, expression in ANSWERS.items():
            self.assertEqual(oracle.evaluate_source(key, "def rule(n):\n    return "+expression),
                             {"ran": 9, "passed": True, "correct": 9})
        self.assertEqual(oracle.evaluate_source("shipping", "def rule(n):\n    return 0 if n > 699000 else 30000"),
                         {"ran": 9, "passed": False, "correct": 8})
        for source in ("raise RuntimeError('do not run')",
                       "def rule(n):\n    return 0 if n >= 0 else open('private')",
                       "import os\ndef rule(n):\n    return 0"):
            self.assertEqual(oracle.evaluate_source("shipping", source)["ran"], 0)

    def test_warranty_prompt_and_oracle_agree_on_two_comparisons(self):
        self.assertIn("nonnegative integer n", paired._spec("warranty"))
        self.assertIn("one or two operators per chain", paired._spec("warranty"))
        template = "def rule(n):\n    return 1 if {} else 0\n"
        for expr in ("0 <= n <= 24", "24 >= n >= 0", "n <= 24"):
            self.assertEqual(oracle.evaluate_source("warranty", template.format(expr)),
                             {"ran": 9, "passed": True, "correct": 9})
        self.assertEqual(oracle.evaluate_source("warranty", template.format("0 <= n < 24")),
                         {"ran": 9, "passed": False, "correct": 8})
        for disallowed in ("25 <= n <= open('private')", "0 <= n <= 24 < 25",
                           "0 <= n is 1", "0 <= (n == 0) <= 2"):
            with self.subTest(expr=disallowed):
                self.assertEqual(oracle.evaluate_source("warranty", template.format(disallowed)),
                                 {"ran": 0, "passed": False, "correct": 0})

    def test_elapsed_ms_accepts_only_bounded_plain_integers(self):
        for value in (0, 123, 1_800_000):
            with self.subTest(value=value):
                self.assertEqual(paired._elapsed_ms(value), value)
                self.assertIs(type(paired._elapsed_ms(value)), int)
        for value in (-1, 1_800_001, False, True, 1.0, "123", None, [], {}):
            with self.subTest(value=value):
                self.assertIsNone(paired._elapsed_ms(value))

    def test_full_ten_arm_fixture_includes_every_failed_case_and_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)/"state"
            prepared = paired.prepare(state, "demo-model", fixture=True)
            self.assertEqual(prepared["planned_arms"], 10)
            events = []

            def fake(provider, role, w, prompt, **kw):
                task = next(t for t in oracle.TASKS if t in Path(w).parts)
                events.append((task, role, kw["model"], kw["timeout_s"]))
                self.assertEqual(provider, "codex")
                self.assertIs(kw["confirm"], True)
                rev = git(w, "rev-parse", "HEAD")
                out = {"status": "completed_unverified", "revision_before": rev,
                       "usage_tokens": {"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1}}
                if role == "builder":
                    out["elapsed_ms"] = 123
                    expr = ANSWERS[task]
                    if "manual" in w.parts and task == "shipping":
                        expr = "0 if n > 699000 else 30000"
                    (w/"candidate.py").write_text("def rule(n):\n    return "+expr+"\n")
                else:
                    if task == "shipping":
                        out["elapsed_ms"] = "invalid"
                    out["review"] = {"head": rev, "verdict": "pass"}
                return out

            with self.assertRaises(paired.PilotError):
                paired.run_one(state, agent=fake, handoff=lambda _: True)
            with self.assertRaises(paired.PilotError):
                paired.export(state)
            self.assertEqual(events, [])
            observed = []
            for task, arm in paired._schedule():
                r = paired.run_one(state, confirmed=True, agent=fake, handoff=lambda head: len(head) == 40)
                diagnostics = json.loads((state/task/arm/"provider-diagnostics.json").read_text())
                self.assertEqual([(d["phase"], d["elapsed_ms"]) for d in diagnostics],
                                 [("build", 123), ("review", None)])
                observed.append(r)
                self.assertEqual((r["task"], r["cohort"]), (task, arm))
                with self.assertRaises(paired.PilotError):
                    paired.run_one(state, confirmed=True, agent=fake, handoff=lambda _: True)
                paired.record(state, "0.001")
            self.assertEqual(len(events), 20)
            self.assertEqual(observed[0]["checks_passed"], 8)
            self.assertEqual(observed[0]["status"], "not_accepted")
            self.assertTrue(all(r["evidence_kind"] == "fixture" for r in observed))
            self.assertEqual(sum(r["status"] == "accepted_local" for r in observed), 9)
            exp = paired.export(state)
            self.assertEqual(len(exp["runs"]), 10)
            self.assertEqual(exp["evidence_kind"], "fixture")
            self.assertNotIn("usage_tokens", json.dumps(exp))
            self.assertNotIn("elapsed_ms", json.dumps(exp))
            report = compare(exp)
            self.assertIsNone(report["cohorts"]["manual"]["cost"]["total_usd"])
            self.assertEqual(report["cohorts"]["manual"]["case_counts"]["passed"], 44)
            self.assertEqual(report["cohorts"]["factory"]["case_counts"]["passed"], 45)

    def test_mismatched_fixture_injection_and_drift_fail_before_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(paired, "source_revision", return_value="a"*40):
            state = Path(tmp)/"state"
            paired.prepare(state, "demo-model")
            with self.assertRaises(paired.PilotError):
                paired.run_one(state, confirmed=True, agent=lambda *a, **kw: self.fail("must not dispatch"))
            with patch.object(paired, "source_revision", return_value="b"*40), \
                 self.assertRaisesRegex(paired.PilotError, "checkout drifted"):
                paired.run_one(state, confirmed=True)
            (state/"shipping"/"verify.py").write_text("print('unsafe')")
            with patch.object(paired.sys.stdin, "isatty", return_value=True), self.assertRaises(paired.PilotError):
                paired.run_one(state, confirmed=True)
            self.assertFalse((state/"shipping"/"manual"/"started.json").exists())


if __name__ == "__main__":
    unittest.main()
