"""Owner-side dispatch ledger: pin limits, reserve atomically, record observed cost.

Put this database outside agent worktrees and keep it owner-controlled. This is a
local call/time budget, not a sandbox or a provider-side spending limit.
"""
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_CEILING, localcontext
import re
import sqlite3
import time
from pathlib import Path


DEFAULT_MAX_CALLS = 2
DEFAULT_MAX_SECONDS = 600
_MAX_SECONDS = 86_400
_MAX_CALLS = 1_000
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}\Z")
_OUTCOMES = {"succeeded", "failed", "timed_out", "cancelled"}

_SCHEMA = ("""
CREATE TABLE IF NOT EXISTS budget_runs (
    id TEXT PRIMARY KEY, max_calls INTEGER NOT NULL, max_ms INTEGER NOT NULL
)
""", """
CREATE TABLE IF NOT EXISTS budget_attempts (
    run_id TEXT NOT NULL REFERENCES budget_runs(id), id TEXT NOT NULL,
    reserved_ms INTEGER NOT NULL, reserved_at INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('running','completed','unknown')),
    elapsed_ms INTEGER, finished_at INTEGER, cost_nano_usd INTEGER, outcome TEXT,
    PRIMARY KEY(run_id, id)
)
""")


class BudgetError(Exception):
    """Budget unavailable, invalid, or unable to authorize this attempt."""


def _ident(value, name):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise BudgetError(f"Invalid {name}: use 1–64 ASCII letters, digits, dots, underscores or hyphens.")
    return value


def _limit(value, name, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise BudgetError(f"{name} must be a whole number between 1 and {maximum}.")
    return value


def _measurement(value, name, max_value):
    if type(value) not in (str, int, float, Decimal):
        raise BudgetError(f"Invalid {name}.")
    try:
        raw = str(value)
        parsed = Decimal(raw) if len(raw) <= 64 else Decimal("NaN")
    except (ValueError, InvalidOperation):
        raise BudgetError(f"Invalid {name}.") from None
    if not parsed.is_finite() or not 0 <= parsed <= max_value:
        raise BudgetError(f"Invalid {name}.")
    return parsed


def _cost_nanos(value):
    if value is None:
        return None
    usd = _measurement(value, "measured_cost_usd", 1_000_000)
    # Nine decimal places keeps accounting exact down to a nanodollar.
    with localcontext() as ctx:
        ctx.prec = 80
        rounded = usd.quantize(Decimal("0.000000001"))
        if rounded != usd:
            raise BudgetError("measured_cost_usd has more than nine decimal places.")
        return int(rounded.scaleb(9))


def _usd(nanos):
    return None if nanos is None else nanos / 1_000_000_000


def _s(ms):
    return None if ms is None else ms / 1000


class Budget:
    def __init__(self, path):
        path = Path(path)
        if str(path) == ":memory:":
            raise BudgetError("A persistent budget database path is required.")
        self.path = path.absolute()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._transaction() as db:
                for statement in _SCHEMA:
                    db.execute(statement)
        except OSError:
            raise BudgetError("Could not prepare the budget database path.") from None

    @contextmanager
    def _transaction(self, write=True):
        db = None
        try:
            db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA synchronous = FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except sqlite3.Error:
            raise BudgetError("Could not access or commit the budget ledger; do not dispatch.") from None
        finally:
            if db is not None:
                db.close()  # Rolls back any uncommitted changes.

    @staticmethod
    def _run(db, run_id):
        _ident(run_id, "run_id")
        row = db.execute("SELECT * FROM budget_runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise BudgetError("Unknown budget run.")
        return row

    @staticmethod
    def _attempt(db, run_id, attempt_id):
        _ident(run_id, "run_id")
        _ident(attempt_id, "attempt_id")
        row = db.execute("SELECT * FROM budget_attempts WHERE run_id = ? AND id = ?", (run_id, attempt_id)).fetchone()
        if row is None:
            raise BudgetError("Unknown budget attempt.")
        return row

    @staticmethod
    def _charged(row):
        return row["elapsed_ms"] if row["status"] == "completed" else row["reserved_ms"]

    @classmethod
    def _receipt(cls, row):
        return {
            "run_id": row["run_id"], "attempt_id": row["id"], "status": row["status"],
            "outcome": row["outcome"], "reserved_s": _s(row["reserved_ms"]),
            "elapsed_s": _s(row["elapsed_ms"]), "charged_s": _s(cls._charged(row)),
            "measured_cost_usd": _usd(row["cost_nano_usd"]),
            "reserved_at": row["reserved_at"], "finished_at": row["finished_at"],
        }

    def open_run(self, run_id, max_calls=DEFAULT_MAX_CALLS, max_seconds=DEFAULT_MAX_SECONDS):
        """Pin limits for a new run, or reopen it only with exactly the same limits."""
        _ident(run_id, "run_id")
        _limit(max_calls, "max_calls", _MAX_CALLS)
        max_ms = _limit(max_seconds, "max_seconds", _MAX_SECONDS) * 1000
        with self._transaction() as db:
            row = db.execute("SELECT * FROM budget_runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                db.execute("INSERT INTO budget_runs VALUES (?, ?, ?)", (run_id, max_calls, max_ms))
            elif (row["max_calls"], row["max_ms"]) != (max_calls, max_ms):
                raise BudgetError("Budget limits are pinned for this run and cannot change.")
            return {"run_id": run_id, "max_calls": max_calls, "max_seconds": max_seconds}

    def reserve(self, run_id, attempt_id, timeout_s):
        """Commit a receipt before dispatch; a duplicate ID never authorizes launch."""
        _ident(attempt_id, "attempt_id")
        reserved_ms = _limit(timeout_s, "timeout_s", _MAX_SECONDS) * 1000
        with self._transaction() as db:
            run = self._run(db, run_id)
            if db.execute("SELECT 1 FROM budget_attempts WHERE run_id = ? AND id = ?", (run_id, attempt_id)).fetchone():
                raise BudgetError("Duplicate attempt; do not dispatch or retry automatically.")
            calls, charged = db.execute(
                """SELECT count(*), coalesce(sum(CASE WHEN status='completed'
                   THEN elapsed_ms ELSE reserved_ms END), 0) FROM budget_attempts WHERE run_id = ?""",
                (run_id,),
            ).fetchone()
            if calls >= run["max_calls"]:
                raise BudgetError("Agent call budget exhausted; do not dispatch.")
            if charged + reserved_ms > run["max_ms"]:
                raise BudgetError("Agent time budget exceeded; do not dispatch.")
            db.execute(
                "INSERT INTO budget_attempts(run_id, id, reserved_ms, reserved_at, status) VALUES (?, ?, ?, ?, 'running')",
                (run_id, attempt_id, reserved_ms, int(time.time())),
            )
            return self._receipt(self._attempt(db, run_id, attempt_id))

    def complete(self, run_id, attempt_id, elapsed_s, measured_cost_usd=None, *, outcome=None):
        """Record observed elapsed time (rounded up to ms) and optional actual USD cost."""
        if outcome is not None and (not isinstance(outcome, str) or outcome not in _OUTCOMES):
            raise BudgetError("Invalid completion outcome.")
        elapsed = _measurement(elapsed_s, "elapsed_s", 31_536_000)
        with localcontext() as ctx:
            ctx.prec = 80
            elapsed_ms = max(int(elapsed > 0), int((elapsed * 1000).to_integral_value(rounding=ROUND_CEILING)))
        cost = _cost_nanos(measured_cost_usd)
        with self._transaction() as db:
            row = self._attempt(db, run_id, attempt_id)
            if row["status"] == "completed" and (row["elapsed_ms"], row["cost_nano_usd"], row["outcome"]) == (elapsed_ms, cost, outcome):
                return self._receipt(row)
            if row["status"] != "running":
                raise BudgetError("Cannot replace a terminal budget receipt.")
            db.execute(
                """UPDATE budget_attempts SET status='completed', elapsed_ms=?, cost_nano_usd=?, outcome=?, finished_at=?
                   WHERE run_id=? AND id=?""",
                (elapsed_ms, cost, outcome, int(time.time()), run_id, attempt_id),
            )
            return self._receipt(self._attempt(db, run_id, attempt_id))

    def mark_unknown(self, run_id, attempt_id):
        """Record a confirmed interruption without refunding its reservation or relaunching."""
        with self._transaction() as db:
            row = self._attempt(db, run_id, attempt_id)
            if row["status"] == "unknown":
                return self._receipt(row)
            if row["status"] != "running":
                raise BudgetError("Cannot replace a terminal budget receipt.")
            db.execute("UPDATE budget_attempts SET status='unknown', finished_at=? WHERE run_id=? AND id=?",
                       (int(time.time()), run_id, attempt_id))
            return self._receipt(self._attempt(db, run_id, attempt_id))

    def summary(self, run_id):
        """Read a consistent view, without changing an in-flight receipt on restart."""
        with self._transaction(write=False) as db:
            run = self._run(db, run_id)
            rows = db.execute("SELECT * FROM budget_attempts WHERE run_id=? ORDER BY rowid", (run_id,)).fetchall()
            charged = sum(self._charged(row) for row in rows)
            costs = [row["cost_nano_usd"] for row in rows if row["cost_nano_usd"] is not None]
            return {
                "run_id": run_id, "max_calls": run["max_calls"], "max_seconds": _s(run["max_ms"]),
                "calls_used": len(rows), "calls_remaining": run["max_calls"] - len(rows),
                "elapsed_seconds_used": _s(charged), "elapsed_seconds_remaining": _s(max(0, run["max_ms"] - charged)),
                "known_cost_usd": _usd(sum(costs)) if costs else None,
                "unmeasured_calls": len(rows) - len(costs), "cost_cap_enforced": False,
                "attempts": [self._receipt(row) for row in rows],
            }
