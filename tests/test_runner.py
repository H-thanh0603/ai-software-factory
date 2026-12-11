import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from runner import run_checks, RunnerConfigError, MAX_OUTPUT


@unittest.skipUnless(os.name == "posix", "runner supports POSIX process groups")
class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "demo@example.invalid")
        self.git("config", "user.name", "Demo")
        (self.repo / "value.txt").write_text("candidate", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "candidate")
        self.sha = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def ck(self, name, script, kind="json", timeout=10):
        return {"id":name,"argv":[sys.executable,"-c",script],"evidence":kind,
                "timeout_s":timeout}

    def test_old_commit_and_no_checkout_side_effects(self):
        (self.repo/"value.txt").write_text("newer", encoding="utf-8")
        self.git("commit","-qam","newer")
        head = self.git("rev-parse","HEAD")
        (self.repo/"value.txt").write_text("uncommitted", encoding="utf-8")
        checks = [self.ck("a", "from pathlib import Path; import json; "
                     "assert Path('value.txt').read_text()=='candidate'; "
                     "Path('extra').touch(); print(json.dumps({'passed':True,'ran':1}))"),
                  self.ck("b", "import pathlib; assert not pathlib.Path('extra').exists()", "exit")]
        result = run_checks(self.repo, self.sha, checks)
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["checks"][0]["tests_run"], 1)
        self.assertEqual(result["checks"][0]["revision"], self.sha)
        self.assertEqual(len(result["checks"][0]["output_sha256"]), 64)
        self.assertEqual(self.git("rev-parse","HEAD"), head)
        self.assertEqual((self.repo/"value.txt").read_text(), "uncommitted")
        self.assertEqual(self.git("worktree","list","--porcelain").count("worktree "), 1)

    def test_policy_fails_before_launch(self):
        good=self.ck("a","pass")
        bad=[([],self.sha),([good,good],self.sha),([good],"HEAD"),
             ([{**good,"argv":"echo hi"}],self.sha),([{**good,"timeout_s":0}],self.sha),
             ([{**good,"evidence":"magic"}],self.sha)]
        for checks, sha in bad:
            with self.subTest(checks=checks,sha=sha), self.assertRaises(RunnerConfigError):
                run_checks(self.repo,sha,checks)
        with self.assertRaises(RunnerConfigError):
            run_checks(self.repo,self.sha,[good],env_allowlist=["HOME"])
        self.assertEqual(run_checks(self.repo,"a"*40,[good])["reason"],"unknown_or_noncommit_revision")

    def test_missing_zero_and_rejected_evidence(self):
        checks=[self.ck("missing","print('done')"),
                self.ck("zero",'''print('{"passed":true,"ran":0}')'''),
                self.ck("skips",'''print('{"passed":true,"ran":2,"skipped":2}')'''),
                self.ck("false",'''print('{"passed":false,"ran":1}')'''),
                self.ck("bad",'''print('{"passed":true,"ran":true}')'''),
                self.ck("rc","raise SystemExit(9)")]
        result=run_checks(self.repo,self.sha,checks)
        self.assertFalse(result["passed"])
        self.assertEqual([r["reason"] for r in result["checks"]],[
            "missing_evidence","zero_executed_tests","zero_executed_tests","verifier_rejected",
            "missing_evidence","nonzero_exit"])

    def test_unittest_proof_and_skips(self):
        checks=[]
        for name,body in (("real","def test_ok(self): pass"),
                          ("skips","@unittest.skip('sample')\n def test_ok(self): pass"),
                          ("empty","pass")):
            code="import unittest\nclass T(unittest.TestCase):\n "+body+"\nunittest.main()"
            checks.append(self.ck(name,code,"unittest"))
        result=run_checks(self.repo,self.sha,checks)
        self.assertEqual([r["reason"] for r in result["checks"]],
                         ["tests_passed","zero_executed_tests","zero_executed_tests"])

    def test_secret_not_inherited_or_logged(self):
        key="ASF_TEST_SECRET"
        value="fictional-do-not-print-test-value"
        with patch.dict(os.environ,{key:value}):
            result=run_checks(self.repo,self.sha,[
                self.ck("absent",f"import os; assert {key!r} not in os.environ","exit")])
            self.assertTrue(result["passed"])
            result=run_checks(self.repo,self.sha,[
                self.ck("allowed",f"import os;print(os.environ[{key!r}])","exit")],
                env_allowlist=[key])
            self.assertTrue(result["passed"])
            self.assertNotIn(value,json.dumps(result))
            self.assertNotIn(key,json.dumps(result))

    def test_limits_and_process_error(self):
        checks=[self.ck("timeout","import time; time.sleep(10)","exit",1),
                self.ck("output",f"import sys;sys.stdout.buffer.write(b'x'*{MAX_OUTPUT+1})","exit"),
                {"id":"notfound","argv":["/definitely/not-a-check"],"evidence":"exit"}]
        rows=run_checks(self.repo,self.sha,checks)["checks"]
        self.assertEqual([r["reason"] for r in rows],["timeout","output_limit","process_error"])
        self.assertTrue(rows[1]["truncated"])

    def test_candidate_mutation_invalidates_pass(self):
        check=self.ck("mutate","from pathlib import Path;Path('value.txt').write_text('wrong')","exit")
        result=run_checks(self.repo,self.sha,[check])
        self.assertFalse(result["passed"])
        self.assertEqual(result["checks"][0]["reason"],"tracked_candidate_changed")
        self.assertEqual((self.repo/"value.txt").read_text(),"candidate")

if __name__ == "__main__":
    unittest.main()
