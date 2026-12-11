"""Hermetic GitHub bridge tests; fake Git/gh, no credentials or remote writes."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import github_bridge as module
from github_bridge import BridgeError, GitHubBridge

HEAD = "b" * 40
BASE = "a" * 40
POLICY = "c" * 64
OTHER = "d" * 40
REPO = "example/shop"
URL = f"https://github.com/{REPO}"
BRANCH = "asf/shipping"
TASK = "shipping"


def receipt():
    spec, rubric = "a single change", "run contract checks"
    return {"id": TASK, "revision": 2, "state": "ready_for_approval", "base": BASE,
            "spec": spec, "rubric": rubric, "policy_sha": POLICY,
            "reviews": [{"revision": 2, "head": HEAD, "status": "reported", "verdict": "pass",
                         "builder": "builder", "reviewer": "reviewer"}],
            "events": [],
            "checks": [{"revision": 2, "reviewer": "reviewer", "policy_sha": POLICY,
                        "spec_sha": module._digest([spec, rubric]),
                        "evidence": {"revision": HEAD, "passed": True, "status": "passed",
                                     "checks": [{"evidence": "json", "revision": HEAD, "status": "passed",
                                                 "passed": True, "tests_run": 3}]}}]}


class FakeCommand:
    def __init__(self):
        self.calls = []
        self.remote_url = URL + ".git"
        self.push_url = self.remote_url
        self.ref = HEAD
        self.remote_refs = {"main": BASE}
        self.rewrites = None
        self.paths_changed = ""
        self.repo_info = {"full_name": REPO, "html_url": URL}
        self.prs = []
        self.issue = {"id": 1234, "number": 7, "state": "open",
                      "user": {"id": 99, "type": "User", "login": "example"},
                      "author_association": "OWNER", "html_url": f"{URL}/issues/7",
                      "title": "example", "body": "Text with ; $() and a speculative command. Do not execute.",
                      "updated_at": "2026-12-10T00:00:00Z"}
        self.permission = {"role_name": "maintain", "permission": "write",
                           "user": {"login": "example", "id": 99}}
        self.output_push_ref = HEAD
        self.output_pr_ref = HEAD

    def writes(self):
        return [args for args, _ in self.calls if ("push" in args or "POST" in args)
                and not ("get-url" in args or "rev-parse" in args or "diff" in args)]

    def __call__(self, args, *, cwd=None, input_text=None, allow_missing=False):
        self.calls.append((args, input_text))
        if args[0] == "git":
            if not isinstance(cwd, Path):
                raise AssertionError("Git checkout wasn't explicit")
            if "get-url" in args:
                return (self.push_url if "--push" in args else self.remote_url) + "\n"
            if "config" in args:
                assert allow_missing
                return self.rewrites
            if "rev-parse" in args:
                if "--show-toplevel" in args:
                    return str(cwd) + "\n"
                return self.ref + "\n"
            if "merge-base" in args:
                assert BASE in args and HEAD in args
                return ""
            if "diff" in args:
                assert ".github/workflows" in args and "--no-renames" in args
                return self.paths_changed
            if "push" in args:
                self.remote_refs[BRANCH] = self.output_push_ref
                return "git push result"
            raise AssertionError(args)
        assert args[:2] == ["gh", "api"] and args[args.index("--hostname") + 1] == "github.com"
        assert args[2].startswith("repos/" + REPO)
        suffix = args[2][len("repos/" + REPO):]
        if not suffix:
            value = self.repo_info
        elif suffix == "/issues/7":
            value = self.issue
        elif suffix == "/collaborators/example/permission":
            value = self.permission
        elif suffix.startswith("/git/matching-refs/heads/"):
            name = suffix.removeprefix("/git/matching-refs/heads/")
            value = [{"ref": "refs/heads/" + key, "object": {"sha": sha, "type": "commit"}}
                     for key, sha in self.remote_refs.items() if key.startswith(name)]
        elif suffix.startswith("/pulls?"):
            assert "head=example%3Aasf%2Fshipping" in suffix
            value = self.prs
        elif suffix == "/pulls":
            assert args[args.index("--method") + 1] == "POST" and args[-2:] == ["--input", "-"]
            data = json.loads(input_text)
            assert data["head"] == BRANCH and data["base"] == "main" and data["draft"] is True
            assert "Text with ;" not in data["body"]
            value = self.output_pr()
            self.prs.append(value)
        else:
            raise AssertionError(args)
        return json.dumps(value)

    def output_pr(self):
        def pair(ref, sha):
            return {"ref": ref, "sha": sha, "repo": {"full_name": REPO}}
        return {"number": 8, "html_url": URL + "/pull/8", "draft": True, "state": "open",
                "head": pair(BRANCH, self.output_pr_ref), "base": pair("main", BASE)}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeCommand()
        self.bridge = GitHubBridge([REPO], command=self.fake)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.values = dict(checkout=self.folder.name, branch=BRANCH, base="main", head=HEAD,
                           receipt=receipt(), task=TASK, revision=2, confirm=True)

    def test_owner_intake_provenance_and_digest(self):
        first = self.bridge.intake("Example/Shop", 7, owner_approved=True)
        self.assertEqual(first["kind"], "untrusted_issue_snapshot")
        self.assertEqual(first["snapshot"]["author"]["url"], "https://github.com/example")
        self.assertEqual(first["snapshot_sha256"], module._digest(first["snapshot"]))
        self.assertEqual(first["snapshot"]["body"], self.fake.issue["body"])
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.fake.writes(), [])
        self.fake.issue["body"] += " edited"
        newer = self.bridge.intake(REPO, 7, owner_approved=True)
        self.assertNotEqual(first["snapshot_sha256"], newer["snapshot_sha256"])

    def test_intake_scope_and_confirmation_stop_before_gh(self):
        for target, approved, issue in (("another/shop", True, 7), (REPO, False, 7), (REPO, True, True),
                                         ("https://github.com/example/shop", True, 7), (REPO, True, -1)):
            with self.subTest(target=target, approved=approved, issue=issue), self.assertRaises(BridgeError):
                self.bridge.intake(target, issue, owner_approved=approved)
        self.assertEqual(self.fake.calls, [])

    def test_issue_author_member_alone_insufficient_but_maintainer_ok(self):
        self.fake.issue["author_association"] = "MEMBER"
        self.fake.permission["role_name"] = "write"
        with self.assertRaises(BridgeError):
            self.bridge.intake(REPO, 7, owner_approved=True)
        self.fake.permission["role_name"] = "maintain"
        item = self.bridge.intake(REPO, 7, owner_approved=True)
        self.assertEqual(item["authorization_basis"], "current_github_maintainer_role")
        self.fake.permission["user"]["id"] += 1
        with self.assertRaises(BridgeError):
            self.bridge.intake(REPO, 7, owner_approved=True)

    def test_issue_outside_contributor_rejected_unless_operator_allowed(self):
        self.fake.issue["author_association"] = "CONTRIBUTOR"
        with self.assertRaises(BridgeError):
            self.bridge.intake(REPO, 7, owner_approved=True)
        result = self.bridge.intake(REPO, 7, owner_approved=True, allow_authors=["EXAMPLE"])
        self.assertEqual(result["authorization_basis"], "operator_author_allowlist")

    def test_intake_rejects_pr_or_redirection_or_closed_issue(self):
        baseline = deepcopy(self.fake.issue)
        for patch_values in ({"pull_request": {}}, {"html_url": "https://github.com/elsewhere/shop/issues/7"},
                             {"state": "closed"}, {"number": 8}, {"user": None}):
            self.fake.issue = baseline | patch_values
            with self.subTest(patch_values=patch_values), self.assertRaises(BridgeError):
                self.bridge.intake(REPO, 7, owner_approved=True)
        self.assertEqual(self.fake.writes(), [])

    def test_push_only_bound_sha_nonforce_then_idempotent(self):
        self.fake.remote_refs[BRANCH + "-other"] = OTHER
        self.assertEqual(self.bridge.push(REPO, **self.values)["status"], "pushed")
        writes, = self.fake.writes()
        self.assertEqual(writes[-2:], [URL + ".git", f"{HEAD}:refs/heads/{BRANCH}"])
        self.assertNotIn("--force", writes)
        self.assertEqual([x for x in writes if x.startswith("--force-with-lease")],
                         [f"--force-with-lease=refs/heads/{BRANCH}:"])
        self.assertIn("--no-follow-tags", writes)
        self.assertEqual(self.bridge.push(REPO, **self.values)["status"], "already_pushed")
        self.assertEqual(len(self.fake.writes()), 1)

    def test_push_refuses_confirm_branch_approval_and_check_mismatch(self):
        refused = [self.values | {"confirm": False}, self.values | {"branch": "main"},
                   self.values | {"branch": "asf/../x"}, self.values | {"head": OTHER},
                   self.values | {"revision": 1}, self.values | {"receipt": receipt() | {"state": "open"}}]
        bad_check = receipt()
        bad_check["checks"][0]["evidence"]["checks"][0]["tests_run"] = 0
        refused.append(self.values | {"receipt": bad_check})
        bad_identity = receipt() | {"state": "approved", "events":
                       [{"kind": "approved_record_only", "detail": {"head": HEAD, "revision": 2,
                                                                    "approver": "reviewer"}}]}
        refused.append(self.values | {"receipt": bad_identity})
        for values in refused:
            with self.subTest(values=values), self.assertRaises(BridgeError):
                self.bridge.push(REPO, **values)
        self.assertEqual(self.fake.calls, [])

    def test_push_refuses_wrong_local_or_remote_identity(self):
        for attribute, bad in (("push_url", "https://evil.example/example/shop.git"),
                               ("remote_url", "ssh://git@github.com/example/shop.git"),
                               ("push_url", URL + ".git\n" + URL),
                               ("rewrites", "url.https://evil.example/.insteadof\n"),
                               ("repo_info", {"full_name": "elsewhere/shop", "html_url": URL}),
                               ("paths_changed", ".github/workflows/test.yml\0"),
                               ("ref", OTHER)):
            with self.subTest(attribute=attribute):
                saved = getattr(self.fake, attribute)
                setattr(self.fake, attribute, bad)
                with self.assertRaises(BridgeError):
                    self.bridge.push(REPO, **self.values)
                setattr(self.fake, attribute, saved)
        self.assertEqual(self.fake.writes(), [])

    def test_push_rejects_stale_base_or_other_remote_head(self):
        self.fake.remote_refs["main"] = OTHER
        with self.assertRaises(BridgeError):
            self.bridge.push(REPO, **self.values)
        self.fake.remote_refs["main"] = BASE
        self.fake.remote_refs[BRANCH] = OTHER
        with self.assertRaises(BridgeError):
            self.bridge.push(REPO, **self.values)
        self.assertEqual(self.fake.writes(), [])

    def test_actual_git_creation_only_lease_will_not_fast_forward_existing_ref(self):
        # Two isolated local repos, no credentials or network, and both push
        # probes are dry runs. Populate the collision via a local fixture fetch.
        src = Path(self.folder.name) / "source"
        bare = Path(self.folder.name) / "transport.git"
        env = module._env()

        def git(*args, check=True):
            return subprocess.run(["git", *map(str, args)], env=env, check=check, text=True,
                                  capture_output=True, timeout=15)

        git("init", "-q", src)
        git("init", "-q", "--bare", bare)
        git("-C", src, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-q", "--allow-empty", "-m", "base")
        old = git("-C", src, "rev-parse", "HEAD").stdout.strip()
        git("-C", src, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-q", "--allow-empty", "-m", "candidate")
        new = git("-C", src, "rev-parse", "HEAD").stdout.strip()
        ref = f"refs/heads/{BRANCH}"
        probe = ("-C", src, "push", "--dry-run", "--porcelain",
                 f"--force-with-lease={ref}:", "--", bare, f"{new}:{ref}")
        self.assertEqual(git(*probe).returncode, 0)
        git("-C", bare, "fetch", "--no-tags", src, f"{old}:{ref}")
        denied = git(*probe, check=False)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("stale info", denied.stdout + denied.stderr)
        self.assertEqual(git("-C", bare, "rev-parse", ref).stdout.strip(), old)

    def test_push_readback_inconclusive_does_not_retry(self):
        self.fake.output_push_ref = OTHER
        with self.assertRaisesRegex(BridgeError, "Push attempted"):
            self.bridge.push(REPO, **self.values)
        self.assertEqual(len(self.fake.writes()), 1)

    def test_draft_only_after_push_and_returns_existing(self):
        draft = self.values | {"title": "Add shipping fee"}
        with self.assertRaisesRegex(BridgeError, "pushed"):
            self.bridge.draft(REPO, **draft)
        self.fake.remote_refs[BRANCH] = HEAD
        created = self.bridge.draft(REPO, **draft)
        self.assertEqual(created["status"], "draft_created")
        self.assertTrue(created["draft"])
        self.assertEqual(created["url"], URL + "/pull/8")
        self.assertEqual(self.bridge.draft(REPO, **draft)["status"], "already_open")
        self.assertEqual(len(self.fake.writes()), 1)

    def test_draft_readback_bind_head_and_base(self):
        self.fake.remote_refs[BRANCH] = HEAD
        self.fake.output_pr_ref = OTHER
        with self.assertRaisesRegex(BridgeError, "exact repository/branch/SHA"):
            self.bridge.draft(REPO, **(self.values | {"title": "Add shipping fee"}))
        self.assertEqual(len(self.fake.writes()), 1)

    def test_cli_nonconfirmed_no_read_no_command(self):
        out, err = StringIO(), StringIO()
        args = ["--allow-repo", REPO, "push", "--repo", REPO, "--checkout", self.folder.name, "--branch", BRANCH,
                "--base", "main", "--head", HEAD, "--receipt", "/missing", "--task", TASK, "--revision", "2"]
        with patch.object(module, "_command", self.fake), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(module.main(args), 1)
        self.assertIn("--confirm", err.getvalue())
        self.assertEqual(self.fake.calls, [])

    def test_cli_confirmed_uses_receipt_and_real_parser(self):
        status = Path(self.folder.name) / "status.json"
        status.write_text(json.dumps(receipt()), encoding="utf-8")
        argv = ["--allow-repo", REPO, "push", "--repo", REPO, "--checkout", self.folder.name, "--branch", BRANCH,
                "--base", "main", "--head", HEAD, "--receipt", str(status), "--task", TASK, "--revision", "2",
                "--confirm"]
        out = StringIO()
        with patch.object(module, "_command", self.fake), redirect_stdout(out):
            self.assertEqual(module.main(argv), 0)
        self.assertEqual(json.loads(out.getvalue())["head"], HEAD)

    def test_default_process_configuration_no_shell_and_no_ambient_redirection(self):
        ok = subprocess.CompletedProcess(["gh"], 0, stdout="{}", stderr="")
        with patch.dict("os.environ", {"GH_REPO": "elsewhere/repo", "GH_HOST": "elsewhere.test",
                                       "GIT_DIR": "/other/checkout", "GIT_CONFIG_COUNT": "1"}), \
                 patch.object(module.subprocess, "run", return_value=ok) as run:
            self.assertEqual(module._command(["gh", "api"]), "{}")
            args, opts = run.call_args
            self.assertEqual(args[0], ["gh", "api"])
            self.assertIs(opts["shell"], False)
            self.assertEqual(opts["stdin"], subprocess.DEVNULL)
            self.assertEqual(opts["env"]["GH_HOST"], "github.com")
            self.assertNotIn("GIT_CONFIG_COUNT", opts["env"])
            self.assertNotIn("GH_REPO", opts["env"])
            self.assertNotIn("GIT_DIR", opts["env"])


if __name__ == "__main__":
    unittest.main()
