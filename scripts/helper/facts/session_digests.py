"""One compact row per recorded session: prompts, commit messages and file effects, for progressive disclosure.

Prompts are clipped per prompt (one long paste never hides the ones after it), then per session; commit
messages are clipped per message and per session. `files_modified` unions recorded edits/writes (new files
included) with files added or changed by commits the session is witnessed to have made; deletions are not listed.
"""
from .message_segments import prose
from ..ingest.projection import human

GRAIN = "one recorded session id (recordings sharing it are merged)"
COLUMNS = {"session": "VARCHAR", "harness": "VARCHAR", "root": "VARCHAR", "started_at": "VARCHAR",
           "ended_at": "VARCHAR", "prompt_count": "BIGINT", "prompts_clipped": "BIGINT", "user_prompts": "VARCHAR",
           "commit_count": "BIGINT", "commit_shas": "JSON", "commit_messages": "VARCHAR",
           "files_modified": "JSON"}
PROMPT_CHARS, PROMPTS_CHARS = 2_000, 24_000   # per prompt, per session
COMMIT_CHARS, COMMITS_CHARS = 4_000, 16_000   # per message, per session
SEPARATOR = "\n\n---\n\n"


def clip(text, limit):
    text = text.strip()
    return text if len(text) <= limit else f"{text[:limit].rstrip()} …[+{len(text) - limit} chars]"


def joined(parts, per_item, total):
    """(text, clipped items): each part clipped to per_item, the whole to total."""
    out, clipped = [], 0
    for part in parts:
        clipped += len(part.strip()) > per_item
        out.append(clip(part, per_item))
    text = SEPARATOR.join(out)
    return (clip(text, total) if text else None), clipped


def commit_details(resolver, root, sha):
    """(full message, added/changed paths) for one commit; empty when Git cannot resolve it."""
    text = resolver.run(root, "show", "--no-ext-diff", "--no-renames", "--name-status", "--format=%B%x00", sha) \
        if root else None
    if not text:
        return None, []
    message, _, names = text.partition("\x00")
    rows = (row.partition("\t") for row in names.strip().splitlines())
    return message.strip(), [path for status, _, path in rows if status[:1] in "AMT"]


def build(sessions, events, operations, links, repo_path, resolver, root):
    """Rows keyed by session id. `repo_path(op)` maps an operation to a repo-relative path or None."""
    groups = {}
    for row in sessions:
        group = groups.setdefault(row["session"], {"rows": [], "prompts": [], "ops": [], "shas": []})
        group["rows"].append(row)
    recording_session = {row["recording_id"]: row["session"] for row in sessions}
    for event in events:
        session = recording_session.get(event.get("recording_id"))
        if session and event.get("kind") == "user_message" and human(event) and (text := prose(event)):
            groups[session]["prompts"].append((event.get("order") or 0, text))
    for op in operations:
        if op.get("session") in groups:
            groups[op["session"]]["ops"].append(op)
    for link in links:
        if (link.get("session") in groups and link.get("sha") and not link.get("failed")
                and link.get("confidence") != "unresolved" and link["sha"] not in groups[link["session"]]["shas"]):
            groups[link["session"]]["shas"].append(link["sha"])

    out = []
    for session, group in groups.items():
        rows = group["rows"]
        modified = {path for op in group["ops"] if op.get("action") == "file_edit" and op.get("outcome") != "failed"
                    and (path := repo_path(op))}
        messages = []
        for sha in group["shas"]:
            message, paths = commit_details(resolver, root, sha)
            if message:
                messages.append(f"{sha[:12]} {message}")
            modified.update(paths)
        prompts, clipped = joined([text for _, text in sorted(group["prompts"], key=lambda p: p[0])],
                                  PROMPT_CHARS, PROMPTS_CHARS)
        commits, _ = joined(messages, COMMIT_CHARS, COMMITS_CHARS)
        starts = [r["started_at"] for r in rows if r.get("started_at")]
        ends = [r["ended_at"] for r in rows if r.get("ended_at")]
        out.append({"session": session, "harness": rows[0].get("harness"), "root": rows[0].get("root"),
                    "started_at": min(starts, default=None), "ended_at": max(ends, default=None),
                    "prompt_count": len(group["prompts"]), "prompts_clipped": clipped, "user_prompts": prompts,
                    "commit_count": len(group["shas"]), "commit_shas": group["shas"], "commit_messages": commits,
                    "files_modified": sorted(modified)})
    out.sort(key=lambda r: r["started_at"] or "", reverse=True)
    return out
