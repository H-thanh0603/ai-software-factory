"""Executable stubs exercise the live path without auth, provider calls or networking."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import agent_exec


@unittest.skipUnless(os.name == "posix" and shutil.which("git"), "local Git and POSIX required")
class AgentExecTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "target"
        self.repo.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.out = self.root / "receipts"
        self.git("init", "-q")
        (self.repo / "product.txt").write_text("before\n")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "clean fixture")
        self.sha = self.git("rev-parse", "HEAD").strip()
        git = shutil.which("git")
        (self.bin / "git").symlink_to(git)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True)

    def stub(self, body):
        binary = self.bin / "codex"
        binary.write_text("#!" + sys.executable + "\n" + body)
        binary.chmod(0o700)

    def run_exec(self, role="builder", provider="codex", confirm=True, timeout_s=5, model=None):
        with patch.dict(os.environ, {"PATH": str(self.bin),
                                    "OPENAI_API_KEY": "secret-from-parent",
                                    "CUSTOM_SERVER_SECRET": "private-local-token"}):
            return agent_exec.run_agent(provider, role, self.repo, "fake-private-task",
                                        out_dir=self.out, confirm=confirm, timeout_s=timeout_s, model=model)

    def review_message(self, text):
        return ("import json\n"
                "print(json.dumps({'type':'item.completed','item': "
                "{'type':'agent_message','text':" + repr(text) + "}}))\n"
                "print(json.dumps({'type':'turn.completed'}))\n")

    def test_requires_confirm_and_clean_worktree(self):
        self.stub("raise AssertionError('must not launch')\n")
        with self.assertRaisesRegex(ValueError, "confirmation"):
            self.run_exec(confirm=False)
        (self.repo / "untracked").touch()
        with self.assertRaisesRegex(ValueError, "clean"):
            self.run_exec()
        self.assertFalse(self.out.exists())

    def test_receipt_directory_not_in_checkout_or_symlinked_to_it(self):
        inside = self.repo / "receipts"
        self.out.symlink_to(inside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "outside"):
            self.run_exec()
        self.assertFalse(inside.exists())

    def test_mock_executable_builder_writes_and_redacts_receipt(self):
        self.stub("""import os, pathlib, sys
args = sys.argv[1:]
assert args[0] == "exec" and args[-1] == "-"
assert "--ephemeral" in args
assert "--ignore-user-config" in args
assert args[args.index("--sandbox") + 1] == "workspace-write"
assert 'approval_policy="never"' in args
assert '--dangerously-bypass-approvals-and-sandbox' not in args
assert 'fake-private-task' in sys.stdin.read()
assert 'OPENAI_API_KEY' not in os.environ and 'CUSTOM_SERVER_SECRET' not in os.environ
pathlib.Path("product.txt").write_text("changed")
print("stdout-private-marker")
print("stderr-private-marker", file=sys.stderr)
print('{"type":"turn.completed"}')
""")
        receipt = self.run_exec(model="local-label-untrusted-content")
        self.assertEqual(receipt["status"], "completed_unverified")
        self.assertTrue(receipt["model_pinned"])
        self.assertNotIn("local-label-untrusted-content", json.dumps(receipt))
        self.assertEqual(receipt["revision_before"], self.sha)
        self.assertEqual(receipt["revision_after"], self.sha)
        self.assertEqual((self.repo / "product.txt").read_text(), "changed")
        saved = Path(receipt["receipt_path"])
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
        self.assertFalse(receipt["evidence"])
        self.assertFalse(receipt["approved"])
        self.assertNotIn("fake-private-task", saved.read_text())
        self.assertNotIn("private-marker", saved.read_text())
        self.assertNotIn("secret-from-parent", saved.read_text())
        self.assertIsNone(receipt["review"])

    def test_missing_binary_and_unsupported_provider_have_no_approval(self):
        missing = self.run_exec()
        self.assertEqual((missing["status"], missing["reason"]), ("setup_required", "codex_missing"))
        unsupported = self.run_exec(provider="opencode")
        self.assertEqual(unsupported["status"], "unsupported")
        self.assertNotEqual(missing["receipt_path"], unsupported["receipt_path"])
        self.assertFalse(unsupported["approved"])

    def test_usage_copies_only_safe_provider_token_counts(self):
        def emit(usage, count=1, exit_code=0):
            evt = {"type": "turn.completed", "usage": usage}
            self.stub("import sys\n"
                      + "".join("print(" + repr(json.dumps(evt)) + ")\n" for _ in range(count))
                      + f"sys.exit({exit_code})\n")
            return self.run_exec()

        valid = {"input_tokens": 42, "cached_input_tokens": 4, "output_tokens": 8,
                 "reasoning_output_tokens": 2}
        receipt = emit(valid | {"internal": "private-marker"})
        self.assertEqual(receipt["usage_tokens"], valid)
        self.assertNotIn("private-marker", json.dumps(receipt))
        for invalid in (None, valid | {"cached_input_tokens": 43},
                        valid | {"output_tokens": True}, valid | {"input_tokens": 1 << 63},
                        valid | {"reasoning_output_tokens": -1}):
            self.assertIsNone(emit(invalid)["usage_tokens"])
        self.assertIsNone(emit(valid, count=2)["usage_tokens"])
        self.assertIsNone(emit(valid, exit_code=1)["usage_tokens"])

    def test_read_only_provider_startup_has_a_fixed_diagnostic(self):
        self.stub('import sys\nprint("Error: failed to initialize in-process app-server client: '
                  'Read-only file system (os error 30): private-path", file=sys.stderr)\nsys.exit(1)\n')
        receipt = self.run_exec()
        self.assertEqual((receipt["status"], receipt["reason"]),
                         ("setup_required", "host_storage_read_only"))
        self.assertNotIn("private-path", json.dumps(receipt))

    def test_auth_and_cli_errors_are_sanitized(self):
        self.stub('import sys\nprint("Not logged in sensitive-credential", file=sys.stderr)\nsys.exit(1)\n')
        receipt = self.run_exec()
        self.assertEqual((receipt["status"], receipt["reason"]), ("setup_required", "auth_or_quota"))
        self.assertNotIn("sensitive-credential", json.dumps(receipt))
        self.stub('import sys\nprint("error: unexpected argument", file=sys.stderr)\nsys.exit(2)\n')
        receipt = self.run_exec()
        self.assertEqual((receipt["status"], receipt["reason"]), ("setup_required", "cli_options"))

    def test_timeout_and_output_cap(self):
        self.stub("import time\ntime.sleep(8)\n")
        receipt = self.run_exec(timeout_s=1)
        self.assertEqual(receipt["status"], "timed_out")
        self.assertLess(receipt["elapsed_ms"], 5000)
        self.stub("import sys\nprint('private' * 50000, file=sys.stderr)\n")
        with patch.object(agent_exec, "MAX_OUTPUT_BYTES", 4096):
            receipt = self.run_exec()
        self.assertEqual(receipt["status"], "output_limit")
        self.assertEqual(receipt["output_bytes"], 4096)

    def test_zero_exit_alone_is_not_success(self):
        self.stub('print("done")\n')
        receipt = self.run_exec()
        self.assertEqual((receipt["status"], receipt["reason"]),
                         ("provider_error", "missing_turn_completion"))

    def test_reviewer_accepts_only_latest_exact_json_event(self):
        message = json.dumps({"head": self.sha, "verdict": "pass"})
        self.stub("import sys\n"
                  "assert sys.argv[sys.argv.index('--sandbox') + 1] == 'read-only'\n"
                  "assert " + repr(self.sha) + " in sys.stdin.read()\n"
                  + self.review_message(message))
        receipt = self.run_exec("reviewer")
        self.assertEqual(receipt["status"], "completed_unverified")
        self.assertEqual(receipt["review"], {"verdict": "pass", "head": self.sha})
        self.assertFalse(receipt["evidence"])
        for wrong in ("\u0060\u0060\u0060json\n" + message + "\n\u0060\u0060\u0060",
                      '{"head":"' + self.sha + '","verdict":"fail","verdict":"pass"}',
                      json.dumps({"head": "0" * 40, "verdict": "pass"}),
                      json.dumps({"head": self.sha, "verdict": "pass", "extra": "payload"}),
                      "I reviewed and passed"):
            with self.subTest(wrong=wrong):
                self.stub(self.review_message(wrong))
                receipt = self.run_exec("reviewer")
                self.assertEqual((receipt["status"], receipt["reason"]),
                                 ("provider_error", "missing_exact_review"))
                self.assertIsNone(receipt["review"])

    def test_reviewer_retains_only_bounded_exact_findings(self):
        finding = {"path":"dist/index.html","line":15,
                   "expected":"Keep size M and page 2 after returning to the catalog.",
                   "observed":"Header link drops the query and opens page 1."}
        message = {"head":self.sha,"verdict":"fail","findings":[finding]}
        self.stub(self.review_message(json.dumps(message)))
        receipt = self.run_exec("reviewer")
        self.assertEqual(receipt["review"], {"head":self.sha,"verdict":"fail"})
        self.assertEqual(receipt["review_findings"], [finding])
        self.assertEqual(json.loads(Path(receipt["receipt_path"]).read_text())["review_findings"], [finding])
        self.assertEqual(stat.S_IMODE(Path(receipt["receipt_path"]).stat().st_mode), 0o600)
        self.assertFalse(receipt["approved"])

        for bad in ({"path":"../outside"}, {"path":"/outside"}, {"line":True},
                    {"path":None}, {"observed":"extra\nline"}, {"expected":"x"*201}, {"raw":"x"}):
            with self.subTest(bad=bad):
                self.stub(self.review_message(json.dumps({**message, "findings":[{**finding, **bad}]})))
                outcome = self.run_exec("reviewer")
                self.assertEqual(outcome["reason"],"missing_exact_review")
                self.assertIsNone(outcome["review_findings"])

        for altered in ({"head":"0"*40},{"verdict":"pass"},{"findings":[finding]*4},{"findings":[]}):
            with self.subTest(altered=altered):
                self.stub(self.review_message(json.dumps({**message, **altered})))
                outcome = self.run_exec("reviewer")
                self.assertEqual(outcome["reason"],"missing_exact_review")
                self.assertIsNone(outcome["review_findings"])

        self.stub(self.review_message(json.dumps({"head":self.sha,"verdict":"pass","findings":[]})))
        self.assertEqual(self.run_exec("reviewer")["review_findings"],[])

    def test_findings_on_a_changed_checkout_are_discarded(self):
        msg = self.review_message(json.dumps({"head":self.sha,"verdict":"blocked","findings":[
            {"path":None,"line":None,"expected":"Browser evidence.","observed":"No browser evidence supplied."}]}))
        self.stub('from pathlib import Path\nPath("product.txt").write_text("changed")\n' + msg)
        outcome = self.run_exec("reviewer")
        self.assertEqual(outcome["reason"],"reviewer_checkout_changed")
        self.assertIsNone(outcome["review_findings"])

    def test_reviewer_message_after_completed_turn_not_accepted(self):
        terminal_then_message = 'print(\'{"type":"turn.completed"}\')\n' + self.review_message(
            json.dumps({"head": self.sha, "verdict": "pass"})).splitlines()[0] + "\n"
        terminal_then_message += self.review_message(
            json.dumps({"head": self.sha, "verdict": "pass"})).splitlines()[1] + "\n"
        self.stub(terminal_then_message)
        receipt = self.run_exec("reviewer")
        self.assertEqual(receipt["reason"], "missing_exact_review")
        self.assertIsNone(receipt["review"])

    def test_reviewer_checkout_change_invalidates_parsed_assessment(self):
        msg = self.review_message(json.dumps({"head": self.sha, "verdict": "pass"}))
        self.stub('from pathlib import Path\nPath("product.txt").write_text("changed")\n' + msg)
        receipt = self.run_exec("reviewer")
        self.assertEqual(receipt["reason"], "reviewer_checkout_changed")
        self.assertIsNone(receipt["review"])


if __name__ == "__main__":
    unittest.main()
