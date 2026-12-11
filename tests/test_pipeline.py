import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from factory import Factory, FactoryError, git
from pipeline import PipelineError, run_pipeline

class FlowTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.repo=self.root/'repo';self.repo.mkdir()
        self.state=self.root/'state'
        self.policy=self.root/'policy.json'
        self.verifier=self.root/'verify.py'
        self.verifier.write_text("""
import json, runpy
from pathlib import Path
got=runpy.run_path(str(Path.cwd()/'target.py'))['unit'](1)
print(json.dumps({"ran":1,"passed":got==2}))
""")
        self.policy.write_text(json.dumps({"schema_version":1,"checks":[{"id":"behavior","argv":[sys.executable,
          str(self.verifier)],"evidence":"json","timeout_s":7}],"trusted_files":{
          str(self.verifier):hashlib.sha256(self.verifier.read_bytes()).hexdigest()}}))
        git(self.repo,'init','-q')
        git(self.repo,'config','user.name','Test');git(self.repo,'config','user.email','fixture@example.invalid')
        git(self.repo,'config','commit.gpgSign','false')
        (self.repo/'target.py').write_text('def unit(n):\n    return 0\n')
        git(self.repo,'add','.');git(self.repo,'commit','-qm','Baseline')
        self.base=git(self.repo,'rev-parse','HEAD')
        self.opts=dict(repo=self.repo,state_dir=self.state,policy_path=self.policy,task_id="test",
           base=self.base,spec="Add one to n.",rubric="unit(1) returns 2.",allowed_paths=['target.py'],
           confirmed=True,timeout_s=10,max_seconds=20)
        self.calls=[]
        self.variant='ok'

    def simulate(self,provider,role,w,prompt,**kwargs):
        self.calls.append(role)
        rev=git(w,'rev-parse','HEAD')
        out={'status':'completed_unverified','revision_before':rev}
        if role=='builder':
            if self.variant=='scope':
                (w/'OTHER').write_text('unexpected')
            else:
                (w/'target.py').write_text('def unit(n):\n    return n + '+('5' if self.variant=='bad' else '1')+'\n')
        else:
            out['review']={'verdict':'pass','head':self.base if self.variant=='stale' else rev}
        return out

    def factory(self):
        return Factory(self.state/'factory.sqlite3',self.repo,policy_path=self.policy)

    def test_dispatch_exact_and_retain_branch(self):
        got=run_pipeline(**self.opts,agent=self.simulate)
        self.assertEqual(self.calls,['builder','reviewer'])
        self.assertEqual(got['stage'],'ready_for_draft_pr')
        self.assertEqual(git(self.repo,'rev-parse',got['branch']),got['head'])
        self.assertEqual(git(self.repo,'rev-parse','HEAD'),self.base)
        self.assertEqual(self.factory().status('test')['state'],'ready_for_approval')
        with self.assertRaises((PipelineError,FactoryError,ValueError)):
            run_pipeline(**self.opts,agent=self.simulate)
        self.assertEqual(self.calls,['builder','reviewer'])

    def test_review_claim_cannot_replace_required_check(self):
        self.variant='bad'
        got=run_pipeline(**self.opts,agent=self.simulate)
        self.assertEqual(got['reason'],'mandatory_checks_failed')
        self.assertEqual(self.factory().status('test')['state'],'changes_requested')

    def test_stale_reviewer(self):
        self.variant='stale'
        got=run_pipeline(**self.opts,agent=self.simulate)
        self.assertEqual(got['reason'],'reviewer_not_verified')
        self.assertEqual(self.factory().status('test')['state'],'blocked')

    def test_rejection_handoff_keeps_why_and_blocks_release(self):
        finding={"path":"target.py","line":2,"expected":"Add one.","observed":"Adds five."}
        self.variant='bad'
        def agent(provider,role,w,prompt,**kw):
            out=self.simulate(provider,role,w,prompt,**kw)
            if role=='reviewer':
                out['review']['verdict']='fail'
                out['review_findings']=[finding]
            return out
        got=run_pipeline(**self.opts,agent=agent)
        self.assertEqual(got['reason'],'reviewer_fail')
        self.assertEqual(got['review_handoff'],{'head':got['head'],'verdict':'fail',
                                                'status':'actionable','findings':[finding]})
        doc=json.loads((self.state/'runs'/'test.json').read_text())
        self.assertEqual(doc['review_handoff'],got['review_handoff'])
        state=self.factory().status('test')
        self.assertEqual(state['state'],'changes_requested')
        self.assertEqual(state['checks'],[])
        self.assertNotIn(finding['observed'],json.dumps(state))

    def test_wrong_head_never_exports_findings(self):
        self.variant='stale'
        def agent(provider,role,w,prompt,**kw):
            out=self.simulate(provider,role,w,prompt,**kw)
            if role=='reviewer':
                out['review']['verdict']='fail'
                out['review_findings']=[{"path":"target.py","line":2,"expected":"Correction.","observed":"Stale proof."}]
            return out
        got=run_pipeline(**self.opts,agent=agent)
        self.assertEqual(got['reason'],'reviewer_not_verified')
        self.assertNotIn('review_handoff',got)
        self.assertEqual(self.factory().status('test')['state'],'blocked')

    def test_rejection_without_findings_is_not_accepted(self):
        def agent(provider,role,w,prompt,**kw):
            out=self.simulate(provider,role,w,prompt,**kw)
            if role=='reviewer':out['review']['verdict']='blocked'
            return out
        got=run_pipeline(**self.opts,agent=agent)
        self.assertEqual(got['review_handoff']['status'],'no_findings')
        self.assertIsNone(got['review_handoff']['findings'])
        self.assertEqual(got['stage'],'blocked')

    def repair_agent(self, mode):
        def agent(provider,role,w,prompt,**kwargs):
            rev=git(w,'rev-parse','HEAD')
            fourth=len(self.calls)==3
            self.calls.append((role,rev))
            out={"status":"completed_unverified","revision_before":rev}
            if role=="builder":
                if len(self.calls)==1:
                    (w/'target.py').write_text('def unit(n):\n    return n + 5\n')
                else:
                    self.assertIn('"path": "target.py"',prompt)
                    self.assertNotIn("out-of-scope reviewer text",prompt)
                    if mode=="repair_scope":
                        (w/'OTHER').write_text("rejected")
                    (w/'target.py').write_text('def unit(n):\n    return n + '+('8' if mode=='repair_bad' else '1')+'\n')
            else:
                verdict="pass" if fourth and mode!="both_fail" else "fail"
                if mode=="blocked":
                    verdict="blocked"
                out["review"]={"verdict":verdict,"head":self.base if (mode=="stale" or (fourth and mode=="repair_stale")) else rev}
                if verdict!="pass" and mode!="legacy":
                    out["review_findings"]=[{"path":"OTHER" if mode=="out_of_scope" else "target.py",
                        "line":2,"expected":"Adds one.","observed":"out-of-scope reviewer text"}]
            return out
        return agent

    def test_one_repair_starts_from_rejected_head_checks_only_replacement(self):
        got=run_pipeline(**(self.opts|{"repair_once":True,"max_seconds":40}),agent=self.repair_agent("ok"))
        self.assertEqual(got["stage"],"ready_for_draft_pr")
        self.assertEqual(got["budget"]["calls_used"],4)
        rejected=got["repair"]["rejected_head"]
        self.assertEqual(got["repair"]["replacement_head"],got["head"])
        self.assertEqual(self.calls,[("builder",self.base),("reviewer",rejected),("builder",rejected),("reviewer",got["head"])])
        self.assertEqual(git(self.repo,"rev-parse",got["head"]+"^"),rejected)
        self.assertEqual(git(self.repo,"rev-parse",got["branch"]),got["head"])
        self.assertEqual(git(self.repo,"rev-parse","HEAD"),self.base)
        state=self.factory().status("test")
        self.assertEqual(state["revision"],2)
        self.assertEqual([x["evidence"]["revision"] for x in state["checks"]],[got["head"]])
        self.assertEqual(got["repair"]["rejected_review"]["verdict"],"fail")
        self.assertEqual(state["state"],"ready_for_approval")

    def test_enabled_repair_never_spends_extra_calls_on_first_pass(self):
        got=run_pipeline(**(self.opts|{"repair_once":True,"max_seconds":40}),agent=self.simulate)
        self.assertEqual(got["stage"],"ready_for_draft_pr")
        self.assertEqual(got["budget"]["calls_used"],2)
        self.assertNotIn("repair",got)

    def test_repair_is_explicit_and_requires_budget(self):
        with self.assertRaisesRegex(PipelineError,"budget"):
            run_pipeline(**(self.opts|{"repair_once":True}),agent=self.repair_agent("ok"))
        self.assertEqual(self.calls,[])
        got=run_pipeline(**self.opts,agent=self.repair_agent("ok"))
        self.assertEqual(got["stage"],"blocked")
        self.assertEqual(len(self.calls),2)
        self.assertNotIn("repair",got)

    def test_no_repair_on_unknown_out_of_scope_or_stale_findings(self):
        for mode in ("blocked","out_of_scope","stale","legacy"):
            with self.subTest(mode=mode):
                self.calls=[]
                opts=self.opts|{"repair_once":True,"max_seconds":40,"task_id":mode.replace("_","-")}
                got=run_pipeline(**opts,agent=self.repair_agent(mode))
                self.assertEqual(len(self.calls),2)
                self.assertEqual(got["stage"],"blocked")
                self.assertNotIn("repair",got)

    def test_second_attempt_cannot_bypass_review_checks_or_call_limit(self):
        for mode,reason in (("both_fail","reviewer_fail"),("repair_bad","mandatory_checks_failed"),
                            ("repair_stale","reviewer_not_verified")):
            with self.subTest(mode=mode):
                self.calls=[]
                got=run_pipeline(**(self.opts|{"repair_once":True,"max_seconds":40,"task_id":mode.replace("_","-")}),
                                 agent=self.repair_agent(mode))
                self.assertEqual((got["stage"],got["reason"]),("blocked",reason))
                self.assertEqual(len(self.calls),4)
                self.assertEqual(got["budget"]["calls_remaining"],0)

    def test_out_of_scope_repair_cannot_move_branch(self):
        with self.assertRaisesRegex(PipelineError,"outside"):
            run_pipeline(**(self.opts|{"repair_once":True,"max_seconds":40}),agent=self.repair_agent("repair_scope"))
        receipt=json.loads((self.state/"runs"/"test.json").read_text())
        self.assertEqual(git(self.repo,"rev-parse","asf/test"),receipt["repair"]["rejected_head"])
        self.assertIsNone(receipt["repair"]["replacement_head"])
        self.assertEqual(receipt["stage"],"blocked")
        self.assertEqual(len(self.calls),3)

    def test_scope_and_opt_in(self):
        with self.assertRaises(PipelineError):
            run_pipeline(**(self.opts|{'confirmed':False}),agent=self.simulate)
        self.assertFalse(self.calls)
        self.variant='scope'
        with self.assertRaises(PipelineError):
            run_pipeline(**self.opts,agent=self.simulate)
        self.assertEqual(self.calls,['builder'])

    def test_unknown_operation_is_not_replayed(self):
        def broken(*args,**kwargs):
            self.calls.append('interrupted')
            raise OSError('local worker interrupted')
        with self.assertRaises(OSError):
            run_pipeline(**self.opts,agent=broken)
        with self.assertRaises((PipelineError,FactoryError,ValueError)):
            run_pipeline(**self.opts,agent=broken)
        self.assertEqual(self.calls,['interrupted'])

    def test_publish_only_gate_then_draft_without_claiming_ci(self):
        from publish_draft import publish
        got=run_pipeline(**self.opts,agent=self.simulate)
        steps=[]
        class FakeGitHub:
            def push(self,repo,**kw):
                steps.append(('push',kw['head']))
                if kw['receipt']['state']!='ready_for_approval':
                    raise RuntimeError("wrong state")
                return {'status':'pushed'}
            def draft(self,repo,**kw):
                steps.append(('draft',kw['head']))
                return {'draft':True,'status':'draft_created'}
        result=publish(repo=self.repo,state_dir=self.state,policy_path=self.policy,
             github_repo="example/factory",task="test",base_branch="main",
             title="Fixture",confirm=True,bridge=FakeGitHub())
        self.assertEqual(steps,[('push',got['head']),('draft',got['head'])])
        self.assertEqual(result['ci_status'],'not_verified')
        self.assertEqual(result['staging_status'],'not_verified')

    def test_unrelated_pin_does_not_count(self):
        policy=json.loads(self.policy.read_text())
        policy['checks'][0]['argv']=[sys.executable,'-c','print(1)',str(self.verifier)]
        self.policy.write_text(json.dumps(policy))
        with self.assertRaisesRegex(PipelineError,'count-bearing'):
            run_pipeline(**self.opts,agent=self.simulate)
        self.assertFalse(self.calls)
