"""Read-through curation: opt-in trigger gates, one atomic cooldown lock, a stdlib detached spawn.

The foreground request never waits on a curator and never writes into the analyzed repository:
the packet, the lock and the log live under the cache store path (D168, D169). A disabled config,
the recursion guard or a missing trigger all return without spawning anything.
"""
import atexit
import json
import os
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from . import discovery
from .graph_store import digest

PACKET_SCHEMA = "remember_curate_packet/v1"
# The curator reads a bounded brief, never the whole archive.
MAX_PACKET_BYTES = 32 * 1024
MAX_LEADS, MAX_ENTRIES = 20, 40
# One uncurated signal is a lead; two are a cluster worth a curator run (D168).
CLUSTER = 2
OPERATIONS = ("investigate", "inspect")
DEFAULTS = {"enabled": False, "model": "commandcode/deepseek/deepseek-v4.1-flash", "thinking": "low",
            "command": None, "cooldown_seconds": 1800, "timeout_seconds": 60}
STALE = ("drifted", "stale")
TRIGGERS = ("stale_hit", "uncurated_signal_cluster")
# Detached children are polled here so a finished process is reaped, never garbage-collected mid-run.
RUNNING = []


def _reap():
    RUNNING[:] = [process for process in RUNNING if process.poll() is None]


atexit.register(_reap)


def settings():
    """The `journal` block of settings.json with defaults filled; a broken block falls back, never raises."""
    cfg = dict(DEFAULTS)
    path = discovery.SETTINGS
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        data = {}
    block = data.get("journal") if isinstance(data, dict) else None
    if isinstance(block, dict):
        for key, default in DEFAULTS.items():
            value = block.get(key)
            if value is None:
                continue
            cfg[key] = value
    for key in ("cooldown_seconds", "timeout_seconds"):
        try:
            cfg[key] = max(1, int(cfg[key]))
        except (TypeError, ValueError):
            cfg[key] = DEFAULTS[key]
    command = cfg.get("command")
    if isinstance(command, str):
        command = shlex.split(command)
    cfg["command"] = [str(item) for item in command] if isinstance(command, (list, tuple)) and command else None
    cfg["thinking"] = str(cfg["thinking"])
    cfg["model"] = str(cfg["model"])
    return cfg


def config():
    """One merged configuration: settings.json, then environment overrides (D158)."""
    cfg = settings()
    flag = os.environ.get("REMEMBER_CURATE")
    if flag is not None:
        cfg["enabled"] = flag.strip().lower() not in ("", "0", "false", "no", "off")
    for key, name in (("model", "REMEMBER_CURATOR_MODEL"), ("thinking", "REMEMBER_CURATOR_THINKING")):
        if os.environ.get(name):
            cfg[key] = os.environ[name]
    for key, name in (("cooldown_seconds", "REMEMBER_CURATOR_COOLDOWN"), ("timeout_seconds", "REMEMBER_CURATOR_TIMEOUT")):
        if os.environ.get(name):
            try:
                cfg[key] = max(1, int(os.environ[name]))
            except ValueError:
                pass
    if os.environ.get("REMEMBER_CURATOR_CMD"):
        command = shlex.split(os.environ["REMEMBER_CURATOR_CMD"])
        cfg["command"] = command or None
    return cfg


def command(cfg):
    """The curator command: explicit override first, else the Node runner shipped beside this skill."""
    if cfg.get("command"):
        return list(cfg["command"])
    return ["node", str(Path(__file__).resolve().parents[1] / "curate.mjs")]


def blockers(operation, layers, cfg=None, env=None):
    """Why this invocation must not curate at all: recursion guard, opt-in, operation, layer choice."""
    env = os.environ if env is None else env
    cfg = config() if cfg is None else cfg
    reasons = []
    if str(env.get("REMEMBER_NO_CURATE") or "") == "1":
        reasons.append("recursion_guard")
    if not cfg.get("enabled"):
        reasons.append("disabled")
    if operation not in OPERATIONS:
        reasons.append("operation_not_view")
    if tuple(layers) == ("raw",):
        reasons.append("raw_only")
    return reasons


def evaluate(operation, layers, notes=(), assets=(), leads=(), cfg=None, env=None):
    """The two in-memory gates plus the blockers; pure, so a test can call it directly (D168)."""
    reasons = blockers(operation, layers, cfg, env)
    triggers = []
    if "notes" in layers or "assets" in layers:
        live = [row for row in (*notes, *assets) if row.get("lifecycle") == "active"]
        if any(row.get("freshness") in STALE for row in live):
            triggers.append("stale_hit")
        cited = {str(value) for row in live for value in row.get("source_cites") or ()}
        cluster = [lead for lead in leads
                   if lead.get("evidence") != "curated_note"
                   and {"pitfall", "decision"} & set(lead.get("categories") or ())
                   and str(lead.get("ref")) not in cited]
        if len(cluster) >= CLUSTER:
            triggers.append("uncurated_signal_cluster")
    return {"eligible": not reasons and bool(triggers), "reasons": reasons, "triggers": triggers}


def lock_path(store, target_key, head):
    """One lock per (target, HEAD) inside the cache workspace, never in the repository (D168)."""
    return Path(store.path) / f"curate-lock-{digest([str(target_key), str(head or '')])[:16]}.json"


def cooling(store, target_key, head, cfg, now=None):
    """True when this (target, HEAD) was claimed inside the cooldown window."""
    path = lock_path(store, target_key, head)
    try:
        stamp = float(json.loads(path.read_text(encoding="utf-8")).get("at"))
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    now = time.time() if now is None else now
    return 0 <= now - stamp < int(cfg["cooldown_seconds"])


def claim(store, target_key, head, cfg):
    """Take the cooldown lock atomically before any spawn; False when another run already holds it."""
    path = lock_path(store, target_key, head)
    if cooling(store, target_key, head, cfg):
        return False
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="curate-lock-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"at": time.time(), "target": str(target_key), "head": str(head or "")}, stream)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return True


def session_dir(repo, env=None):
    """Curator sessions beside the Pi archive, never among coding sessions (D159)."""
    env = os.environ if env is None else env
    if env.get("PI_CODING_AGENT_SESSION_DIR"):
        return env["PI_CODING_AGENT_SESSION_DIR"]
    try:
        roots = discovery.default_recordings().get("pi") or []
    except (ValueError, OSError):
        return None
    if not roots:
        return None
    slug = "--" + str(Path(repo)).strip(os.sep).replace(os.sep, "-").replace(":", "-") + "--"
    return str(Path(roots[0]) / "_journal" / slug)


def _note(row):
    return {key: row.get(key) for key in ("cite", "kind", "title", "summary", "rule", "proof", "trap",
                                          "freshness", "lifecycle", "bound_paths", "source_cites")}


def _asset(row):
    return {key: row.get(key) for key in ("cite", "kind", "name", "trigger_when", "summary", "entrypoint",
                                          "freshness", "lifecycle", "bound_paths", "source_cites")}


def _lead(row):
    return {key: row.get(key) for key in ("ref", "categories", "kinds", "excerpt", "evidence", "freshness",
                                          "match_bases", "timestamp")}


def packet(operation, layers, goal="", paths=(), errors=(), head=None, notes=(), assets=(), leads=()):
    """The bounded brief a curator receives; evidence only, and never over the byte cap."""
    body = {"schema": PACKET_SCHEMA, "operation": operation, "layers": list(layers), "goal": goal,
            "paths": [str(item) for item in paths], "errors": [str(item) for item in errors],
            "head_sha": head,
            "notes": [_note(row) for row in notes if row.get("lifecycle") == "active"][:MAX_ENTRIES],
            "assets": [_asset(row) for row in assets if row.get("lifecycle") == "active"][:MAX_ENTRIES],
            "leads": [_lead(row) for row in leads][:MAX_LEADS]}
    text = json.dumps(body, ensure_ascii=True, separators=(",", ":"))
    while len(text.encode("utf-8")) > MAX_PACKET_BYTES:
        if body["leads"]:
            body["leads"].pop()
        elif body["notes"]:
            body["notes"].pop()
        elif body["assets"]:
            body["assets"].pop()
        elif body["errors"]:
            body["errors"].pop()
        else:
            body["goal"] = str(body["goal"])[:200]
            break
        text = json.dumps(body, ensure_ascii=True, separators=(",", ":"))
    return text


def spawn(store, repo, argv, packet_path, cfg, env=None):
    """Detached, silent and non-blocking: the caller finishes before the curator starts work (D169)."""
    env_map = dict(os.environ if env is None else env)
    child = {"REMEMBER_NO_CURATE": "1"}
    where = session_dir(repo, env_map)
    if where:
        child["PI_CODING_AGENT_SESSION_DIR"] = where
    log = Path(store.path) / "curate.log"
    log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    kwargs = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} \
        if os.name == "nt" else {"start_new_session": True}
    with open(log, "ab") as stream:
        _reap()
        process = subprocess.Popen([*argv, "--repo", str(repo), "--packet", str(packet_path),
                                    "--model", cfg["model"], "--thinking", cfg["thinking"],
                                    "--timeout", str(cfg["timeout_seconds"])],
                                   stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                   env={**env_map, **child}, close_fds=True, cwd=str(repo), **kwargs)
    RUNNING.append(process)
    return process.pid


def maybe_spawn(store, operation, layers, cfg=None, env=None, goal="", paths=(), errors=(), head=None,
                notes=(), assets=(), leads=()):
    """Evaluate, claim the cooldown lock, write one packet, spawn detached. Never raises, never waits."""
    cfg = config() if cfg is None else cfg
    env_map = dict(os.environ if env is None else env)
    verdict = evaluate(operation, layers, notes, assets, leads, cfg, env_map)
    decision = {"eligible": verdict["eligible"], "triggers": verdict["triggers"], "reasons": verdict["reasons"]}
    if not verdict["eligible"]:
        return decision
    target = goal or ",".join(str(item) for item in paths) or operation
    if not claim(store, target, head, cfg):
        return {**decision, "eligible": False, "reasons": [*decision["reasons"], "cooldown"]}
    text = packet(operation, layers, goal, paths, errors, head, notes, assets, leads)
    fd, name = tempfile.mkstemp(dir=Path(store.path), prefix="curate-packet-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        pid = spawn(store, store.root, command(cfg), name, cfg, env_map)
    except OSError as error:
        # A missing Node or a vanished packet must not change the foreground answer.
        if os.path.exists(name):
            os.unlink(name)
        return {**decision, "eligible": False, "reasons": [*decision["reasons"], f"spawn_failed: {error}"]}
    return {**decision, "spawned": pid, "packet": name,
            "session_dir": session_dir(store.root, env_map)}
