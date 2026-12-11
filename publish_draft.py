"""Publish one previously checked branch and open a draft PR, never merge."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from factory import Factory, FactoryError
from github_bridge import BridgeError, GitHubBridge
from policy import verify_trusted_files

def publish(*, repo, state_dir, policy_path, github_repo, task, base_branch, title, confirm=False, bridge=None):
    if confirm is not True:
        raise BridgeError("Confirm the exact draft PR destination before publishing.")
    if not isinstance(task,str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,45}",task):
        raise BridgeError("Invalid task.")
    if not isinstance(title,str) or not title.strip() or len(title)>140 or any(ord(c)<32 or ord(c)==127 for c in title):
        raise BridgeError("A single-line PR title of 1–140 characters is required.")
    state=Path(state_dir).resolve()
    with (state/"runs"/(task+".json")).open("rb") as f:
        raw=f.read(65537)
    if len(raw)>65536:
        raise BridgeError("Pipeline receipt exceeds the local limit.")
    run=json.loads(raw)
    if not isinstance(run,dict) or run.get("task")!=task or run.get("stage")!="ready_for_draft_pr":
        raise BridgeError("Pipeline has not completed successfully.")
    factory=Factory(state/"factory.sqlite3",repo,policy_path=policy_path)
    receipt=factory.status(task)
    policy=factory.policy_for(receipt)
    if not policy:
        raise BridgeError("This draft requires an exact pinned Factory policy.")
    verify_trusted_files(policy)
    branch="asf/"+task
    if (run.get("branch")!=branch or run.get("base")!=receipt.get("base") or
        run.get("spec_sha256")!=hashlib.sha256(receipt["spec"].encode()).hexdigest()):
        raise BridgeError("The pipeline snapshot does not match current factory state.")
    if bridge is None:
        bridge=GitHubBridge([github_repo])
    args=dict(checkout=Path(repo).resolve(),branch=branch,base=base_branch,head=run["head"],
              receipt=receipt,task=task,revision=receipt["revision"],confirm=True)
    def save(report):
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=state/"runs",delete=False) as out:
            json.dump(report,out,ensure_ascii=False,indent=2)
        os.replace(out.name,state/"runs"/(task+".pr.json"))
    pushed=bridge.push(github_repo,**args)
    report={"pushed":pushed,"draft":None,"publication_status":"draft_not_verified",
            "ci_status":"not_verified","staging_status":"not_verified"}
    save(report)
    if factory.status(task)!=receipt:
        raise BridgeError("Factory state changed after push. Draft PR not attempted.")
    report["draft"]=bridge.draft(github_repo,title=title,**args)
    report["publication_status"]="draft_verified"
    save(report)
    return report

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('repo','state-dir','policy','github-repo','task','base-branch','title'):
        p.add_argument('--'+k,required=True)
    p.add_argument('--confirm-draft',action='store_true')
    a=p.parse_args()
    try:
        print(json.dumps(publish(repo=a.repo,state_dir=a.state_dir,policy_path=a.policy,
            github_repo=a.github_repo,task=a.task,base_branch=a.base_branch,title=a.title,
            confirm=a.confirm_draft),ensure_ascii=False,indent=2))
    except (BridgeError,FactoryError,OSError,ValueError) as exc:
        print("Draft publication not verified:",str(exc),file=sys.stderr)
        return 1
    return 0

if __name__=="__main__":
    sys.exit(main())
