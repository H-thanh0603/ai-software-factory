"""Offline end-to-end on disposable Git repos. No agents, credentials or remote merges."""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from contextlib import closing

from factory import Factory, FactoryError

ROOT = Path(__file__).resolve().parent
EX = ROOT / "examples"
PY = sys.executable

def run(*args, env=None, expected=0):
    proc = subprocess.run(args, capture_output=True, text=True, env=env, timeout=40)
    if proc.returncode != expected:
        raise RuntimeError(f"{args[:3]}: expected {expected}, got {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout.strip()

def rehearse_recovery(temp, repo, policy, base, head):
    """Verify recovery from a SQLite snapshot; Git objects and policy stay pinned."""
    task = "recovery"
    source_db = temp / "factory.sqlite3"
    restored_db = temp / "recovered.sqlite3"
    now = 1_000_000
    original = Factory(source_db, repo, clock=lambda: now, policy_path=policy)
    original.create(task, base, "Use the approved RAM checker.", "Recheck its exact commit.")
    original.submit(task, head, "fixture-builder")
    old = original.claim("fixture-reviewer", task=task, lease=10)
    if old is None:
        raise RuntimeError("The review to recover was not claimed.")

    def args(packet):
        return (task, packet["revision"], packet["head"], packet["reviewer"], packet["lease_token"])

    first = original.verify(*args(old))
    if first["evidence"]["passed"] is not True or first["head"] != head:
        raise RuntimeError("Recovery fixture needs current green evidence before interruption.")
    with closing(sqlite3.connect(source_db.as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(restored_db)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("The restored database failed its integrity check.")

    resumed = Factory(restored_db, repo, clock=lambda: old["expires_at"], policy_path=policy)
    before = resumed.status(task)
    if before["checks"][0]["evidence"]["passed"] is not True:
        raise RuntimeError("Backup did not restore the pre-interruption evidence.")
    new = resumed.claim("fixture-reviewer", task=task, lease=10)
    if (new is None or new["head"] != head or new["revision"] != old["revision"]
            or new["lease_token"] == old["lease_token"]):
        raise RuntimeError("Recovery did not issue a fresh claim for the exact candidate.")

    def require_denied(action, expected_message):
        try:
            action()
        except FactoryError as error:
            if expected_message in str(error):
                return
            raise
        raise RuntimeError("An unsafe review action was accepted after recovery.")

    require_denied(lambda: resumed.report(*args(old), "pass", "stale credential"),
                   "Review lease expired or token did not match")
    require_denied(lambda: resumed.report(*args(new), "pass", "old evidence"),
                   "Pass requires local successful checks for this exact review claim")
    verified = resumed.verify(*args(new))
    if verified["evidence"]["passed"] is not True or verified["evidence"]["revision"] != head:
        raise RuntimeError("Restored worker did not prove the exact candidate again.")
    resumed.report(*args(new), "pass", "fresh checks after restore")
    approval = resumed.approve(task, new["revision"], head, "fixture-operator")
    after = resumed.status(task)
    if (approval["merged"] is not False or approval["head"] != head
            or after["state"] != "approved" or after["reviews"][0]["attempts"] != 2
            or original.status(task) != before):
        raise RuntimeError("Recovery changed the source state or recorded the wrong approval.")
    return {"sqlite_integrity": True, "same_candidate": True, "stale_lease_rejected": True,
            "prior_evidence_rejected": True, "fresh_checks_passed": True,
            "approval_record_only": True, "source_db_unchanged": True}


def main():
    with tempfile.TemporaryDirectory(prefix="factory-demo-") as tmp:
        temp = Path(tmp)
        repo = temp / "build"
        repo.mkdir()
        policy = temp / "trusted-policy.json"
        checker = EX / "verify_candidate.py"
        policy.write_text(json.dumps({"schema_version":1,
            "protected_paths":[".github/**","AGENTS.md"],
            "trusted_files":{str(checker):hashlib.sha256(checker.read_bytes()).hexdigest()},
            "checks":[{"id":"ram-spec","argv":[PY,"-B",str(checker)],"timeout_s":15,"evidence":"json"}]}))
        def git(*args):
            return run("git","-C",str(repo),*args)
        def cli(*args, env=None, expected=0):
            out = run(PY,str(ROOT/"factory.py"),"--repo",str(repo),"--db",str(temp/"factory.sqlite3"),
                      "--policy",str(policy),*args,env=env,expected=expected)
            return json.loads(out) if out else None
        git("init","-q")
        git("config","user.email","demo@example.invalid")
        git("config","user.name","Factory Demo")
        git("config","commit.gpgSign","false")
        target = repo / "ram.py"
        target.write_text("def check(sku, typed, ram):\n    raise NotImplementedError\n")
        (repo / "AGENTS.md").write_text("Don't change the factory policy.\n")
        git("add",".")
        git("commit","-qm","Base")
        base = git("rev-parse","HEAD")
        cli("create","ram","--base",base,"--spec",str(EX/"SPEC.md"),"--rubric",str(EX/"REVIEW.md"))
        def submit(head, expected=0):
            return cli("submit","ram","--head",head,"--builder","fixture-builder",expected=expected)
        def candidate(name):
            target.write_bytes((EX/name).read_bytes())
            git("add","ram.py")
            git("commit","-qm",name)
            return git("rev-parse","HEAD")
        proof=temp/"review.md"
        proof.write_text("Demo reviewer assessed the spec on the exact submitted revision.\n")
        def review(command, packet, *args, expected=0):
            return cli(command,"ram","--revision",str(packet["revision"]),"--head",packet["head"],
                       "--reviewer","fixture-reviewer",*args,
                       env={**os.environ,"FACTORY_LEASE_TOKEN":packet["lease_token"]},expected=expected)
        (repo/"AGENTS.md").write_text("Removed mandatory instructions.\n")
        git("add","AGENTS.md"); git("commit","-qm","Policy disturbance")
        submit(git("rev-parse","HEAD"),1)
        git("checkout","--detach",base)
        bad=candidate("ram_bad.py")
        submit(bad)
        assert cli("claim","--reviewer","fixture-builder","--task","ram") is None
        one=cli("claim","--reviewer","fixture-reviewer","--task","ram")
        review("report",one,"--verdict","pass","--evidence",str(proof),expected=1)
        bad_check=review("verify",one,expected=2)
        review("report",one,"--verdict","pass","--evidence",str(proof),expected=1)
        review("report",one,"--verdict","fail","--evidence",str(proof))
        good=candidate("ram_reference.py")
        submit(good)
        review("verify",one,expected=1)
        cli("approve","ram","--revision","1","--head",bad,"--approver","operator",expected=1)
        two=cli("claim","--reviewer","fixture-reviewer","--task","ram")
        # Dirt in the builder checkout must not influence the detached exact-commit check.
        target.write_text("raise RuntimeError('not part of the submitted candidate')\n")
        good_check=review("verify",two)
        review("report",two,"--verdict","pass","--evidence",str(proof))
        ack=cli("approve","ram","--revision","2","--head",good,"--approver","operator")
        audit=cli("status","ram")
        assert len(audit["checks"])==2
        recovery = rehearse_recovery(temp, repo, policy, base, good)
        print(json.dumps({"protected_path_submission":"blocked","self_review":"blocked",
            "pass_without_checks":"blocked","bad_candidate":bad_check["evidence"],
            "stale_review":"blocked","good_candidate":good_check["evidence"],
            "approval":ack,"recovery":recovery,"provider_calls":0},indent=2))

if __name__=="__main__":
    main()
