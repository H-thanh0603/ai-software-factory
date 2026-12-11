"""Deterministic, offline provider handoff plans. No execution or credential access."""
import json
import os
import re
import unicodedata

PROVIDERS = ("codex", "opencode", "agy")
ROLES = ("builder", "reviewer")
_ARG_MARKER = "{APPROVED_HANDOFF_TEXT}"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,179}")
_ROLE_TEXT = {
    "builder": "Implement only the stated acceptance criteria inside your assigned worktree. "
               "Report changed paths, remaining risks and the revision for independent review.",
    "reviewer": "Review the assigned revision without editing it. For each finding give the path, "
                "line or behavior, and a reproducible acceptance case. Do not approve or merge.",
}


def _text(value, name, limit, *, multiline=False):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"Invalid {name}: expected non-empty bounded text")
    if any(unicodedata.category(c).startswith("C") and
           (not multiline or c not in "\n\t") for c in value):
        raise ValueError(f"Invalid {name}: unsupported control character")
    return value


def plan(provider, role, worktree, prompt, *, model=None):
    """Return a private manual handoff. Does not read or verify the worktree.

    argv is a list/template, never a shell string. For OpenCode, manually replace
    the last placeholder with handoff_text as ONE argument after inspecting it.
    The report is not a sandbox, execution receipt, passing test or approval.
    """
    if provider not in PROVIDERS or role not in ROLES:
        raise ValueError("Unsupported provider or role")
    try:
        cwd = _text(os.fspath(worktree), "worktree", 4096)
    except TypeError:
        raise ValueError("Invalid worktree") from None
    task = _text(prompt, "task", 32768, multiline=True)
    if model is not None:
        if not isinstance(model, str) or not _MODEL.fullmatch(model):
            raise ValueError("Invalid model identifier")
        if provider == "opencode" and not all(model.partition("/")[::2]):
            raise ValueError("OpenCode model must be provider/model")
    opts = ["--model", model] if model is not None else []
    handoff = ("Factory role: " + role + ". " + _ROLE_TEXT[role] +
               " Do not publish, deploy, or access secrets.\n\nTask packet:\n" + task)
    stdin, handoff_text = None, None
    if provider == "codex":
        sandbox = "workspace-write" if role == "builder" else "read-only"
        argv = ["codex", "exec", "--sandbox", sandbox, "--json", *opts, "-"]
        stdin = handoff
        warning = "Verify effective sandbox, settings and enabled integrations before any live run."
    elif provider == "opencode":
        agent = "build" if role == "builder" else "plan"
        argv = ["opencode", "run", "--standalone", "--agent", agent, "--format", "json",
                *opts, _ARG_MARKER]
        handoff_text = handoff
        warning = ("OpenCode v2 plan profile is not OS-level read-only. Check installed flags; "
                   "use an isolated checkout and replace the final marker with one argument, never shell text.")
    else:
        argv = ["agy", "--input-format", "stream-json", "--output-format", "stream-json",
                "--mode", "default", "--sandbox", "--print-timeout", "10m", *opts]
        stdin = json.dumps({"event": "user", "message": {"content": handoff}},
                           ensure_ascii=False) + "\n"
        warning = ("Official CLI only; its terminal sandbox is not a read-only checkout. "
                   "An unavailable tool can be skipped even on exit zero.")
    return {
        "schema_version": 1, "mode": "plan-only", "provider": provider, "role": role,
        "cwd": cwd, "argv": argv, "stdin": stdin, "handoff_text": handoff_text,
        "warnings": [warning, "Private packet: do not put credentials in tasks or logs."],
        "verification": {"executed": False, "tests_verified": False, "approved": False,
                         "must_check": "Independent acceptance evidence for the exact Git revision"},
    }
