"""Emit a retcon CuratedCheckpoint v2 document (schemas/curated-checkpoint.v2.json) from graph, Git and history.

Deterministic and unpaged: written straight to stdout so it pipes into `retcon compile`.
"""
import json
import re
from pathlib import Path

from ..graph import queries as graph_queries
from ..graph.queries import impact

SCHEMA_VERSION = 2
HEX_SHA = re.compile(r"^[0-9a-f]{7,40}$")
MAX_PITFALLS, MAX_FILES = 2, 16


def line(text, limit=280):
    return " ".join(str(text or "").split())[:limit]


def repo_info(resolver, root):
    """Optional `repo` provenance; an unborn HEAD omits `head`."""
    git_root = resolver.repo(root)
    if not git_root:
        return None
    info = {"root": git_root}
    head = (resolver.run(git_root, "rev-parse", "--verify", "HEAD") or "").strip().lower()
    if HEX_SHA.fullmatch(head):
        info["head"] = head
    branch = (resolver.run(git_root, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    if branch:
        info["branch"] = branch
    status = resolver.run(git_root, "status", "--porcelain")
    if status is not None:
        info["dirty"] = bool(status.strip())
    return info


def detect_baseline(root):
    """Best-effort test command from root manifests, else None."""
    base = Path(root)
    try:
        test = json.loads((base / "package.json").read_text(encoding="utf-8")).get("scripts", {}).get("test")
        if isinstance(test, str) and test.strip() and "no test specified" not in test:
            return "npm test"
    except (OSError, ValueError, AttributeError):
        pass
    for marker, command in (("Cargo.toml", "cargo test"), ("go.mod", "go test ./..."),
                            ("pyproject.toml", "pytest -q"), ("pytest.ini", "pytest -q")):
        if (base / marker).is_file():
            return command
    return None


def impact_paths(graph, targets):
    """Tests, direct consumers/cross-domain siblings, then 1-hop dependencies of the resolvable targets."""
    resolvable = [t for t in targets if len(graph.resolve(t)) == 1]
    if not resolvable:
        return []
    try:
        rows = impact(graph, resolvable, depth=1)["results"]
    except (ValueError, KeyError):
        return []
    tests = [r["test"].get("path") for r in rows if r.get("kind") == "verification" and isinstance(r.get("test"), dict)]
    consumers = [r.get("path") for r in rows if (r.get("role") == "possible_consumer" and r.get("reach") == "direct")
                 or r.get("kind") == "cross_cutting_sibling"]
    deps = [r.get("path") for r in rows if r.get("role") == "dependency_context"]
    return tests + consumers + deps


def prior_paths(rows):
    """Current names of paths touched by ranked prior-work commits; deleted paths are skipped."""
    for row in rows:
        if row.get("section") != "prior_work":
            continue
        for raw in row.get("paths") or ():
            if " -> gone" not in raw:
                yield raw.split(" -> ")[-1]


def live_files(root, queue):
    base, out = Path(root), []
    for raw in queue:
        path = str(raw or "").strip().removeprefix("./")
        if path and path not in out and (base / path).is_file():
            out.append(path)
            if len(out) >= MAX_FILES:
                break
    return out


def pitfalls(resolver, root, rows, plugin_pitfalls=()):
    """Assistant findings and plugin pitfall hints whose referenced paths still exist and have no commits since."""
    base, out = Path(root), []
    for item in plugin_pitfalls or ():
        if isinstance(item, dict):
            text = line(item.get("text") or item.get("statement"))
            paths = [str(p).strip().removeprefix("./") for p in (item.get("paths") or ())
                     if isinstance(p, str) and p.strip()]
            stamp = item.get("timestamp")
            if not text or len(text) < 10:
                continue
            if paths and stamp:
                if not all((base / p).is_file() for p in paths):
                    continue
                since = resolver.run(root, "log", "--oneline", f"--since={stamp}", "--", *paths)
                if since is None or since.strip():
                    continue
                entry = f"{text} (0 commits on {', '.join(paths[:2])} since {str(stamp)[:10]})"
            else:
                continue
        elif isinstance(item, str) and len(line(item)) >= 10:
            entry = line(item)
        else:
            continue
        if entry not in out:
            out.append(entry)
            if len(out) >= MAX_PITFALLS:
                return out
    for row in rows:
        if (row.get("section") != "lead" or row.get("active_context")
                or "assistant_finding" not in (row.get("kinds") or ())):
            continue
        stamp = row.get("timestamp")
        paths = [p for p in row.get("matched") or () if isinstance(p, str) and ("/" in p or "." in p)]
        if not stamp or not paths or not all((base / p).is_file() for p in paths):
            continue
        since = resolver.run(root, "log", "--oneline", f"--since={stamp}", "--", *paths)
        text = line(row.get("excerpt"))
        if since is None or since.strip() or len(text) < 20:
            continue
        out.append(f"{text} (0 commits on {', '.join(paths[:2])} since {str(stamp)[:10]})")
        if len(out) >= MAX_PITFALLS:
            break
    return out


def closing_anchor(goal, repo, files, baseline, targets, thinking):
    lines = ["Context loaded."]
    if repo:
        lines.append(f"- Branch {repo.get('branch') or '?'} @ {(repo.get('head') or '?')[:10]}"
                     + (" (dirty)" if repo.get("dirty") else ""))
    lines.append(f"- Files read: {', '.join(files) if files else '(none)'}")
    if baseline:
        lines.append(f"- Baseline ran: `{baseline}`")
    focus = f" (starting from {', '.join(targets[:2])})" if targets else ""
    lines += ["", f"Task: {line(goal, 600)}", f"Next: implement{focus}, then verify."]
    anchor = {"say": "\n".join(lines)}
    if thinking != "off":
        anchor["think"] = "Files and workspace state loaded. Ready to implement."
    return anchor


def paths_of(values):
    return list(dict.fromkeys(p.strip().removeprefix("./") for p in values or () if p and p.strip()))


def build(args, store, resolver, history, hints=None):
    """CuratedCheckpoint v2 dict. `history()` returns investigate rows; it may raise ValueError (no usable goal)."""
    goal = " ".join(args.goal or ()).strip()
    if not goal:
        raise ValueError("checkpoint requires GOAL words")
    root = store.root
    targets, write_paths = paths_of(args.path), paths_of(args.write_path)
    rows = []
    if not args.no_sessions:
        try:
            rows = history()
        except ValueError:  # generic goal words or no recordings: graph and targets still apply
            rows = []
    try:
        graph = graph_queries.get_graph(store, args)
    except (ValueError, OSError):
        graph = None
    repo = repo_info(resolver, root)
    hint_files = paths_of((hints or {}).get("files"))
    hint_pitfalls = list((hints or {}).get("verified_pitfalls") or ())
    files = live_files(root, [*targets, *(impact_paths(graph, targets) if graph and targets else ()),
                              *hint_files, *prior_paths(rows)])
    baseline = None if args.no_baseline else (args.baseline or detect_baseline(root))
    thinking = args.thinking
    task = {"goal": goal, **({"targets": targets} if targets else {}),
            **({"write_paths": write_paths} if write_paths else {})}
    doc = {"schema_version": SCHEMA_VERSION, **({"repo": repo} if repo else {}), "task": task,
           "recommended_thinking": thinking, "files": files}
    if baseline:
        doc["baseline_cmd"] = baseline
    if args.include_pitfalls and repo and (found := pitfalls(resolver, repo["root"], rows, hint_pitfalls)):
        doc["verified_pitfalls"] = found
    if thinking != "off":
        doc["orient_think"] = "Checking git state and reading relevant files."
    doc["closing_anchor"] = closing_anchor(goal, repo, files, baseline, targets, thinking)
    options = {**({"maxReadBytes": args.max_read_bytes} if args.max_read_bytes else {}),
               **({"prompt_style": args.prompt_style} if args.prompt_style else {})}
    if options:
        doc["options"] = options
    return doc
