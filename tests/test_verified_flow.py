"""Integration tests for runtime evidence and claim fencing."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from factory import Factory, FactoryError, git
from policy import PolicyError

class VerifyFlowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root=Path(self.directory.name)
        self.repo=self.root/"repo"
        self.repo.mkdir()
        self.clock=100
        git(self.repo,"init","-q")
        for key,value in (("user.name","Test"),("user.email","test@example.invalid"),("commit.gpgSign","false")):
            git(self.repo,"config",key,value)
        self.base=self.commit("base")
        self.head=self.commit("candidate")
        self.policy=self.root/"policy.json"
        self.verifier=self.root/"verifier.py"
        self.verifier.write_text('import json; print(json.dumps({"ran":1,"passed":True}))\n')
        self.policy.write_text(json.dumps({"schema_version":1,"trusted_files":{
            str(self.verifier):hashlib.sha256(self.verifier.read_bytes()).hexdigest()},
            "checks":[{"id":"core","argv":[sys.executable,"-B",str(self.verifier)],
                       "timeout_s":5,"evidence":"json"}],"protected_paths":["AGENTS.md"]}))
        self.f=Factory(self.root/"state.sqlite",self.repo,lambda:self.clock,policy_path=self.policy)
        self.f.create("sample",self.base,"spec","rubric")
        self.f.submit("sample",self.head,"builder")
        self.packet=self.f.claim("reviewer",lease=10,task="sample")

    def commit(self,value):
        (self.repo/"fixture.txt").write_text(value)
        git(self.repo,"add","fixture.txt")
        git(self.repo,"commit","-qm",value)
        return git(self.repo,"rev-parse","HEAD")

    def args(self,p=None):
        p=p or self.packet
        return ("sample",p["revision"],p["head"],p["reviewer"],p["lease_token"])

    def test_pass_cannot_be_self_reported(self):
        with self.assertRaises(FactoryError):
            self.f.report(*self.args(),"pass","I passed")
        self.assertTrue(self.f.verify(*self.args())["evidence"]["passed"])
        self.f.report(*self.args(),"pass","independent reviewer observed behavior")
        self.assertFalse(self.f.approve("sample",1,self.head,"human")["merged"])

    def test_changed_policy_cannot_be_substituted(self):
        self.policy.write_text(self.policy.read_text()+"\n")
        with self.assertRaises(FactoryError):
            self.f.verify(*self.args())

    def test_changed_checker_cannot_be_substituted(self):
        self.verifier.write_text(self.verifier.read_text()+"\n")
        with self.assertRaises(PolicyError):
            self.f.verify(*self.args())

    def test_stale_claim_success_not_reusable(self):
        self.assertTrue(self.f.verify(*self.args())["evidence"]["passed"])
        self.clock+=10
        p=self.f.claim("reviewer2",lease=5,task="sample")
        with self.assertRaises(FactoryError):
            self.f.report(*self.args(p),"pass","old success")
        self.f.verify(*self.args(p))
        self.f.report(*self.args(p),"pass","current review")

    def test_superseded_while_checks_outside_transaction(self):
        with patch("factory.run_checks", side_effect=self.supersede):
            with self.assertRaises(FactoryError):
                self.f.verify(*self.args())
        self.assertFalse(self.f.status("sample")["checks"][0]["evidence"]["passed"])

    def supersede(self,*args,**kwargs):
        new=self.commit("revision two")
        self.f.submit("sample",new,"builder")
        return {"revision":self.head,"passed":True}

    def test_no_second_verification_with_same_claim(self):
        self.f.verify(*self.args())
        with self.assertRaises(FactoryError):
            self.f.verify(*self.args())

    def test_pending_check_cannot_publish_report(self):
        with patch("factory.run_checks", side_effect=self.assert_pending_blocks):
            self.assertTrue(self.f.verify(*self.args())["evidence"]["passed"])

    def assert_pending_blocks(self,*args,**kwargs):
        with self.assertRaises(FactoryError):
            self.f.report(*self.args(),"pass","cannot be used while check runs")
        return {"revision":self.head,"passed":True}

    def test_claim_filters_pinned_policy(self):
        alt=self.root/"different.json"
        alt.write_text(self.policy.read_text()+"\n")
        other=Factory(self.f.db,self.repo,lambda:self.clock,policy_path=alt)
        other.create("other",self.base,"other spec","other rubric")
        other.submit("other",self.head,"builder")
        self.assertIsNone(self.f.claim("reviewer",task="other"))
        self.assertEqual(other.claim("reviewer",task="other")["task"],"other")
