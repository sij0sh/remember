"""Lazy subprocess Fact-Plugin protocol for opaque custom_entries (mirrors graph/external.py).

Plugins are configured in settings.json (`"plugins": [...]`), via `$REMEMBER_PLUGINS`, or via `--plugin`.
A plugin subprocess is spawned ONLY if:
  (a) a SQL query names one of its declared `tables`, OR
  (b) `investigate` / `checkpoint` runs AND `custom_entries` contains at least one row matching
      the plugin's `custom_types`.

If no plugins are configured or no matching custom entries exist, zero subprocesses are started.
Failure when a plugin IS invoked is strict (ValueError -> exit 2), matching SubprocessGraphProvider.
"""
import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..core.budget import timeout
from ..ingest import discovery

PROTOCOL_SCHEMA = 1
TIMEOUT_SECONDS = 15
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
ENV_PLUGINS = "REMEMBER_PLUGINS"
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VALID_CATEGORIES = frozenset(("pitfall", "invariant", "decision", "task"))
VALID_STATUSES = frozenset(("active", "superseded", "rejected"))


@dataclass(frozen=True)
class PluginSpec:
    name: str
    custom_types: tuple[str, ...]
    command: tuple[str, ...]
    tables: tuple[str, ...]
    table_schemas: dict[str, dict[str, str]]


def _expand_token(token):
    return os.path.expanduser(os.path.expandvars(str(token)))


def parse_spec(raw, source="plugin"):
    if not isinstance(raw, dict):
        raise ValueError(f"{source}: plugin descriptor must be a JSON object")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{source}: plugin 'name' must be a non-empty string")
    name = name.strip()
    raw_types = raw.get("custom_types")
    if not isinstance(raw_types, list) or not raw_types or not all(isinstance(t, str) and t.strip() for t in raw_types):
        raise ValueError(f"{source} ({name}): 'custom_types' must be a non-empty list of strings")
    raw_cmd = raw.get("command")
    if isinstance(raw_cmd, str):
        cmd = tuple(_expand_token(t) for t in shlex.split(raw_cmd))
    elif isinstance(raw_cmd, list) and raw_cmd and all(isinstance(t, str) and t for t in raw_cmd):
        cmd = tuple(_expand_token(t) for t in raw_cmd)
    else:
        raise ValueError(f"{source} ({name}): 'command' must be a non-empty command string or argv list")
    if not cmd:
        raise ValueError(f"{source} ({name}): 'command' is empty")
    raw_tables = raw.get("tables", ())
    tables = []
    table_schemas = {}
    if isinstance(raw_tables, dict):
        for tname, cols in raw_tables.items():
            if not isinstance(tname, str) or not IDENTIFIER.fullmatch(tname):
                raise ValueError(f"{source} ({name}): invalid table name {tname!r}")
            if not isinstance(cols, dict) or not cols:
                raise ValueError(f"{source} ({name}): table {tname!r} schema must be a non-empty column dict")
            tables.append(tname)
            table_schemas[tname] = {str(k): str(v) for k, v in cols.items()}
    elif isinstance(raw_tables, list) and all(isinstance(t, str) for t in raw_tables):
        for tname in raw_tables:
            if not IDENTIFIER.fullmatch(tname):
                raise ValueError(f"{source} ({name}): invalid table name {tname!r}")
            tables.append(tname)
    elif raw_tables != ():
        raise ValueError(f"{source} ({name}): 'tables' must be a list of names or dict of table schemas")
    extra_schemas = raw.get("table_schemas")
    if isinstance(extra_schemas, dict):
        for tname, cols in extra_schemas.items():
            if tname in tables and isinstance(cols, dict) and cols:
                table_schemas[tname] = {str(k): str(v) for k, v in cols.items()}
    return PluginSpec(
        name=name,
        custom_types=tuple(dict.fromkeys(t.strip() for t in raw_types)),
        command=cmd,
        tables=tuple(dict.fromkeys(tables)),
        table_schemas=table_schemas,
    )


def _load_json_specs(raw_value, source):
    if isinstance(raw_value, str) and raw_value.strip().startswith(("{", "[")):
        data = json.loads(raw_value)
    else:
        path = Path(_expand_token(raw_value))
        if not path.is_file():
            raise ValueError(f"{source}: plugin config file not found: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "plugins" in data and isinstance(data["plugins"], list):
        return [parse_spec(item, source) for item in data["plugins"]]
    if isinstance(data, list):
        return [parse_spec(item, source) for item in data]
    if isinstance(data, dict):
        return [parse_spec(data, source)]
    raise ValueError(f"{source}: expected a plugin object, list, or {{\"plugins\": [...]}}")


def configured_plugins(args=None):
    """Load plugin descriptors from settings.json, $REMEMBER_PLUGINS, and --plugin CLI args."""
    specs = []
    seen = set()

    def add(spec):
        if spec.name in seen:
            return
        seen.add(spec.name)
        specs.append(spec)

    # 1. Explicit CLI --plugin flags (highest priority)
    for item in getattr(args, "plugin", None) or ():
        for spec in _load_json_specs(item, "--plugin"):
            add(spec)

    # 2. $REMEMBER_PLUGINS environment variable (JSON file path or inline JSON)
    env_val = os.environ.get(ENV_PLUGINS)
    if env_val:
        for spec in _load_json_specs(env_val, ENV_PLUGINS):
            add(spec)

    # 3. settings.json ("plugins": [...])
    settings_path = discovery.SETTINGS
    if settings_path.is_file():
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8"))
        except ValueError as error:
            raise ValueError(f"{settings_path}: invalid JSON ({error})") from None
        if isinstance(data, dict) and "plugins" in data:
            raw_list = data["plugins"]
            if not isinstance(raw_list, list):
                raise ValueError(f"{settings_path}: 'plugins' must be a list")
            for item in raw_list:
                add(parse_spec(item, str(settings_path)))

    return specs


def matching_plugins(specs, custom_rows):
    """Return plugins that have at least one matching custom_type in custom_rows."""
    present = {row.get("custom_type") for row in custom_rows if row.get("custom_type")}
    if not present:
        return []
    return [spec for spec in specs if present & set(spec.custom_types)]


def plugins_for_tables(specs, table_names):
    """Return plugins declaring any table in table_names."""
    wanted = set(table_names)
    return [spec for spec in specs if wanted & set(spec.tables)]


def sql_mentions_plugin_tables(specs, sql_text):
    """Return plugins whose declared table names appear as identifiers in sql_text."""
    if not specs or not sql_text:
        return []
    tokens = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", sql_text))
    return [spec for spec in specs if tokens & set(spec.tables)]


def _validate_output(spec, body):
    if not isinstance(body, dict):
        raise ValueError(f"plugin {spec.name!r} must print a JSON object")
    if body.get("schema_version") != PROTOCOL_SCHEMA:
        raise ValueError(
            f"plugin {spec.name!r} returned unsupported schema_version: {body.get('schema_version')!r}"
        )

    tables = {}
    raw_tables = body.get("tables") or {}
    if not isinstance(raw_tables, dict):
        raise ValueError(f"plugin {spec.name!r} 'tables' must be an object")
    for tname, tdef in raw_tables.items():
        if not isinstance(tname, str) or not IDENTIFIER.fullmatch(tname):
            raise ValueError(f"plugin {spec.name!r} returned invalid table name: {tname!r}")
        if not isinstance(tdef, dict):
            raise ValueError(f"plugin {spec.name!r} table {tname!r} must be an object")
        cols = tdef.get("columns")
        rows = tdef.get("rows")
        if not isinstance(cols, dict) or not cols:
            raise ValueError(f"plugin {spec.name!r} table {tname!r} missing non-empty 'columns'")
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError(f"plugin {spec.name!r} table {tname!r} 'rows' must be a list of objects")
        tables[tname] = {"columns": {str(k): str(v) for k, v in cols.items()}, "rows": rows}

    leads = []
    raw_leads = body.get("leads") or []
    if not isinstance(raw_leads, list):
        raise ValueError(f"plugin {spec.name!r} 'leads' must be a list")
    for item in raw_leads:
        if not isinstance(item, dict):
            continue
        category = item.get("category")
        status = item.get("status", "active")
        text = item.get("text")
        if category not in VALID_CATEGORIES or status not in VALID_STATUSES:
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        paths = item.get("paths")
        leads.append({
            "category": category,
            "status": status,
            "text": text.strip(),
            "paths": [str(p) for p in paths if isinstance(p, str) and p.strip()] if isinstance(paths, list) else [],
            "cite": item.get("cite") if isinstance(item.get("cite"), str) else None,
            "ref": item.get("ref"),
            "session": item.get("session"),
            "timestamp": item.get("timestamp") if isinstance(item.get("timestamp"), str) else None,
        })

    hints = body.get("checkpoint_hints") or {}
    if not isinstance(hints, dict):
        raise ValueError(f"plugin {spec.name!r} 'checkpoint_hints' must be an object")
    checkpoint_hints = {
        "files": [str(p) for p in (hints.get("files") or ()) if isinstance(p, str) and p.strip()],
        "verified_pitfalls": list(hints.get("verified_pitfalls") or ()),
        "topics": [str(t) for t in (hints.get("topics") or ()) if isinstance(t, str) and t.strip()],
    }

    return {
        "plugin": spec.name,
        "schema_version": PROTOCOL_SCHEMA,
        "tables": tables,
        "leads": leads,
        "checkpoint_hints": checkpoint_hints,
    }


def invoke_plugin(spec, repo_info, entries, parent_sessions=None, cwd=None, seconds=TIMEOUT_SECONDS):
    """Run one plugin subprocess over matching custom_entries with strict timeout & validation."""
    allowed = set(spec.custom_types)
    filtered = [row for row in entries if row.get("custom_type") in allowed]
    request = {
        "schema_version": PROTOCOL_SCHEMA,
        "repo": repo_info,
        "parent_sessions": parent_sessions or {},
        "entries": filtered,
    }
    label = shlex.join(spec.command)
    try:
        proc = subprocess.run(
            list(spec.command),
            cwd=cwd or repo_info.get("root"),
            input=json.dumps(request, ensure_ascii=True).encode("utf-8"),
            capture_output=True,
            timeout=timeout(seconds),
        )
    except subprocess.TimeoutExpired:
        raise ValueError(f"plugin {spec.name!r} timed out after {seconds}s: {label}") from None
    except OSError as error:
        raise ValueError(
            f"plugin {spec.name!r} could not start ({error.strerror or error}): {label}"
        ) from None
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip()[-500:]
        raise ValueError(
            f"plugin {spec.name!r} exited {proc.returncode}: {label}" + (f": {tail}" if tail else "")
        )
    if len(proc.stdout) > MAX_OUTPUT_BYTES:
        raise ValueError(f"plugin {spec.name!r} output exceeds {MAX_OUTPUT_BYTES} bytes")
    try:
        body = json.loads(proc.stdout)
    except ValueError as error:
        raise ValueError(f"plugin {spec.name!r} printed invalid JSON ({error}): {label}") from None
    return _validate_output(spec, body)
