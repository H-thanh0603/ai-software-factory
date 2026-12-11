"""Offline end-to-end on disposable Git repos. No agents, credentials or remote merges."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EX = ROOT / "examples"
PY = sys.executable

def run(*args, env=None, expected=0):
    proc = subprocess.run(args, capture_output=True, text=True, env=env, timeout=40)
    if proc.returncode != expected:
        raise RuntimeError(f"{args[:3]}: expected {expected}, got {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout.strip()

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
        print(json.dumps({"protected_path_submission":"blocked","self_review":"blocked",
            "pass_without_checks":"blocked","bad_candidate":bad_check["evidence"],
            "stale_review":"blocked","good_candidate":good_check["evidence"],
            "approval":ack,"provider_calls":0},indent=2))

if __name__=="__main__":
    main()
