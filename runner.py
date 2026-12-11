"""Evidence runner for trusted local checks on Linux/other POSIX hosts.

One separate temporary Git worktree and HOME per check; the caller supplies
trusted argv, never ticket text. This is not a security sandbox: executed
candidate code has the OS user's filesystem/network access. Run untrusted
candidates only in an external hardened sandbox without secrets or network.
An exit-only check is suitable for lint or compilation, not proof tests ran.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import tempfile
import time

MAX_OUTPUT = 256 * 1024
FULL_SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
CHECK_ID = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z")


class RunnerConfigError(ValueError):
    """Invalid verifier policy or input; no checks should be credited."""


def _base_env(home):
    return {"PATH": os.defpath, "HOME": str(home), "TMPDIR": str(home),
            "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1", "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1"}


def _execute(argv, cwd, env, timeout):
    """Drain binary streams concurrently, enforcing elapsed time and total bytes."""
    start = time.monotonic()
    out = [bytearray(), bytearray()]
    count = 0
    reason = None
    rc = None
    proc = None
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True, shell=False)
        assert proc.stdout is not None and proc.stderr is not None
        with selectors.DefaultSelector() as sel:
            for n, stream in enumerate((proc.stdout, proc.stderr)):
                sel.register(stream, selectors.EVENT_READ, n)
            while sel.get_map() and not reason:
                left = timeout - (time.monotonic() - start)
                if left <= 0:
                    reason = "timeout"
                    break
                for key, _ in sel.select(min(left, .2)):
                    chunk = os.read(key.fd, 32768)
                    if not chunk:
                        sel.unregister(key.fileobj)
                        continue
                    remaining = MAX_OUTPUT - count
                    count += len(chunk)
                    out[key.data].extend(chunk[:remaining])
                    if count > MAX_OUTPUT:
                        reason = "output_limit"
                        break
        if not reason:
            try:
                rc = proc.wait(timeout=max(.001, timeout - (time.monotonic() - start)))
            except subprocess.TimeoutExpired:
                reason = "timeout"
    except OSError:
        reason = "process_error"
    finally:
        if proc is not None:
            # Stop background members of this process group even if the leader
            # exited. This does NOT contain a process that creates a new session.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        stream.close()
                rc = proc.wait()
    return bytes(out[0]), bytes(out[1]), rc, reason, count, int((time.monotonic()-start)*1000)


def _git(repo, args, env):
    out, _, rc, reason, _, _ = _execute(
        ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "color.ui=false",
         "-c", "submodule.recurse=false", "-C", str(repo), *args],
        repo, env, 30)
    return out.strip() if rc == 0 and reason is None else None


def _judge(kind, out, err):
    if kind == "exit":
        return True, "exit_zero", None
    if kind == "unittest":
        # The stdlib TextTestRunner normally writes to stderr; require one
        # unambiguous suite summary, a final OK and at least one non-skipped test.
        text = (out + b"\n" + err).decode("utf-8", "replace").strip()
        counts = re.findall(r"(?m)^Ran (\d{1,12}) tests? in [\d.]+s\s*$", text)
        ok = re.search(r"(?:^|\n)OK(?: \(([^\n]*)\))?\Z", text)
        if counts == ["0"] and (ok or text.endswith("\nNO TESTS RAN")):
            return False, "zero_executed_tests", 0
        if len(counts) != 1 or not ok:
            return False, "missing_evidence", None
        ran = int(counts[0])
        skipped = re.search(r"\bskipped=(\d{1,12})\b", ok.group(1) or "")
        if ran == 0 or (skipped and int(skipped.group(1)) >= ran):
            return False, "zero_executed_tests", ran
        return True, "tests_passed", ran
    try:
        value = json.loads(out)
    except (ValueError, UnicodeError, RecursionError):
        return False, "missing_evidence", None
    if not isinstance(value, dict) or type(value.get("ran")) is not int or type(value.get("passed")) is not bool:
        return False, "missing_evidence", None
    ran, skipped = value["ran"], value.get("skipped", 0)
    if ran < 0 or type(skipped) is not int or not 0 <= skipped <= ran:
        return False, "invalid_evidence", None
    if ran == skipped:
        return False, "zero_executed_tests", ran
    return value["passed"], "tests_passed" if value["passed"] else "verifier_rejected", ran


def _validate(revision, checks, env_allowlist):
    if not isinstance(revision, str) or not FULL_SHA.fullmatch(revision):
        raise RunnerConfigError("revision must be a full lowercase Git commit SHA")
    if not isinstance(checks, (list, tuple)) or not 1 <= len(checks) <= 32:
        raise RunnerConfigError("expected 1 to 32 required checks")
    seen = set()
    for c in checks:
        if not isinstance(c, dict) or set(c) - {"id","argv","timeout_s","evidence"}:
            raise RunnerConfigError("invalid check fields")
        label = c.get("id")
        if not isinstance(label, str) or not CHECK_ID.fullmatch(label) or label in seen:
            raise RunnerConfigError("invalid or duplicate check id")
        seen.add(label)
        argv = c.get("argv")
        if not isinstance(argv, (list, tuple)) or not 1 <= len(argv) <= 128 or not all(isinstance(x,str) and len(x)<=65536 and "\x00" not in x for x in argv) or not argv[0]:
            raise RunnerConfigError("argv must be a nonempty list of bounded strings")
        timeout = c.get("timeout_s", 30)
        if type(timeout) not in (int,float) or not 1 <= timeout <= 300:
            raise RunnerConfigError("timeout_s must be 1..300")
        if c.get("evidence", "json") not in ("json","unittest","exit"):
            raise RunnerConfigError("evidence must be json, unittest or exit")
    if not isinstance(env_allowlist, (tuple,list)) or not all(isinstance(k,str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) for k in env_allowlist):
        raise RunnerConfigError("env_allowlist must contain exact variable names")
    if any(k in _base_env("") and k != "PATH" for k in env_allowlist):
        raise RunnerConfigError("cannot override isolated HOME/TMPDIR or fixed runner variables")


def _check(repo, revision, c, env_allowlist):
    kind = c.get("evidence", "json")
    result = {"id":c["id"], "evidence":kind, "revision":revision, "passed":False,
              "status":"error", "reason":"worktree_setup_error", "returncode":None,
              "duration_ms":0, "output_bytes":0,"truncated":False, "output_sha256":None}
    with tempfile.TemporaryDirectory(prefix="asf-check-") as temp:
        root = Path(temp)
        tree, home = root/"checkout", root/"home"
        home.mkdir()
        env = _base_env(home)
        added = _git(repo, ["worktree", "add", "--quiet", "--detach", str(tree), revision], env) is not None
        try:
            if not added or _git(tree, ["rev-parse", "HEAD"], env) != revision.encode():
                return result
            check_env = dict(env)
            check_env.update({k:os.environ[k] for k in env_allowlist if k in os.environ})
            out, err, rc, reason, count, ms = _execute(c["argv"], tree, check_env, c.get("timeout_s",30))
            digest = hashlib.sha256(len(out).to_bytes(8, "big")+out+err).hexdigest()
            result.update(returncode=rc, duration_ms=ms, output_sha256=digest,
                          output_bytes=count, truncated=reason=="output_limit")
            if reason:
                result["reason"] = reason
            elif rc != 0:
                result.update(status="failed", reason="nonzero_exit")
                # Python 3.13+ exits 5 for an empty unittest suite.
                if rc == 5 and kind == "unittest":
                    _, why, ran = _judge(kind, out, err)
                    if why == "zero_executed_tests":
                        result.update(reason=why, tests_run=ran)
            else:
                passed, why, ran = _judge(kind, out, err)
                result.update(passed=passed, status="passed" if passed else "failed", reason=why)
                if ran is not None:
                    result["tests_run"] = ran
            if _git(tree, ["rev-parse", "HEAD"], env) != revision.encode() or _git(tree, ["diff", "--quiet", "--no-ext-diff", "HEAD", "--"], env) is None:
                result.update(passed=False, status="error", reason="tracked_candidate_changed")
        finally:
            if added and _git(repo, ["worktree", "remove", "--force", str(tree)], env) is None:
                result.update(passed=False, status="error", reason="worktree_cleanup_error")
    return result


def run_checks(repo, revision, checks, *, env_allowlist=()):
    """All checks are required. Exit 0 alone never certifies JSON/unittest checks.

    `output_sha256` hashes stdout length (8-byte big endian), stdout and stderr.
    For output overflow, only the captured prefix is hashed; output_bytes is a
    lower bound. No raw stdout, stderr, env values or command arguments returned.
    """
    _validate(revision, checks, env_allowlist)
    report = {"schema_version":1, "revision":revision, "passed":False,
              "status":"error", "checks":[]}
    if os.name != "posix":
        return {**report, "reason":"unsupported_os"}
    repo = Path(repo).resolve()
    if not repo.is_dir():
        return {**report, "reason":"repo_not_found"}
    with tempfile.TemporaryDirectory(prefix="asf-git-") as home:
        found = _git(repo, ["rev-parse", "--verify", revision + "^{commit}"], _base_env(home))
    if found != revision.encode():
        return {**report, "reason":"unknown_or_noncommit_revision"}
    for c in checks:
        report["checks"].append(_check(repo, revision, c, env_allowlist))
    statuses = {r["status"] for r in report["checks"]}
    report["status"] = "error" if "error" in statuses else "failed" if "failed" in statuses else "passed"
    report["passed"] = report["status"] == "passed"
    return report
