"""Measure the local Factory quality gate on deterministic benign fixtures.

No model calls, user repos, network or deployment. Latency covers real local
create -> submit -> claim -> verify -> verdict operations in one process.
"""

from evidence_revision import source_revision
import argparse
import hashlib
import json
import math
import os
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from factory import Factory, FactoryError
from policy import PolicyError
from runner import RunnerConfigError

CASES = (
    ("accepted", "approved"),
    ("shipping_boundary", "semantic_rejection"),
    ("ram_ambiguity", "semantic_rejection"),
    ("lookup_unavailable", "semantic_rejection"),
    ("empty_suite", "zero_tests_rejected"),
    ("stale_revision", "stale_revision_rejected"),
)
# Truth lives outside the candidate. Inputs include just-below/at/above,
# a partial hardware name, unknown stock, and an unavailable dependency.
ORACLE = (
    (["shipping", 698999], 30000),
    (["shipping", 699000], 0),
    (["shipping", 699001], 0),
    (["shipping", 0], 30000),
    (["ram", None, "PRIME B760M-A"], "needs_confirmation"),
    (["ram", None, "PRIME B760M-A D4"], "DDR4"),
    (["ram", "b760m-a", None], "DDR5"),
    (["ram", None, ""], "needs_confirmation"),
    (["lookup", "cable", True], "in_stock"),
    (["lookup", "keyboard", True], "not_found"),
    (["lookup", "cable", False], "upstream_unavailable"),
    (["lookup", "keyboard", False], "upstream_unavailable"),
)
CORRECT = '''import json
import sys

def candidate(case):
    op, *args = case
    if op == "shipping":
        return 0 if args[0] >= 699000 else 30000
    if op == "ram":
        sku, label = args
        if label == "PRIME B760M-A D4":
            return "DDR4"
        if sku == "b760m-a":
            return "DDR5"
        return "needs_confirmation"
    if op == "lookup":
        sku, online = args
        if not online:
            return "upstream_unavailable"
        return "in_stock" if sku == "cable" else "not_found"
    raise ValueError("unsupported case")

print(json.dumps([candidate(case) for case in json.load(sys.stdin)]))
'''
SUITE = '''import json
import subprocess
import sys
from pathlib import Path

if len(sys.argv) == 2 and sys.argv[1] == "empty":
    print(json.dumps({"ran": 0, "passed": True}))
else:
    oracle = json.loads(Path(__file__).with_name("oracle.json").read_text(encoding="utf-8"))
    proc = subprocess.run([sys.executable, "-I", "-B", str(Path.cwd() / "candidate.py")],
                          input=json.dumps([case[0] for case in oracle]), capture_output=True,
                          text=True, check=True, timeout=4)
    expected = [case[1] for case in oracle]
    print(json.dumps({"ran": len(expected), "passed": json.loads(proc.stdout) == expected}))
'''


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _git(env, cwd, *argv):
    return subprocess.check_output(["git", *argv], env=env, cwd=cwd,
                                   stderr=subprocess.PIPE, text=True, timeout=15).strip()


def _setup(root):
    repo, trusted = root / "repository", root / "trusted"
    repo.mkdir()
    trusted.mkdir()
    home = root / "home"
    home.mkdir()
    env = {"PATH": os.defpath, "HOME": str(home), "LANG": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}
    _git(env, repo, "init", "-q", "--template=", "--object-format=sha1", "-b", "quality-lab")
    revisions = {}

    def commit(label, source):
        (repo / "candidate.py").write_text(source, encoding="utf-8", newline="\n")
        _git(env, repo, "add", "candidate.py")
        _git(env, repo, "-c", "user.name=Factory Fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "commit.gpgSign=false", "commit", "-qm", label)
        sha = _git(env, repo, "rev-parse", "HEAD")
        revisions[label] = sha
        return sha

    base = commit("base", "raise NotImplementedError\n")
    commit("accepted", CORRECT)
    for label, correct, defect in (
        ("shipping_boundary", "args[0] >= 699000", "args[0] > 699000"),
        ("ram_ambiguity", 'sku == "b760m-a"', 'sku == "b760m-a" or label == "PRIME B760M-A"'),
        ("lookup_unavailable", 'return "upstream_unavailable"', 'return "not_found"'),
    ):
        _git(env, repo, "checkout", "--quiet", "--detach", base)
        assert CORRECT.count(correct) == 1
        commit(label, CORRECT.replace(correct, defect))
    checker, oracle_file = trusted / "verify.py", trusted / "oracle.json"
    checker.write_text(SUITE, encoding="utf-8")
    oracle_file.write_text(json.dumps(ORACLE, separators=(",", ":")), encoding="utf-8")
    pins = {str(p): _sha(p.read_bytes()) for p in (checker, oracle_file)}
    policies = []
    for label, args in (("normal", []), ("empty", ["empty"])):
        path = trusted / (label + ".json")
        body = {"schema_version": 1, "trusted_files": pins,
                "checks": [{"id": "fixture", "argv": [sys.executable, "-I", "-B", str(checker), *args],
                            "evidence": "json", "timeout_s": 10}]}
        path.write_text(json.dumps(body), encoding="utf-8")
        policies.append(path)
    fixture_digest = _sha(json.dumps([revisions, ORACLE, SUITE], sort_keys=True).encode())
    return repo, revisions, policies, fixture_digest, _git(env, repo, "--version")


def _is_refused(action):
    try:
        action()
    except FactoryError:
        return True
    return False


def _scenario(factory, task, scenario, revisions):
    head = revisions.get(scenario, revisions["accepted"])
    factory.create(task, revisions["base"], "Meet the fixed fixture contract.", "Run the pinned oracle independently.")
    first = factory.submit(task, head, "builder")
    packet = factory.claim("reviewer", task=task)
    if not packet or packet["head"] != head or packet["revision"] != first["revision"]:
        return {"observed": "wrong_claim", "head": head}

    args = (task, packet["revision"], packet["head"], packet["reviewer"], packet["lease_token"])
    verdict = factory.verify(*args)["evidence"]
    detail = {"head": head, "proof_head": verdict["revision"], "observed": "unexpected_evidence"}
    if verdict["revision"] != head or len(verdict["checks"]) != 1:
        return detail
    check = verdict["checks"][0]
    reason, count = check["reason"], check.get("tests_run")
    detail.update(reason=reason, tests_run=count)
    if check["revision"] != head or check["returncode"] != 0:
        return detail

    def report_pass():
        return factory.report(*args, "pass", "Checked the exact submitted candidate against the fixture.")

    def approve():
        return factory.approve(task, packet["revision"], head, "operator")

    successful_proof = verdict["passed"] is True and reason == "tests_passed" and count == len(ORACLE)
    if scenario == "stale_revision" and successful_proof:
        newer = factory.submit(task, revisions["shipping_boundary"], "builder")
        report_refused = _is_refused(report_pass)
        approval_refused = _is_refused(approve)
        status = factory.status(task)
        reviews = status["reviews"]
        if (report_refused and approval_refused and newer["revision"] == first["revision"]+1 and
                status["revision"] == newer["revision"] and reviews[0]["status"] == "stale"):
            detail.update(observed="stale_revision_rejected", newer_head=newer["head"])
    elif scenario == "accepted" and successful_proof:
        report = report_pass()
        result = approve()
        if (report["state"] == "ready_for_approval" and result["state"] == "approved"
                and result["head"] == head and result["merged"] is False):
            detail.update(observed="approved")
    elif verdict["passed"] is False:
        if _is_refused(report_pass) and _is_refused(approve):
            if reason == "verifier_rejected" and count == len(ORACLE):
                detail.update(observed="semantic_rejection")
            elif reason == "zero_executed_tests" and count == 0:
                detail.update(observed="zero_tests_rejected")
    return detail


def latency_summary(values):
    """Return the measured nearest-rank percentiles over durations in ms."""
    measured = sorted(values)
    if not measured:
        raise ValueError("measurements are required")
    pick = lambda percentage: measured[math.ceil(percentage * len(measured))-1]
    return {"samples": len(measured), "p50": round(pick(.5), 3), "p95": round(pick(.95), 3),
            "min": round(measured[0], 3), "max": round(measured[-1], 3)}


def measure(iterations=5):
    if type(iterations) is not int or not 1 <= iterations <= 30:
        raise ValueError("iterations must be an integer from 1 to 30")
    with tempfile.TemporaryDirectory(prefix="factory-quality-lab-") as tmp:
        root = Path(tmp)
        repo, revisions, policies, fixture_sha, git_version = _setup(root)
        stores = tuple(Factory(root/"state.sqlite", repo, policy_path=policy) for policy in policies)
        case_rows = [{"id": name, "expected": expected, "matched": 0, "samples": []} for name, expected in CASES]
        pooled = []
        for iteration in range(iterations):
            # Alternate the order to avoid having the same test always warm a cache.
            rows = case_rows if iteration % 2 == 0 else reversed(case_rows)
            for row in rows:
                name = row["id"]
                factory = stores[name == "empty_suite"]
                start = time.perf_counter_ns()
                try:
                    sample = _scenario(factory, f"lab-{iteration+1}-{name}", name, revisions)
                except (FactoryError, PolicyError, RunnerConfigError, OSError, sqlite3.Error,
                        subprocess.SubprocessError) as exc:
                    sample = {"observed": "execution_error", "error_type": type(exc).__name__}
                duration = (time.perf_counter_ns() - start) / 1_000_000
                matched = sample["observed"] == row["expected"]
                row["matched"] += int(matched)
                row["samples"].append({**sample, "matched": matched, "duration_ms": round(duration, 3)})
                pooled.append(duration)
        for row in case_rows:
            row["latency_ms"] = latency_summary([sample["duration_ms"] for sample in row["samples"]])
    total, matched = len(CASES)*iterations, sum(row["matched"] for row in case_rows)
    return {"schema_version": 1, "evidence_kind": "offline_factory_benchmark",
            "ok": total == matched, "source_revision": source_revision(), "iterations": iterations, "cases_total": total, "cases_matched": matched,
            "fixture_sha256": fixture_sha, "fixture_checks_per_full_run": len(ORACLE), "cases": case_rows,
            "latency_ms": latency_summary(pooled), "latency_method": "nearest_rank; local wall clock; serial",
            "measurement_boundary": "Factory API create through final expected decision; setup excluded",
            "measured_at_utc": datetime.now(timezone.utc).isoformat(),
            "environment": {"python": platform.python_version(), "git": git_version,
                            "system": platform.system(), "machine": platform.machine(),
                            "sqlite": sqlite3.sqlite_version},
            "provider_calls": 0,
            "scope": "Synthetic offline gate only, not model accuracy, provider latency, or production throughput."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", default=5, type=int, help="number of samples per scenario (1–30)")
    args = parser.parse_args(argv)
    if not 1 <= args.iterations <= 30:
        parser.error("iterations must be between 1 and 30")
    try:
        result = measure(args.iterations)
    except (OSError, subprocess.SubprocessError) as exc:
        result = {"schema_version": 1, "evidence_kind": "offline_factory_benchmark",
                  "ok": False, "reason": type(exc).__name__, "provider_calls": 0}
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
