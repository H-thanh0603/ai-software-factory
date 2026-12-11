"""Project/version-scoped, operator-curated lessons; never injected into prompts.

Use a private operator-owned SQLite file outside agent checkouts. Candidate and
evidence digests are operator-attested citations, not signatures or proof of
pass/fail. Store a short sanitized lesson, not raw logs, prompts, or secrets.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time


DEFAULT_TTL_DAYS = 90
MAX_LESSONS_PER_PROJECT = 500
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TABLE = """CREATE TABLE IF NOT EXISTS owner_lessons (
    project TEXT NOT NULL, lesson_id TEXT NOT NULL, version TEXT NOT NULL,
    text TEXT NOT NULL, candidate_sha TEXT NOT NULL, evidence_sha256 TEXT NOT NULL,
    operator TEXT NOT NULL, added_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
    PRIMARY KEY (project, lesson_id)
)"""


class MemoryError(ValueError):
    """Invalid lesson or unavailable local lesson store."""


def _identifier(value, label):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise MemoryError(f"Invalid {label}: use 1–64 ASCII letters, digits, dots, underscores or hyphens.")
    return value


def _text(value, limit, label):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(ord(c) < 32 and c not in "\n\r\t" for c in value)):
        raise MemoryError(f"Invalid {label}: use 1–{limit} characters of ordinary text.")
    return value.strip()


def _digest(value, pattern, label):
    if not isinstance(value, str) or not pattern.fullmatch(value) or not value.strip("0"):
        raise MemoryError(f"A full lowercase {label} digest is required.")
    return value


def _confirm(value):
    if value is not True:
        raise MemoryError("This operation requires explicit operator confirmation.")


class FactoryMemory:
    def __init__(self, db, project, *, clock=time.time):
        self._project = _identifier(project, "project")
        if str(db) == ":memory:":
            raise MemoryError("Select a persistent, operator-owned SQLite file.")
        self._db = Path(db).absolute()
        self._clock = clock

    @contextmanager
    def _connect(self, *, write=False, create=False):
        db = None
        try:
            if create:
                self._db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    fd = os.open(self._db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    pass
                else:
                    os.close(fd)
            try:
                metadata = self._db.lstat()
            except FileNotFoundError:
                if create:
                    raise
                yield None
                return
            if (not stat.S_ISREG(metadata.st_mode)
                    or (os.name == "posix" and stat.S_IMODE(metadata.st_mode) & 0o077)):
                raise MemoryError("The lesson store must be a private regular file (mode 0600 on POSIX).")
            mode = "rw" if write else "ro"
            db = sqlite3.connect(self._db.as_uri() + "?mode=" + mode, uri=True, timeout=10,
                                 isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            if write:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("BEGIN IMMEDIATE")
            if create:
                db.execute(_TABLE)
            elif db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_lessons'").fetchone() is None:
                yield None
                return
            yield db
            if write:
                db.commit()
        except (OSError, sqlite3.Error):
            raise MemoryError("Could not access or update the operator's lesson store.") from None
        finally:
            if db is not None:
                db.close()

    def add(self, lesson_id, *, text, version, candidate_sha, evidence_sha256, operator,
            confirm=False, ttl_days=DEFAULT_TTL_DAYS):
        """Attest and save a new lesson, or reject a duplicate ID in this project."""
        _confirm(confirm)
        lesson_id = _identifier(lesson_id, "lesson ID")
        version = _identifier(version, "compatibility version")
        operator = _identifier(operator, "operator")
        text = _text(text, 2_000, "lesson text")
        candidate_sha = _digest(candidate_sha, _SHA, "Git commit")
        evidence_sha256 = _digest(evidence_sha256, _SHA256, "evidence SHA-256")
        if type(ttl_days) is not int or not 1 <= ttl_days <= 365:
            raise MemoryError("Retention must be a whole number of days from 1 to 365.")
        now = int(self._clock())
        row = dict(project=self._project, lesson_id=lesson_id, version=version, text=text,
                   candidate_sha=candidate_sha, evidence_sha256=evidence_sha256, operator=operator,
                   added_at=now, expires_at=now + ttl_days * 86_400)
        with self._connect(write=True, create=True) as db:
            if db.execute("SELECT 1 FROM owner_lessons WHERE project=? AND lesson_id=?",
                          (self._project, lesson_id)).fetchone():
                raise MemoryError("Lesson ID already exists in this project.")
            total = db.execute("SELECT count(*) FROM owner_lessons WHERE project=?", (self._project,)).fetchone()[0]
            if total >= MAX_LESSONS_PER_PROJECT:
                raise MemoryError("Project lesson limit reached; review and purge expired records first.")
            db.execute("""INSERT INTO owner_lessons
                (project, lesson_id, version, text, candidate_sha, evidence_sha256, operator, added_at, expires_at)
                VALUES (:project, :lesson_id, :version, :text, :candidate_sha, :evidence_sha256, :operator,
                        :added_at, :expires_at)""", row)
        return row

    def query(self, *, version, limit=5, text=None):
        """Explicitly request at most 20 active lessons from this exact project/version."""
        version = _identifier(version, "compatibility version")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise MemoryError("Limit must be between 1 and 20.")
        keyword = _text(text, 120, "search text") if text is not None else None
        with self._connect() as db:
            if db is None:
                return []
            now = int(self._clock())
            return [dict(row) for row in db.execute("""SELECT * FROM owner_lessons
                WHERE project=? AND version=? AND expires_at>? AND added_at<=?
                  AND (? IS NULL OR instr(text, ?) > 0)
                ORDER BY added_at DESC, lesson_id ASC LIMIT ?""",
                (self._project, version, now, now, keyword, keyword, limit))]

    def forget(self, lesson_id, *, confirm=False):
        """Delete this one lesson from active storage; does not erase backups."""
        _confirm(confirm)
        lesson_id = _identifier(lesson_id, "lesson ID")
        with self._connect(write=True) as db:
            return db is not None and bool(db.execute("DELETE FROM owner_lessons WHERE project=? AND lesson_id=?",
                                                     (self._project, lesson_id)).rowcount)

    def purge_expired(self, *, confirm=False):
        """Delete expired local records from this project only."""
        _confirm(confirm)
        with self._connect(write=True) as db:
            if db is None:
                return 0
            return db.execute("DELETE FROM owner_lessons WHERE project=? AND expires_at<=?",
                              (self._project, int(self._clock()))).rowcount


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", required=True, help="Operator-owned SQLite file outside agent checkouts")
    p.add_argument("--project", required=True, help="Stable, exact project ID")
    ops = p.add_subparsers(dest="command", required=True)
    add = ops.add_parser("add", help="Explicitly attest a short sanitized lesson")
    add.add_argument("lesson_id")
    for flag in ("version", "text", "candidate-sha", "evidence-sha256", "operator"):
        add.add_argument("--" + flag, required=True)
    add.add_argument("--ttl-days", type=int, default=DEFAULT_TTL_DAYS)
    query = ops.add_parser("query", help="Explicit lookup; no prompt insertion")
    query.add_argument("--version", required=True)
    query.add_argument("--limit", type=int, default=5)
    query.add_argument("--contains")
    forget = ops.add_parser("forget", help="Delete one local project lesson")
    forget.add_argument("lesson_id")
    purge = ops.add_parser("purge-expired", help="Delete this project's expired lessons")
    for mutator in (add, forget, purge):
        mutator.add_argument("--confirm", action="store_true")
    a = p.parse_args(argv)
    try:
        store = FactoryMemory(a.db, a.project)
        if a.command == "add":
            result = store.add(a.lesson_id, text=a.text, version=a.version, candidate_sha=a.candidate_sha,
                               evidence_sha256=a.evidence_sha256, operator=a.operator, confirm=a.confirm,
                               ttl_days=a.ttl_days)
        elif a.command == "query":
            result = store.query(version=a.version, limit=a.limit, text=a.contains)
        elif a.command == "forget":
            result = {"forgotten": store.forget(a.lesson_id, confirm=a.confirm)}
        else:
            result = {"purged": store.purge_expired(confirm=a.confirm)}
    except MemoryError as exc:
        print(f"Lesson store: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
