"""Build an offline plan for owner-selected benign software maintenance.

No subprocesses, model calls, downloads, CI, repository writes or publication.
Catalog artifacts are owner-vetted local Markdown, never executable capabilities.
Planning does not authorize execution or establish that any check has run.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys


MAX_JSON_BYTES = 64 * 1024
MAX_ITEMS = 8
MAX_ARTIFACTS = 32
KINDS = {"bugfix", "documentation", "feature", "refactor", "tests"}
TAGS = {"api", "backend", "docs", "frontend", "git", "python", "tests"}
ROLES = ("builder", "verifier", "reviewer")
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")
_VERSION = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}\Z")
_PATH = re.compile(r"[A-Za-z0-9_./-]{1,160}\Z")
_GIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_PROTECTED = {"codeowners", "factory-policy.json"}


class PlanError(ValueError):
    """Input is out of scope, unsafe or exceeds the declared plan bounds."""


def _value(value, pattern, name):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise PlanError(f"Invalid {name}.")
    return value


def _sha(value, pattern, name):
    value = _value(value, pattern, name)
    if not value.strip("0"):
        raise PlanError(f"Invalid {name}.")
    return value


def _number(value, lo, hi, name):
    if type(value) is not int or not lo <= value <= hi:
        raise PlanError(f"{name} must be an integer between {lo} and {hi}.")
    return value


def _fields(value, required, optional=()):
    if not isinstance(value, dict) or set(required) - value.keys() or value.keys() - set(required).union(optional):
        raise PlanError("Missing or unsupported planning fields.")
    return value


def _list(value, lo, hi, label, parse):
    if not isinstance(value, list) or not lo <= len(value) <= hi:
        raise PlanError(f"{label} must contain {lo}–{hi} items.")
    result = tuple(parse(v) for v in value)
    if len(set(result)) != len(result):
        raise PlanError(f"Duplicate {label}.")
    return tuple(sorted(result))


def _choice(value, choices, name):
    if not isinstance(value, str) or value not in choices:
        raise PlanError(f"Unsupported {name}.")
    return value


def _path(value, *, context=False):
    value = _value(value, _PATH, "path")
    p = PurePosixPath(value)
    if (p.is_absolute() or not p.parts or str(p) != value or any(x.startswith((".", "-")) for x in p.parts)
            or p.name.lower() in _PROTECTED or (context and p.suffix.lower() != ".md")):
        raise PlanError("Use an ordinary relative file path, not a protected path or executable artifact.")
    return value


def _read(path, size=MAX_JSON_BYTES):
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        # Tee no raw user-selected content into errors or output.
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(stream.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > size:
                raise PlanError("Expected a small regular local file.")
            data = stream.read(size + 1)
        if len(data) > size:
            raise PlanError("Local planner input exceeds its size bound.")
        return data
    except OSError:
        raise PlanError("Could not read the selected local planner file.") from None


def _pairs(pairs):
    values = {}
    for k, v in pairs:
        if k in values:
            raise PlanError("Duplicate JSON input key.")
        values[k] = v
    return values


def _decode(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, PlanError):
            raise
        raise PlanError("Invalid bounded UTF-8 planner JSON.") from None


@dataclass(frozen=True)
class Artifact:
    id: str
    version: str
    role: str
    path: str
    sha256: str
    source_revision: str
    kinds: tuple[str, ...]
    tags: tuple[str, ...]
    preference: int


@dataclass(frozen=True)
class Catalog:
    sha256: str
    artifacts: tuple[Artifact, ...]


def load_catalog(path, expected_sha256):
    """Read one authorized local catalog; match its complete bytes before parsing it."""
    wanted = _sha(expected_sha256, _SHA, "owner catalog SHA-256")
    raw = _read(path)
    if hashlib.sha256(raw).hexdigest() != wanted:
        raise PlanError("Catalog differs from the owner-pinned SHA-256.")
    data = _fields(_decode(raw), ("schema_version", "artifacts"))
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise PlanError("Unsupported catalog format version.")
    items, ids = [], set()
    if not isinstance(data["artifacts"], list) or len(data["artifacts"]) > MAX_ARTIFACTS:
        raise PlanError("The catalog can contain up to 32 artifacts.")
    for value in data["artifacts"]:
        a = _fields(value, ("id", "version", "role", "path", "sha256", "source_revision", "kinds", "tags", "preference"))
        aid = _value(a["id"], _ID, "artifact ID")
        if aid in ids:
            raise PlanError("Duplicate artifact ID.")
        ids.add(aid)
        items.append(Artifact(aid, _value(a["version"], _VERSION, "artifact version"),
                     _choice(a["role"], ROLES, "artifact role"), _path(a["path"], context=True),
                     _sha(a["sha256"], _SHA, "artifact SHA-256"), _sha(a["source_revision"], _GIT, "source revision"),
                     _list(a["kinds"], 1, len(KINDS), "artifact kinds", lambda v: _choice(v, KINDS, "kind")),
                     _list(a["tags"], 0, len(TAGS), "artifact tags", lambda v: _choice(v, TAGS, "tag")),
                     _number(a["preference"], 0, 100, "artifact preference")))
    return Catalog(wanted, tuple(sorted(items, key=lambda x: x.id)))


def _batches(graph, maximum):
    order, batches = set(), []
    while len(order) < len(graph):
        ready = sorted(a for a, deps in graph.items() if a not in order and set(deps) <= order)
        if not ready:
            raise PlanError("Workflow dependencies contain a cycle or an unknown node.")
        batch = ready[:maximum]
        batches.append(batch)
        order.update(batch)
    return batches


def _artifact_status(root, artifact):
    if root is None:
        return "no_owner_resource_root"
    path = root / artifact.path
    try:
        real = path.resolve(strict=True)
        if real != path or not real.is_relative_to(root):
            return "path_not_local"
        raw = _read(real)
        if hashlib.sha256(raw).hexdigest() != artifact.sha256:
            return "artifact_digest_mismatch"
        return "verified_local_bytes"
    except (PlanError, OSError, RuntimeError):
        return "artifact_missing_or_unreadable"


def _catalog_choices(catalog, allowed, kind, item, root, verified):
    tags, chosen, decisions = set(item["tags"]), {}, []
    for role in ROLES:
        candidates = sorted((a for a in catalog.artifacts if a.role == role), key=lambda a: (-a.preference, a.id))
        for a in candidates:
            if a.id not in allowed:
                reason = "not_owner_allowlisted"
            elif kind not in a.kinds or not set(a.tags) <= tags:
                reason = "task_not_applicable"
            elif role in chosen:
                reason = "lower_rank"
            else:
                if a.id not in verified:
                    verified[a.id] = _artifact_status(root, a)
                reason = verified[a.id]
                if reason == "verified_local_bytes":
                    chosen[role] = {"id": a.id, "version": a.version, "path": a.path,
                                    "sha256": a.sha256, "source_revision": a.source_revision}
                    reason = "selected"
            decisions.append({"id": a.id, "role": role, "reason": reason})
    return chosen, decisions


def plan_workflow(request, catalog, *, resource_root=None):
    """Return a deterministic, nonexecuting plan and structured reuse reasons."""
    if not isinstance(catalog, Catalog):
        raise PlanError("An owner-pinned catalog is required.")
    r = _fields(request, ("schema_version", "project", "kind", "base_sha", "spec_sha256", "items"),
                ("allow_resources", "max_parallel", "max_agent_calls", "max_agent_seconds", "agent_timeout_s"))
    if type(r["schema_version"]) is not int or r["schema_version"] != 1:
        raise PlanError("Unsupported request format version.")
    project = _value(r["project"], _ID, "project ID")
    kind = _choice(r["kind"], KINDS, "maintenance kind")
    base = _sha(r["base_sha"], _GIT, "Git base")
    spec = _sha(r["spec_sha256"], _SHA, "spec SHA-256")
    parallel = _number(r.get("max_parallel", 2), 1, 4, "max_parallel")
    max_calls = _number(r.get("max_agent_calls", 2), 2, 2 * MAX_ITEMS, "max_agent_calls")
    max_seconds = _number(r.get("max_agent_seconds", 400), 20, 7200, "max_agent_seconds")
    timeout = _number(r.get("agent_timeout_s", 180), 10, 900, "agent_timeout_s")
    allowed = set(_list(r.get("allow_resources", []), 0, MAX_ARTIFACTS, "allowlisted resource IDs",
                        lambda v: _value(v, _ID, "artifact ID")))
    if allowed - {a.id for a in catalog.artifacts}:
        raise PlanError("Allowlist references an unknown catalog artifact.")
    if not isinstance(r["items"], list) or not 1 <= len(r["items"]) <= MAX_ITEMS:
        raise PlanError("Plan 1–8 maintenance work items.")
    items, graph, approved_paths = {}, {}, set()
    for unparsed in r["items"]:
        item = _fields(unparsed, ("id", "paths"), ("depends_on", "tags"))
        sid = _value(item["id"], _ID, "work item ID")
        if sid in items:
            raise PlanError("Duplicate work item ID.")
        deps = _list(item.get("depends_on", []), 0, MAX_ITEMS - 1, "dependencies", lambda v: _value(v, _ID, "dependency"))
        paths = _list(item["paths"], 1, 12, "source paths", _path)
        for path in paths:
            folded = path.casefold()
            if any(folded == p or folded.startswith(p + "/") or p.startswith(folded + "/") for p in approved_paths):
                raise PlanError("Work items overlap on an exact or nested path.")
            approved_paths.add(folded)
        tags = _list(item.get("tags", []), 0, len(TAGS), "maintenance tags", lambda v: _choice(v, TAGS, "tag"))
        items[sid] = {"paths": list(paths), "tags": tags}
        graph[sid] = deps
    _batches(graph, parallel)  # Validate task DAG before accessing reusable local resources.
    calls = 2 * len(items)
    if calls > max_calls or calls * timeout > max_seconds:
        raise PlanError("The plan does not fit the declared agent-call and elapsed-time bounds.")
    if resource_root is None:
        root = None
    else:
        try:
            root = Path(resource_root).resolve(strict=True)
        except (OSError, RuntimeError):
            raise PlanError("Use an existing owner-controlled resource directory.") from None
        if not root.is_dir():
            raise PlanError("Use an existing owner-controlled resource directory.")

    nodes, node_graph, reuse, verified = {}, {}, {}, {}

    def put(node_id, action, depends, **details):
        ordered = sorted(depends)
        node_graph[node_id] = ordered
        nodes[node_id] = {"id": node_id, "action": action, "depends_on": ordered, **details}

    for sid in sorted(items):
        item = items[sid]
        recommendations, reuse[sid] = _catalog_choices(catalog, allowed, kind, item, root, verified)
        put(f"{sid}:build", "propose_patch", (f"{dep}:review" for dep in graph[sid]),
            writable_paths=item["paths"], agent_timeout_s=timeout, reuse=recommendations.get("builder"))
        put(f"{sid}:verify", "require_owner_check", [f"{sid}:build"],
            revision_binding="exact_candidate", reuse=recommendations.get("verifier"))
        put(f"{sid}:review", "require_independent_review", [f"{sid}:verify"],
            revision_binding="exact_candidate", agent_timeout_s=timeout, reuse=recommendations.get("reviewer"))
    put("integration:verify", "require_integrated_check", [f"{sid}:review" for sid in items],
        revision_binding="exact_integrated_candidate")
    put("owner:gate", "await_operator_decision", ["integration:verify"])
    batches = _batches(node_graph, parallel)
    return {"schema_version": 1, "status": "plan_only", "project": project, "kind": kind,
            "base_sha": base, "spec_sha256": spec, "catalog_sha256": catalog.sha256,
            "caps": {"max_parallel": parallel, "max_agent_calls": max_calls,
                     "max_agent_seconds": max_seconds, "planned_agent_calls": calls,
                     "planned_agent_timeout_seconds": calls * timeout},
            "waves": batches, "nodes": [nodes[node] for batch in batches for node in batch],
            "reuse_decisions": reuse, "evidence_verified": False, "external_actions_executed": 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, help="Owner-approved maintenance plan JSON")
    parser.add_argument("--catalog", required=True, help="Owner-vetted local Markdown catalog JSON")
    parser.add_argument("--catalog-sha256", required=True, help="Catalog digest pinned by operator")
    parser.add_argument("--resource-root", help="Trusted local directory containing pinned Markdown files")
    args = parser.parse_args(argv)
    try:
        catalog = load_catalog(args.catalog, args.catalog_sha256)
        plan = plan_workflow(_decode(_read(args.request)), catalog, resource_root=args.resource_root)
    except PlanError as exc:
        print(f"Planning stopped: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(plan, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
