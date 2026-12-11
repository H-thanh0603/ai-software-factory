"""Trusted local policy (v1) for the AI Software Factory.

This is a developer-authored policy, not a source for shell commands extracted
from tickets or candidate code. The caller is responsible for trusting the
policy's parent directories and check executables/evaluators. A SHA-256 digest
identifies exact bytes; it is not a signature. No network calls or Git writes.

Patterns are case-sensitive and anchored at the repository root. Slash
separates components; * and ? never cross a slash. A whole ** component can
match zero or more components. A trailing / includes the directory entry and
all descendants. Dots are ordinary filename characters. Bracket classes and
negation are not supported. Built-in paths cannot be removed by a manifest.
"""
import fnmatch
import hashlib
import json
import os
import re
import stat
import subprocess
import threading

MAX_POLICY_BYTES = 65536
MAX_DIFF_BYTES = 2 * 1024 * 1024
MAX_CHANGED_PATHS = 10000
MAX_PATTERNS = 64
DEFAULT_PROTECTED = (".github/workflows/", ".factory/", ".github/CODEOWNERS",
                     "CODEOWNERS", "factory-policy.json")
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_ENV = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,63}\Z")


class PolicyError(ValueError):
    """Invalid policy, inconclusive Git evidence, or configured limit exceeded."""


def _pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise PolicyError("duplicate policy key: " + key[:64])
        obj[key] = value
    return obj


def _list(value, limit, field):
    if not isinstance(value, (list, tuple)) or len(value) > limit:
        raise PolicyError(f"{field} must be a list with at most {limit} entries")
    return value


def _keys(obj, allowed, required, label):
    if not isinstance(obj, dict) or not required.issubset(obj) or set(obj) - allowed:
        raise PolicyError("missing or unrecognized keys in " + label)


def _pattern(p):
    if (not isinstance(p, str) or not 1 <= len(p) <= 256 or
            any(ord(c) < 32 or ord(c) == 127 for c in p) or
            any(c in p for c in "\\[]") or p.startswith(("/", "!")) or
            re.match(r"^[A-Za-z]:", p)):
        raise PolicyError("invalid protected path pattern")
    parts = p.removesuffix("/").split("/")
    if (len(parts) > 32 or any(x in ("", ".", "..") for x in parts) or
            any("**" in x and x != "**" for x in parts)):
        raise PolicyError("invalid protected path components")
    return parts + (["**"] if p.endswith("/") else [])


def _read_manifest(path):
    if not hasattr(os, "O_NOFOLLOW") and os.path.islink(path):
        raise PolicyError("the policy file must not be a symlink")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_POLICY_BYTES:
            raise PolicyError("expected a regular policy file <= 64 KiB")
        raw = f.read(MAX_POLICY_BYTES + 1)
    if len(raw) > MAX_POLICY_BYTES:
        raise PolicyError("policy exceeds size limit")
    return raw


def load_policy(path):
    """Return a normalized dict including raw-byte `sha256`; raise PolicyError."""
    try:
        raw = _read_manifest(path)
        d = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    except PolicyError:
        raise
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise PolicyError("cannot read/decode policy JSON") from exc
    _keys(d, {"schema_version", "protected_paths", "checks", "env_allowlist", "trusted_files"}, {"checks"}, "policy")
    version = d.get("schema_version", 1)
    if type(version) is not int or version != 1:
        raise PolicyError("unsupported policy schema_version")
    pats = list(DEFAULT_PROTECTED)
    for p in _list(d.get("protected_paths", []), MAX_PATTERNS - len(pats), "protected_paths"):
        _pattern(p)
        if p not in pats:
            pats.append(p)
    names = list(_list(d.get("env_allowlist", []), 32, "env_allowlist"))
    if any(not isinstance(x, str) or not _ENV.fullmatch(x) for x in names):
        raise PolicyError("invalid env_allowlist name")
    if len(set(names)) != len(names):
        raise PolicyError("duplicate env_allowlist name")
    pins = d.get("trusted_files", {})
    if not isinstance(pins, dict) or len(pins) > 32:
        raise PolicyError("trusted_files must map at most 32 absolute paths to SHA-256")
    for target, digest in pins.items():
        if (not isinstance(target, str) or len(target) > 4096 or not os.path.isabs(target)
                or "\0" in target or not isinstance(digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise PolicyError("invalid trusted file path or SHA-256")
    checks = []
    ids = set()
    for c in _list(d["checks"], 32, "checks"):
        _keys(c, {"id", "argv", "timeout_s", "evidence"}, {"id", "argv"}, "check")
        cid = c["id"]
        if not isinstance(cid, str) or not _ID.fullmatch(cid) or cid.casefold() in ids:
            raise PolicyError("invalid or duplicate check ID")
        ids.add(cid.casefold())
        argv = list(_list(c["argv"], 96, "argv"))
        if (not argv or not all(isinstance(a, str) and len(a) <= 4096 and
                                "\0" not in a for a in argv) or not argv[0].strip()):
            raise PolicyError("invalid argv")
        timeout_s = c.get("timeout_s", 30)
        if type(timeout_s) is not int or not 1 <= timeout_s <= 300:
            raise PolicyError("timeout_s must be an integer from 1 to 300")
        evidence = c.get("evidence", "json")
        if evidence not in ("json", "unittest", "exit"):
            raise PolicyError("invalid check evidence mode")
        checks.append(dict(id=cid, argv=argv, timeout_s=timeout_s, evidence=evidence))
    if not any(c["evidence"] in ("json","unittest") for c in checks):
        raise PolicyError("at least one count-bearing json or unittest check is required")
    return dict(schema_version=1, sha256=hashlib.sha256(raw).hexdigest(), checks=checks,
                protected_paths=pats, env_allowlist=names, trusted_files=dict(pins))


def verify_trusted_files(policy):
    """Verify each pinned trusted regular file. Call before and after checks.

    File identity checks are not OS isolation: keep evaluator files read-only
    to the candidate, and pin transitive inputs separately when needed.
    """
    limit = 8 * 1024 * 1024
    for path, expected in policy["trusted_files"].items():
        try:
            if not hasattr(os, "O_NOFOLLOW") and os.path.islink(path):
                raise PolicyError("trusted file must not be a symlink")
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(path, flags), "rb") as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
                    raise PolicyError("trusted file must be regular and <= 8 MiB")
                data = f.read(limit + 1)
            if len(data) > limit or hashlib.sha256(data).hexdigest() != expected:
                raise PolicyError("trusted file digest mismatch: " + path)
        except OSError as exc:
            raise PolicyError("cannot read pinned trusted file: " + path) from exc


def _match(pattern, path):
    # Fast path for literal common policy entries.
    if not any("*" in x or "?" in x for x in pattern):
        return pattern == path
    positions = {0}
    for part in pattern:
        if not positions:
            return False
        if part == "**":
            positions = set(range(min(positions), len(path) + 1))
        else:
            positions = {i+1 for i in positions if i < len(path) and fnmatch.fnmatchcase(path[i], part)}
    return len(path) in positions


def _git(repo, args, limit=256):
    # Read limit+1, not an unbounded subprocess capture. Separate process wait
    # bounds time even if Git never produces output. Never consult global config.
    env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0",
           "GIT_OPTIONAL_LOCKS": "0"}
    try:
        with subprocess.Popen(["git", "--no-pager", "-c", "core.fsmonitor=false", "-C",
                               os.fspath(repo), *args], env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            data = []
            def read():
                chunk = proc.stdout.read(limit + 1)
                data.append(chunk)
                if len(chunk) > limit:
                    proc.kill()
            worker = threading.Thread(target=read, daemon=True)
            worker.start()
            try:
                code = proc.wait(timeout=15)
            except subprocess.TimeoutExpired as exc:
                proc.kill()
                proc.wait()
                raise PolicyError("Git policy comparison timed out") from exc
            finally:
                worker.join(timeout=1)
            if not data or len(data[0]) > limit:
                raise PolicyError("Git policy comparison incomplete or exceeds output limit")
            return code, data[0]
    except OSError as exc:
        raise PolicyError("could not run Git") from exc


def protected_changes(repo, base, head, patterns=()):
    """List protected paths changed in the base→candidate net tree diff.

    Both commits must exist by full object ID, with base an ancestor of head.
    It checks changed names, not only added lines. A rename is both an old
    and a new path. This is not a history scan or sandbox.
    """
    pats = list(DEFAULT_PROTECTED)
    for p in _list(patterns, MAX_PATTERNS, "protected_paths"):
        if p not in pats:
            pats.append(p)
    pats = [_pattern(p) for p in pats]
    for rev in (base, head):
        if not isinstance(rev, str) or not _SHA.fullmatch(rev):
            raise PolicyError("a full lowercase Git commit SHA is required")
        rc, out = _git(repo, ["cat-file", "-t", rev])
        exact_rc, exact = _git(repo, ["rev-parse", "--verify", rev + "^{commit}"])
        if rc or exact_rc or out.strip() != b"commit" or exact.strip() != rev.encode("ascii"):
            raise PolicyError("revision is not a Git commit")
    if _git(repo, ["merge-base", "--is-ancestor", base, head])[0]:
        raise PolicyError("candidate is not descended from the baseline")
    rc, raw = _git(repo, ["diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                         "--ignore-submodules=none", "--no-relative", "--name-only", "-z", base, head, "--"], MAX_DIFF_BYTES)
    if rc or (raw and not raw.endswith(b"\0")):
        raise PolicyError("cannot establish complete Git changed paths")
    if raw.count(b"\0") > MAX_CHANGED_PATHS:
        raise PolicyError("too many changed paths to evaluate")
    blocked = set()
    for name in raw.split(b"\0"):
        if not name:
            continue
        path = os.fsdecode(name)
        parts = path.split("/")
        if any(_match(p, parts) for p in pats):
            blocked.add(path)
    return sorted(blocked)
