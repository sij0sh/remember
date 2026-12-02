"""Declarative public table catalog. Dependencies drive execution and schema help."""
from dataclasses import dataclass
from . import (commit_links, edit_hunks, episode_links, file_observations, git_file_history, journal,
               message_segments, operation_facts, repo_files, summaries)
from .graph_queries import TABLES
from .projection import FIELDS


def _recon_tables():
    """Recon projection columns from the shared engine beside this skill (skills/_engine), else empty."""
    import sys
    from pathlib import Path
    base = next((p for p in Path(__file__).resolve().parents if (p / '_engine' / '__init__.py').is_file()), None)
    if base is None:
        return {}
    if str(base) not in sys.path:
        sys.path.append(str(base))
    try:
        from _engine.recon.query import PROJECTIONS
    except ImportError:
        return {}
    return PROJECTIONS


RECON = _recon_tables()


@dataclass(frozen=True)
class Table:
    columns: dict
    provider: str
    grain: str
    keys: tuple = ()
    retention: str = "source"


EVENT_COLUMNS = {name: "TEXT" for name in (*FIELDS, "cite", "repo_path")}
EVENT_COLUMNS.update({name: "INTEGER" for name in ("exit_code", "text_chars", "text_start", "text_omitted",
                                                    "is_shell", "byte_offset", "item_index", "seq",
                                                    "ancestry_depth", "message_ambiguous")})
SESSION_COLUMNS = {name: "TEXT" for name in (
    "session", "parent_session", "independent_session", "harness", "harness_version", "recording_id", "root",
    "started_at", "ended_at", "first_request", "first_request_cite")}
SESSION_COLUMNS.update({name: "INTEGER" for name in ("events", "user_messages", "tool_calls", "failed_calls",
                                                       "repo_paths")})
CATALOG = {
    "workflow_decisions": Table({"run_id":"TEXT", "session_id":"TEXT", "decision_id":"TEXT", "question":"TEXT",
                                 "answer":"TEXT", "status":"TEXT", "source_ref":"TEXT"},
                                "workflow", "one explicit recorded plan or project ADR decision"),
    "workflow_authorizations": Table({"run_id":"TEXT", "session_id":"TEXT", "plan_revision":"INTEGER",
                                      "draft_hash":"TEXT", "user_ref":"TEXT", "source":"TEXT", "source_ref":"TEXT"},
                                     "workflow", "one reported authorization; not proof of user consent"),
    "workflow_events": Table({"run_id": "TEXT", "revision": "INTEGER", "event_id": "TEXT",
                              "kind": "TEXT", "payload": "TEXT", "source_ref": "TEXT"},
                             "workflow", "one committed workflow event", ("source_ref",)),
    "workflow_runs": Table({"run_id": "TEXT", "revision": "INTEGER", "state": "TEXT", "source_ref": "TEXT"},
                           "workflow", "one exact journal stream head", ("source_ref",)),
    "nodes": Table(TABLES["nodes"], "graph", "one source node", ("id",)),
    "edges": Table(TABLES["edges"], "graph", "one typed relationship", ("id",)),
    "gaps": Table(TABLES["gaps"], "graph", "one unresolved occurrence"),
    "files": Table({**TABLES["files"], "content": "TEXT", "lines": "INTEGER", "language": "TEXT"},
                   "graph", "one captured source path", ("path",)),
    "events": Table(EVENT_COLUMNS, "recordings", "one recorded event", ("recording_id", "event_id"), "transient"),
    "sessions": Table(SESSION_COLUMNS, "recordings", "one recorded session file; join events USING(recording_id)",
                      ("recording_id",), "transient"),
    "commits": Table({**git_file_history.COMMIT_COLUMNS, "ref": "TEXT"}, "git", git_file_history.COMMIT_GRAIN, ("repo_id", "sha")),
    "changes": Table(git_file_history.CHANGE_COLUMNS, "git", git_file_history.CHANGE_GRAIN, ("repo_id", "sha", "path")),
    "commit_links": Table(commit_links.COLUMNS, "links", commit_links.GRAIN, (), "transient"),
    "edit_hunks": Table(edit_hunks.HUNK_COLUMNS, "edits", edit_hunks.HUNK_GRAIN, (), "transient"),
    "edit_symbols": Table(edit_hunks.SYMBOL_COLUMNS, "edits", edit_hunks.SYMBOL_GRAIN, (), "transient"),
    "file_status": Table(repo_files.FILE_COLUMNS, "status", "one live Git worktree path", ("path",)),
    "operations": Table(operation_facts.OPERATION_COLUMNS, "operations", operation_facts.OPERATION_GRAIN,
                        ("operation_id", "association_key"), "transient"),
    "message_segments": Table(message_segments.COLUMNS, "segments", message_segments.GRAIN,
                              ("segment_id",), "transient"),
    "episodes": Table(episode_links.EPISODE_COLUMNS, "episodes", episode_links.EPISODE_GRAIN,
                      ("episode_id",), "transient"),
    "episode_links": Table(episode_links.LINK_COLUMNS, "episodes", episode_links.LINK_GRAIN,
                           ("link_id",), "transient"),
    "file_observations": Table(file_observations.OBSERVATION_COLUMNS, "observations",
                               file_observations.OBSERVATION_GRAIN, ("observation_id",), "transient"),
    "change_observations": Table(file_observations.CHANGE_COLUMNS, "observations",
                                 file_observations.CHANGE_GRAIN, ("change_id",), "transient"),
    "checkpoints": Table(operation_facts.CHECKPOINT_COLUMNS, "checkpoints", operation_facts.CHECKPOINT_GRAIN,
                         ("checkpoint_id",), "transient"),
    "notes": Table(journal.NOTE_COLUMNS, "journal", journal.NOTE_GRAIN, ("cite",), "transient"),
    "assets": Table(journal.ASSET_COLUMNS, "journal", journal.ASSET_GRAIN, ("cite",), "transient"),
    "summaries": Table(summaries.SUMMARY_COLUMNS, "summaries", summaries.SUMMARY_GRAIN,
                       ("summary_id",), "transient"),
    "summary_items": Table(summaries.ITEM_COLUMNS, "summaries", summaries.ITEM_GRAIN,
                           ("item_id",), "transient"),
    "summary_refs": Table(summaries.REF_COLUMNS, "summaries", summaries.REF_GRAIN,
                          ("ref_id",), "transient"),
}
RECON_TABLES = {name: Table({**{c: ("INTEGER" if c in ("revision", "record_revision", "closed") else "TEXT")
                               for c in RECON[name]}, "source_ref": "TEXT"}, "workflow", grain, ("source_ref",))
                 for name, grain in (
                     ("recon_snapshots", "one recon snapshot head; journal is authoritative"),
                     ("recon_components", "one recon component record in a snapshot"),
                     ("recon_contracts", "one recon contract record; unknown fields are NULL"),
                     ("recon_relationships", "one recon relationship record"),
                     ("recon_observations", "one recon observation; inferred patterns are not decisions"),
                     ("recon_gaps", "one recon discovery gap")) if name in RECON}
CATALOG.update(RECON_TABLES)
DEPENDENCIES = {"workflow": (), "graph": (), "recordings": (), "git": (), "links": ("recordings",),
                "edits": ("recordings", "graph"), "operations": ("recordings",),
                "checkpoints": ("recordings",), "summaries": ("checkpoints",), "segments": ("recordings",),
                "episodes": ("recordings", "operations", "links"),
                "observations": ("recordings", "operations"), "status": (), "journal": ()}


def providers_for(names):
    ordered = []
    def visit(name):
        for required in DEPENDENCIES[name]:
            visit(required)
        if name not in ordered:
            ordered.append(name)
    for name in sorted(names):
        if name in CATALOG:
            visit(CATALOG[name].provider)
    return ordered


def describe(name=None):
    if name and name not in CATALOG:
        raise ValueError(f"Unknown table {name!r}; tables: {', '.join(CATALOG)}")
    return [{"name": key, "columns": item.columns, "grain": item.grain, "keys": list(item.keys),
             "provider": item.provider, "dependencies": list(DEPENDENCIES[item.provider]), "retention": item.retention}
            for key, item in CATALOG.items() if name is None or key == name]
