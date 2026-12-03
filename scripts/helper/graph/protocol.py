"""Contract between remember's query/ops layers and any source-graph producer.

A provider owns one repository root and a snapshot cache. `snapshot()` captures the live tree
(remember always captures: ignore rules, byte caps and digests stay here) and returns a
`GraphSnapshot` body: {schema, source, producer, nodes, edges, gaps, coverage}.
"""
from typing import Any, Protocol, runtime_checkable

SNAPSHOT_SCHEMA = 1
REQUIRED_TOP_KEYS = ("schema", "source", "producer", "nodes", "edges", "gaps", "coverage")
# What a producer builds from a capture; remember adds schema, source and producer.
PRODUCED_KEYS = ("nodes", "edges", "gaps", "coverage")
NODE_KINDS = frozenset({"directory", "file", "symbol", "external"})
PREDICATES = {
    "CONTAINS": "Directory/file containment; never an impact propagation edge.",
    "DECLARES": "Source file declares a symbol.",
    "IMPORTS": "Literal import mapped by the documented resolver rule; not a call.",
    "CALLS_STATIC": "Python, TS/JS or Rust call (or construction) with one supported binding; not observed execution.",
    "TESTS": "Test file imports an implementation file; association, not assertion coverage.",
    "REFERENCES": "Manifest or CI file names this path (package.json, tsconfig, Cargo.toml, workflow); not an import.",
}
DEPENDENCIES = ("IMPORTS", "CALLS_STATIC")


@runtime_checkable
class GraphProvider(Protocol):
    """Produces or loads a validated GraphSnapshot body for one repository root."""

    name: str
    root: str  # resolved repository root
    path: Any  # per-workspace cache directory (pathlib.Path)

    def snapshot(self, **limits) -> tuple[str, dict[str, Any]]:
        """Capture (or reuse cached) snapshot; returns (snapshot_id, hydrated_body).
        limits: max_files, max_file_bytes, max_total_bytes, exclude."""
        ...

    def load(self, key: str) -> dict[str, Any]:
        """Load a previously pinned snapshot ID and hydrate verified live file text."""
        ...

    def freshness(self, body: dict[str, Any]) -> dict[str, Any]:
        """Report whether the live workspace changed relative to `body`."""
        ...


def validate_snapshot_body(body: Any) -> dict[str, Any]:
    """Fail fast when a built-in or external provider emits a malformed snapshot."""
    if not isinstance(body, dict):
        raise ValueError("GraphSnapshot body must be a JSON object")
    missing = [k for k in REQUIRED_TOP_KEYS if k not in body]
    if missing:
        raise ValueError(f"GraphSnapshot missing keys: {', '.join(missing)}")
    if body["schema"] != SNAPSHOT_SCHEMA:
        raise ValueError(f"Unsupported GraphSnapshot schema {body['schema']!r}; expected {SNAPSHOT_SCHEMA}")
    for key in ("nodes", "edges", "gaps"):
        if not isinstance(body[key], list):
            raise ValueError(f"GraphSnapshot.{key} must be a list")
    if not isinstance(body["coverage"], dict):
        raise ValueError("GraphSnapshot.coverage must be an object")
    src = body["source"]
    if not isinstance(src, dict) or not isinstance(src.get("files"), list):
        raise ValueError("GraphSnapshot.source.files must be a list")
    ids = set()
    for idx, node in enumerate(body["nodes"]):
        if (not isinstance(node, dict) or node.get("kind") not in NODE_KINDS or not isinstance(node.get("id"), str)
                or not node["id"] or "key" not in node):
            raise ValueError(f"GraphSnapshot.nodes[{idx}] needs string id, key and kind in {sorted(NODE_KINDS)}")
        if node["kind"] in ("file", "directory", "symbol") and not isinstance(node.get("path"), str):
            raise ValueError(f"GraphSnapshot.nodes[{idx}] ({node['kind']}) needs a path")
        if node["kind"] == "symbol" and not isinstance(node.get("qualname"), str):
            raise ValueError(f"GraphSnapshot.nodes[{idx}] (symbol) needs a qualname")
        ids.add(node["id"])
    for idx, edge in enumerate(body["edges"]):
        if (not isinstance(edge, dict) or edge.get("predicate") not in PREDICATES
                or not edge.get("id") or not edge.get("source") or not edge.get("target")):
            raise ValueError(f"GraphSnapshot.edges[{idx}] needs id, source, target and predicate in {sorted(PREDICATES)}")
        if edge["source"] not in ids or edge["target"] not in ids:
            raise ValueError(f"GraphSnapshot.edges[{idx}] references an unknown node")
    for idx, gap in enumerate(body["gaps"]):
        if not isinstance(gap, dict) or not gap.get("area") or not gap.get("reason"):
            raise ValueError(f"GraphSnapshot.gaps[{idx}] needs area and reason")
    return body
