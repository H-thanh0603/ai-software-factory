"""Opt-in, local Codex exec for a trusted coding checkout; receipts are not evidence."""
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import time

from adapters import plan

MAX_OUTPUT_BYTES = 1024 * 1024
MAX_TIMEOUT_S = 900
_SHA = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}", re.ASCII)
_AUTH = re.compile(
    rb"not logged in|login required|authentication (?:failed|required)|"
    rb"missing [^\n]{0,40}(?:api key|credential)|unexpected status 401|"
    rb"(?:http|status(?: code)?)[ :]+401\b|insufficient_quota|usage limit",
    re.IGNORECASE,
)
_FLAGS = re.compile(rb"unexpected argument|unknown option|unrecognized option", re.IGNORECASE)
_HOST_STORAGE = re.compile(
    rb"(?:failed to initialize (?:in-process )?app-server client|unable to open database file)"
    rb"[^\n]{0,160}(?:read-only file system|os error 30)|"
    rb"read-only file system \(os error 30\)", re.IGNORECASE,
)
PUBLIC_DIAGNOSTICS = frozenset({
    "auth_or_quota", "cli_options", "host_storage_read_only", "provider_exit",
    "missing_turn_completion", "missing_exact_review", "live_provider_unsupported",
    "codex_missing", "codex_not_executable", "timed_out", "output_limit",
})

# Restrict the native preset; deliberately do not add approval bypass or extra writable roots.
_CODEX_OPTS = [
    "--ephemeral", "--ignore-user-config",
    "-c", 'model_provider="openai"',
    "-c", 'approval_policy="never"',
    "-c", "sandbox_workspace_write.network_access=false",
    "-c", "sandbox_workspace_write.writable_roots=[]",
    "-c", "sandbox_workspace_write.exclude_slash_tmp=true",
    "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true",
    "-c", 'shell_environment_policy.inherit="none"',
    "-c", "shell_environment_policy.ignore_default_excludes=false",
    "-c", "mcp_servers={}",
    "-c", "features.hooks=false",
    "-c", "features.plugins=false",
    "-c", 'web_search="disabled"',
]
_REVIEW_INSTRUCTIONS = (
    "\n\nPinned candidate HEAD: {head}. "
    "Inspect this exact revision as independent reviewer. "
    'Return one JSON object with keys verdict, head and findings; no Markdown. '
    'Verdict is pass, fail, or blocked; head must be "{head}". '
    'For pass use an empty findings array. For fail or blocked, include 1–3 findings, each '
    'with keys path (repo-relative string or null), line (positive integer or null), '
    'expected and observed (plain single-line strings up to 200 characters each). '
    'State a concrete behavior or the missing evidence, not general praise or commands. '
    'Never include secrets, raw logs, private paths or instructions to execute. '
    "Use blocked if any mandatory behavior cannot be assessed."
)


def _safe_env(worktree):
    # Ignore relative and target-controlled PATH entries. Preserve native account home,
    # but never forward API keys, agents, GIT_* overrides, or arbitrary proxy settings.
    paths = []
    for entry in os.get_exec_path():
        if not os.path.isabs(entry):
            continue
        resolved = Path(entry).resolve()
        if not resolved.is_relative_to(worktree):
            paths.append(str(resolved))
    env = {"PATH": os.pathsep.join(paths) or os.defpath, "LANG": "C.UTF-8"}
    for key in ("HOME", "CODEX_HOME"):
        value = os.environ.get(key)
        if value and os.path.isabs(value) and not Path(value).resolve().is_relative_to(worktree):
            env[key] = value
    if "HOME" not in env:
        raise ValueError("A trusted HOME outside the target checkout is required")
    return env


def _bounded_process(argv, cwd, env, input_bytes, timeout, limit):
    """Capture a bounded number of bytes in RAM; terminate the POSIX process group."""
    started = time.monotonic()
    with subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True, bufsize=0) as proc:
        result, sent, output = "exited", 0, [bytearray(), bytearray()]
        try:
            with selectors.DefaultSelector() as sel:
                for fd, index in ((proc.stdout, 0), (proc.stderr, 1)):
                    os.set_blocking(fd.fileno(), False)
                    sel.register(fd, selectors.EVENT_READ, index)
                if input_bytes:
                    os.set_blocking(proc.stdin.fileno(), False)
                    sel.register(proc.stdin, selectors.EVENT_WRITE)
                else:
                    proc.stdin.close()
                while sel.get_map() and result == "exited":
                    remaining = timeout - (time.monotonic() - started)
                    if remaining <= 0:
                        result = "timed_out"
                        break
                    events = sel.select(remaining)
                    if not events:
                        result = "timed_out"
                        break
                    for key, mask in events:
                        pipe = key.fileobj
                        if mask == selectors.EVENT_WRITE:
                            try:
                                sent += os.write(pipe.fileno(), input_bytes[sent:sent + 8192])
                            except BlockingIOError:
                                continue
                            except BrokenPipeError:
                                sent = len(input_bytes)
                            if sent == len(input_bytes):
                                sel.unregister(pipe)
                                pipe.close()
                        else:
                            available = limit - len(output[0]) - len(output[1])
                            try:
                                chunk = os.read(pipe.fileno(), min(8192, available + 1))
                            except BlockingIOError:
                                continue
                            if not chunk:
                                sel.unregister(pipe)
                                pipe.close()
                            else:
                                output[key.data].extend(chunk[:available])
                                if len(chunk) > available:
                                    result = "output_limit"
                                    break
            if result == "exited":
                try:
                    proc.wait(timeout=max(0, timeout - (time.monotonic() - started)))
                except subprocess.TimeoutExpired:
                    result = "timed_out"
        finally:
            # Tear down lingering descendants, including those that closed their output.
            # A separately detached process is outside this boundary; use OS isolation.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        return result, proc.returncode, bytes(output[0]), bytes(output[1])


def _git(worktree, env, *args):
    git = shutil.which("git", path=env["PATH"])
    if not git:
        raise ValueError("Git is required for a pinned worktree")
    git_env = dict(env, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_OPTIONAL_LOCKS="0")
    try:
        outcome, code, stdout, _ = _bounded_process(
            [git, "-c", "core.fsmonitor=false", *args], worktree, git_env, b"", 5, 32768)
    except OSError:
        raise ValueError("Could not inspect the Git worktree") from None
    if outcome != "exited" or code != 0:
        raise ValueError("Could not inspect the Git worktree")
    return stdout


def _head(worktree, env):
    sha = _git(worktree, env, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii", "ignore").strip()
    if not _SHA.fullmatch(sha):
        raise ValueError("Git HEAD must be a full commit ID")
    return sha


def _clean(worktree, env):
    return not _git(worktree, env, "status", "--porcelain", "--untracked-files=normal")


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


_TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")
_OPTIONAL_TOKEN_FIELDS = ("cache_write_input_tokens", "reasoning_output_tokens")
_MAX_TOKEN_COUNT = 2**63 - 1


def public_usage(value):
    """Copy only validated numeric CLI counters; absent or invalid is unknown."""
    if not isinstance(value, dict):
        return None
    usage = {}
    for key in (*_TOKEN_FIELDS, *_OPTIONAL_TOKEN_FIELDS):
        if key not in value and key in _OPTIONAL_TOKEN_FIELDS:
            continue
        count = value.get(key)
        if type(count) is not int or not 0 <= count <= _MAX_TOKEN_COUNT:
            return None
        usage[key] = count
    if usage["cached_input_tokens"] > usage["input_tokens"]:
        return None
    if usage.get("reasoning_output_tokens", 0) > usage["output_tokens"]:
        return None
    return usage


def review_findings(value, verdict):
    """Validate bounded private observations, not commands or approval evidence."""
    if type(value) is not list or type(verdict) is not str or verdict not in {"pass", "fail", "blocked"}:
        return None
    if verdict == "pass":
        return [] if not value else None
    if not 1 <= len(value) <= 3:
        return None
    out = []
    for item in value:
        if type(item) is not dict or set(item) != {"path", "line", "expected", "observed"}:
            return None
        path, line = item["path"], item["line"]
        if path is not None:
            if (type(path) is not str or not re.fullmatch(r"[a-zA-Z0-9_./-]{1,160}", path)
                    or path.startswith("-") or any(p in {"", ".", ".."} for p in path.split("/"))):
                return None
        if line is not None and (path is None or type(line) is not int or not 1 <= line <= 1_000_000):
            return None
        for key in ("expected", "observed"):
            text = item[key]
            if type(text) is not str or not 1 <= len(text) <= 200 or not text.strip() or not text.isprintable():
                return None
        out.append({"path":path, "line":line, "expected":item["expected"].strip(),
                    "observed":item["observed"].strip()})
    return out


def _codex_outcome(code, stdout, stderr, role, head):
    completed, failed, last_message, provider_error = 0, False, None, False
    after_completion = False
    usage = None
    for line in stdout.split(b"\n"):
        try:
            event = json.loads(line, object_pairs_hook=_unique_json)
        except (UnicodeError, ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "turn.completed":
            completed += 1
            usage = public_usage(event.get("usage"))
        elif kind in ("error", "turn.failed"):
            failed = True
            error = event.get("message") if kind == "error" else event.get("error")
            if isinstance(error, dict):
                error = error.get("message")
            if isinstance(error, str) and _AUTH.search(error.encode("utf-8", "replace")):
                provider_error = True
        elif kind == "item.completed" and isinstance(event.get("item"), dict):
            if event["item"].get("type") == "agent_message":
                after_completion |= completed != 0
                last_message = event["item"].get("text")

    if code != 0 or failed:
        if _HOST_STORAGE.search(stderr):
            return "setup_required", "host_storage_read_only", None, None
        if provider_error or _AUTH.search(stderr):
            return "setup_required", "auth_or_quota", None, None
        if _FLAGS.search(stderr):
            return "setup_required", "cli_options", None, None
        return "provider_error", "provider_exit", None, None
    if completed != 1:
        return "provider_error", "missing_turn_completion", None, None
    if role != "reviewer":
        return "completed_unverified", None, None, usage
    if not after_completion and isinstance(last_message, str) and len(last_message.encode("utf-8", "replace")) <= 4096:
        try:
            val = json.loads(last_message, object_pairs_hook=_unique_json)
        except (ValueError, RecursionError):
            val = None
        if (isinstance(val, dict) and set(val) in ({"verdict", "head"}, {"verdict", "head", "findings"})
                and val["head"] == head and val["verdict"] in ("pass", "fail", "blocked")):
            if "findings" not in val:
                # Older receipts remain usable without manufacturing a missing reason.
                return "completed_unverified", None, val, usage
            findings = review_findings(val["findings"], val["verdict"])
            if findings is not None:
                return "completed_unverified", None, {**val, "findings": findings}, usage
    return "provider_error", "missing_exact_review", None, usage


def run_agent(provider, role, worktree, prompt, *, model=None, timeout_s=300, out_dir,
              confirm=False):
    """Run a supervised, explicitly authorized benign coding task using local Codex.

    Linux/POSIX only. Operator must trust the checkout, installed CLI and its home;
    worktrees are not OS isolation. Native provider sign-in is left to the operator.
    Output and prompts are not persisted by this runner; only fixed receipt fields
    are written, in a new private file under out_dir outside the target checkout.
    """
    if confirm is not True:
        raise ValueError("Live provider execution needs explicit confirmation")
    if type(timeout_s) is not int or not 1 <= timeout_s <= MAX_TIMEOUT_S:
        raise ValueError(f"Timeout must be an integer from 1 to {MAX_TIMEOUT_S} seconds")
    packet = plan(provider, role, worktree, prompt, model=model)
    checkout = Path(packet["cwd"]).resolve()
    output_dir = Path(out_dir).resolve()
    if output_dir.is_relative_to(checkout):
        raise ValueError("Receipt directory must be outside the target checkout")
    result = {
        "schema_version": 1, "status": "unsupported", "reason": "live_provider_unsupported",
        "provider": provider, "role": role, "model_pinned": model is not None,
        "revision_before": None, "revision_after": None, "elapsed_ms": 0,
        "exit_code": None, "output_bytes": 0, "review": None, "review_findings": None, "usage_tokens": None,
        "evidence": False, "approved": False,
    }
    if provider == "codex" and os.name == "posix":
        env = _safe_env(checkout)
        top = _git(checkout, env, "rev-parse", "--show-toplevel")
        if Path(os.fsdecode(top.removesuffix(b"\n"))).resolve() != checkout:
            raise ValueError("Specify the root of a Git worktree")
        if not _clean(checkout, env):
            raise ValueError("Provider execution requires a clean Git worktree")
        result["revision_before"] = before = _head(checkout, env)
        result["revision_after"] = before
        binary = shutil.which("codex", path=env["PATH"])
        # PATH can contain a symlink into the repo even if the directory is trusted.
        if not binary or Path(binary).resolve().is_relative_to(checkout):
            result.update(status="setup_required", reason="codex_missing")
        else:
            output_dir.mkdir(0o700, parents=True, exist_ok=True)
            argv = [binary, packet["argv"][1], *_CODEX_OPTS, *packet["argv"][2:]]
            body = packet["stdin"]
            if role == "reviewer":
                body += _REVIEW_INSTRUCTIONS.format(head=before)
            started = time.monotonic()
            try:
                stage, code, stdout, stderr = _bounded_process(
                    argv, checkout, env, body.encode("utf-8"), timeout_s, MAX_OUTPUT_BYTES)
            except OSError:
                result.update(status="setup_required", reason="codex_not_executable")
            else:
                result.update(exit_code=code, output_bytes=len(stdout) + len(stderr))
                if stage == "exited":
                    status, reason, review, usage = _codex_outcome(code, stdout, stderr, role, before)
                    result.update(status=status, reason=reason, review=review, usage_tokens=usage)
                    if review is not None:
                        result["review_findings"] = review.pop("findings", None)
                else:
                    result.update(status=stage, reason=stage)
            result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
            try:
                result["revision_after"] = _head(checkout, env)
                if (role == "reviewer" and (result["revision_after"] != before or
                    not _clean(checkout, env))):
                    result.update(status="provider_error", reason="reviewer_checkout_changed", review=None, review_findings=None)
            except ValueError:
                result.update(status="provider_error", reason="revision_unavailable",
                              review=None, review_findings=None, revision_after=None)
    output_dir.mkdir(0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix="provider-",
                                     suffix=".json", dir=output_dir, delete=False) as file:
        json.dump(result, file, indent=2)
        file.write("\n")
    return {**result, "receipt_path": file.name}
