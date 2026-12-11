"""Offline release and rollback rehearsal for a synthetic PC shop RAM checker.

All commits, artifacts and the active release pointer live in a temporary dir.
No hosting, network, payment, credentials, provider calls or real product data.
"""

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from evidence_revision import source_revision
from factory import Factory, FactoryError


class LabError(Exception):
    """A required release identity or expected outcome is missing."""


FIXTURE = "pc-ram-synthetic-v1"
PROGRAM = '''import json
import sys
from pathlib import Path

catalog = json.loads(Path(__file__).with_name("catalog.json").read_text(encoding="utf-8"))
payload = json.load(sys.stdin)
if payload["profile"] not in catalog["profiles"]:
    print(json.dumps({"state": "catalog_profile_unavailable"}))
    sys.exit(3)

def check(request):
    sku, label, proposed = request
    selected = catalog["skus"].get(sku) if sku else catalog["exact_labels"].get(label)
    if sku and label and catalog["exact_labels"].get(label) != selected:
        return ["needs_confirmation", None]
    if selected is None or proposed not in ["DDR4", "DDR5"]:
        return ["needs_confirmation", None]
    if selected != proposed:
        return ["different_generation", None]
    return ["same_generation", "generation_only"]

print(json.dumps({"state": "ok", "results": [check(case) for case in payload["requests"]]}))
'''
# Codes are invented. The user-facing result never says that motherboard, slots,
# firmware, capacity or speed are compatible; this lab checks generation only.
STABLE = {"profiles": ["fixture-current", "fixture-degraded"],
          "skus": {"BOARD-760-D4": "DDR4", "BOARD-760-D5": "DDR5"},
          "exact_labels": {"BOARD 760 D4": "DDR4", "BOARD 760 D5": "DDR5"}}
NEXT = {"profiles": ["fixture-current"],
        "skus": {**STABLE["skus"], "BOARD-760-R": "DDR5"},
        "exact_labels": {**STABLE["exact_labels"], "BOARD 760 REFRESH": "DDR5"}}
BAD = {**NEXT, "exact_labels": {**NEXT["exact_labels"], "BOARD 760": "DDR5"}}
REQUESTS = (
    ("BOARD-760-D4", None, "DDR4"), ("BOARD-760-D4", None, "DDR5"),
    ("BOARD-760-D5", None, "DDR5"), ("BOARD-760-D5", None, "DDR4"),
    (None, "BOARD 760", "DDR5"), (None, "BOARD 760 D4", "DDR4"),
    ("NOT-IN-CATALOG", None, "DDR4"), ("BOARD-760-D4", None, "unspecified"),
    (None, "BOARD 760 REFRESH", "DDR5"), ("BOARD-760-R", None, "DDR4"),
    ("BOARD-760-D4", "BOARD 760 D5", "DDR4"),
)
MATCH, MISMATCH, UNKNOWN = ["same_generation", "generation_only"], ["different_generation", None], ["needs_confirmation", None]
COMMON_EXPECTED = [MATCH, MISMATCH, MATCH, MISMATCH, UNKNOWN, MATCH, UNKNOWN, UNKNOWN]
ORACLES = {"stable": COMMON_EXPECTED + [UNKNOWN, UNKNOWN, UNKNOWN], "next": COMMON_EXPECTED + [MATCH, MISMATCH, UNKNOWN]}
VERIFIER = '''import json
import subprocess
import sys
from pathlib import Path

cases = json.loads(Path(__file__).with_name("cases.json").read_bytes())
proc = subprocess.run([sys.executable, "-I", "-B", str(Path.cwd()/"compat.py")],
                      input=json.dumps({"profile":"fixture-current","requests":cases["requests"]}),
                      capture_output=True,text=True,check=True,timeout=5)
got = json.loads(proc.stdout)
expected = cases["expected"][sys.argv[1]]
print(json.dumps({"passed":got["state"]=="ok" and got["results"]==expected,"ran":len(expected)}))
'''


def _must(condition, message):
    if not condition:
        raise LabError(message)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _env(root):
    home = root/"home"
    home.mkdir(exist_ok=True)
    return {"HOME": str(home), "PATH": os.defpath, "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}


def _git(repo, env, *args, data=None):
    return subprocess.check_output(["git", *args], cwd=repo, env=env, input=data,
                                   stderr=subprocess.PIPE, timeout=10)


def _init(root, env):
    repo, trusted = root/"source", root/"trusted"
    repo.mkdir()
    trusted.mkdir()
    _git(repo, env, "init", "-q", "--template=", "--object-format=sha1", "-b", "fixture")
    (repo/"compat.py").write_text(PROGRAM, encoding="utf-8")

    def commit(label, catalog):
        (repo/"catalog.json").write_text(json.dumps(catalog, sort_keys=True) + "\n", encoding="utf-8")
        _git(repo, env, "add", "compat.py", "catalog.json")
        _git(repo, env, "-c", "user.name=PC Fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "commit.gpgSign=false", "commit", "-qm", label)
        return _git(repo, env, "rev-parse", "HEAD").decode().strip()

    base = commit("bootstrap", {"profiles": [], "skus": {}, "exact_labels": {}})
    old = commit("working release", STABLE)
    bad = commit("unsafe ambiguous guess", BAD)
    _git(repo, env, "checkout", "-q", "--detach", old)
    good = commit("add explicit boards only", NEXT)
    verifier = trusted/"verify.py"
    cases = trusted/"cases.json"
    verifier.write_text(VERIFIER, encoding="utf-8")
    cases.write_text(json.dumps({"requests": REQUESTS, "expected": ORACLES}), encoding="utf-8")
    policies = {}
    for phase in ORACLES:
        path = trusted/(phase+".json")
        manifest = {"schema_version":1,
                    "trusted_files":{str(p):_sha(p.read_bytes()) for p in (verifier,cases)},
                    "checks":[{"id":"ram-oracle","argv":[sys.executable,"-I","-B",str(verifier),phase],
                               "evidence":"json","timeout_s":8}]}
        path.write_text(json.dumps(manifest), encoding="utf-8")
        policies[phase] = path
    return repo, {"base":base,"previous":old,"bad":bad,"candidate":good}, policies


def _review(root, repo, policy, task, base, head):
    factory = Factory(root/"state.sqlite", repo, policy_path=policy)
    factory.create(task, base, "PC shop fixture: generation only, never infer an ambiguous board.",
                   "Independently verify exact SKU, ambiguity and unavailable input.")
    factory.submit(task, head, "fixture-builder")
    packet = factory.claim("fixture-reviewer", task=task)
    _must(packet is not None and packet["head"] == head, "wrong review claim")
    args = (task, packet["revision"], head, packet["reviewer"], packet["lease_token"])
    evidence = factory.verify(*args)["evidence"]
    _must(evidence["revision"] == head and len(evidence["checks"]) == 1, "wrong verifier revision")
    check = evidence["checks"][0]
    _must(check.get("tests_run") == len(REQUESTS), "oracle not executed")
    if evidence["passed"]:
        factory.report(*args, "pass", "Independent synthetic RAM generation oracle passed.")
        receipt = factory.approve(task, packet["revision"], head, "fixture-operator")
        _must(receipt["state"] == "approved" and not receipt["merged"], "missing exact local approval")
    else:
        try:
            factory.report(*args, "pass", "This deliberate false pass must fail closed.")
        except FactoryError:
            pass
        else:
            raise LabError("incorrect candidate passed the Factory gate")
        factory.report(*args, "fail", "Oracle rejected this candidate.")
        receipt = None
    return {"head":head,"approved":receipt is not None,"checks":check["tests_run"],"reason":check["reason"]}


class _LocalLane:
    """Internal single-writer release pointers for this disposable rehearsal."""

    def __init__(self, root, repo, env):
        self.root, self.repo, self.env = root, repo, env
        self.pointer = root/"active.json"
        self.receipts = {}

    def package(self, revision):
        _must(re.fullmatch(r"[a-f0-9]{40}", revision) is not None, "expected immutable Git SHA")
        data = _git(self.repo, self.env, "archive", "--format=tar", revision)
        digest = _sha(data)
        path = self.root/(digest+".tar")
        path.write_bytes(data)
        return {"sha":revision,"archive_sha256":digest,"deployment_id":"ram-local-"+digest[:16],"fixture_id":FIXTURE}

    def extract(self, release, directory):
        digest = release["archive_sha256"]
        _must(re.fullmatch(r"[a-f0-9]{64}", digest) is not None, "invalid package digest")
        data = (self.root/(digest+".tar")).read_bytes()
        _must(len(data) <= 32768 and _sha(data) == digest, "package digest mismatch")
        embedded = _git(self.repo, self.env, "get-tar-commit-id", data=data).decode().strip()
        _must(embedded == release["sha"], "package revision mismatch")
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            members = archive.getmembers()
            _must(len(members) == 2 and {m.name for m in members} == {"compat.py","catalog.json"} and
                  all(m.isfile() and m.size <= 8192 for m in members), "unexpected fixture archive content")
            for member in members:
                with archive.extractfile(member) as source:
                    (directory/member.name).write_bytes(source.read())

    def probe(self, release, phase, profile="fixture-current"):
        with tempfile.TemporaryDirectory(prefix="installed-", dir=self.root) as temp:
            directory = Path(temp)
            self.extract(release, directory)
            run = subprocess.run([sys.executable,"-I","-B",str(directory/"compat.py")], env=self.env,
                                 cwd=directory, input=json.dumps({"profile":profile,"requests":REQUESTS}),
                                 capture_output=True, text=True, timeout=8)
            output = json.loads(run.stdout)
        actual = output.get("results")
        return {"passed":run.returncode == 0 and output.get("state") == "ok" and actual == ORACLES[phase],
                "runtime_state":output.get("state"),"cases":len(REQUESTS) if isinstance(actual,list) else 0,
                "ambiguous_result":actual[4] if isinstance(actual,list) and len(actual)>4 else None,
                "refresh_result":actual[8] if isinstance(actual,list) and len(actual)>8 else None}

    def stage(self, release, proof, phase):
        _must(release["sha"] == proof["head"] and proof["approved"], "no exact approved Factory decision")
        _must(release["fixture_id"] == FIXTURE, "wrong fixture")
        result = self.probe(release, phase)
        _must(result["passed"], "packaged artifact failed staging smoke")
        self.receipts[release["sha"]] = (dict(release), phase)
        return result

    def active(self):
        return json.loads(self.pointer.read_text(encoding="utf-8")) if self.pointer.exists() else None

    def activate(self, release, expected):
        _must(self.active() == expected, "active release changed")
        receipt = self.receipts.get(release["sha"])
        _must(receipt is not None and receipt[0] == release, "no exact staging receipt")
        # Recompute the digest + embedded commit even after staging, before
        # replacing the pointer. This also protects restoration of old bytes.
        with tempfile.TemporaryDirectory(prefix="candidate-", dir=self.root) as temp:
            self.extract(release, Path(temp))
        next_pointer = self.root/"active.next"
        next_pointer.write_text(json.dumps(release, sort_keys=True), encoding="utf-8")
        os.replace(next_pointer, self.pointer)


def _expect_block(action, reason):
    try:
        action()
    except LabError as exc:
        _must(str(exc) == reason, "unexpected rejection: " + str(exc))
        return "blocked"
    raise LabError("expected rejection: " + reason)


def run_lab():
    with tempfile.TemporaryDirectory(prefix="factory-ram-release-") as temp:
        root = Path(temp)
        env = _env(root)
        repo, shas, policies = _init(root, env)
        lane = _LocalLane(root, repo, env)
        previous, bad, candidate = (lane.package(shas[k]) for k in ("previous","bad","candidate"))
        v1 = _review(root, repo, policies["stable"], "working", shas["base"], shas["previous"])
        old_stage = lane.stage(previous, v1, "stable")
        lane.activate(previous, None)
        before = lane.probe(lane.active(), "stable")
        _must(before["passed"], "previous release not healthy")

        red = _review(root, repo, policies["next"], "bad", shas["previous"], shas["bad"])
        _must(red["reason"] == "verifier_rejected", "bad candidate did not fail independently")
        blocked_bad = _expect_block(lambda: lane.stage(bad, red, "next"), "no exact approved Factory decision")
        blocked_stale = _expect_block(lambda: lane.stage(candidate, v1, "next"), "no exact approved Factory decision")
        swapped = {**previous, "archive_sha256":candidate["archive_sha256"]}
        blocked_swap = _expect_block(lambda: lane.stage(swapped, v1, "stable"), "package revision mismatch")
        green = _review(root, repo, policies["next"], "next", shas["previous"], shas["candidate"])
        new_stage = lane.stage(candidate, green, "next")

        altered = {**candidate, "deployment_id":"different-instance"}
        blocked_deployment = _expect_block(lambda: lane.activate(altered, previous), "no exact staging receipt")
        selected = root/(candidate["archive_sha256"]+".tar")
        original = selected.read_bytes()
        selected.write_bytes(original+b"changed")
        try:
            blocked_tamper = _expect_block(lambda: lane.activate(candidate, previous), "package digest mismatch")
        finally:
            selected.write_bytes(original)
        _must(lane.active() == previous, "blocked activation changed pointer")
        lane.activate(candidate, previous)
        promoted = lane.active()
        active_green = lane.probe(promoted, "next")
        _must(promoted == candidate and active_green["passed"], "promoted release not healthy")

        # Simulate external runtime capability loss after a successful rollout.
        # The old release was built to work under this degraded fixture profile.
        fault = lane.probe(lane.active(), "next", profile="fixture-degraded")
        _must(not fault["passed"] and fault["runtime_state"] == "catalog_profile_unavailable",
              "did not observe the expected synthetic incident")
        start = time.perf_counter_ns()
        lane.activate(previous, candidate)
        restored = lane.active()
        recovered = lane.probe(restored, "stable", profile="fixture-degraded")
        elapsed = (time.perf_counter_ns()-start)/1_000_000
        _must(restored == previous and recovered["passed"], "previous exact artifact failed after rollback")
        return {"schema_version":1,"evidence_kind":"offline_ram_fixture_release_rollback","ok":True,
                "source_revision":source_revision(),
                "scope":"Temporary local app fixture; not live website staging or production CD.",
                "synthetic_data":True,"live_deployment":False,"provider_calls":0,"cases_per_healthy_probe":len(REQUESTS),
                "blocked":{"incorrect_candidate":blocked_bad,"stale_approval":blocked_stale,
                           "different_deployment":blocked_deployment,"tampered_package":blocked_tamper,
                           "valid_digest_wrong_commit":blocked_swap},
                "previous":{"identity":previous,"staging":old_stage,"active_before":before},
                "candidate":{"identity":candidate,"staging":new_stage,"active_after":active_green},
                "incident":fault,
                "rollback":{"restored_identity":restored,"probe":recovered,"duration_ms":round(elapsed,3),
                            "measurement":"local pointer restore plus probe, not production MTTR"}}


def main():
    try:
        result = run_lab()
    except (LabError, FactoryError, subprocess.SubprocessError, OSError, ValueError) as exc:
        result = {"schema_version":1,"evidence_kind":"offline_ram_fixture_release_rollback","ok":False,
                  "reason":str(exc) if isinstance(exc, LabError) else type(exc).__name__}
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
