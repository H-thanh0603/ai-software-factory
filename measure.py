"""Compare matched manual and factory coding receipts; no price or ROI estimates."""
import argparse
from decimal import Context, Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
import json
from pathlib import Path
import re
import sys

_KINDS = {"fixture", "local", "live"}
_COHORTS = ("manual", "factory")
_PHASES = {"build", "review", "rework"}
_OUTCOMES = {"completed", "failed", "blocked"}
_DOCUMENT = {"schema_version", "evidence_kind", "runs"}
_RUN = {
    "pair_id", "cohort", "task_sha256", "base_commit", "model", "evaluator_sha256", "accepted",
    "checks_expected", "checks_executed", "checks_passed", "human_active_seconds",
    "wall_seconds", "attempts",
}
_ATTEMPT = {"phase", "outcome", "cost_usd"}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_BASE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_ARITHMETIC = Context(prec=32, rounding=ROUND_HALF_EVEN)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@#+/-]{0,179}")
_NUMBER = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_MAX_FILE = 2 * 1024 * 1024
_MAX_RUNS = 1000
_MAX_ATTEMPTS_PER_RUN = 100
_MAX_SECONDS = 604800
_MAX_COST_USD = 1000000


class MeasureError(ValueError):
    """The receipts do not support the advertised comparison."""


def _keys(value, names, label):
    if not isinstance(value, dict) or set(value) != names:
        raise MeasureError(f"Invalid {label} fields")


def _one_of(value, values, label):
    if not isinstance(value, str) or value not in values:
        raise MeasureError(f"Invalid {label}")


def _matches(value, pattern, label):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise MeasureError(f"Invalid {label}")


def _int_range(value, minimum, maximum, label):
    if type(value) is not int or not minimum <= value <= maximum:
        raise MeasureError(f"Invalid {label}")


def _decimal(value, maximum, places, label):
    if type(value) not in (int, float, str, Decimal):
        raise MeasureError(f"Invalid {label}")
    # Limit numeric text and magnitude before doing arithmetic or rendering decimals.
    if isinstance(value, int) and not 0 <= value <= maximum:
        raise MeasureError(f"Invalid {label}")
    text = str(value)
    if len(text) > 64 or not _NUMBER.fullmatch(text):
        raise MeasureError(f"Invalid {label}")
    try:
        num = Decimal(text)
    except InvalidOperation:
        raise MeasureError(f"Invalid {label}") from None
    if not 0 <= num <= maximum or (num != 0 and num.as_tuple().exponent < -places):
        raise MeasureError(f"Invalid {label}: outside range or too many decimal places")
    return Decimal(0) if num == 0 else num


def _run(value):
    _keys(value, _RUN, "run")
    _matches(value["pair_id"], _ID, "pair ID")
    _one_of(value["cohort"], _COHORTS, "cohort")
    for key in ("task_sha256", "evaluator_sha256"):
        _matches(value[key], _SHA256, key)
    _matches(value["base_commit"], _BASE, "full starting commit")
    _matches(value["model"], _MODEL, "model profile")
    if type(value["accepted"]) is not bool:
        raise MeasureError("accepted must be a boolean")
    expected, executed, passed = (value[key] for key in (
        "checks_expected", "checks_executed", "checks_passed"))
    _int_range(expected, 1, 100000, "expected case count")
    _int_range(executed, 0, expected, "executed case count")
    _int_range(passed, 0, executed, "passed case count")
    human = _decimal(value["human_active_seconds"], _MAX_SECONDS, 3, "human-active seconds")
    wall = _decimal(value["wall_seconds"], _MAX_SECONDS, 3, "wall seconds")
    if human > wall:
        raise MeasureError("Human-active seconds must not exceed wall seconds; measure the same one operator")
    attempts = value["attempts"]
    if not isinstance(attempts, list) or not 1 <= len(attempts) <= _MAX_ATTEMPTS_PER_RUN:
        raise MeasureError("Each run must account for at least one attempt")
    phases_completed, costs = set(), []
    for attempt in attempts:
        _keys(attempt, _ATTEMPT, "attempt")
        _one_of(attempt["phase"], _PHASES, "attempt phase")
        _one_of(attempt["outcome"], _OUTCOMES, "attempt outcome")
        if attempt["outcome"] == "completed":
            phases_completed.add(attempt["phase"])
        raw = attempt["cost_usd"]
        costs.append(None if raw is None else _decimal(raw, _MAX_COST_USD, 9, "attempt cost USD"))
    if attempts[0]["phase"] != "build":
        raise MeasureError("First attempt in each run must be the build phase")
    if value["accepted"] and (passed != expected or not {"build", "review"} <= phases_completed):
        raise MeasureError("An accepted run requires completed build and review and all expected cases passed")
    return value | {"human_active_seconds": human, "wall_seconds": wall, "_costs": costs}


def _usd(value):
    if value is None:
        return None
    with localcontext(_ARITHMETIC):
        text = format(value.quantize(Decimal("0.000000000001")), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _seconds(value):
    return float(round(value, 3))


def _totals(runs):
    count = len(runs)
    accepted = sum(run["accepted"] for run in runs)
    all_costs = [cost for run in runs for cost in run["_costs"]]
    known = [cost for cost in all_costs if cost is not None]
    known_total = sum(known, Decimal(0))
    total = known_total if len(known) == len(all_costs) else None
    active = sum(run["human_active_seconds"] for run in runs)
    wall = sum(run["wall_seconds"] for run in runs)
    expected = sum(run["checks_expected"] for run in runs)
    executed = sum(run["checks_executed"] for run in runs)
    passed = sum(run["checks_passed"] for run in runs)
    return {
        "runs": count, "accepted_runs": accepted, "not_accepted_runs": count - accepted,
        "case_counts": {"expected": expected, "executed": executed, "passed": passed,
                        "executed_not_passed": executed - passed, "not_executed": expected - executed},
        "time": {
            "human_active_seconds_total": _seconds(active),
            "human_active_seconds_mean": _seconds(active / count),
            "wall_seconds_total": _seconds(wall), "wall_seconds_mean": _seconds(wall / count),
        },
        "cost": {
            "attempts": len(all_costs), "unknown_cost_attempts": len(all_costs) - len(known),
            "complete": total is not None,
            "attempts_by_phase": {phase: sum(a["phase"] == phase for r in runs for a in r["attempts"])
                                  for phase in sorted(_PHASES)},
            "attempts_by_outcome": {outcome: sum(a["outcome"] == outcome for r in runs for a in r["attempts"])
                                    for outcome in sorted(_OUTCOMES)},
            "known_cost_usd_subtotal": _usd(known_total) if known else None,
            "total_usd": _usd(total),
            "usd_per_accepted_run": _usd(total / accepted) if accepted and total is not None else None,
        },
    }


def compare(receipts, *, require_live=False):
    """Compare a fully paired, operator-recorded experiment.

    A run is one task submission (accepted or not) with every attempt included.
    Use the same model profile, task/spec, starting commit, evaluator and number of expected
    cases in each pair. Separate engine calls cost USD only when observed;
    human labor is represented separately as measured active seconds.
    """
    scoped = isinstance(receipts, dict) and "factory_source_revision" in receipts
    _keys(receipts, _DOCUMENT | ({"factory_source_revision"} if scoped else set()), "receipt document")
    if scoped:
        _matches(receipts["factory_source_revision"], _BASE, "Factory source revision")
    if type(receipts["schema_version"]) is not int or receipts["schema_version"] != 1:
        raise MeasureError("Unsupported receipt schema version")
    kind = receipts["evidence_kind"]
    _one_of(kind, _KINDS, "evidence kind")
    if require_live and kind != "live":
        raise MeasureError("Fixture or local evidence cannot support a live ROI comparison")
    raw = receipts["runs"]
    if not isinstance(raw, list) or not 2 <= len(raw) <= _MAX_RUNS or len(raw) % 2:
        raise MeasureError("Receipts must contain complete manual/factory pairs")
    groups = {}
    for value in raw:
        run = _run(value)
        if kind == "live" and run["wall_seconds"] <= 0:
            raise MeasureError("Live runs require positive wall time")
        pair = groups.setdefault(run["pair_id"], {})
        if run["cohort"] in pair:
            raise MeasureError("Duplicate receipt for one side of a pair")
        pair[run["cohort"]] = run
    fixed = ("task_sha256", "base_commit", "model", "evaluator_sha256", "checks_expected")
    for pair in groups.values():
        if set(pair) != set(_COHORTS):
            raise MeasureError("Missing manual or factory receipt for a pair")
        if any(pair["manual"][field] != pair["factory"][field] for field in fixed):
            raise MeasureError("Each pair must use identical task, starting commit, model, evaluator and expected case count")
    paired_acceptance = {key: [] for key in ("both", "factory_only", "manual_only", "neither")}
    for name, pair in sorted(groups.items()):
        manual, factory = (pair[c]["accepted"] for c in ("manual", "factory"))
        key = "both" if manual and factory else "manual_only" if manual else "factory_only" if factory else "neither"
        paired_acceptance[key].append(name)
    # Bound the context independently of the embedding application's Decimal settings.
    with localcontext(_ARITHMETIC):
        cohorts = {name: _totals([pair[name] for pair in groups.values()]) for name in _COHORTS}
        m, f = cohorts["manual"], cohorts["factory"]
        m_cost, f_cost = (side["cost"]["usd_per_accepted_run"] for side in (m, f))
        delta = {
            "accepted_runs": f["accepted_runs"] - m["accepted_runs"],
            "checks_passed": f["case_counts"]["passed"] - m["case_counts"]["passed"],
            "human_active_seconds_total": round(
                f["time"]["human_active_seconds_total"] - m["time"]["human_active_seconds_total"], 3),
            "wall_seconds_total": round(f["time"]["wall_seconds_total"] - m["time"]["wall_seconds_total"], 3),
            "usd_per_accepted_run": _usd(Decimal(f_cost) - Decimal(m_cost))
            if f_cost is not None and m_cost is not None else None,
        }
    return {
        "schema_version": 1, "evidence_kind": kind, "evidence_operator_reported": True,
        "comparison_scope": "matched receipts only; not a general ROI claim",
        "non_live_cannot_support_live_roi": kind != "live",
        "factory_source_revision": receipts.get("factory_source_revision"),
        "matched_pairs": len(groups),
        "distinct_tasks": len({pool["manual"]["task_sha256"] for pool in groups.values()}),
        "cohorts": cohorts, "factory_minus_manual": delta, "paired_acceptance": paired_acceptance,
    }


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise MeasureError("Duplicate JSON object field")
        obj[key] = value
    return obj


def _nonfinite(_):
    raise MeasureError("Non-finite JSON number")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Receipts must attest every build, review and rework, including failed attempts. "
        "Use null for unmeasured cost; use 0 only when observed, not when unknown."
    ))
    parser.add_argument("receipts", type=Path, help="schema-1 JSON document")
    parser.add_argument("--require-live", action="store_true", help="reject fixture and local labels")
    args = parser.parse_args(argv)
    try:
        with args.receipts.open("rb") as file:
            raw = file.read(_MAX_FILE + 1)
        if len(raw) > _MAX_FILE:
            raise MeasureError("Receipts file is too large")
        doc = json.loads(raw, parse_float=Decimal, parse_constant=_nonfinite,
                         object_pairs_hook=_unique_object)
        report = compare(doc, require_live=args.require_live)
    except MeasureError as exc:
        print(f"Measurement refused: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError, RecursionError):
        print("Measurement refused: unreadable or invalid JSON receipts.", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
