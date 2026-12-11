"""Local AI Software Factory: persistent, exact-revision review handoffs."""
import argparse
import contextlib
import json
import hashlib
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from policy import PolicyError, load_policy, protected_changes, verify_trusted_files
from runner import RunnerConfigError, run_checks

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY, spec TEXT NOT NULL, rubric TEXT NOT NULL,
 base TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
 state TEXT NOT NULL DEFAULT 'open', policy_sha TEXT);
CREATE TABLE IF NOT EXISTS reviews(
 task TEXT NOT NULL REFERENCES tasks(id), revision INTEGER NOT NULL,
 head TEXT NOT NULL, builder TEXT NOT NULL, status TEXT NOT NULL,
 reviewer TEXT, token TEXT, deadline INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
 verdict TEXT, evidence TEXT, PRIMARY KEY(task,revision));
CREATE TABLE IF NOT EXISTS checks(
 task TEXT NOT NULL, revision INTEGER NOT NULL, head TEXT NOT NULL, policy_sha TEXT NOT NULL,
 spec_sha TEXT NOT NULL, reviewer TEXT NOT NULL, claim_sha TEXT NOT NULL, passed INTEGER NOT NULL, evidence TEXT NOT NULL,
 PRIMARY KEY(task,revision), FOREIGN KEY(task,revision) REFERENCES reviews(task,revision));
CREATE TABLE IF NOT EXISTS events(
 sequence INTEGER PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id),
 at INTEGER NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL);
"""
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
class FactoryError(Exception):
    pass

def ident(value):
    if not IDENT.fullmatch(value):
        raise FactoryError("Invalid identifier: use 1–64 letters, numbers, dot, underscore or hyphen.")
    return value.lower()

def git(repo, *args):
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       timeout=20, env={**os.environ, "GIT_TERMINAL_PROMPT":"0"})
    if p.returncode:
        raise FactoryError("Git: " + (p.stderr.strip() or "command failed"))
    return p.stdout.strip()

def sha(repo, value):
    # Resolve only explicit full object IDs; never interpret a user string as a revision expression.
    if not SHA.fullmatch(value):
        raise FactoryError("Provide a full Git commit SHA.")
    actual = git(repo, "rev-parse", "--verify", value + "^{commit}")
    if actual != value:
        raise FactoryError("Object is not the exact commit.")
    return actual

class Factory:
    def __init__(self, db, repo, clock=time.time, policy_path=None):
        self.db = Path(db)
        self.repo = Path(repo)
        self.clock = clock
        self.policy_path = Path(policy_path).resolve() if policy_path else None

    @contextlib.contextmanager
    def transaction(self):
        self.db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
            if "policy_sha" not in {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}:
                conn.execute("ALTER TABLE tasks ADD COLUMN policy_sha TEXT")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def event(self, db, task, kind, **detail):
        db.execute("INSERT INTO events(task,at,kind,detail) VALUES(?,?,?,?)",
                   (task, int(self.clock()), kind, json.dumps(detail, ensure_ascii=False)))

    def task(self, db, task):
        row = db.execute("SELECT * FROM tasks WHERE id=?", (task,)).fetchone()
        if row is None:
            raise FactoryError("Unknown task: " + task)
        return row

    def review(self, db, task, revision):
        row = db.execute("SELECT * FROM reviews WHERE task=? AND revision=?",
                         (task, revision)).fetchone()
        if row is None:
            raise FactoryError("Unknown review revision.")
        return row

    @staticmethod
    def spec_sha(task):
        text = json.dumps([task["spec"], task["rubric"]], ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def policy_for(self, task=None):
        required = task["policy_sha"] if task is not None else None
        if not self.policy_path:
            if required:
                raise FactoryError("This task requires its pinned --policy file.")
            return None
        if task is not None and not required:
            return None
        policy = load_policy(self.policy_path)
        if required and required != policy["sha256"]:
            raise FactoryError("Policy changed. Use the exact pinned file or create a new task.")
        return policy

    def enforce_paths(self, policy, base, head):
        denied = protected_changes(self.repo, base, head, policy["protected_paths"])
        if denied:
            raise FactoryError("Protected paths changed: " + ", ".join(repr(x) for x in denied[:8]))

    def create(self, task, base, spec, rubric):
        task, base = ident(task), sha(self.repo, base)
        if not spec.strip() or not rubric.strip() or len(spec) > 64000 or len(rubric) > 32000:
            raise FactoryError("Spec and rubric must be nonempty and at most 64K/32K characters.")
        policy = self.policy_for()
        if policy:
            verify_trusted_files(policy)
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM tasks WHERE id=?", (task,)).fetchone():
                raise FactoryError("Task already exists.")
            db.execute("INSERT INTO tasks(id,spec,rubric,base,policy_sha) VALUES(?,?,?,?,?)",
                       (task, spec, rubric, base, policy["sha256"] if policy else None))
            self.event(db, task, "created", base=base)
        return {"task": task, "base": base, "state": "open", "policy_sha": policy["sha256"] if policy else None}

    def submit(self, task, head, builder):
        task, head, builder = ident(task), sha(self.repo, head), ident(builder)
        with self.transaction() as db:
            t = self.task(db, task)
            if t["state"] == "approved":
                raise FactoryError("Approved task is closed; create a new task.")
            if head == t["base"] or not git(self.repo, "rev-list", "--ancestry-path",
                                           t["base"] + ".." + head):
                raise FactoryError("Candidate must descend from (and differ from) the recorded base.")
            if git(self.repo, "rev-parse", head + "^{tree}") == git(self.repo, "rev-parse", t["base"] + "^{tree}"):
                raise FactoryError("Candidate has no file changes relative to base.")
            policy = self.policy_for(t)
            if policy:
                self.enforce_paths(policy, t["base"], head)
            if t["revision"]:
                current = self.review(db, task, t["revision"])
                if current["head"] == head:
                    if current["builder"] != builder:
                        raise FactoryError("Candidate is already attributed to another builder.")
                    return {"task": task, "revision": t["revision"], "head": head, "duplicate": True}
                db.execute("UPDATE reviews SET status='stale',token=NULL,deadline=NULL WHERE task=? AND revision=?",
                           (task, t["revision"]))
                self.event(db, task, "superseded", revision=t["revision"])
            revision = t["revision"] + 1
            db.execute("INSERT INTO reviews(task,revision,head,builder,status) VALUES(?,?,?,?,'queued')",
                       (task, revision, head, builder))
            db.execute("UPDATE tasks SET revision=?,state='waiting_review' WHERE id=?", (revision, task))
            self.event(db, task, "review_queued", revision=revision, head=head, builder=builder)
        return {"task": task, "revision": revision, "head": head, "state": "waiting_review"}

    def claim(self, reviewer, lease=900, task=None):
        reviewer = ident(reviewer)
        task = ident(task) if task is not None else None
        if not 1 <= lease <= 86400:
            raise FactoryError("Lease must be 1–86400 seconds.")
        worker_policy = self.policy_for()
        worker_policy_sha = worker_policy["sha256"] if worker_policy else None
        with self.transaction() as db:
            now = int(self.clock())
            expired = db.execute("SELECT * FROM reviews WHERE status='claimed' AND deadline<=?", (now,)).fetchall()
            for row in expired:
                exhausted = row["attempts"] >= 3
                db.execute("UPDATE reviews SET status=?,token=NULL,deadline=NULL,reviewer=NULL WHERE task=? AND revision=?",
                           ("exhausted" if exhausted else "queued", row["task"], row["revision"]))
                if exhausted:
                    db.execute("UPDATE tasks SET state='blocked' WHERE id=? AND revision=?",
                               (row["task"], row["revision"]))
                self.event(db, row["task"], "lease_exhausted" if exhausted else "lease_expired",
                           revision=row["revision"], reviewer=row["reviewer"])
            row = db.execute("""SELECT r.*, t.base,t.spec,t.rubric,t.policy_sha FROM reviews AS r
                JOIN tasks AS t ON r.task=t.id AND r.revision=t.revision
                WHERE r.status='queued' AND r.builder<>? AND t.policy_sha IS ? AND (? IS NULL OR r.task=?)
                ORDER BY r.rowid LIMIT 1""", (reviewer, worker_policy_sha, task, task)).fetchone()
            if row is None:
                return None
            token = secrets.token_urlsafe(24)
            db.execute("""UPDATE reviews SET status='claimed', reviewer=?,token=?,deadline=?,
                       attempts=attempts+1 WHERE task=? AND revision=?""",
                       (reviewer, token, now+lease, row["task"], row["revision"]))
            self.event(db, row["task"], "review_claimed", revision=row["revision"], reviewer=reviewer)
            return {k: row[k] for k in ("task", "revision", "base", "head", "spec", "rubric", "policy_sha")} | {
                "reviewer": reviewer, "lease_token": token, "expires_at": now+lease, "spec_sha": self.spec_sha(row)}

    @staticmethod
    def claim_sha(token):
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def require_claim(self, t, r, revision, head, reviewer, token):
        if revision != t["revision"] or head != r["head"]:
            raise FactoryError("Stale revision or wrong commit.")
        if r["status"] != "claimed" or r["reviewer"] != reviewer or r["builder"] == reviewer:
            raise FactoryError("No matching independent review claim.")
        if not isinstance(token, str) or not token.isascii() or not secrets.compare_digest(r["token"], token) or r["deadline"] <= int(self.clock()):
            raise FactoryError("Review lease expired or token did not match.")

    def verify(self, task, revision, head, reviewer, token):
        task, reviewer = ident(task), ident(reviewer)
        with self.transaction() as db:
            t = self.task(db, task)
            r = self.review(db, task, revision)
            self.require_claim(t, r, revision, head, reviewer, token)
            policy = self.policy_for(t)
            if not policy:
                raise FactoryError("Verification requires a task created with a pinned policy.")
            spec_sha = self.spec_sha(t)
            base = t["base"]
            lease_hash = self.claim_sha(token)
            prior = db.execute("SELECT claim_sha FROM checks WHERE task=? AND revision=?", (task,revision)).fetchone()
            if prior and prior["claim_sha"] == lease_hash:
                raise FactoryError("Verification already started for this claim. Never reuse green evidence during a retry.")
            stamp = {"schema_version":1,"revision":head,"status":"pending","passed":False,"checks":[]}
            db.execute("""INSERT INTO checks(task,revision,head,policy_sha,spec_sha,reviewer,claim_sha,passed,evidence)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(task,revision) DO UPDATE SET
                head=excluded.head,policy_sha=excluded.policy_sha,spec_sha=excluded.spec_sha,
                reviewer=excluded.reviewer,claim_sha=excluded.claim_sha,passed=excluded.passed,evidence=excluded.evidence""",
                (task,revision,head,policy["sha256"],spec_sha,reviewer,lease_hash,0,json.dumps(stamp)))
            self.event(db,task,"local_checks_started",revision=revision,head=head,reviewer=reviewer)
        self.enforce_paths(policy, base, head)
        verify_trusted_files(policy)
        outcome = run_checks(self.repo, head, policy["checks"], env_allowlist=policy["env_allowlist"])
        with self.transaction() as db:
            t = self.task(db, task)
            r = self.review(db, task, revision)
            self.require_claim(t, r, revision, head, reviewer, token)
            execution_policy = self.policy_for(t)
            verify_trusted_files(execution_policy)
            if execution_policy["sha256"] != policy["sha256"] or self.spec_sha(t) != spec_sha or outcome.get("revision") != head:
                raise FactoryError("Verification evidence did not match the pinned policy, spec, or candidate.")
            db.execute("""INSERT INTO checks(task,revision,head,policy_sha,spec_sha,reviewer,claim_sha,passed,evidence)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(task,revision) DO UPDATE SET
                head=excluded.head,policy_sha=excluded.policy_sha,spec_sha=excluded.spec_sha,
                reviewer=excluded.reviewer,claim_sha=excluded.claim_sha,passed=excluded.passed,evidence=excluded.evidence""",
                (task,revision,head,policy["sha256"],spec_sha,reviewer,self.claim_sha(token),
                 int(outcome.get("passed") is True),json.dumps(outcome,ensure_ascii=False)))
            self.event(db, task, "local_checks_recorded", revision=revision, head=head, reviewer=reviewer,
                       passed=outcome.get("passed") is True, policy_sha=policy["sha256"],spec_sha=spec_sha)
        return {"task":task,"review_revision":revision,"head":head,"policy_sha":policy["sha256"],
                "spec_sha":spec_sha,"evidence":outcome}

    def report(self, task, revision, head, reviewer, token, verdict, evidence):
        task, reviewer = ident(task), ident(reviewer)
        if verdict not in {"pass", "fail", "blocked"}:
            raise FactoryError("Invalid review verdict.")
        if not evidence.strip() or len(evidence) > 32000:
            raise FactoryError("Provide nonempty evidence (up to 32K characters).")
        with self.transaction() as db:
            t = self.task(db, task)
            r = self.review(db, task, revision)
            self.require_claim(t, r, revision, head, reviewer, token)
            if verdict == "pass" and t["policy_sha"]:
                # This record is written only by an unexpired local verify run, never by the builder report.
                proof = db.execute("SELECT * FROM checks WHERE task=? AND revision=?", (task, revision)).fetchone()
                if not (proof and proof["passed"] and proof["head"] == head
                        and proof["policy_sha"] == t["policy_sha"] and proof["spec_sha"] == self.spec_sha(t)
                        and proof["reviewer"] == reviewer and proof["claim_sha"] == self.claim_sha(token)):
                    raise FactoryError("Pass requires local successful checks for this exact review claim.")
            state = {"pass":"ready_for_approval", "fail":"changes_requested", "blocked":"blocked"}[verdict]
            db.execute("""UPDATE reviews SET status='reported',token=NULL,deadline=NULL,verdict=?,evidence=?
                       WHERE task=? AND revision=?""", (verdict, evidence, task, revision))
            db.execute("UPDATE tasks SET state=? WHERE id=?", (state, task))
            self.event(db, task, "review_reported", revision=revision, head=head, reviewer=reviewer, verdict=verdict)
        return {"task":task, "revision":revision, "head":head, "state":state}

    def approve(self, task, revision, head, approver):
        task, approver = ident(task), ident(approver)
        with self.transaction() as db:
            t = self.task(db, task)
            r = self.review(db, task, revision)
            if t["revision"] != revision or r["head"] != head or t["state"] != "ready_for_approval" or r["verdict"] != "pass":
                raise FactoryError("Only the exact current reviewed commit can be approved.")
            if t["policy_sha"]:
                policy = self.policy_for(t)
                verify_trusted_files(policy)
                sha(self.repo, head)
                sha(self.repo, t["base"])
                proof = db.execute("SELECT passed,head,policy_sha,spec_sha FROM checks WHERE task=? AND revision=?",
                                   (task, revision)).fetchone()
                if not (proof and proof["passed"] and proof["head"] == head and proof["policy_sha"] == t["policy_sha"]
                        and proof["spec_sha"] == self.spec_sha(t)):
                    raise FactoryError("Approval requires exact successful check evidence.")
            if approver in {r["builder"], r["reviewer"]}:
                raise FactoryError("Approval requires a third identity.")
            db.execute("UPDATE tasks SET state='approved' WHERE id=?", (task,))
            self.event(db, task, "approved_record_only", revision=revision, head=head, approver=approver)
        return {"task":task, "revision":revision, "head":head, "state":"approved", "merged":False}

    def status(self, task):
        task = ident(task)
        with self.transaction() as db:
            t = dict(self.task(db, task))
            t["reviews"] = [dict(r) for r in db.execute("""SELECT task,revision,head,builder,status,
                reviewer,deadline,attempts,verdict,evidence FROM reviews WHERE task=? ORDER BY revision""", (task,))]
            t["checks"] = [{"revision":r["revision"],"reviewer":r["reviewer"],"policy_sha":r["policy_sha"],
                            "spec_sha":r["spec_sha"],"evidence":json.loads(r["evidence"])}
                           for r in db.execute("SELECT * FROM checks WHERE task=? ORDER BY revision", (task,))]
            t["events"] = [dict(r) | {"detail":json.loads(r["detail"])} for r in db.execute(
                "SELECT * FROM events WHERE task=? ORDER BY sequence", (task,))]
        return t

    def listing(self):
        with self.transaction() as db:
            return [dict(r) for r in db.execute("""SELECT t.id,t.base,t.revision,t.state,
                    r.head,r.builder,r.reviewer,r.status AS review_status,r.attempts
                    FROM tasks t LEFT JOIN reviews r ON r.task=t.id AND r.revision=t.revision
                    ORDER BY t.rowid""")]

def read(path):
    return Path(path).read_text(encoding="utf-8")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default=os.getenv("FACTORY_DB", ".factory/state.sqlite3"))
    p.add_argument("--repo", default=".")
    p.add_argument("--policy", help="Trusted JSON outside the candidate checkout; required for new tasks.")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("create"); c.add_argument("task"); c.add_argument("--base",required=True)
    c.add_argument("--spec",required=True); c.add_argument("--rubric",required=True)
    c = sub.add_parser("submit"); c.add_argument("task"); c.add_argument("--head",required=True)
    c.add_argument("--builder",required=True)
    c = sub.add_parser("claim"); c.add_argument("--reviewer",required=True)
    c.add_argument("--task"); c.add_argument("--lease",type=int, default=900)
    c.add_argument("--wait",type=int,default=0, help="Wait at most N seconds; never calls a model.")
    c = sub.add_parser("verify"); c.add_argument("task"); c.add_argument("--revision",type=int,required=True)
    c.add_argument("--head",required=True); c.add_argument("--reviewer",required=True)
    c = sub.add_parser("report"); c.add_argument("task"); c.add_argument("--revision",type=int,required=True)
    c.add_argument("--head",required=True); c.add_argument("--reviewer",required=True)
    c.add_argument("--verdict",choices=("pass","fail","blocked"),required=True); c.add_argument("--evidence",required=True)
    c = sub.add_parser("approve"); c.add_argument("task"); c.add_argument("--revision",type=int,required=True)
    c.add_argument("--head",required=True); c.add_argument("--approver",required=True)
    c = sub.add_parser("status"); c.add_argument("task")
    sub.add_parser("list")
    c = sub.add_parser("agent-plan", help="Preview a manual provider command; does not launch it.")
    c.add_argument("provider", choices=("codex","opencode","agy"))
    c.add_argument("role", choices=("builder","reviewer"))
    c.add_argument("--worktree",required=True); c.add_argument("--prompt",required=True); c.add_argument("--model")
    a = p.parse_args()
    f = Factory(a.db,a.repo,policy_path=a.policy)
    try:
        if a.command == "create":
            if not a.policy:
                raise FactoryError("Create a task with a trusted --policy JSON file.")
            result = f.create(a.task,a.base,read(a.spec),read(a.rubric))
        elif a.command == "submit":
            result = f.submit(a.task,a.head,a.builder)
        elif a.command == "claim":
            if not 0 <= a.wait <= 3600:
                raise FactoryError("Wait must be 0–3600 seconds.")
            until = time.monotonic() + a.wait
            while True:
                result = f.claim(a.reviewer,a.lease,a.task)
                left = until - time.monotonic()
                if result is not None or left <= 0:
                    break
                time.sleep(min(0.5,left))
        elif a.command in {"report","verify"}:
            token = os.getenv("FACTORY_LEASE_TOKEN")
            if not token:
                raise FactoryError("Set FACTORY_LEASE_TOKEN to the token from claim.")
            if a.command == "verify":
                result = f.verify(a.task,a.revision,a.head,a.reviewer,token)
            else:
                result = f.report(a.task,a.revision,a.head,a.reviewer,token,a.verdict,read(a.evidence))
        elif a.command == "approve":
            if not a.policy:
                raise FactoryError("Approval via CLI requires a pinned --policy.")
            if not f.status(a.task)["policy_sha"]:
                raise FactoryError("Legacy task has no pinned policy; recreate to apply v0.2 checks.")
            result = f.approve(a.task,a.revision,a.head,a.approver)
        elif a.command == "agent-plan":
            from adapters import plan
            result = plan(a.provider,a.role,a.worktree,read(a.prompt),model=a.model)
        elif a.command == "status":
            result = f.status(a.task)
        else:
            result = f.listing()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if a.command == "verify" and result["evidence"]["passed"] is not True:
            return 2
    except (FactoryError, OSError, sqlite3.Error, subprocess.TimeoutExpired, UnicodeError, PolicyError, RunnerConfigError, ValueError) as exc:
        print("factory: " + str(exc), file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
