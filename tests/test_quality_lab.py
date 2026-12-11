import contextlib
import io
import json
import unittest
from unittest.mock import patch

from quality_lab import CASES, ORACLE, latency_summary, main, measure


class QualityLabTests(unittest.TestCase):
    def test_actual_factory_checks_and_decision_fences(self):
        result = measure(1)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["evidence_kind"], "offline_factory_benchmark")
        self.assertEqual(result["cases_total"], 6)
        self.assertEqual(result["cases_matched"], 6)
        self.assertEqual(result["provider_calls"], 0)
        self.assertEqual(len(result["fixture_sha256"]), 64)
        self.assertEqual(result["latency_ms"]["samples"], 6)
        self.assertGreater(result["latency_ms"]["p50"], 0)
        observed = {row["id"]:row for row in result["cases"]}
        for name, expected in CASES:
            sample, = observed[name]["samples"]
            self.assertEqual(sample["observed"], expected)
            self.assertEqual(sample["head"], sample["proof_head"])
            self.assertEqual(sample["tests_run"], 0 if name == "empty_suite" else len(ORACLE))
        self.assertNotEqual(observed["stale_revision"]["samples"][0]["head"],
                            observed["stale_revision"]["samples"][0]["newer_head"])

    def test_nearest_rank_and_validation(self):
        result = latency_summary([3, 1, 10, 5, 2])
        self.assertEqual(result, {"samples": 5, "p50": 3, "p95": 10, "min": 1, "max": 10})
        for invalid in (False, 0, 31, 1.1):
            with self.assertRaises(ValueError):
                measure(invalid)

    def test_cli_nonzero_on_a_wrong_gate_decision(self):
        stream = io.StringIO()
        with patch("quality_lab.measure", return_value={"ok": False}), contextlib.redirect_stdout(stream):
            self.assertEqual(main(["--iterations", "1"]), 1)
        self.assertIs(json.loads(stream.getvalue())["ok"], False)


if __name__ == "__main__":
    unittest.main()
