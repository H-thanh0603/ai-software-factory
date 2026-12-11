"""Operator-only GitHub bridge: one approved issue, exact tested push, draft PR.

Uses the official GitHub CLI for REST API calls and Git for an explicit HTTPS
refspec. The operator must protect the checkout's Git config and Factory status
receipt from the builder. This is not an authorization broker or a network sandbox.
No repository text, issue comments, or agent output is interpreted as commands.

API: https://docs.github.com/en/rest/issues/issues#get-an-issue
     https://docs.github.com/en/rest/collaborators/collaborators#get-repository-permissions-for-a-user
     https://docs.github.com/en/rest/git/refs#list-matching-references
     https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote, urlencode


HOST = "github.com"
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")
REPO_PART = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-/]{0,127}\Z")
TASK = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}\Z")
SHA1 = re.compile(r"[a-f0-9]{40}\Z")
SHA256 = re.compile(r"[a-f0-9]{64}\Z")


class BridgeError(ValueError):
    """Inconclusive or out-of-scope request; stop without another write."""


def _valid(pattern, text):
    return isinstance(text, str) and pattern.fullmatch(text) is not None


def _repo(value):
    if not isinstance(value, str) or value.count("/") != 1:
        raise BridgeError("Repository must be a bare OWNER/REPO on github.com.")
    owner, name = value.split("/")
    if (not _valid(LOGIN, owner) or not _valid(REPO_PART, name)
            or name in (".", "..") or name.lower().endswith(".git")):
        raise BridgeError("Repository must be a bare OWNER/REPO on github.com.")
    return value.lower()


def _login(value):
    if not _valid(LOGIN, value):
        raise BridgeError("Invalid GitHub user login.")
    return value.lower()


def _branch(value):
    if (not _valid(BRANCH, value) or ".." in value or value.endswith(".")
            or any(not x or x.startswith(".") or x.lower().endswith(".lock")
                   for x in value.split("/"))):
        raise BridgeError("Invalid or unsupported Git branch name.")
    return value


def _positive(value, label):
    if type(value) is not int or not 1 <= value <= 2**53 - 1:
        raise BridgeError(f"Invalid {label}.")
    return value


def _digest(value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _text(value, label, limit, *, multiline=False):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\0" in value:
        raise BridgeError(f"Invalid {label}.")
    if not multiline and any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise BridgeError(f"Invalid {label}.")
    return value


def _map(value, label):
    if not isinstance(value, dict):
        raise BridgeError(f"Invalid {label}.")
    return value


def _list(value, label):
    if not isinstance(value, list):
        raise BridgeError(f"Invalid {label}.")
    return value


def _pairs(items):
    obj = {}
    for key, value in items:
        if key in obj:
            raise BridgeError("Ambiguous JSON with a duplicated key.")
        obj[key] = value
    return obj


def _decode(text):
    if len(text) > 2 * 1024 * 1024:
        raise BridgeError("JSON exceeds bridge size limit.")
    try:
        return json.loads(text, object_pairs_hook=_pairs)
    except (ValueError, RecursionError, UnicodeError) as exc:
        raise BridgeError("Invalid bridge JSON.") from exc


def _env():
    # Use the operator's supported login / credential helper, but no ambient
    # redirection of which Git checkout, repository, host, config override,
    # pager/editor or detached worktree is targeted by this bridge.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") and k not in ("GH_REPO", "GH_HOST", "GH_ENTERPRISE_TOKEN",
                                                    "GH_FORCE_TTY", "GH_EDITOR", "GH_PAGER", "GH_DEBUG")}
    env.update(GH_HOST=HOST, GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0",
               GIT_NO_REPLACE_OBJECTS="1", LC_ALL="C")
    return env


def _command(args, *, cwd=None, input_text=None, allow_missing=False):
    try:
        stdin = {"stdin": subprocess.DEVNULL} if input_text is None else {"input": input_text}
        proc = subprocess.run(args, cwd=cwd, env=_env(), **stdin,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              encoding="utf-8", errors="strict", shell=False, timeout=90)
    except (OSError, UnicodeError, subprocess.TimeoutExpired) as exc:
        raise BridgeError(f"{args[0]} did not complete; check the operator session and remote state before retrying.") from exc
    if proc.returncode == 1 and allow_missing:
        return None
    if proc.returncode:
        # Raw stderr/API responses may contain credentials or operator-only data.
        raise BridgeError(f"{args[0]} exited {proc.returncode}; check the operator session and remote state before retrying.")
    return proc.stdout


def _matching_receipt(raw, task, revision, head):
    """Validate the shape of operator-exported Factory status, not a signature."""
    r = _map(raw, "Factory receipt")
    if (r.get("id") != task or type(r.get("revision")) is not int
            or r["revision"] != revision or r.get("state") not in ("ready_for_approval", "approved")
            or not _valid(SHA256, r.get("policy_sha")) or not _valid(SHA1, r.get("base"))
            or r["base"] == head or not isinstance(r.get("spec"), str)
            or not isinstance(r.get("rubric"), str)):
        raise BridgeError("Expected a current ready_for_approval or approved Factory status receipt for this task/revision.")
    reviews = [_map(x, "review") for x in _list(r.get("reviews"), "receipt reviews")]
    reviews = [x for x in reviews if type(x.get("revision")) is int and x["revision"] == revision]
    if (len(reviews) != 1 or reviews[0].get("head") != head
            or reviews[0].get("status") != "reported" or reviews[0].get("verdict") != "pass"
            or not _valid(TASK, reviews[0].get("builder")) or not _valid(TASK, reviews[0].get("reviewer"))
            or reviews[0]["builder"] == reviews[0]["reviewer"]):
        raise BridgeError("Receipt has no matching independent review for this head.")
    events = [_map(x, "receipt event") for x in _list(r.get("events"), "receipt events")]
    approvals = [x.get("detail") for x in events if x.get("kind") == "approved_record_only"]
    if r["state"] == "approved":
        if len(approvals) != 1:
            raise BridgeError("Receipt has no unique approval event.")
        approve = _map(approvals[0], "approval")
        if (type(approve.get("revision")) is not int or approve["revision"] != revision or approve.get("head") != head
                or not _valid(TASK, approve.get("approver")) or approve["approver"] in
                (reviews[0]["builder"], reviews[0]["reviewer"])):
            raise BridgeError("Receipt has no matching third-party approval.")
    elif approvals:
        raise BridgeError("Approval events are inconsistent with the task state.")
    proofs = [_map(x, "receipt proof") for x in _list(r.get("checks"), "receipt checks")]
    proofs = [x for x in proofs if type(x.get("revision")) is int and x["revision"] == revision]
    spec_sha = _digest([r["spec"], r["rubric"]])
    if (len(proofs) != 1 or proofs[0].get("policy_sha") != r["policy_sha"]
            or proofs[0].get("spec_sha") != spec_sha or proofs[0].get("reviewer") != reviews[0]["reviewer"]):
        raise BridgeError("Receipt does not bind the check to the policy, spec, and reviewer.")
    e = _map(proofs[0].get("evidence"), "check evidence")
    if e.get("revision") != head or e.get("passed") is not True or e.get("status") != "passed":
        raise BridgeError("Receipt does not show successful checks for this exact head.")
    checks = [_map(x, "check") for x in _list(e.get("checks"), "evidence checks")]
    if (not checks or any(x.get("passed") is not True or x.get("status") != "passed" or x.get("revision") != head
                          for x in checks)
            or not any(x.get("evidence") in ("json", "unittest") and type(x.get("tests_run")) is int
                       and x["tests_run"] > 0 for x in checks)):
        raise BridgeError("Receipt lacks required successful, count-bearing checks.")
    return r["base"], r["policy_sha"]


class GitHubBridge:
    def __init__(self, allowed_repos, *, command=_command):
        self.allowed = {_repo(repo) for repo in allowed_repos}
        if not self.allowed:
            raise BridgeError("Configure an explicit repository allowlist.")
        self.command = command

    def _repo(self, repo):
        repo = _repo(repo)
        if repo not in self.allowed:
            raise BridgeError("Repository not in the operator's allowlist.")
        return repo

    def _api(self, repo, path, *, data=None):
        method = "GET" if data is None else "POST"
        endpoint = f"repos/{repo}" + (f"/{path}" if path else "")
        args = ["gh", "api", endpoint, "--hostname", HOST, "--method", method,
                "-H", "Accept: application/vnd.github+json"]
        if data is not None:
            args += ["--input", "-"]
        return _decode(self.command(args, input_text=None if data is None else json.dumps(data, ensure_ascii=False)))

    def intake(self, repo, number, *, owner_approved=False, allow_authors=()):
        repo, number = self._repo(repo), _positive(number, "issue number")
        if owner_approved is not True:
            raise BridgeError("Intake requires an explicit operator owner-approval flag.")
        allowed = {_login(x) for x in allow_authors}
        obj = _map(self._api(repo, f"issues/{number}"), "GitHub issue")
        url = f"https://{HOST}/{repo}/issues/{number}"
        if (not isinstance(obj.get("html_url"), str) or obj["html_url"].lower() != url
                or type(obj.get("number")) is not int or obj["number"] != number
                or obj.get("state") != "open" or "pull_request" in obj):
            raise BridgeError("Expected the exact allowed open issue, not a PR or redirected repository.")
        author = _map(obj.get("user"), "issue author")
        login = _login(author.get("login"))
        association = obj.get("author_association")
        if (author.get("type") != "User" or not isinstance(association, str)
                or not re.fullmatch(r"[A-Z_]{1,32}", association)):
            raise BridgeError("Unrecognized issue author.")
        if association == "OWNER":
            authorization = "github_owner_association"
        elif login in allowed:
            authorization = "operator_author_allowlist"
        elif association in ("MEMBER", "COLLABORATOR"):
            p = _map(self._api(repo, f"collaborators/{login}/permission"), "collaborator permission")
            principal = _map(p.get("user"), "collaborator principal")
            if (p.get("role_name") not in ("admin", "maintain", "owner")
                    or _login(principal.get("login")) != login
                    or _positive(principal.get("id"), "collaborator ID") != author.get("id")):
                raise BridgeError("Member/collaborator alone is not a maintainer; use explicit author allowlisting if approved.")
            authorization = "current_github_maintainer_role"
        else:
            raise BridgeError("Issue author not approved for intake.")
        body = obj.get("body")
        if body is None:
            body = ""
        if not isinstance(body, str) or len(body) > 65_536 or "\0" in body:
            raise BridgeError("Invalid issue body.")
        snapshot = {"repo": repo, "issue_number": number, "issue_id": _positive(obj.get("id"), "issue ID"),
                    "url": url, "author": {"login": login, "association": association,
                                           "url": f"https://{HOST}/{login}",
                                           "id": _positive(author.get("id"), "author ID")},
                    "updated_at": _text(obj.get("updated_at"), "issue timestamp", 64),
                    "title": _text(obj.get("title"), "issue title", 512), "body": body}
        return {"schema_version": 1, "kind": "untrusted_issue_snapshot",
                "authorization_basis": authorization, "snapshot_sha256": _digest(snapshot), "snapshot": snapshot}

    def _git(self, checkout, args, *, allow_missing=False):
        return self.command(["git", "-c", "core.hooksPath=" + os.devnull,
                             "-c", "core.fsmonitor=false", "-C", str(checkout), *args],
                            cwd=checkout, allow_missing=allow_missing)

    def _checkout(self, checkout, repo, branch, remote, head, base_sha):
        checkout = Path(checkout).resolve(strict=True)
        if not checkout.is_dir() or not _valid(TASK, remote):
            raise BridgeError("Expected an operator checkout and a simple named remote.")
        root = self._git(checkout, ["rev-parse", "--show-toplevel"]).rstrip("\n")
        if not root or Path(root).resolve() != checkout:
            raise BridgeError("Use the exact root of the operator checkout.")
        expect_urls = {f"https://{HOST}/{repo}", f"https://{HOST}/{repo}.git"}
        for scope in ([], ["--push"]):
            urls = self._git(checkout, ["remote", "get-url", "--all", *scope, remote]).splitlines()
            if len(urls) != 1 or urls[0].lower() not in expect_urls:
                raise BridgeError("Fetch and push URLs must each match the exact allowed GitHub.com HTTPS repository.")
        url_rewrites = self._git(checkout, ["config", "--includes", "--name-only", "--get-regexp",
                                            r"^url\..*\.(insteadof|pushinsteadof)$"], allow_missing=True)
        if url_rewrites is not None:
            raise BridgeError("Remove Git URL rewrite rules from this operator setup before publishing.")
        got_head = self._git(checkout, ["rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"]).strip()
        if got_head != head:
            raise BridgeError("Named local branch no longer points at the approved head.")
        self._git(checkout, ["merge-base", "--is-ancestor", base_sha, head])
        if self._git(checkout, ["diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                                "--ignore-submodules=none", "--name-only", "-z", base_sha, head, "--",
                                ".github/workflows", ".github/CODEOWNERS", "CODEOWNERS", ".factory",
                                "factory-policy.json"]):
            raise BridgeError("Workflow or other protected control files changed; no publication.")
        return checkout

    def _remote_ref(self, repo, branch):
        refs = _list(self._api(repo, "git/matching-refs/heads/" + quote(branch, safe="/")), "remote refs")
        exact = [item for row in refs if (item := _map(row, "remote ref")).get("ref") == f"refs/heads/{branch}"]
        if not exact:
            return None
        if len(exact) != 1:
            raise BridgeError("Ambiguous remote branch.")
        gitobj = _map(exact[0].get("object"), "ref object")
        if gitobj.get("type") != "commit" or not _valid(SHA1, gitobj.get("sha")):
            raise BridgeError("Remote branch does not point to a known commit.")
        return gitobj["sha"]

    def _prepare(self, repo, checkout, branch, base, head, receipt, task, revision, confirm, remote):
        repo = self._repo(repo)
        branch, base = _branch(branch), _branch(base)
        if not branch.startswith("asf/") or branch == base:
            raise BridgeError("Use a dedicated asf/... branch different from the PR base.")
        if confirm is not True or not _valid(SHA1, head) or not _valid(TASK, task):
            raise BridgeError("Provide explicit confirmation, the full approved commit SHA, and the task ID.")
        _positive(revision, "revision")
        base_sha, policy_sha = _matching_receipt(receipt, task, revision, head)
        checkout = self._checkout(checkout, repo, branch, remote, head, base_sha)
        identity = _map(self._api(repo, ""), "GitHub repository")
        if (_repo(identity.get("full_name")) != repo or not isinstance(identity.get("html_url"), str)
                or identity["html_url"].lower() != f"https://{HOST}/{repo}"
                or identity.get("archived") is True or identity.get("disabled") is True):
            raise BridgeError("GitHub repository identity changed or repository is not writable.")
        if self._remote_ref(repo, base) != base_sha:
            raise BridgeError("Remote base changed or is missing; verify again against the current base.")
        return repo, checkout, base_sha, policy_sha

    def push(self, repo, *, checkout, branch, base, head, receipt, task, revision, confirm=False, remote="origin"):
        repo, checkout, base_sha, _ = self._prepare(repo, checkout, branch, base, head, receipt, task, revision,
                                                    confirm, remote)
        found = self._remote_ref(repo, branch)
        if found == head:
            return {"repo": repo, "branch": branch, "head": head, "status": "already_pushed"}
        if found is not None:
            raise BridgeError("Remote branch belongs to a different commit; will not overwrite it.")
        # Use the literal validated HTTPS repository, not a mutable remote
        # config alias. An empty lease expectation means the ref must not
        # exist; no overwrite (including fast-forward), tags, hook or --force.
        # https://git-scm.com/docs/git-push#Documentation/git-push.txt---force-with-leaseltrefnamegtltexpectgt
        self._git(checkout, ["-c", "push.gpgSign=false", "-c", "push.pushOption=",
                             "-c", "http.followRedirects=false", "-c", "protocol.allow=never",
                             "-c", "protocol.https.allow=always", "push", "--porcelain",
                             "--no-verify", "--no-follow-tags", "--recurse-submodules=no",
                             f"--force-with-lease=refs/heads/{branch}:",
                             "--", f"https://{HOST}/{repo}.git", f"{head}:refs/heads/{branch}"])
        if self._remote_ref(repo, branch) != head or self._remote_ref(repo, base) != base_sha:
            raise BridgeError("Push attempted; remote branch/base did not match on read-back. Inspect GitHub before retrying.")
        return {"repo": repo, "branch": branch, "head": head, "status": "pushed"}

    def _pr(self, row, repo, branch, base, head, base_sha, status):
        row = _map(row, "GitHub PR")
        n = _positive(row.get("number"), "PR number")
        expected_url = f"https://{HOST}/{repo}/pull/{n}"
        url, draft = row.get("html_url"), row.get("draft")
        if not isinstance(url, str) or url.lower() != expected_url or type(draft) is not bool:
            raise BridgeError("Unexpected PR response; inspect GitHub before retrying.")
        for key, name, oid in (("head", branch, head), ("base", base, base_sha)):
            info = _map(row.get(key), "PR " + key)
            remote = _map(info.get("repo"), "PR repository")
            if (info.get("ref") != name or info.get("sha") != oid or _repo(remote.get("full_name")) != repo):
                raise BridgeError("PR exists but its exact repository/branch/SHA did not match. Inspect GitHub before retrying.")
        if row.get("state") != "open" or (status == "draft_created" and draft is not True):
            raise BridgeError("PR exists but its state was unexpected. Inspect GitHub before retrying.")
        return {"repo": repo, "number": n, "url": expected_url, "draft": draft, "status": status, "head": head}

    def draft(self, repo, *, checkout, branch, base, head, receipt, task, revision, title,
              confirm=False, remote="origin"):
        title = _text(title, "PR title", 140)
        repo, _, base_sha, policy_sha = self._prepare(repo, checkout, branch, base, head, receipt, task, revision,
                                                       confirm, remote)
        if self._remote_ref(repo, branch) != head:
            raise BridgeError("Expected the previously pushed approved head on this exact remote branch.")
        owner = repo.split("/", 1)[0]
        query = urlencode({"state": "open", "head": f"{owner}:{branch}", "base": base, "per_page": 10})
        path = "pulls?" + query
        rows = _list(self._api(repo, path), "open PR list")
        if len(rows) > 1:
            raise BridgeError("More than one matching PR; resolve manually.")
        if rows:
            return self._pr(rows[0], repo, branch, base, head, base_sha, "already_open")
        body = (f"Factory task: {task}\nReview revision: {revision}\n"
                f"Verified commit: {head}\nVerification policy: {policy_sha}\n\n"
                "Draft for human review; no automated merge or deployment.\n")
        result = self._api(repo, "pulls", data={"head": branch, "base": base, "title": title,
                                                 "body": body, "draft": True})
        return self._pr(result, repo, branch, base, head, base_sha, "draft_created")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--allow-repo", action="append", required=True, metavar="OWNER/REPO")
    sub = p.add_subparsers(dest="verb", required=True)
    intake = sub.add_parser("intake", help="Read, validate, and snapshot one selected issue.")
    intake.add_argument("--repo", required=True)
    intake.add_argument("--issue", type=int, required=True)
    intake.add_argument("--owner-approved", action="store_true")
    intake.add_argument("--allow-author", action="append", default=[])
    for verb in ("push", "draft"):
        cmd = sub.add_parser(verb, help="Separate operator-confirmed publication step.")
        cmd.add_argument("--repo", required=True)
        cmd.add_argument("--checkout", required=True, type=Path)
        cmd.add_argument("--branch", required=True)
        cmd.add_argument("--base", required=True)
        cmd.add_argument("--head", required=True)
        cmd.add_argument("--receipt", required=True, type=Path, help="Trusted file from Factory CLI status.")
        cmd.add_argument("--task", required=True)
        cmd.add_argument("--revision", required=True, type=int)
        cmd.add_argument("--remote", default="origin")
        cmd.add_argument("--confirm", action="store_true")
        if verb == "draft":
            cmd.add_argument("--title", required=True)
    a = p.parse_args(argv)
    try:
        bridge = GitHubBridge(a.allow_repo, command=_command)
        if a.verb == "intake":
            outcome = bridge.intake(a.repo, a.issue, owner_approved=a.owner_approved, allow_authors=a.allow_author)
        else:
            if not a.confirm:
                raise BridgeError("Publication requires explicit --confirm.")
            with a.receipt.open("rb") as stream:
                receipt = _decode(stream.read(2 * 1024 * 1024 + 1))
            opts = dict(checkout=a.checkout, branch=a.branch, base=a.base, head=a.head, receipt=receipt,
                        task=a.task, revision=a.revision, confirm=a.confirm, remote=a.remote)
            if a.verb == "draft":
                opts["title"] = a.title
            outcome = getattr(bridge, a.verb)(a.repo, **opts)
        print(json.dumps(outcome, ensure_ascii=True, indent=2))
    except (BridgeError, OSError, UnicodeError) as exc:
        print("github-bridge: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
