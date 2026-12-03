"""Declarative public table catalog. Dependencies drive execution and schema help."""
from dataclasses import dataclass
from ..facts import (commit_links, custom_entries, edit_hunks, episode_links, file_observations, message_segments,
                     operation_facts, repo_files, session_digests, summaries)
from ..git import file_history as git_file_history
from ..graph.queries import TABLES
from ..ingest.projection import FIELDS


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
    "nodes": Table(TABLES["nodes"], "graph", "one source node", ("id",)),
    "edges": Table(TABLES["edges"], "graph", "one typed relationship", ("id",)),
    "gaps": Table(TABLES["gaps"], "graph", "one unresolved occurrence"),
    "files": Table({**TABLES["files"], "content": "TEXT", "lines": "INTEGER", "language": "TEXT"},
                   "graph", "one captured source path", ("path",)),
    "events": Table(EVENT_COLUMNS, "recordings", "one recorded event", ("recording_id", "event_id"), "transient"),
    "sessions": Table(SESSION_COLUMNS, "recordings", "one recorded session file; join events USING(recording_id)",
                      ("recording_id",), "transient"),
    "session_digests": Table(session_digests.COLUMNS, "digests", session_digests.GRAIN, ("session",), "transient"),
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
    "summaries": Table(summaries.SUMMARY_COLUMNS, "summaries", summaries.SUMMARY_GRAIN,
                       ("summary_id",), "transient"),
    "summary_items": Table(summaries.ITEM_COLUMNS, "summaries", summaries.ITEM_GRAIN,
                           ("item_id",), "transient"),
    "summary_refs": Table(summaries.REF_COLUMNS, "summaries", summaries.REF_GRAIN,
                          ("ref_id",), "transient"),
    "custom_entries": Table(custom_entries.COLUMNS, "custom_entries", custom_entries.GRAIN,
                            ("recording_id", "entry_id"), "transient"),
}
DEPENDENCIES = {"graph": (), "recordings": (), "git": (), "links": ("recordings",),
                "edits": ("recordings", "graph"), "operations": ("recordings",),
                "checkpoints": ("recordings",), "summaries": ("checkpoints",), "segments": ("recordings",),
                "episodes": ("recordings", "operations", "links"),
                "observations": ("recordings", "operations"), "status": (),
                "digests": ("recordings", "operations", "links"),
                "custom_entries": ("recordings",)}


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


def describe(name=None, plugin_specs=()):
    plugin_entries = {}
    for spec in plugin_specs or ():
        for tname in spec.tables:
            if tname in CATALOG or tname in plugin_entries:
                continue
            plugin_entries[tname] = {
                "name": tname,
                "columns": dict(spec.table_schemas.get(tname) or {}),
                "grain": f"plugin table provided by {spec.name}",
                "keys": [],
                "provider": f"plugin:{spec.name}",
                "dependencies": ["recordings", "custom_entries"],
                "retention": "transient",
            }
    all_names = (*CATALOG, *plugin_entries)
    if name and name not in CATALOG and name not in plugin_entries:
        raise ValueError(f"Unknown table {name!r}; tables: {', '.join(all_names)}")
    rows = [{"name": key, "columns": item.columns, "grain": item.grain, "keys": list(item.keys),
             "provider": item.provider, "dependencies": list(DEPENDENCIES[item.provider]), "retention": item.retention}
            for key, item in CATALOG.items() if name is None or key == name]
    rows += [entry for key, entry in plugin_entries.items() if name is None or key == name]
    return rows
