"""Separate offline engineering evidence from readiness for a real rollout."""
import argparse
from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
import re
import sys

_HEX = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_CHECKS = {"restart_recall","cross_project_isolation","version_isolation","forgotten","forget_persists_after_restart"}
_SCENARIOS = {
    "accepted": ("approved","tests_passed",12),
    "shipping_boundary": ("semantic_rejection","verifier_rejected",12),
    "ram_ambiguity": ("semantic_rejection","verifier_rejected",12),
    "lookup_unavailable": ("semantic_rejection","verifier_rejected",12),
    "empty_suite": ("zero_tests_rejected","zero_executed_tests",0),
    "stale_revision": ("stale_revision_rejected","tests_passed",12),
}

def _sha(x):
    return isinstance(x,str) and bool(_HEX.fullmatch(x))

def _count(x):
    return type(x) is int and x>=0

def _number(x):
    if isinstance(x,bool) or x is None:
        raise ValueError("Invalid number in evidence.")
    try:
        z=Decimal(str(x))
    except (InvalidOperation,ValueError):
        raise ValueError("Invalid number in evidence.") from None
    if not z.is_finite() or z<0:
        raise ValueError("Invalid number in evidence.")
    return z

def _fmt(x):
    return format(x.quantize(Decimal("0.000001")).normalize(),"f")

def _local(lab,memory,source):
    if not _sha(source):
        raise ValueError("Provide the full Git SHA of the tested checkout.")
    durations=lab.get("latency_ms",{})
    cases=lab.get("cases")
    iterations=lab.get("iterations")
    correct=(lab.get("schema_version")==1 and lab.get("evidence_kind")=="offline_factory_benchmark"
             and lab.get("source_revision")==source
             and lab.get("provider_calls")==0 and lab.get("ok") is True
             and _count(iterations) and 3<=iterations<=30
             and _count(lab.get("cases_total")) and lab["cases_total"]==len(_SCENARIOS)*iterations
             and lab.get("cases_matched")==lab["cases_total"] and isinstance(cases,list)
             and len(cases)==len(_SCENARIOS)
             and {c.get("id") for c in cases if isinstance(c,dict)}==set(_SCENARIOS))
    durations_observed=[]
    if correct:
        for row in cases:
            key=row["id"]
            outcome,reason,count=_SCENARIOS[key]
            samples=row.get("samples")
            if row.get("expected")!=outcome or row.get("matched")!=iterations or not isinstance(samples,list) or len(samples)!=iterations:
                correct=False
                break
            for sample in samples:
                if (not isinstance(sample,dict) or sample.get("observed")!=outcome or sample.get("reason")!=reason
                    or type(sample.get("tests_run")) is not int or sample["tests_run"]!=count
                    or sample.get("matched") is not True or not _sha(sample.get("head"))
                    or sample.get("head")!=sample.get("proof_head")
                    or (key=="stale_revision" and (not _sha(sample.get("newer_head")) or sample["newer_head"]==sample["head"]))):
                    correct=False
                    break
                d=_number(sample.get("duration_ms"))
                if d==0: correct=False
                durations_observed.append(d)
    latency_ok=False
    if correct and isinstance(durations,dict) and durations.get("samples")==len(durations_observed):
        sequence=sorted(durations_observed)
        picks=(_number(durations.get("p50")),_number(durations.get("p95")))
        latency_ok=tuple(sequence[math.ceil(r*len(sequence))-1] for r in (.5,.95))==picks
    checks=memory.get("checks",{})
    memory_ok=(memory.get("schema_version")==1 and memory.get("evidence_kind")=="offline_memory_probe"
               and memory.get("source_revision")==source
               and memory.get("provider_calls")==0 and memory.get("ok") is True
               and memory.get("processes")==3 and set(checks)==_CHECKS and all(v is True for v in checks.values()))
    return {"source_revision":source,"correctness":{"passed":bool(correct),"matched":lab.get("cases_matched"),
             "total":lab.get("cases_total"),"scope":"deterministic local decisions only"},
            "latency":{"passed":latency_ok,"p50_ms":durations.get("p50"),"p95_ms":durations.get("p95"),
             "samples":durations.get("samples"),"scope":"local verifier and exact-commit gate; excludes model latency"},
            "memory":{"passed":memory_ok,"checks":checks,"scope":"operator memory; not model recall or RAM usage"},
            "engineering_ready":correct and latency_ok and memory_ok}

def evaluate(lab,memory,source,smoke=None,paired=None,*,min_pairs=5,active_max="0.80",wall_max="1.10",cost_max="1.00"):
    if type(min_pairs) is not int or not 5<=min_pairs<=200:
        raise ValueError("Minimum live comparison needs at least 5 paired tasks.")
    active,wall,cost=map(_number,(active_max,wall_max,cost_max))
    report=_local(lab,memory,source)
    live_ok=False
    if isinstance(smoke,dict):
        statuses=smoke.get("provider_status",{})
        live_ok=(smoke.get("schema_version")==1 and smoke.get("mode")=="live" and smoke.get("source_revision")==source
                 and smoke.get("stage")=="smoke_passed_local" and _sha(smoke.get("candidate_head"))
                 and smoke.get("cases_expected")==9 and smoke.get("cases_executed")==9
                 and smoke.get("cases_all_passed") is True and smoke.get("provider_calls_reserved")==2
                 and statuses.get("builder")=="completed_unverified"
                 and statuses.get("reviewer")=="completed_unverified")
    out={"smoke_receipt_valid":bool(live_ok),"paired_receipt_valid":False,"pairs":0,
         "distinct_tasks":0,"active_ratio":None,"wall_ratio":None,"cost_per_accepted_ratio":None,
         "acceptance_factory":None,"acceptance_manual":None,
         "note":"Receipt checks do not authenticate the source or replace human review."}
    blockers=[]
    if not report["engineering_ready"]: blockers.append("offline_engineering_gate_not_passed")
    if not live_ok: blockers.append("missing_successful_live_codex_smoke")
    if paired is None:
        blockers.append("missing_live_paired_comparison")
    else:
        from measure import compare
        comparison=compare(paired,require_live=True) # Validate task/base/model/evaluator and pair completeness.
        out["paired_acceptance"]=comparison["paired_acceptance"]
        if out["paired_acceptance"]["manual_only"]:
            blockers.append("factory_lost_a_manual_accepted_task")
        out["paired_receipt_valid"]=paired.get("factory_source_revision")==source
        if not out["paired_receipt_valid"]: blockers.append("live_comparison_for_different_or_missing_factory_revision")
        arms={c:[r for r in paired["runs"] if r["cohort"]==c] for c in ("manual","factory")}
        out["pairs"]=len(arms["manual"])
        out["distinct_tasks"]=len({r["task_sha256"] for r in arms["manual"]})
        if min(out["pairs"],out["distinct_tasks"])<min_pairs: blockers.append("too_few_distinct_live_pairs")
        passed={k:sum(r["accepted"] is True for r in rows) for k,rows in arms.items()}
        out["acceptance_manual"]=passed["manual"]
        out["acceptance_factory"]=passed["factory"]
        if not passed["manual"] or not passed["factory"] or passed["factory"]<passed["manual"]:
            blockers.append("acceptance_regressed_or_no_accepted_work")
        for field,label,maximum in (("human_active_seconds","active",active),("wall_seconds","wall",wall)):
            totals={k:sum(_number(r[field]) for r in rows) for k,rows in arms.items()}
            if totals["manual"]==0:
                blockers.append(label+"_baseline_missing")
            else:
                ratio=totals["factory"]/totals["manual"]
                out[label+"_ratio"]=_fmt(ratio)
                if ratio>maximum: blockers.append(label+"_target_not_met")
        costs={k:[a["cost_usd"] for r in rows for a in r["attempts"]] for k,rows in arms.items()}
        if any(v is None for group in costs.values() for v in group):
            blockers.append("unknown_cost_including_failed_attempts")
        elif passed["manual"] and passed["factory"]:
            baseline=sum(_number(v) for v in costs["manual"])/passed["manual"]
            result=sum(_number(v) for v in costs["factory"])/passed["factory"]
            if baseline==0:
                if result>0: blockers.append("cost_target_not_met")
                out["cost_ratio_note"]="Zero baseline; ratio is undefined even if both are zero."
            else:
                ratio=result/baseline
                out["cost_per_accepted_ratio"]=_fmt(ratio)
                if ratio>cost: blockers.append("cost_target_not_met")
    report["live"]=out
    report["policy"]={"min_live_pairs":min_pairs,"max_active_ratio":str(active),"max_wall_ratio":str(wall),
                      "max_cost_per_accepted_ratio":str(cost)}
    report["live_ready"]=not blockers
    report["blockers"]=blockers
    return report

def _read(path):
    with Path(path).open("rb") as f:
        raw=f.read(2097153)
    if len(raw)>2097152:
        raise ValueError("Evidence exceeds 2 MiB.")
    obj=json.loads(raw)
    if not isinstance(obj,dict):
        raise ValueError("Expected an evidence JSON object.")
    return obj

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    for k in ("lab","memory","source"):
        p.add_argument("--"+k,required=True)
    p.add_argument("--smoke");p.add_argument("--paired")
    p.add_argument("--require-live",action="store_true")
    p.add_argument("--min-pairs",type=int,default=5)
    p.add_argument("--max-active-ratio",default="0.80")
    p.add_argument("--max-wall-ratio",default="1.10")
    p.add_argument("--max-cost-ratio",default="1.00")
    a=p.parse_args(argv)
    try:
        report=evaluate(_read(a.lab),_read(a.memory),a.source,_read(a.smoke) if a.smoke else None,
                        _read(a.paired) if a.paired else None,min_pairs=a.min_pairs,
                        active_max=a.max_active_ratio,wall_max=a.max_wall_ratio,cost_max=a.max_cost_ratio)
        print(json.dumps(report,ensure_ascii=False,indent=2))
        return 0 if report["engineering_ready"] and (not a.require_live or report["live_ready"]) else 2
    except (ValueError,TypeError,KeyError,AttributeError,OSError) as exc:
        print("Evidence rejected:",str(exc),file=sys.stderr)
        return 1

if __name__=="__main__":
    sys.exit(main())
