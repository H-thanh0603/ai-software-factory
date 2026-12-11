import concurrent.futures
import tempfile
import unittest
from pathlib import Path

from factory import Factory, FactoryError, git

class FactoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo=Path(self.tmp.name)/"repo"; self.repo.mkdir()
        self.clock=100
        git(self.repo,"init","-q")
        for key,value in (("user.name","Test"),("user.email","test@example.invalid"),("commit.gpgSign","false")):
            git(self.repo,"config",key,value)
        self.base=self.commit("base")
        self.one=self.commit("one")
        self.two=self.commit("two")
        self.f=Factory(Path(self.tmp.name)/"db.sqlite",self.repo,lambda:self.clock)
        self.f.create("task",self.base,"fixture spec","fixture rubric")

    def commit(self, value):
        (self.repo/"fixture.txt").write_text(value)
        git(self.repo,"add","fixture.txt")
        git(self.repo,"commit","-qm",value)
        return git(self.repo,"rev-parse","HEAD")

    def queue(self, head=None):
        return self.f.submit("task",head or self.one,"builder")

    def claim(self, user="reviewer", lease=5):
        return self.f.claim(user,lease,task="task")

    def report(self, packet, verdict="pass", token=None, head=None, evidence="test evidence", reviewer=None):
        return self.f.report("task",packet["revision"],head or packet["head"],reviewer or packet["reviewer"],
                             token if token is not None else packet["lease_token"],verdict,evidence)

    def test_end_to_end_and_no_merge(self):
        self.queue(); packet=self.claim(); self.report(packet)
        self.assertFalse(self.f.approve("task",1,self.one,"operator")["merged"])
        self.assertEqual(self.f.status("task")["state"],"approved")
        with self.assertRaises(FactoryError): self.queue(self.two)

    def test_duplicate_is_idempotent_and_cannot_change_author(self):
        self.queue(); self.assertTrue(self.queue()["duplicate"])
        with self.assertRaises(FactoryError): self.f.submit("task",self.one,"someone-else")
        self.assertEqual(len(self.f.status("task")["reviews"]),1)

    def test_builder_cannot_claim_own_job(self):
        self.queue(); self.assertIsNone(self.claim("BUILDER")); self.assertIsNotNone(self.claim())

    def test_wrong_token_head_or_reviewer_rejected(self):
        self.queue(); packet=self.claim()
        for kwargs in ({"token":"wrong"},{"head":self.two},{"reviewer":"other"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(FactoryError): self.report(packet,**kwargs)
        self.assertEqual(self.f.status("task")["reviews"][0]["status"],"claimed")

    def test_new_submission_invalidates_inflight_review(self):
        self.queue(); old=self.claim(); self.queue(self.two)
        with self.assertRaises(FactoryError): self.report(old)
        self.assertEqual(self.claim()["head"],self.two)

    def test_new_submission_invalidates_passed_review(self):
        self.queue(); self.report(self.claim()); self.queue(self.two)
        with self.assertRaises(FactoryError): self.f.approve("task",1,self.one,"operator")

    def test_failed_review_cannot_approve(self):
        self.queue(); self.report(self.claim(),"fail")
        self.assertEqual(self.f.status("task")["state"],"changes_requested")
        with self.assertRaises(FactoryError): self.f.approve("task",1,self.one,"operator")

    def test_only_third_identity_can_approve(self):
        self.queue(); self.report(self.claim())
        for user in ("builder","reviewer"):
            with self.assertRaises(FactoryError): self.f.approve("task",1,self.one,user)

    def test_no_empty_evidence(self):
        self.queue(); packet=self.claim()
        with self.assertRaises(FactoryError): self.report(packet,evidence="  ")
        self.report(packet)

    def test_lease_recovery_survives_restart_and_fences_old_token(self):
        self.queue(); packet=self.claim()
        self.clock+=5
        with self.assertRaises(FactoryError): self.report(packet)
        self.f=Factory(self.f.db,self.repo,lambda:self.clock)
        retry=self.claim("another")
        with self.assertRaises(FactoryError): self.report(retry,token=packet["lease_token"])
        self.report(retry)

    def test_three_expired_attempts_stop(self):
        self.queue()
        for _ in range(3):
            self.assertIsNotNone(self.claim()); self.clock+=5
        self.assertIsNone(self.claim())
        self.assertEqual(self.f.status("task")["state"],"blocked")

    def test_only_one_concurrent_reviewer_gets_claim(self):
        self.queue()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            claims=list(pool.map(self.claim,("r-one","r-two")))
        self.assertEqual(sum(claim is not None for claim in claims),1)

    def test_unrelated_head_and_base_rejected(self):
        with self.assertRaises(FactoryError): self.queue(self.base)
        git(self.repo,"checkout","--orphan","other")
        unrelated=self.commit("unrelated")
        with self.assertRaises(FactoryError): self.queue(unrelated)

    def test_secrets_not_in_status_audit(self):
        self.queue(); packet=self.claim()
        self.assertNotIn(packet["lease_token"],repr(self.f.status("task")))

if __name__=="__main__":
    unittest.main()
