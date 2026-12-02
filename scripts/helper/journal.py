"""Stateless journal provider: Layer 2 notes and Layer 3 assets from accepted Pi tool results.

Every row is rebuilt per invocation from Pi session JSONL `toolResult` records a curator
accepted (`isError` false with the matching `details.schema`). Nothing is persisted, and no
file is written into the analyzed repository. Absence stays explicit: a repository with no
`_journal` directory reports `complete: True` and zero rows.
"""
import os
from pathlib import Path

from . import cite, discovery, graph_store
from .budget import check
from .records import new_scope, records

NOTE_SCHEMA, ASSET_SCHEMA = "journal_note/v1", "journal_asset/v1"
TOOLS = {"journal_note": NOTE_SCHEMA, "journal_asset": ASSET_SCHEMA}
NOTE_GRAIN = "one curated episode note (scar, invariant, decision or quirk)"
ASSET_GRAIN = "one curated operational asset (guide, runbook or micro_skill)"
NOTE_COLUMNS = {name: "TEXT" for name in (
    "cite", "recording_id", "session", "kind", "lifecycle", "freshness", "title", "summary", "rule",
    "proof", "trap", "bound_paths", "source_cites", "head_sha", "created_at", "supersedes",
    "superseded_by", "ref")}
ASSET_COLUMNS = {name: "TEXT" for name in (
    "cite", "recording_id", "session", "kind", "name", "lifecycle", "freshness", "trigger_when",
    "summary", "entrypoint", "body", "bound_paths", "source_cites", "head_sha", "created_at",
    "supersedes", "superseded_by", "ref")}
# Note kinds map onto the four evidence views; assets are context, never a verdict (D164).
CATEGORIES = {"scar": "pitfall", "quirk": "pitfall", "invariant": "invariant", "decision": "decision"}
# Freshness: two files is a real edit for a one-file note; 30% of bound paths reads as stale (D167).
STALE_COUNT, STALE_SHARE = 2, 0.30
# Only a fresh note may hide a raw lead; a stale one is context again.
FRESH = ("current", "drifted")
JOURNAL = "_journal"
MAX_RECORD, MAX_FILE_BYTES = 2 * 1024 * 1024, 32 * 1024 * 1024


def repo_id(resolver, root):
    """Shared identity: the Git common directory (worktrees agree), else the resolved checkout."""
    identity = resolver.identity(resolver.repo(root)) if resolver is not None else None
    return identity or os.path.realpath(root)


def json_files(path):
    """JSONL recordings under one file or directory; a curator session nests below `_journal`."""
    path = Path(path)
    if path.is_file():
        return [path] if path.name.endswith((".jsonl", ".jsonl.zstd")) else []
    out = []
    for base, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not Path(base, d).is_symlink())
        out.extend(Path(base, name) for name in sorted(files)
                   if name.endswith((".jsonl", ".jsonl.zstd")) and not Path(base, name).is_symlink())
    return out


def journal_files():
    """Curator sessions under each configured Pi root; a normal recording walk skips them."""
    try:
        configured = discovery.default_recordings()
    except (ValueError, OSError):
        return []
    found = []
    for base in configured.get("pi", []):
        candidate = Path(base) / JOURNAL
        if candidate.is_dir() and not candidate.is_symlink():
            found.extend(json_files(candidate))
    return found


def files_for(args, recordings):
    """Explicit `--recordings` (including `_journal`), the loaded recordings, and the configured
    `_journal` tree when no archive was named (D159)."""
    explicit = [str(item) for item in (getattr(args, "recordings", None) or ())]
    found, seen = [], set()

    def add(path):
        name = str(Path(path).absolute())
        if name not in seen:
            seen.add(name)
            found.append(Path(name))

    # An archive named on the command line exposes its own _journal/ whatever raw scanning read.
    for item in explicit:
        for path in json_files(Path(item).expanduser()):
            add(path)
    for recording in recordings:
        add(recording["file"])
    if not explicit:
        for path in journal_files():
            add(path)
    return found


def _accepted(path, scope, remaining):
    """Accepted tool results in one recording, with the tool call that produced them."""
    calls, session, out = {}, None, []
    for ref, value, error in records(path, scope, MAX_RECORD, max(1, remaining)):
        check()
        if error or not isinstance(value, dict):
            continue
        if value.get("type") == "session" and isinstance(value.get("id"), str):
            session = session or value["id"]
            continue
        message = value.get("message") if isinstance(value.get("message"), dict) else {}
        role = message.get("role")
        if role == "assistant":
            for item in message.get("content") or ():
                if isinstance(item, dict) and item.get("type") == "toolCall" and item.get("name") in TOOLS:
                    calls[item.get("id")] = item.get("arguments") or {}
        elif role == "toolResult" and message.get("toolName") in TOOLS and message.get("isError") is False:
            details = message.get("details") if isinstance(message.get("details"), dict) else {}
            if details.get("schema") != TOOLS[message["toolName"]]:
                continue
            args = calls.get(message.get("toolCallId"))
            if not isinstance(args, dict):
                continue
            out.append({"tool": message["toolName"], "args": args, "details": details, "ref": ref,
                        "session": session, "timestamp": value.get("timestamp"), "file": str(path)})
    return out


def _texts(row, names):
    return " ".join(str(row.get(name) or "") for name in names).lower()


def _row(entry, root, identity):
    """One projected row. The handler stamps synthesis fields; the model supplies judgment (D161)."""
    args, details = entry["args"], entry["details"]
    binding = details.get("bound_path_digests") if isinstance(details.get("bound_path_digests"), dict) else {}
    bound = sorted(binding) or [str(p) for p in args.get("bound_paths") or () if isinstance(p, str)]
    common = {"cite": cite.token(entry["ref"]), "recording_id": cite.recording_id(Path(entry["file"])),
              "session": entry["session"], "kind": args.get("kind"), "bound_paths": bound,
              "source_cites": [str(c) for c in args.get("source_cites") or () if isinstance(c, str)],
              "head_sha": details.get("head_sha"), "created_at": details.get("created_at") or entry["timestamp"],
              "supersedes": args.get("supersedes"), "ref": entry["ref"], "table": None,
              "_digests": {str(k): str(v) for k, v in binding.items()}}
    # A tombstone retires its target; the handler never deletes, only appends.
    tombstone = args.get("invalidate") is True or args.get("deprecate") is True
    if entry["tool"] == "journal_note":
        common.update(table="notes", title=args.get("title"), summary=args.get("summary"), rule=args.get("rule"),
                      proof=args.get("proof"), trap=args.get("trap"))
        common["_tombstone"] = tombstone
        return common
    common.update(table="assets", name=args.get("name"), trigger_when=args.get("trigger_when"),
                  summary=args.get("summary"), body=args.get("body"), entrypoint=args.get("entrypoint"))
    common["entrypoint_sha256"] = details.get("entrypoint_sha256")
    common["_tombstone"] = tombstone
    return common


def _live_digest(root, path, graph):
    """Live digest of one repo-relative path: the loaded graph's, else the file on disk (D167)."""
    cached = ((getattr(graph, "files", {}) or {}).get(path) or {}).get("digest") if graph is not None else None
    if cached:
        return cached
    try:
        real, base = os.path.realpath(Path(root) / path), os.path.realpath(root)
        if os.path.commonpath([real, base]) != base or real == base:
            return None
    except (OSError, ValueError):
        return None
    row, _ = graph_store.read_file(Path(root), path, MAX_FILE_BYTES, MAX_FILE_BYTES)
    return row.get("digest")


def freshness(row, root, graph=None):
    """Code-bound validity against the live tree: a recorded digest that no longer matches is drift."""
    entrypoint = row.get("entrypoint")
    if row["table"] == "assets" and row.get("kind") == "micro_skill" and entrypoint:
        live = _live_digest(root, entrypoint, graph)
        if live is None:
            return "missing"
        if row.get("entrypoint_sha256") and live != row["entrypoint_sha256"]:
            return "modified"
        if not row["_digests"]:
            return "current"
    binding = row["_digests"]
    if not binding:
        return "unverified"
    changed = 0
    for path, recorded in binding.items():
        live = _live_digest(root, path, graph)
        if live is None:
            return "stale"
        changed += bool(recorded) and live != recorded
    if changed >= STALE_COUNT and changed / len(binding) > STALE_SHARE:
        return "stale"
    return "drifted" if changed else "current"


def _resolve(rows, coverage):
    """Append-only supersedes: tombstones retire targets, cycles keep the newest, forks yield (D166)."""
    by_cite = {row["cite"]: row for row in rows}
    order = sorted(rows, key=lambda r: (str(r.get("created_at") or ""), r["cite"]), reverse=True)
    for row in rows:
        row["lifecycle"], row["superseded_by"] = "active", None
    for row in order:
        if not row["_tombstone"]:
            continue
        row["lifecycle"] = "invalidated"
        target = by_cite.get(str(row.get("supersedes") or ""))
        if target is not None:
            target["lifecycle"] = "invalidated"
    edges = {}

    def reaches(start, goal):
        stack, seen = [start], set()
        while stack:
            cite_ = stack.pop()
            if cite_ == goal:
                return True
            if cite_ in seen:
                continue
            seen.add(cite_)
            if cite_ in edges:
                stack.append(edges[cite_])
        return False

    for row in order:
        if row["lifecycle"] == "invalidated" or not row.get("supersedes"):
            continue
        target = by_cite.get(str(row["supersedes"]))
        if target is None:
            coverage["unresolved_supersedes"] += 1
            continue
        if target["cite"] == row["cite"] or reaches(target["cite"], row["cite"]):
            coverage["cycles_broken"] += 1
            continue
        winner = target["superseded_by"]
        if winner and winner != row["cite"]:
            # Rows are visited newest first, so this fork is the older one and yields.
            row["lifecycle"], row["superseded_by"] = "superseded", winner
            coverage["forks_resolved"] += 1
            continue
        edges[row["cite"]] = target["cite"]
        target["superseded_by"], target["lifecycle"] = row["cite"], "superseded"


def _finish(row, root, identity, graph):
    row["freshness"] = freshness(row, root, graph)
    for key in ("_digests", "_tombstone", "entrypoint_sha256"):
        row.pop(key, None)
    return row


def build(args, recordings=(), root=".", resolver=None, graph=None):
    """(`notes`, `assets`, coverage): every row rebuilt from accepted tool results in this invocation."""
    scope = new_scope()
    limit = int(getattr(args, "max_scan_bytes", 64 * 1024 * 1024) or 0)
    files = files_for(args, recordings)
    identity = repo_id(resolver, root)
    found = []
    for path in files:
        remaining = limit - scope["bytes_scanned"]
        if remaining <= 0:
            scope["scan_complete"] = False
            break
        try:
            found.extend(_accepted(path, scope, remaining))
        except (OSError, ValueError):
            continue
    coverage = {"complete": scope.get("scan_complete", True), "files": len(files),
                "records": scope["records_scanned"], "cross_repo_rejected": 0, "cycles_broken": 0,
                "forks_resolved": 0, "unresolved_supersedes": 0,
                "basis": "accepted curator tool results; an absent _journal means nothing curated yet"}
    rows = []
    for entry in found:
        stored = entry["details"].get("repo_id")
        if stored is not None and stored != identity:
            coverage["cross_repo_rejected"] += 1
            continue
        rows.append(_row(entry, root, identity))
    _resolve(rows, coverage)
    notes = [_finish(row, root, identity, graph) for row in rows if row["table"] == "notes"]
    assets = [_finish(row, root, identity, graph) for row in rows if row["table"] == "assets"]
    coverage.update(notes=len(notes), active_notes=sum(r["lifecycle"] == "active" for r in notes),
                    assets=len(assets), active_assets=sum(r["lifecycle"] == "active" for r in assets))
    return notes, assets, coverage


def active(rows):
    return [row for row in rows if row.get("lifecycle") == "active"]


def match(rows, words=(), paths=(), errors=(), shas=()):
    """Rows matching this task: a bound path, a cited SHA, or the goal's words (D164).

    Matching selects evidence; it never asserts that a note applies.
    """
    wanted = [str(p).replace(os.sep, "/").lstrip("./") for p in paths if p]
    errors = [str(e).lower() for e in errors if e]
    shas = [str(s) for s in shas if s]
    out = []
    for row in rows:
        bound = [str(p) for p in row.get("bound_paths") or ()]
        cites = [str(c) for c in row.get("source_cites") or ()]
        bases, matched = [], []
        for path in wanted:
            if any(b == path or b.endswith("/" + path) or path.endswith("/" + b) for b in bound + cites):
                bases.append("path")
                matched.append(path)
        for sha in shas:
            if any(cite_value.startswith(sha) or sha.startswith(cite_value[:7]) for cite_value in cites
                   if set(cite_value) <= set("0123456789abcdef") and 7 <= len(cite_value) <= 40):
                bases.append("sha")
                matched.append(sha)
        for error in errors:
            if error in _texts(row, ("title", "summary", "rule", "trigger_when", "name")):
                bases.append("error")
                matched.append(error)
        if words and any(word in _texts(row, ("title", "summary", "rule", "trigger_when", "name", "body"))
                         for word in words):
            bases.append("goal")
            matched += [word for word in words if word in _texts(row, ("title", "summary", "rule", "trigger_when",
                                                                      "name", "body"))]
        if bases or not (wanted or errors or shas or words):
            out.append({"row": row, "match_bases": list(dict.fromkeys(bases)),
                        "matched": list(dict.fromkeys(matched))[:3]})
    return out
