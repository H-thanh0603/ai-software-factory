import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from factory import git
from live_smoke import MAX_CALLS, TIMEOUT, main, run_smoke


GOOD = "def shipping_fee(subtotal_vnd):\n    return 0 if subtotal_vnd >= 699000 else 30000\n"
OFF_BY_ONE = GOOD.replace(">=", ">")
SOURCE_WITH_EXTRA_CODE = 'raise RuntimeError("never execute this payload")\n' + GOOD


class LiveSmoke(unittest.TestCase):
    def fake(self, candidate, stale=False):
        self.calls = []
        self.checkout = None

        def invoke(provider, role, worktree, prompt, **kw):
            self.calls.append(role)
            self.assertEqual(provider, "codex")
            self.assertIs(kw["confirm"], True)
            self.assertEqual(kw["timeout_s"], TIMEOUT)
            self.assertIn("699000", prompt)
            self.assertNotIn("GIT_DIR", os.environ)
            self.checkout = worktree
            revision = git(worktree, "rev-parse", "HEAD")
            result = {"status": "completed_unverified", "revision_before": revision}
            if role == "builder":
                (worktree / "shipping.py").write_text(candidate, encoding="utf-8")
            else:
                result["review"] = {"head": "0" * 40 if stale else revision, "verdict": "pass"}
            return result

        return invoke

    def test_unconfirmed_is_only_a_plan(self):
        with patch("live_smoke.run_pipeline", side_effect=AssertionError("must not dispatch")), \
             patch("live_smoke.tempfile.TemporaryDirectory", side_effect=AssertionError("must not write")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main([]), 0)
            report = json.loads(out.getvalue())
        self.assertEqual(report["mode"], "plan")
        self.assertEqual(report["provider_calls_reserved"], 0)
        self.assertEqual(report["provider_calls_max"], MAX_CALLS)

    def test_exact_candidate_passes_nine_and_is_disposed(self):
        with tempfile.TemporaryDirectory() as tmp:
            foreign_git_dir = str(Path(tmp) / "do-not-touch")
            with patch.dict(os.environ, {"GIT_DIR": foreign_git_dir,
                                        "OPENAI_API_KEY": "must-not-report"}):
                result = run_smoke(confirmed=True, agent=self.fake(GOOD))
                self.assertEqual(os.environ["GIT_DIR"], foreign_git_dir)
            self.assertFalse(Path(foreign_git_dir).exists())
        self.assertEqual(self.calls, ["builder", "reviewer"])
        self.assertEqual(result["mode"], "mock")
        self.assertEqual(result["stage"], "smoke_passed_local")
        self.assertEqual(result["cases_executed"], 9)
        self.assertIs(result["cases_all_passed"], True)
        self.assertEqual(result["provider_calls_reserved"], 2)
        self.assertRegex(result["candidate_head"], r"^[0-9a-f]{40,64}$")
        self.assertFalse(self.checkout.exists())
        self.assertFalse(result["pushed"] or result["merged"] or result["deployed"])
        self.assertNotIn("must-not-report", json.dumps(result))

    def test_setup_diagnostic_is_preserved_but_raw_reason_is_not(self):
        def run(reason):
            def invoke(*_args, **_kwargs):
                return {"status": "setup_required", "reason": reason}
            return run_smoke(confirmed=True, agent=invoke)

        blocked = run("host_storage_read_only")
        self.assertEqual(blocked["provider_diagnostic"], {"builder": "host_storage_read_only"})
        self.assertEqual(blocked["provider_calls_reserved"], 1)
        self.assertIsNone(blocked["cases_executed"])
        self.assertEqual(blocked["stage"], "blocked")
        blocked = run("private-path-or-token")
        self.assertEqual(blocked["provider_diagnostic"], {})
        self.assertNotIn("private-path-or-token", json.dumps(blocked))

    def test_usage_and_time_do_not_imply_dollars(self):
        original = self.fake(GOOD)

        def with_usage(*args, **kwargs):
            result = original(*args, **kwargs)
            return result | {"usage_tokens": {"input_tokens": 17, "cached_input_tokens": 0,
                                             "output_tokens": 3, "extra": "private-marker"}}

        report = run_smoke(confirmed=True, agent=with_usage)
        for role in ("builder", "reviewer"):
            self.assertEqual(report["provider_usage_tokens"][role],
                             {"input_tokens": 17, "cached_input_tokens": 0, "output_tokens": 3})
            self.assertGreaterEqual(report["provider_elapsed_ms"][role], 0)
        self.assertIsNone(report["provider_cost_usd"])
        self.assertNotIn("private-marker", json.dumps(report))

    def test_off_by_one_fails_even_when_reviewer_passes(self):
        report = run_smoke(confirmed=True, agent=self.fake(OFF_BY_ONE))
        self.assertEqual(report["reason"], "mandatory_checks_failed")
        self.assertEqual(report["cases_executed"], 9)
        self.assertIs(report["cases_all_passed"], False)

    def test_out_of_shape_code_and_wrong_revision_do_not_get_credit(self):
        report = run_smoke(confirmed=True, agent=self.fake(SOURCE_WITH_EXTRA_CODE))
        self.assertEqual(report["reason"], "mandatory_checks_failed")
        self.assertEqual(report["cases_executed"], 0)
        report = run_smoke(confirmed=True, agent=self.fake(GOOD, stale=True))
        self.assertEqual(report["reason"], "reviewer_not_verified")
        self.assertIsNone(report["cases_executed"])


if __name__ == "__main__":
    unittest.main()
