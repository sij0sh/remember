"""GraphProvider backed by an external indexer command (CodeGraph, codebase-memory-mcp, SCIP wrappers...).

remember still captures the tree (ignore rules, caps, digests) and owns the cache. The command
runs with cwd=root, reads one JSON request on stdin and prints {nodes, edges, gaps, coverage[, producer]}:

  request: {"schema_version": 1, "root": ABS, "files": [{"path", "digest", "state", "size"}],
            "inventory": {"complete", "stable"}, "git": {"available", "head"}}

Failure is strict: non-zero exit, timeout, bad JSON or an invalid snapshot raises ValueError
(exit 2). There is no silent fallback to the built-in producer.
"""
import hashlib
import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

from ..core.budget import timeout
from .protocol import PRODUCED_KEYS, SNAPSHOT_SCHEMA
from .store import Store

REQUEST_SCHEMA = 1
TIMEOUT_SECONDS = 30
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
ENV_COMMAND, ENV_ID = "REMEMBER_GRAPH_CMD", "REMEMBER_GRAPH_ID"


def parse_command(command):
    argv = shlex.split(command) if isinstance(command, str) else list(command or ())
    if not argv:
        raise ValueError("--graph-cmd is empty")
    return argv


def _file_digest(token, cwd):
    """sha256 of an argv token naming a file (script or binary), so edits invalidate cached snapshots."""
    path = Path(token).expanduser()
    if not path.is_absolute():
        path = Path(cwd, path) if (Path(cwd) / path).is_file() else Path(shutil.which(token) or token)
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    except OSError:
        return None


class SubprocessGraphProvider(Store):
    name = "external"

    def __init__(self, root, cache=None, command=(), provider_id=None, seconds=TIMEOUT_SECONDS):
        self.command = parse_command(command)
        self.provider_id = provider_id
        super().__init__(root, cache)
        self.seconds = seconds
        self._identity = None

    def workspace(self, root):
        return [root, self.name, self.command, self.provider_id]

    def identity(self):
        if self._identity is None:
            files = {token: digest for token in self.command
                     if (digest := _file_digest(token, self.root)) is not None}
            self._identity = {"schema": SNAPSHOT_SCHEMA, "provider": "external", "command": self.command,
                              "id": self.provider_id, "files": files}
        return self._identity

    def request(self, source):
        return {"schema_version": REQUEST_SCHEMA, "root": source["root"],
                "files": [{k: f.get(k) for k in ("path", "digest", "state", "size")} for f in source["files"]],
                "inventory": {k: source["inventory"][k] for k in ("complete", "stable")},
                "git": {k: source["git"][k] for k in ("available", "head")}}

    def build(self, source):
        label = shlex.join(self.command)
        try:
            proc = subprocess.run(self.command, cwd=self.root, input=json.dumps(self.request(source)).encode(),
                                  capture_output=True, timeout=timeout(self.seconds))
        except subprocess.TimeoutExpired:
            raise ValueError(f"--graph-cmd timed out after {self.seconds}s: {label}") from None
        except OSError as error:
            raise ValueError(f"--graph-cmd could not start ({error.strerror or error}): {label}") from None
        if proc.returncode != 0:
            tail = proc.stderr.decode("utf-8", "replace").strip()[-500:]
            raise ValueError(f"--graph-cmd exited {proc.returncode}: {label}" + (f": {tail}" if tail else ""))
        if len(proc.stdout) > MAX_OUTPUT_BYTES:
            raise ValueError(f"--graph-cmd output exceeds {MAX_OUTPUT_BYTES} bytes")
        try:
            body = json.loads(proc.stdout)
        except ValueError as error:
            raise ValueError(f"--graph-cmd printed invalid JSON ({error}): {label}") from None
        if not isinstance(body, dict):
            raise ValueError("--graph-cmd must print a JSON object")
        missing = [k for k in PRODUCED_KEYS if k not in body]
        if missing:
            raise ValueError(f"--graph-cmd output missing keys: {', '.join(missing)}")
        coverage = body["coverage"]
        if isinstance(coverage, dict) and "producer" in body:
            coverage = {**coverage, "producer": body["producer"]}
        return {"nodes": body["nodes"], "edges": body["edges"], "gaps": body["gaps"], "coverage": coverage}


def from_environment():
    """(command, provider id) configured through the environment, or (None, None)."""
    return os.environ.get(ENV_COMMAND) or None, os.environ.get(ENV_ID) or None
