"""Single-shot supervised dispatch of an owner-pinned maintenance DAG.

Callbacks are trusted synchronous local capabilities with cooperative deadlines.
This module does not call a shell, provider, network, merge or publication API.
It cannot interrupt a stuck callback; a real adapter needs its own isolation and
timeout. A fixture is not a live provider run. Run only benign maintenance work.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from typing import Callable

from workflow_plan import PlanError, plan_workflow

_SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}\Z")
_AGENT = {"propose_patch", "require_independent_review"}


class DAGError(ValueError):
    """Plan, root, scope, evidence, or replay gate rejected."""


class _Unknown(DAGError):
    pass


@dataclass(frozen=True)
class Dispatch:
    node_id: str
    action: str
    project: str
    plan_sha256: str
    spec_sha256: str
    base_sha: str
    dependency_shas: tuple[str, ...]
    allowed_paths: tuple[str, ...]
    candidate_sha: str | None
    deadline_monotonic: float


@dataclass(frozen=True)
class RevisionObservation:
    """Independent read-back of base, exact included dependencies and tree delta.

    The adapter derives delta from the approved base plus declared dependency
    baselines for builds, and from the approved base for integration. Do not
    return trust claims copied from builder output.
    """
    revision: str
    base_sha: str
    dependency_shas: tuple[str, ...]
    changed_paths: tuple[str, ...]


@dataclass(frozen=True)
class TestEvidence:
    revision: str
    passed: bool
    tests_run: int
    evidence_sha256: str
    skipped: int = 0


@dataclass(frozen=True)
class ReviewEvidence:
    revision: str
    reviewer: str
    verdict: str
    evidence_sha256: str


@dataclass(frozen=True)
class Hooks:
    mode: str  # "fixture" or "operator_local"; neither verifies a provider run.
    builder_id: str
    reviewer_id: str
    read_base: Callable[[], str]
    propose: Callable[[Dispatch], str]
    inspect: Callable[[Dispatch], RevisionObservation]
    verify: Callable[[Dispatch], TestEvidence]
    review: Callable[[Dispatch], ReviewEvidence]
    select_integrated: Callable[[Dispatch], str]  # Select a pre-existing tree. Do not merge.
    verify_integrated: Callable[[Dispatch], TestEvidence]


def plan_digest(plan):
    """Canonical digest for an operator to read and pin."""
    try:
        raw = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                         allow_nan=False).encode("ascii")
    except (ValueError, TypeError, RecursionError):
        raise DAGError("Plan is not canonical JSON.") from None
    return hashlib.sha256(raw).hexdigest()


def _valid(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None and bool(value.strip("0"))


def _invoke(hook, *args):
    try:
        return hook(*args)
    except Exception:
        raise _Unknown("A trusted callback did not provide a confirmed result; inspect before any retry.") from None


def _observed(hooks, dispatch, candidate):
    if (not _valid(candidate, _SHA) or candidate == dispatch.base_sha
            or candidate in dispatch.dependency_shas):
        raise DAGError("Candidate must be a new exact revision for this stage.")
    d = replace(dispatch, candidate_sha=candidate)
    got = _invoke(hooks.inspect, d)
    if (type(got) is not RevisionObservation or got.revision != candidate or got.base_sha != d.base_sha
            or got.dependency_shas != d.dependency_shas):
        raise DAGError("Independent read-back did not bind the candidate, base and dependencies.")
    paths = got.changed_paths
    if (type(paths) is not tuple or not paths or len(paths) > len(d.allowed_paths)
            or any(not isinstance(p, str) or p not in d.allowed_paths for p in paths)
            or len(set(paths)) != len(paths)):
        raise DAGError("Candidate changed a path outside approved scope or has no verified changes.")
    return d, tuple(sorted(paths))


def _tests(e, revision):
    if (type(e) is not TestEvidence or e.revision != revision or e.passed is not True
            or type(e.tests_run) is not int or type(e.skipped) is not int
            or not 0 <= e.skipped < e.tests_run <= 1_000_000 or not _valid(e.evidence_sha256, _DIGEST)):
        raise DAGError("Expected exact, passing, count-bearing independent test evidence.")
    return e.evidence_sha256


class _Ledger:
    def __init__(self, path):
        self.path = Path(path).absolute()
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
            mode = self.path.lstat().st_mode
        except OSError:
            raise DAGError("Cannot open the owner-controlled ledger path.") from None
        if not stat.S_ISREG(mode) or (os.name == "posix" and stat.S_IMODE(mode) & 0o077):
            raise DAGError("Use a private regular ledger file outside all worktrees.")
        self.write("""CREATE TABLE IF NOT EXISTS dispatch_runs (
            id TEXT PRIMARY KEY, plan_sha TEXT NOT NULL UNIQUE, mode TEXT NOT NULL,
            status TEXT NOT NULL, reason TEXT)""")
        self.write("""CREATE TABLE IF NOT EXISTS dispatch_steps (
            run_id TEXT NOT NULL, node TEXT NOT NULL, status TEXT NOT NULL,
            revision TEXT, evidence_sha TEXT, elapsed_ms INTEGER,
            PRIMARY KEY(run_id, node))""")

    def write(self, statement, values=()):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10)) as db, db:
            db.execute(statement, values)

    def begin(self, run_id, digest, mode):
        try:
            self.write("INSERT INTO dispatch_runs VALUES (?,?,?,'running',NULL)", (run_id, digest, mode))
        except sqlite3.IntegrityError:
            raise DAGError("Run or plan already reserved; automatic resume/retry is forbidden.") from None

    def reserve(self, run_id, node):
        self.write("INSERT INTO dispatch_steps VALUES (?,?,'running',NULL,NULL,NULL)", (run_id, node))

    def record(self, run_id, node, status, revision, digest, elapsed):
        self.write("""UPDATE dispatch_steps SET status=?,revision=?,evidence_sha=?,elapsed_ms=?
                      WHERE run_id=? AND node=? AND status='running'""",
                   (status, revision, digest, elapsed, run_id, node))

    def finish(self, run_id, status, reason):
        self.write("UPDATE dispatch_runs SET status=?,reason=? WHERE id=? AND status='running'",
                   (status, reason, run_id))


def execute_dag(request, catalog, *, expected_plan_sha256, ledger_path, run_id, hooks,
                confirmed=False, resource_root=None):
    """Run approved nodes serially and only up to the human gate, never approve.

    Keep the ledger and callbacks outside agent ownership. Reuse references stay
    in the plan; executor does not inject them into callback inputs or prompts.
    """
    if confirmed is not True or not _valid(run_id, _ID):
        raise DAGError("Select a stable run ID and explicitly confirm the exact plan.")
    if (type(hooks) is not Hooks or hooks.mode not in ("fixture", "operator_local")
            or not _valid(hooks.builder_id, _ID) or not _valid(hooks.reviewer_id, _ID)
            or hooks.builder_id == hooks.reviewer_id or hooks.propose == hooks.review
            or not all(callable(h) for h in (hooks.read_base, hooks.propose, hooks.inspect, hooks.verify,
                                             hooks.review, hooks.select_integrated, hooks.verify_integrated))):
        raise DAGError("Explicit independent local callback roles are required.")
    try:
        plan = plan_workflow(request, catalog, resource_root=resource_root)
    except PlanError as exc:
        raise DAGError(str(exc)) from None
    digest = plan_digest(plan)
    if digest != expected_plan_sha256:
        raise DAGError("Regenerated plan differs from the approved plan SHA-256.")
    try:
        return _dispatch(plan, digest, _Ledger(ledger_path), run_id, hooks)
    except sqlite3.Error:
        raise DAGError("Ledger not confirmed; do not resume or retry automatically.") from None


def _dispatch(plan, digest, ledger, run_id, hooks):
    ledger.begin(run_id, digest, hooks.mode)
    base, caps = plan["base_sha"], plan["caps"]
    results, changed, calls, charged_ms = {}, {}, 0, 0
    status, reason, active = "awaiting_operator", None, None
    try:
        for node in plan["nodes"]:
            nid, action = node["id"], node["action"]
            if _invoke(hooks.read_base) != base:
                raise DAGError("Operator base changed or is unavailable; stop before dispatch.")
            if not all(dep in results for dep in node["depends_on"]):
                raise DAGError("Prerequisite does not have confirmed exact evidence.")
            if action == "await_operator_decision":
                break
            agent = action in _AGENT
            timeout = node["agent_timeout_s"] if agent else 300
            if agent and (calls >= caps["max_agent_calls"]
                          or charged_ms + timeout * 1000 > caps["max_agent_seconds"] * 1000):
                raise DAGError("Call or elapsed-time reservation exhausted; stop before dispatch.")
            started = time.monotonic()
            ledger.reserve(run_id, nid)
            active = (nid, started, agent, timeout)
            calls += int(agent)
            deps = tuple(results[s]["revision"] for s in node["depends_on"])
            d = Dispatch(nid, action, plan["project"], digest, plan["spec_sha256"], base, deps,
                         tuple(node.get("writable_paths", ())), None, started + timeout)
            evidence = None
            if action == "propose_patch":
                d, changed[nid] = _observed(hooks, d, _invoke(hooks.propose, d))
                revision = d.candidate_sha
                if revision in {rec["revision"] for rec in results.values()}:
                    raise DAGError("Different work items cannot reuse the same candidate revision.")
            elif action == "require_owner_check":
                revision = deps[0]
                evidence = _tests(_invoke(hooks.verify, replace(d, candidate_sha=revision)), revision)
            elif action == "require_independent_review":
                revision = deps[0]
                e = _invoke(hooks.review, replace(d, candidate_sha=revision))
                if (type(e) is not ReviewEvidence or e.revision != revision or e.reviewer != hooks.reviewer_id
                        or e.verdict != "pass" or not _valid(e.evidence_sha256, _DIGEST)):
                    raise DAGError("Independent reviewer did not accept this exact checked revision.")
                evidence = e.evidence_sha256
            elif action == "require_integrated_check":
                all_changed = tuple(sorted({p for paths in changed.values() for p in paths}))
                if len(deps) == 1:
                    d = replace(d, candidate_sha=deps[0], allowed_paths=all_changed)
                else:
                    d = replace(d, allowed_paths=all_changed)
                    d, paths = _observed(hooks, d, _invoke(hooks.select_integrated, d))
                    if paths != all_changed:
                        raise DAGError("Integrated tree omits part of the reviewed change scope.")
                revision = d.candidate_sha
                evidence = _tests(_invoke(hooks.verify_integrated, d), revision)
            else:
                raise DAGError("Unexpected action in regenerated maintenance graph.")
            if _invoke(hooks.read_base) != base:
                raise DAGError("Base changed during dispatch; no evidence transferred.")
            elapsed = int((time.monotonic() - started) * 1000 + 0.999)
            if elapsed > timeout * 1000:
                raise DAGError("Callback exceeded the cooperative elapsed allowance.")
            charged_ms += elapsed if agent else 0
            ledger.record(run_id, nid, "completed", revision, evidence, elapsed)
            active = None
            results[nid] = {"revision": revision, "evidence_sha256": evidence, "elapsed_ms": elapsed}
    except DAGError as exc:
        status = "needs_operator_inspection" if isinstance(exc, _Unknown) else "blocked"
        reason = str(exc)
        if active is not None:
            nid, started, agent, timeout = active
            elapsed = int((time.monotonic() - started) * 1000 + 0.999)
            charged_ms += max(elapsed, timeout * 1000) if agent else 0
            ledger.record(run_id, nid, "unknown" if isinstance(exc, _Unknown) else "blocked", None, None, elapsed)
    ledger.finish(run_id, status, reason)
    return {"run_id": run_id, "plan_sha256": digest, "mode": hooks.mode, "status": status, "reason": reason,
            "agent_dispatches": calls, "charged_agent_elapsed_ms": charged_ms, "steps": results,
            "operator_approved": False, "merged": False, "published": False, "live_provider_verified": False}
