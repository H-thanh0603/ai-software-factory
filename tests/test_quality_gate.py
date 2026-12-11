import unittest
from quality_gate import evaluate, _SCENARIOS

class GateTest(unittest.TestCase):
    def setUp(self):
        self.lab={"schema_version":1,"evidence_kind":"offline_factory_benchmark","provider_calls":0,
            "source_revision":"2"*40,"ok":True,"iterations":5,"cases_total":30,"cases_matched":30,
            "latency_ms":{"samples":30,"p50":15,"p95":15},"cases":[
              {"id":key,"expected":expected,"matched":5,
               "samples":[{"matched":True,"observed":expected,"reason":reason,"tests_run":count,
                            "head":"a"*40,"proof_head":"a"*40,"newer_head":"b"*40,"duration_ms":15}
                          for _ in range(5)]}
              for key,(expected,reason,count) in _SCENARIOS.items()]}
        self.memory={"schema_version":1,"evidence_kind":"offline_memory_probe","ok":True,"processes":3,
            "source_revision":"2"*40,"provider_calls":0,"checks":dict.fromkeys(("restart_recall","cross_project_isolation","version_isolation",
            "forgotten","forget_persists_after_restart"),True)}
        self.smoke={"schema_version":1,"mode":"live","source_revision":"2"*40,"stage":"smoke_passed_local","candidate_head":"1"*40,
            "cases_expected":9,"cases_executed":9,"cases_all_passed":True,"provider_calls_reserved":2,
            "provider_status":{"builder":"completed_unverified","reviewer":"completed_unverified"}}
        self.rows=[{"pair_id":f"task-{i}","cohort":c,"task_sha256":str(i)*64,"base_commit":"1"*40,
             "model":"codex/controlled","evaluator_sha256":"e"*64,"accepted":True,"checks_expected":9,
             "checks_executed":9,"checks_passed":9,"human_active_seconds":30 if c=="manual" else 15,
             "wall_seconds":50 if c=="manual" else 51,"attempts":[{"phase":"build","outcome":"completed","cost_usd":"0.50"},
              {"phase":"review","outcome":"completed","cost_usd":"0.10"}]}
             for i in range(5) for c in ("manual","factory")]

    def check(self,smoke=None,kind=None):
        paired=None if kind is None else {"schema_version":1,"evidence_kind":kind,"factory_source_revision":"2"*40,"runs":self.rows}
        return evaluate(self.lab,self.memory,"2"*40,smoke,paired)

    def test_offline_green_is_not_live(self):
        out=self.check()
        self.assertTrue(out["engineering_ready"])
        self.assertFalse(out["live_ready"])
        self.assertIn("missing_successful_live_codex_smoke",out["blockers"])

    def test_mismatch_or_missing_memory_blocks_offline(self):
        self.lab["cases_matched"]-=1
        self.memory["checks"].pop("restart_recall")
        self.assertFalse(self.check()["engineering_ready"])

    def test_mock_and_unknown_cost_do_not_pass(self):
        self.rows[-1]["attempts"][1]["cost_usd"]=None
        out=self.check(self.smoke|{"mode":"mock"},"live")
        self.assertFalse(out["live_ready"])
        self.assertIn("unknown_cost_including_failed_attempts",out["blockers"])
        self.assertIn("missing_successful_live_codex_smoke",out["blockers"])

    def test_five_distinct_good_live_receipts_pass_example(self):
        out=self.check(self.smoke,"live")
        self.assertTrue(out["live_ready"])
        self.assertEqual(out["live"]["distinct_tasks"],5)
        self.assertEqual(out["live"]["active_ratio"],"0.5")

    def test_equal_accepted_count_does_not_hide_a_regressed_task(self):
        self.rows[1].update(accepted=False, checks_passed=8)
        self.rows[2].update(accepted=False, checks_passed=8)
        out=self.check(self.smoke,"live")
        self.assertEqual(out["live"]["acceptance_manual"],4)
        self.assertEqual(out["live"]["acceptance_factory"],4)
        self.assertEqual(out["live"]["paired_acceptance"]["manual_only"],["task-0"])
        self.assertEqual(out["live"]["paired_acceptance"]["factory_only"],["task-1"])
        self.assertIn("factory_lost_a_manual_accepted_task",out["blockers"])

    def test_repeating_one_case_does_not_count_as_five(self):
        for r in self.rows: r["task_sha256"]="a"*64
        self.assertIn("too_few_distinct_live_pairs",self.check(self.smoke,"live")["blockers"])

    def test_fixture_cannot_be_live(self):
        with self.assertRaises(ValueError):
            self.check(self.smoke,"fixture")

    def test_empty_stale_or_forged_aggregate_block(self):
        self.lab["cases"][0]["samples"].clear()
        self.assertFalse(self.check()["engineering_ready"])
        self.setUp()
        self.lab["source_revision"]="a"*40
        self.assertFalse(self.check()["engineering_ready"])
        self.setUp()
        self.lab["latency_ms"]["p95"]=300
        self.assertFalse(self.check()["engineering_ready"])

    def test_zero_wall_time_in_live_cohort_is_rejected(self):
        self.rows[-1]["wall_seconds"]=0
        self.rows[-1]["human_active_seconds"]=0
        with self.assertRaises(ValueError):
            self.check(self.smoke,"live")
