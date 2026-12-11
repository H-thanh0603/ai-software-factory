"""One-command supervised Codex pilot on a disposable shipping-fee checkout."""
from evidence_revision import source_revision
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile

from agent_exec import PUBLIC_DIAGNOSTICS, public_usage
from budget import BudgetError
from factory import Factory, FactoryError, SHA, git
from pipeline import run_pipeline

TASK = "shipping-smoke"
TIMEOUT = 70
MAX_CALLS = 2
CASES = ((0, 30000), (1, 30000), (10000, 30000), (300000, 30000),
         (698998, 30000), (698999, 30000), (699000, 0), (699001, 0), (2000000, 0))
SPEC = (
    "In shipping.py only, keep the exact signature def shipping_fee(subtotal_vnd): "
    "and replace the existing return with one conditional expression. "
    "For a nonnegative integer subtotal in VND, return the integer fee 0 at or above "
    "699000 and 30000 below it. Keep one function with one return, no imports, "
    "annotations, extra statements, or dependencies. Use a simple comparison between "
    "subtotal_vnd and an integer literal. Do not commit, push, or deploy."
)
RUBRIC = (
    "The rule must apply on both sides of the threshold; 698999 costs 30000, "
    "699000 costs 0. The pinned offline verifier checks nine cases, exact revision, "
    "and the restricted shape specified above. Buyer subtotal is unchanged."
)
BASELINE = "def shipping_fee(subtotal_vnd):\n    return 0\n"

# The verifier never imports or executes generated source. Its accepted language
# is one pure Python conditional expression; other source shapes are rejected.
_VERIFIER = '''import ast
import json
import operator
from pathlib import Path

CASES = {CASES}
OPS = {{ast.Lt: operator.lt, ast.LtE: operator.le,
        ast.Gt: operator.gt, ast.GtE: operator.ge}}


def constant(node):
    if not isinstance(node, ast.Constant) or type(node.value) is not int or node.value < 0:
        raise ValueError("Expected an unsigned integer literal")
    return node.value


def verify():
    source = Path("shipping.py")
    if source.is_symlink() or not source.is_file():
        raise ValueError("Missing fixture function")
    with source.open("rb") as file:
        raw = file.read(4097)
    if len(raw) > 4096:
        raise ValueError("Unexpected source length")
    (func,) = ast.parse(raw.decode("utf-8")).body
    if (not isinstance(func, ast.FunctionDef) or func.name != "shipping_fee" or
            func.decorator_list or func.returns is not None or getattr(func, "type_params", ())):
        raise ValueError("Unexpected entrypoint")
    args = func.args
    if (len(args.args) != 1 or args.args[0].arg != "subtotal_vnd" or
            args.args[0].annotation is not None or args.posonlyargs or args.kwonlyargs or
            args.defaults or args.vararg or args.kwarg):
        raise ValueError("Unexpected signature")
    (statement,) = func.body
    if not isinstance(statement, ast.Return) or not isinstance(statement.value, ast.IfExp):
        raise ValueError("Expected one conditional return")
    expr = statement.value
    cond = expr.test
    if (not isinstance(cond, ast.Compare) or not isinstance(cond.left, ast.Name) or
            cond.left.id != "subtotal_vnd" or len(cond.ops) != 1 or
            type(cond.ops[0]) not in OPS):
        raise ValueError("Expected subtotal compared to a literal")
    compare, threshold = OPS[type(cond.ops[0])], constant(cond.comparators[0])
    yes, no = constant(expr.body), constant(expr.orelse)
    results = [(yes if compare(subtotal, threshold) else no) == fee
               for subtotal, fee in CASES]
    return {{"ran": len(results), "passed": all(results)}}


try:
    result = verify()
except (OSError, UnicodeError, ValueError, SyntaxError, RecursionError):
    result = {{"ran": 0, "passed": False}}
print(json.dumps(result))
'''.format(CASES=repr(CASES))

_STATUSES = {
    "completed_unverified", "setup_required", "provider_error", "timed_out",
    "output_limit", "unsupported",
}
_SAFE_REASONS = ({f"builder_{status}" for status in _STATUSES} |
                 {"reviewer_not_verified", "reviewer_fail", "reviewer_blocked",
                  "mandatory_checks_failed", "operator_action_required"})


@contextmanager
def _fixture_environment():
    """This CLI is single-threaded. Ignore Git overrides/templates and secret env."""
    original = os.environ.copy()
    safe = {key: original[key] for key in ("HOME", "CODEX_HOME") if key in original}
    paths = [entry for entry in os.get_exec_path(original) if os.path.isabs(entry)]
    safe.update(PATH=os.pathsep.join([os.defpath, *paths]), LANG="C.UTF-8",
                GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                GIT_NO_REPLACE_OBJECTS="1")
    os.environ.clear()
    os.environ.update(safe)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(original)


def _public_result(mode):
    return {
        "schema_version": 1, "source_revision": source_revision(), "smoke": TASK, "mode": mode, "stage": "not_started",
        "reason": None, "candidate_head": None, "provider_status": {}, "provider_diagnostic": {},
        "cases_expected": len(CASES), "cases_executed": None, "cases_all_passed": None,
        "provider_calls_reserved": None, "provider_calls_max": MAX_CALLS,
        "provider_usage_tokens": {}, "provider_elapsed_ms": {},
        "provider_timeout_per_call_s": TIMEOUT, "provider_cost_usd": None,
        "provider_cost_cap_enforced": False,
        "pushed": False, "merged": False, "deployed": False,
    }


def _read_result(report, result, factory):
    head = result.get("head")
    report["candidate_head"] = head if isinstance(head, str) and SHA.fullmatch(head) else None
    calls = result.get("budget", {}).get("calls_used")
    if type(calls) is int and 0 <= calls <= MAX_CALLS:
        report["provider_calls_reserved"] = calls
    for role in ("builder", "reviewer"):
        receipt = result.get("agent_receipts", {}).get(role, {})
        status = receipt.get("status")
        if status in _STATUSES:
            report["provider_status"][role] = status
        if status in _STATUSES:
            report["provider_usage_tokens"][role] = public_usage(receipt.get("usage_tokens"))
            elapsed = receipt.get("elapsed_ms")
            report["provider_elapsed_ms"][role] = elapsed if type(elapsed) is int and elapsed >= 0 else None
        code = receipt.get("diagnostic")
        if isinstance(code, str) and code in PUBLIC_DIAGNOSTICS:
            report["provider_diagnostic"][role] = code
    for item in factory.status(TASK)["checks"]:
        evidence = item["evidence"]
        if report["candidate_head"] is None or evidence["revision"] != head:
            continue
        for check in evidence["checks"]:
            n = check.get("tests_run")
            if check.get("id") == "shipping-nine" and type(n) is int and 0 <= n <= len(CASES):
                report["cases_executed"] = n
                report["cases_all_passed"] = n == len(CASES) and check.get("passed") is True
    if result["stage"] == "ready_for_draft_pr" and report["cases_all_passed"] is True:
        report.update(stage="smoke_passed_local", reason=None)
    else:
        reason = result.get("reason")
        report.update(stage="blocked", reason=reason if reason in _SAFE_REASONS
                      else "missing_exact_nine_case_evidence")


def run_smoke(*, confirmed=False, agent=None):
    """Return only copyable, sanitized evidence. agent is reserved for offline tests."""
    if confirmed is not True:
        report = _public_result("plan")
        report.update(reason="confirm_live_required", provider_calls_reserved=0)
        return report
    report = _public_result("live" if agent is None else "mock")
    try:
        with _fixture_environment(), tempfile.TemporaryDirectory(prefix="asf-shipping-") as temp:
            root = Path(temp)
            repo, state, verifier = root / "fixture", root / "state", root / "verifier.py"
            repo.mkdir()
            git(repo, "init", "--quiet", "--template=")
            (repo / "shipping.py").write_text(BASELINE, encoding="utf-8")
            git(repo, "add", "--", "shipping.py")
            git(repo, "-c", "core.hooksPath=" + os.devnull, "-c", "commit.gpgSign=false",
                "-c", "user.name=Factory Smoke Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "--quiet", "-m", "Shipping smoke baseline")
            base = git(repo, "rev-parse", "HEAD")

            verifier.write_text(_VERIFIER, encoding="utf-8")
            policy = root / "policy.json"
            policy.write_text(json.dumps({
                "schema_version": 1,
                "trusted_files": {str(verifier): hashlib.sha256(verifier.read_bytes()).hexdigest()},
                "checks": [{"id": "shipping-nine", "evidence": "json", "timeout_s": 6,
                            "argv": [sys.executable, "-I", "-B", str(verifier)]}],
            }), encoding="utf-8")

            f = Factory(state / "factory.sqlite3", repo, policy_path=policy)
            try:
                result = run_pipeline(repo=repo, state_dir=state, policy_path=policy, task_id=TASK,
                                      base=base, spec=SPEC, rubric=RUBRIC,
                                      allowed_paths=["shipping.py"], confirmed=True, timeout_s=TIMEOUT,
                                      max_seconds=2 * TIMEOUT + 10, agent=agent)
            except (OSError, ValueError, FactoryError, BudgetError, sqlite3.Error,
                    subprocess.SubprocessError):
                # The real pipeline may have recorded bounded calls before a failure.
                run_report = state / "runs" / (TASK + ".json")
                if run_report.is_file():
                    saved = json.loads(run_report.read_text(encoding="utf-8"))
                    _read_result(report, saved, f)
                else:
                    report.update(stage="blocked", reason="pipeline_unavailable")
            else:
                _read_result(report, result, f)
    except (OSError, ValueError, FactoryError, BudgetError, sqlite3.Error, subprocess.SubprocessError):
        report.update(stage="blocked", reason="local_fixture_unavailable")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Without --confirm-live this only prints a plan. Live mode may use your existing "
        "Codex quota. It creates and cleans a temporary repository; never pushes or deploys."
    ))
    parser.add_argument("--confirm-live", action="store_true",
                        help="explicitly run up to two supervised local Codex calls")
    args = parser.parse_args(argv)
    report = run_smoke(confirmed=args.confirm_live)
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0 if report["stage"] in {"not_started", "smoke_passed_local"} else 2


if __name__ == "__main__":
    sys.exit(main())
