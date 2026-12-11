import concurrent.futures
import json
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
import uuid

import telemetry


def uid():
    return str(uuid.uuid4())


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "private.sqlite"
        self.project = uid()
        self.run = uid()

    def event(self, domain="run", phase="started", subject=None, kind="local", **extra):
        event = {"schema_version": 1, "event_id": uid(), "project_id": self.project,
                 "subject_id": self.run if subject is None else subject,
                 "evidence_kind": kind, "domain": domain, "phase": phase,
                 "occurred_at": "2025-05-02T08:00:00Z"}
        if domain in {"deploy", "rollback"}:
            event.update(revision="b" * 40, environment="staging")
        if domain == "run":
            if phase == "started":
                event["revision"] = "a" * 40
            else:
                event.update(revision="c" * 40, outcome="accepted", intervention="none")
        return event | extra

    def test_missing_is_explicit_does_not_create_database(self):
        report = telemetry.report(self.db, self.project, "live")
        self.assertEqual(report["status"], "not_recorded")
        self.assertEqual(report["runs"]["status"], "not_recorded")
        self.assertIsNone(report["runs"]["acceptance_fraction"])
        self.assertIsNone(report["runs"]["no_intervention_fraction"])
        self.assertIsNone(report["incidents"]["recovery_fraction"])
        self.assertFalse(self.db.exists())

    def test_redaction_before_creation_and_secure_durable_file(self):
        with self.assertRaises(telemetry.TelemetryError):
            telemetry.append(self.db, self.event(prompt="credentials not allowed"))
        self.assertFalse(self.db.exists())
        planned = self.event()
        self.assertEqual(telemetry.append(self.db, planned)["status"], "recorded")
        self.assertEqual(stat.S_IMODE(self.db.stat().st_mode), 0o600)
        for wrong in (planned | {"occurred_at": "2025-05-02T08:00:01Z"},
                      self.event(), self.event(phase="finished", intervention="email=test.invalid")):
            with self.assertRaises(telemetry.TelemetryError):
                telemetry.append(self.db, wrong)
        self.assertEqual(telemetry.report(self.db, self.project, "local")["runs"]["started"], 1)
        self.assertNotIn(b"test.invalid", self.db.read_bytes())

    def test_concurrent_replay_credits_exactly_once(self):
        receipt = self.event()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            statuses = list(pool.map(lambda _: telemetry.append(self.db, receipt)["status"], range(8)))
        self.assertEqual(statuses.count("recorded"), 1)
        self.assertEqual(statuses.count("duplicate"), 7)

    def test_matching_time_and_null_intervention(self):
        for value in [self.event(phase="finished"),
                      self.event(occurred_at="2025-02-30T08:00:00Z")]:
            with self.assertRaises(telemetry.TelemetryError):
                telemetry.append(self.db, value)
        telemetry.append(self.db, self.event())
        for value in [self.event(phase="finished", occurred_at="2025-05-02T07:00:00Z"),
                      self.event(phase="finished", kind="fixture")]:
            with self.assertRaises(telemetry.TelemetryError):
                telemetry.append(self.db, value)
        completed = self.event(phase="finished", occurred_at="2025-05-02T09:00:00Z",
                               intervention="unknown")
        telemetry.append(self.db, completed)
        early = telemetry.report(self.db, self.project, "local", until=completed["occurred_at"])
        self.assertEqual(early["runs"]["open_or_outside_window"], 1)
        self.assertIsNone(early["runs"]["acceptance_fraction"])
        later = telemetry.report(self.db, self.project, "local", until="2025-05-02T10:00:00Z")
        self.assertEqual(later["status"], "incomplete")
        self.assertEqual(later["runs"]["acceptance_fraction"], 1)
        self.assertIsNone(later["runs"]["no_intervention_fraction"])
        self.assertEqual(telemetry.report(self.db, self.project, "fixture")["status"], "not_recorded")
        self.assertEqual(telemetry.report(self.db, uid(), "local")["status"], "not_recorded")

    def test_incident_recovery_and_rollback_are_distinct_observations(self):
        incident, delivery, rollback = uid(), uid(), uid()
        telemetry.append(self.db, self.event("incident", subject=incident))
        self.assertIsNone(telemetry.report(self.db, self.project, "local")["incidents"]["recovery_fraction"])
        telemetry.append(self.db, self.event("incident", "finished", subject=incident, outcome="recovered"))
        telemetry.append(self.db, self.event("deploy", subject=delivery))
        undo = self.event("rollback", subject=rollback, revision="a" * 40, deployment_id=delivery)
        with self.assertRaises(telemetry.TelemetryError):
            telemetry.append(self.db, undo)
        with self.assertRaises(telemetry.TelemetryError):
            telemetry.append(self.db, self.event("deploy", "finished", subject=delivery,
                                                 outcome="succeeded", revision="d" * 40))
        telemetry.append(self.db, self.event("deploy", "finished", subject=delivery, outcome="succeeded"))
        with self.assertRaises(telemetry.TelemetryError):
            telemetry.append(self.db, undo | {"environment": "production"})
        telemetry.append(self.db, undo)
        telemetry.append(self.db, self.event("rollback", "finished", subject=rollback,
                                             revision="a" * 40, deployment_id=delivery, outcome="succeeded"))
        report = telemetry.report(self.db, self.project, "local")
        self.assertEqual(report["status"], "recorded")
        self.assertEqual(report["incidents"]["recovery_fraction"], 1)
        self.assertEqual(report["delivery"]["staging"]["deploy"]["outcomes"]["succeeded"], 1)
        self.assertEqual(report["delivery"]["staging"]["rollback"]["outcomes"]["succeeded"], 1)
        self.assertEqual(report["delivery"]["production"]["deploy"]["status"], "not_recorded")
        self.assertIn("DORA", report["unmeasured"])

    def test_cli_persistence_and_dedicated_database(self):
        cmd = [sys.executable, telemetry.__file__, "--db", str(self.db)]
        file = self.root / "receipt.json"
        file.write_text(json.dumps(self.event()), encoding="utf-8")
        appended = subprocess.run(cmd + ["append", "--receipt", str(file)],
                                  capture_output=True, text=True, timeout=10)
        self.assertEqual(appended.returncode, 0, appended.stderr)
        self.assertEqual(json.loads(appended.stdout)["status"], "recorded")
        options = ["report", "--project-id", self.project, "--evidence-kind", "local"]
        reported = subprocess.run(cmd + options, capture_output=True, text=True, timeout=10)
        self.assertEqual(json.loads(reported.stdout)["runs"]["started"], 1)
        foreign = self.root / "foreign.sqlite"
        with sqlite3.connect(foreign) as db:
            db.execute("CREATE TABLE unrelated (x int)")
        before = foreign.read_bytes()
        with self.assertRaises(telemetry.TelemetryError):
            telemetry.append(foreign, self.event())
        self.assertEqual(foreign.read_bytes(), before)

    def test_duplicate_json_rejected_without_echo(self):
        file = self.root / "payload.json"
        file.write_text('{"field":"do-not-echo","field":"repeat"}', encoding="utf-8")
        got = subprocess.run([sys.executable, telemetry.__file__, "--db", str(self.db),
                              "append", "--receipt", str(file)], capture_output=True, text=True, timeout=10)
        self.assertEqual(got.returncode, 2)
        self.assertNotIn("do-not-echo", got.stderr)
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()
