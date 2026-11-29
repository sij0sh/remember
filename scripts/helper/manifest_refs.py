"""Literal path references in build manifests and CI files; light parsing, never execution.

Read: package.json scripts/main/module/types/bin/exports/files, tsconfig
extends/include/files/references, Cargo.toml target paths, path dependencies
and workspace members, and CI workflow lines. A reference is
``(line, field, raw text, repo-relative path, strong)``. ``strong`` marks a
token that is certainly a path, so a missing target is worth reporting; bare
words in scripts count only when they name a captured path.
"""
import fnmatch
import json
import posixpath
import re
import shlex

from .import_targets import _jsonc

CI = re.compile(r"^(?:\.github/workflows/[^/]+\.ya?ml|\.gitlab-ci\.ya?ml|\.circleci/config\.ya?ml)$")
TSCONFIG = re.compile(r"^(?:tsconfig(?:\.[\w-]+)?|jsconfig)\.json$")
INVARIANTS_YAML = re.compile(r"^\.harness/invariants\.ya?ml$")
WORKFLOW_YAML = re.compile(r"^architecture/workflows/[^/]+\.ya?ml$")
EXTENSION = re.compile(r"\.(?:[cm]?[jt]sx?|py|sh|bash|rs|go|json|jsonc|toml|ya?ml|d\.ts)$")
PATHLIKE = re.compile(r"^(?:\.{1,2}/)?[\w.-]+(?:/[\w.*-]+)+/?$")
# Output locations are written by the command, so a missing one is expected.
OUTPUT_FLAGS = {"-o", "--out", "--outdir", "--outfile", "--out-dir", "--out-file", "--outDir", "--output",
                ">", ">>", "--dist-dir"}
# Build output folders; a reference into one names an artifact, not a missing input.
OUTPUT_DIRS = {"dist", "build", "out", "target", "node_modules", "coverage", ".next"}
SKIP = ("node_modules/", "http:", "https:", "@", "$", "~", "/", "-")
GLOB = re.compile(r"[*?[{]")


def _norm(base, value):
    joined = posixpath.normpath(posixpath.join(base, value))
    return None if joined.startswith("../") or joined == ".." else ("" if joined == "." else joined)


def _line(text, needle, start=0):
    """1-based line of the first quoted occurrence at or after line ``start``, else the first bare one."""
    lines = text.splitlines()
    for wanted in (f'"{needle}"', needle):
        for number in range(start, len(lines)):
            if wanted in lines[number]:
                return number + 1
    return None


def _static(value):
    """The part of a glob before its first wildcard component, without a trailing slash."""
    parts = []
    for part in value.split("/"):
        if GLOB.search(part):
            break
        parts.append(part)
    return "/".join(parts).rstrip("/")


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)


def _tokens(command):
    try:
        words = shlex.split(command, comments=False)
    except ValueError:
        words = command.split()
    output = False
    for word in words:
        if word in OUTPUT_FLAGS:
            output = True
            continue
        flag, sep, value = word.partition("=")
        if sep and flag.startswith("-"):
            yield value, flag in OUTPUT_FLAGS
        elif not word.startswith("-") and word not in ("&&", "||", ";", "|"):
            yield word, output
        output = False


def _command_refs(text, base, field, command, start=0):
    line = _line(text, command[:60], start) if command else None
    for token, output in _tokens(command):
        token = token.strip("'\"").rstrip(";,)")
        if not token or token.startswith(SKIP) or "://" in token or "$" in token:
            continue
        strong = bool(PATHLIKE.match(token) or (EXTENSION.search(token) and token.count("/") == 0
                                                  and re.match(r"^[\w.-]+$", token)))
        path = _norm(base, _static(token))
        if path is not None:
            yield line, field, token, path, strong and not output


def package_json(path, text):
    body = _jsonc(text) or {}
    base = posixpath.dirname(path)
    for name, command in (body.get("scripts") or {}).items():
        if isinstance(command, str):
            yield from _command_refs(text, base, f"scripts.{name}", command)
    for field in ("main", "module", "types", "typings", "bin", "exports", "files", "browser"):
        for value in _strings(body.get(field)):
            if field == "files" or value.startswith(("./", "../")) or "/" in value or EXTENSION.search(value):
                target = _norm(base, _static(value))
                if target is not None:
                    # Build outputs are named here before they exist; only files/types inputs are strong.
                    yield _line(text, value), field, value, target, False


def tsconfig(path, text):
    body = _jsonc(text) or {}
    base = posixpath.dirname(path)
    extends = body.get("extends")
    for value in _strings(extends):
        if value.startswith(("./", "../")):
            target = _norm(base, value)
            if target is not None:
                yield _line(text, value), "extends", value, target, True
    for field in ("include", "files"):
        for value in _strings(body.get(field)):
            target = _norm(base, _static(value))
            if target is not None:
                yield _line(text, value), field, value, target, True
    for item in body.get("references") or []:
        value = item.get("path") if isinstance(item, dict) else None
        if isinstance(value, str):
            target = _norm(base, value)
            if target is not None:
                yield _line(text, value), "references", value, target, True


def cargo(path, text):
    try:
        import tomllib
        body = tomllib.loads(text)
    except Exception:
        return
    base = posixpath.dirname(path)
    found = []
    lib = body.get("lib")
    if isinstance(lib, dict) and isinstance(lib.get("path"), str):
        found.append(("lib.path", lib["path"]))
    for table in ("bin", "test", "bench", "example"):
        for item in body.get(table) or []:
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                found.append((f"{table}.path", item["path"]))
    package = body.get("package")
    if isinstance(package, dict) and isinstance(package.get("build"), str):
        found.append(("package.build", package["build"]))
    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
        for name, spec in (body.get(section) or {}).items():
            if isinstance(spec, dict) and isinstance(spec.get("path"), str):
                found.append((f"{section}.{name}", spec["path"]))
    workspace = body.get("workspace")
    if isinstance(workspace, dict):
        found += [("workspace.members", m) for m in workspace.get("members") or [] if isinstance(m, str)]
    for field, value in found:
        target = _norm(base, _static(value))
        if target is not None:
            yield _line(text, value), field, value, target, True


def ci(path, text):
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith(("#", "uses:", "- uses:", "image:")) or "uses:" in stripped:
            continue
        for token, output in _tokens(stripped.split(":", 1)[1] if re.match(r"^-?\s*[\w-]+:\s", stripped) else stripped):
            token = token.strip("'\"").rstrip(";,)")
            if (not token or token.startswith(SKIP) or "://" in token or "$" in token
                    or not (token.startswith("./") or ("/" in token and EXTENSION.search(token)))):
                continue
            target = _norm("", _static(token))
            if target is not None:
                yield number, "run", token, target, not output


def _strip_yaml_scalar(value):
    text = value.strip()
    if text and text[0] in ("'", '"') and text[-1:] == text[0] and len(text) >= 2:
        return text[1:-1]
    if " #" in text:
        text = text.split(" #", 1)[0].strip()
    return text


def _split_inline_list(value):
    inner = value.strip()[1:-1].strip()
    if not inner:
        return []
    return [_strip_yaml_scalar(item) for item in inner.split(",") if _strip_yaml_scalar(item)]


def _yaml_path_refs(text, fields):
    """Extract repo-relative path references under named YAML list/scalar fields (stdlib only)."""
    active_field = None
    active_indent = -1
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        is_item = stripped.startswith("- ")
        body = stripped[2:].strip() if is_item else stripped
        if ":" in body and not body.startswith(("http:", "https:")):
            key, _, rest = body.partition(":")
            key = key.strip().strip("'\"")
            rest = rest.strip()
            if key in fields:
                active_field, active_indent = key, indent
                if rest.startswith("[") and rest.endswith("]"):
                    for val in _split_inline_list(rest):
                        target = _norm("", _static(val))
                        if target:
                            yield number, key, val, target, True
                    active_field = None
                elif rest and not rest.startswith(("|", ">", "#")):
                    val = _strip_yaml_scalar(rest)
                    target = _norm("", _static(val))
                    if target:
                        yield number, key, val, target, True
                    active_field = None
                continue
            if not is_item and indent <= active_indent:
                active_field = None
            elif active_field and key in ("path", "file", "test", "target") and rest:
                val = _strip_yaml_scalar(rest)
                target = _norm("", _static(val))
                if target:
                    yield number, active_field, val, target, True
            continue
        if is_item and active_field and indent >= active_indent:
            val = _strip_yaml_scalar(body)
            if val and not val.startswith(("#", "$")):
                target = _norm("", _static(val))
                if target:
                    yield number, active_field, val, target, True


LIST_VALUE_KEYS = {"path", "file", "test", "target"}
# Entries no longer in force; their stale paths are history, not broken references.
INACTIVE = {"retired", "deprecated"}


def _inactive_lines(text):
    """Line numbers that belong to retired/deprecated manifest entries."""
    blocks = _parse_yaml_blocks(text)
    lines = set()
    for i, block in enumerate(blocks):
        if str(block.get("status") or "").lower() in INACTIVE:
            end = blocks[i + 1]["line"] if i + 1 < len(blocks) else len(text.splitlines()) + 1
            lines.update(range(block["line"], end))
    return lines


def _active_refs(text, fields):
    skip = _inactive_lines(text)
    yield from (ref for ref in _yaml_path_refs(text, fields) if ref[0] not in skip)


def invariants_yaml(path, text):
    yield from _active_refs(text or "", {"code_paths", "proven_by"})


def workflow_yaml(path, text):
    yield from _active_refs(text or "", {"code_paths", "proven_by", "canonical_extension_points",
                                         "cross_cutting_layers"})


def flags_json(path, text):
    try:
        body = json.loads(text or "{}")
    except (ValueError, TypeError):
        return
    entries = body.values() if isinstance(body, dict) else (body if isinstance(body, list) else ())
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for field in ("code_paths", "files", "path"):
            for value in _strings(entry.get(field)):
                target = _norm("", _static(value))
                if target:
                    yield _line(text, value), field, value, target, True


def _matches_path(pattern, target_path):
    clean = pattern.rstrip("/")
    if not clean:
        return False
    if GLOB.search(clean):
        return fnmatch.fnmatch(target_path, clean)
    return target_path == clean or target_path.startswith(clean + "/")


def _parse_yaml_blocks(text):
    """Lightweight block/item parser for .harness/invariants.yaml and architecture/workflows/*.yaml."""
    items = []
    current = None
    active_list, active_indent = None, 0
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        is_item = stripped.startswith("- ")
        body = stripped[2:].strip() if is_item else stripped
        if is_item and active_list and indent >= active_indent:
            # A list value of the open field: `- path` or `- path: x` (also file/test/target), not a new entry.
            key, sep, rest = body.partition(":")
            if not sep or key.strip().strip("'\"") in LIST_VALUE_KEYS:
                val = _strip_yaml_scalar(rest if sep else body)
                if val and isinstance(current.get(active_list), list):
                    current[active_list].append(val)
                continue
        if is_item and ":" in body and indent <= 4:
            if current:
                items.append(current)
            current = {"line": number}
            active_list = None
        if current is None and not is_item and indent == 0:
            current = {"line": number}
        if current is None:
            continue
        if ":" in body and not body.startswith(("http:", "https:")):
            key, _, rest = body.partition(":")
            key = key.strip().strip("'\"")
            rest = rest.strip()
            if rest.startswith("[") and rest.endswith("]"):
                current[key] = _split_inline_list(rest)
                active_list = None
            elif rest and not rest.startswith(("|", ">", "#")):
                current[key] = _strip_yaml_scalar(rest)
                active_list = None
            else:
                current.setdefault(key, [])
                active_list, active_indent = key, indent
    if current:
        items.append(current)
    return items


def contract_matches(files, target_paths):
    """Return attributed repo-manifest entries matching any path in ``target_paths``."""
    targets = [p for p in target_paths if p]
    if not targets:
        return []
    out = []
    for row in files or ():
        path = row.get("path") or ""
        text = row.get("text")
        if text is None:
            continue
        if INVARIANTS_YAML.match(path) or WORKFLOW_YAML.match(path):
            kind = "invariant_manifest" if INVARIANTS_YAML.match(path) else "workflow_manifest"
            for item in _parse_yaml_blocks(text):
                matched_fields = []
                for field in ("code_paths", "proven_by", "canonical_extension_points", "cross_cutting_layers"):
                    vals = item.get(field)
                    vals = [vals] if isinstance(vals, str) else (vals if isinstance(vals, list) else [])
                    if any(_matches_path(str(v), t) for v in vals for t in targets):
                        matched_fields.append(field)
                scars = item.get("historical_scars") or []
                scar_list = [scars] if isinstance(scars, str) else (scars if isinstance(scars, list) else [])
                if not matched_fields and any(t in str(s) for s in scar_list for t in targets):
                    matched_fields.append("historical_scars")
                if not matched_fields:
                    continue
                out.append({
                    "kind": kind,
                    "manifest": path,
                    "line": item.get("line") or 1,
                    "id": item.get("id") or item.get("name") or posixpath.basename(path),
                    "status": item.get("status"),
                    "severity": item.get("severity"),
                    "statement": item.get("statement") or item.get("rationale"),
                    "owner": item.get("owner"),
                    "matched_fields": matched_fields,
                    "historical_scars": scar_list[:5],
                    "cross_cutting_layers": item.get("cross_cutting_layers") or [],
                    "canonical_extension_points": item.get("canonical_extension_points") or [],
                    "proven_by": item.get("proven_by") or [],
                })
        elif path == "flags.json":
            try:
                body = json.loads(text)
            except (ValueError, TypeError):
                continue
            items = body.items() if isinstance(body, dict) else enumerate(body if isinstance(body, list) else ())
            for name, entry in items:
                if not isinstance(entry, dict):
                    continue
                paths = list(_strings(entry.get("code_paths"))) + list(_strings(entry.get("files"))) + list(_strings(entry.get("path")))
                if any(_matches_path(p, t) for p in paths for t in targets):
                    out.append({
                        "kind": "flag_manifest",
                        "manifest": path,
                        "line": _line(text, str(name)) or 1,
                        "id": str(entry.get("name") or name),
                        "owner": entry.get("owner"),
                        "expires_at": entry.get("expires_at"),
                        "permanent": entry.get("permanent"),
                        "statement": entry.get("justification"),
                        "matched_fields": ["code_paths"],
                    })
    return out


def references(path, text):
    """Literal path references in one manifest or CI file; empty for every other file."""
    name = posixpath.basename(path)
    if name == "package.json":
        reader = package_json
    elif TSCONFIG.match(name):
        reader = tsconfig
    elif name == "Cargo.toml":
        reader = cargo
    elif CI.match(path):
        reader = ci
    elif INVARIANTS_YAML.match(path):
        reader = invariants_yaml
    elif WORKFLOW_YAML.match(path):
        reader = workflow_yaml
    elif path == "flags.json":
        reader = flags_json
    else:
        return []
    seen, out = set(), []
    for line, field, raw, target, strong in reader(path, text or ""):
        if target and target != path and (field, target) not in seen:
            seen.add((field, target))
            strong = strong and not OUTPUT_DIRS & set(target.split("/"))
            out.append({"line": line or 1, "field": field, "text": raw, "target": target, "strong": strong})
    return out
