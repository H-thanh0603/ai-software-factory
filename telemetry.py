"""Owner-submitted redacted Factory telemetry. No agent calls or external writes.

Only fixed enums, UUIDv4 identifiers, exact Git IDs and UTC seconds are stored.
Report metrics cover registered events only, not authenticated completeness;
fixture, local and live labels are never mixed.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys

SCHEMA_VERSION = 1
KINDS = {"fixture", "local", "live"}
COMMON = {"schema_version", "event_id", "project_id", "subject_id",
          "evidence_kind", "domain", "phase", "occurred_at"}
OUTCOMES = {
    "run": {"accepted", "rejected", "blocked"},
    "incident": {"recovered", "escalated", "unresolved"},
    "deploy": {"succeeded", "failed", "cancelled"},
    "rollback": {"succeeded", "failed", "cancelled"},
}
DELIVERY = {"deploy", "rollback"}
ENVIRONMENTS = {"staging", "production"}
INTERVENTIONS = {"none", "occurred", "unknown"}
UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
FULL_SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
UTC_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_MAX_RECEIPT = 8192
_SQL = """
CREATE TABLE IF NOT EXISTS telemetry_metadata(
  schema_version INTEGER PRIMARY KEY CHECK (schema_version = 1)
);
CREATE TABLE IF NOT EXISTS telemetry_events(
  id TEXT PRIMARY KEY,
  project TEXT NOT NULL,
  evidence_kind TEXT NOT NULL,
  domain TEXT NOT NULL,
  subject TEXT NOT NULL,
  phase TEXT NOT NULL,
  occurred_at TEXT NOT NULL,
  received_at TEXT NOT NULL,
  revision TEXT,
  outcome TEXT,
  intervention TEXT,
  environment TEXT,
  deployment TEXT,
  digest TEXT NOT NULL,
  UNIQUE(project, evidence_kind, domain, subject, phase)
);
CREATE INDEX IF NOT EXISTS telemetry_time
ON telemetry_events(project, evidence_kind, phase, occurred_at);
INSERT OR IGNORE INTO telemetry_metadata VALUES (1);
"""


class TelemetryError(ValueError):
    """The event or database is invalid; no evidence credited."""


def _choice(value, permitted, label):
    if not isinstance(value, str) or value not in permitted:
        raise TelemetryError(f"Invalid {label}")


def _match(value, pattern, label):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise TelemetryError(f"Invalid {label}")


def _utc(value):
    _match(value, UTC_TIME, "UTC timestamp (use YYYY-MM-DDTHH:MM:SSZ)")
    try:
        return datetime.fromisoformat(value[:-1]).replace(tzinfo=timezone.utc)
    except ValueError:
        raise TelemetryError("Invalid calendar timestamp") from None


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def validate(event):
    """Validate the entire receipt before writing; rejects unknown keys and free text."""
    if not isinstance(event, dict) or not COMMON <= set(event):
        raise TelemetryError("Missing receipt fields")
    if type(event["schema_version"]) is not int or event["schema_version"] != SCHEMA_VERSION:
        raise TelemetryError("Unsupported telemetry schema")
    for label in ("event_id", "project_id", "subject_id"):
        _match(event[label], UUID4, label)
    if len({event[part] for part in ("event_id", "project_id", "subject_id")}) != 3:
        raise TelemetryError("IDs must serve different roles")
    _choice(event["evidence_kind"], KINDS, "evidence_kind")
    domain, phase = event["domain"], event["phase"]
    _choice(domain, OUTCOMES, "domain")
    _choice(phase, {"started", "finished"}, "phase")
    timestamp = _utc(event["occurred_at"])
    if timestamp - _now() > timedelta(minutes=5):
        raise TelemetryError("An observed event may not be in the future")

    allowed = set(COMMON)
    if domain in DELIVERY:
        allowed.update(("revision", "environment"))
    if domain == "rollback":
        allowed.add("deployment_id")
    if domain == "run" and phase == "started":
        allowed.add("revision")
    if phase == "finished":
        allowed.add("outcome")
        _choice(event.get("outcome"), OUTCOMES[domain], "outcome")
        if domain == "run":
            allowed.add("intervention")
            _choice(event.get("intervention"), INTERVENTIONS, "intervention")
            if event["outcome"] == "accepted" or "revision" in event:
                allowed.add("revision")
    if set(event) != allowed:
        raise TelemetryError("Unexpected or missing fields for this event type")
    if "revision" in event:
        _match(event["revision"], FULL_SHA, "full Git revision")
    if domain in DELIVERY:
        _choice(event["environment"], ENVIRONMENTS, "environment")
    if domain == "rollback":
        _match(event["deployment_id"], UUID4, "deployment_id")
        if event["deployment_id"] in {event["event_id"], event["subject_id"], event["project_id"]}:
            raise TelemetryError("Rollback must reference a different deployment subject")
    return dict(event)


def _file(path, write):
    # Trusted operator-owned directory required. Refuse symlinks and nonregular files.
    path = Path(path).absolute()
    if write:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        if not write:
            return None
        raise
    if not stat.S_ISREG(mode):
        raise TelemetryError("Telemetry database must be a regular non-symlink file")
    return path


@contextmanager
def _database(path, write):
    path = _file(path, write)
    if path is None:
        yield None
        return
    uri = path.as_uri() + ("?mode=rw" if write else "?mode=ro")
    db = sqlite3.connect(uri, uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        if write:
            db.execute("BEGIN IMMEDIATE")
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        if write and not tables:
            for statement in _SQL.split(";"):
                if statement.strip():
                    db.execute(statement)
        elif tables != {"telemetry_metadata", "telemetry_events"}:
            raise TelemetryError("Telemetry database must be dedicated to this ledger")
        versions = db.execute("SELECT schema_version FROM telemetry_metadata").fetchall()
        if len(versions) != 1 or versions[0][0] != SCHEMA_VERSION:
            raise TelemetryError("Telemetry database schema mismatch")
        yield db
        if write:
            db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def append(path, receipt):
    """Persist one event, with idempotent retry and strict subject transitions."""
    ev = validate(receipt)
    payload = json.dumps(ev, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(payload.encode("ascii")).hexdigest()
    p, k, d, subject, phase = (ev[x] for x in (
        "project_id", "evidence_kind", "domain", "subject_id", "phase"))
    fingerprint = (p, k, d, subject)
    with _database(path, True) as db:
        existing = db.execute("SELECT digest FROM telemetry_events WHERE id=?", (ev["event_id"],)).fetchone()
        if existing:
            if existing["digest"] == digest:
                return {"status": "duplicate", "event_id": ev["event_id"]}
            raise TelemetryError("Event ID already used with different facts")
        states = {row["phase"]: row for row in db.execute(
            "SELECT * FROM telemetry_events WHERE project=? AND evidence_kind=? AND domain=? AND subject=?",
            fingerprint)}
        if phase in states:
            raise TelemetryError("Subject already has an event in this phase")
        if phase == "finished":
            start = states.get("started")
            if not start:
                raise TelemetryError("Completion needs a matching start in the same project and evidence class")
            if ev["occurred_at"] < start["occurred_at"]:
                raise TelemetryError("Completion precedes start")
            if d in DELIVERY and any(ev.get(key) != start[col] for key, col in (
                    ("revision", "revision"), ("environment", "environment"),
                    ("deployment_id", "deployment"))):
                raise TelemetryError("Delivery completion changed revision, environment or deployment link")
        if d == "rollback" and phase == "started":
            deployment = db.execute("""
                SELECT occurred_at, environment, revision FROM telemetry_events WHERE
                project=? AND evidence_kind=? AND domain='deploy' AND subject=? AND phase='finished'
                AND outcome IN ('succeeded','failed')
                """, (p, k, ev["deployment_id"])).fetchone()
            if (not deployment or deployment["environment"] != ev["environment"] or
                    deployment["revision"] == ev["revision"] or ev["occurred_at"] < deployment["occurred_at"]):
                raise TelemetryError("Rollback needs a prior delivery and a different target in the same environment")
        db.execute("""
          INSERT INTO telemetry_events
          (id,project,evidence_kind,domain,subject,phase,occurred_at,received_at,
           revision,outcome,intervention,environment,deployment,digest)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (ev["event_id"], *fingerprint, phase, ev["occurred_at"],
              _now().strftime("%Y-%m-%dT%H:%M:%SZ"), ev.get("revision"), ev.get("outcome"),
              ev.get("intervention"), ev.get("environment"), ev.get("deployment_id"), digest))
    return {"status": "recorded", "event_id": ev["event_id"]}


def _group(domain, stats):
    outcomes = {name: stats.get(name, 0) for name in sorted(OUTCOMES[domain])}
    all_started = stats.get("started", 0)
    finished = sum(outcomes.values())
    return {"status": "not_recorded" if not all_started else
            "incomplete" if all_started != finished else "recorded",
            "started": all_started, "finished": finished,
            "open_or_outside_window": all_started - finished, "outcomes": outcomes}


def _fraction(n, d):
    return round(n / d, 6) if d else None


def report(path, project_id, evidence_kind, *, since=None, until=None):
    """Summarize start cohorts [since, until) with terminals before until, never merge classes."""
    _match(project_id, UUID4, "project_id")
    _choice(evidence_kind, KINDS, "evidence_kind")
    if since is not None:
        _utc(since)
    if until is not None:
        _utc(until)
    if since is not None and until is not None and since >= until:
        raise TelemetryError("Since must precede until")
    lower, upper = since or "0000-01-01T00:00:00Z", until or "9999-12-31T23:59:59Z"
    with _database(path, False) as db:
        rows = [] if db is None else db.execute("""
            SELECT a.domain,a.environment,b.outcome,b.intervention,count(*) AS n
            FROM telemetry_events AS a LEFT JOIN telemetry_events AS b
            ON a.project=b.project AND a.evidence_kind=b.evidence_kind AND a.domain=b.domain
            AND a.subject=b.subject AND b.phase='finished' AND b.occurred_at < ?
            WHERE a.project=? AND a.evidence_kind=? AND a.phase='started'
            AND a.occurred_at >= ? AND a.occurred_at < ?
            GROUP BY a.domain,a.environment,b.outcome,b.intervention
            """, (upper, project_id, evidence_kind, lower, upper)).fetchall()
    counts = {}
    for row in rows:
        slot = counts.setdefault((row["domain"], row["environment"]), {})
        n = row["n"]
        slot["started"] = slot.get("started", 0) + n
        for key in (row["outcome"], row["intervention"]):
            if key is not None:
                slot[key] = slot.get(key, 0) + n
    seen = sum(group["started"] for group in counts.values())
    runs_raw = counts.get(("run", None), {})
    runs = _group("run", runs_raw)
    runs["intervention"] = {name: runs_raw.get(name, 0) for name in sorted(INTERVENTIONS)}
    if runs["intervention"]["unknown"]:
        runs["status"] = "incomplete"
    runs["acceptance_fraction"] = (
        _fraction(runs["outcomes"]["accepted"], runs["started"]) if runs["open_or_outside_window"] == 0 else None)
    runs["no_intervention_fraction"] = (
        _fraction(runs["intervention"]["none"], runs["started"])
        if runs["open_or_outside_window"] == 0 and runs["intervention"]["unknown"] == 0 else None)
    incidents = _group("incident", counts.get(("incident", None), {}))
    incidents["recovery_fraction"] = (
        _fraction(incidents["outcomes"]["recovered"], incidents["started"])
        if incidents["open_or_outside_window"] == 0 else None)
    delivery = {env: {d: _group(d, counts.get((d, env), {})) for d in ("deploy", "rollback")}
                for env in sorted(ENVIRONMENTS)}
    any_open = (runs["open_or_outside_window"] or incidents["open_or_outside_window"] or
                any(group["open_or_outside_window"] for env in delivery.values() for group in env.values()))
    return {
        "schema_version": SCHEMA_VERSION, "project_id": project_id, "evidence_kind": evidence_kind,
        "status": ("not_recorded" if not seen else "incomplete" if any_open or
                   runs["intervention"]["unknown"] else "recorded"),
        "since_inclusive": since, "until_exclusive": until, "source": "operator_submitted",
        "scope": "registered starts only; no independent proof of coverage or production activity",
        "runs": runs, "incidents": incidents, "delivery": delivery,
        "unmeasured": ["audit_coverage", "unauthorized_actions", "DORA", "alert_delivery"],
    }


def _strict_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise TelemetryError("Duplicate JSON field")
        obj[key] = value
    return obj


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, required=True, help="operator-owned path; never commit this ledger")
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("append", help="record one schema-1 JSON receipt")
    a.add_argument("--receipt", type=Path, required=True)
    r = sub.add_parser("report", help="read aggregate counts without opening user projects")
    r.add_argument("--project-id", required=True)
    r.add_argument("--evidence-kind", required=True, choices=sorted(KINDS))
    r.add_argument("--since")
    r.add_argument("--until")
    args = p.parse_args(argv)
    try:
        if args.command == "append":
            with args.receipt.open("rb") as file:
                raw = file.read(_MAX_RECEIPT + 1)
            if len(raw) > _MAX_RECEIPT:
                raise TelemetryError("Receipt size exceeds limit")
            result = append(args.db, json.loads(raw, object_pairs_hook=_strict_object))
        else:
            result = report(args.db, args.project_id, args.evidence_kind, since=args.since, until=args.until)
    except (TelemetryError, OSError, ValueError, sqlite3.Error, RecursionError):
        # Parser/DB exceptions can include file names or user-supplied data.
        print('{"status":"telemetry_unavailable_or_rejected"}', file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
