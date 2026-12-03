"""The built-in producer: tree-sitter / Python-ast syntax, import resolution and static calls."""
import hashlib
import importlib.metadata
import platform
from pathlib import Path

from .build import build
from .store import SCHEMA, Store

# Every module whose code changes the built graph; a change invalidates cached snapshots.
PRODUCER_SOURCES = ("build.py", "store.py", "symbols.py", "classify.py", "protocol.py", "code_symbols.py",
                    "import_targets.py", "syntax_calls.py", "manifest_refs.py", "python_roots.py")
PACKAGES = ("tree-sitter", "tree-sitter-bash", "tree-sitter-go", "tree-sitter-javascript",
            "tree-sitter-rust", "tree-sitter-typescript")


def producer_identity():
    base = Path(__file__).parent
    sources = {name: hashlib.sha256((base / name).read_bytes()).hexdigest()
               for name in PRODUCER_SOURCES if (base / name).is_file()}
    packages = {}
    for name in PACKAGES:
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = None
    return {"schema": SCHEMA, "provider": "builtin", "python": platform.python_version(), "sources": sources,
            "packages": packages}


class BuiltinGraphProvider(Store):
    name = "builtin"

    def identity(self):
        return producer_identity()

    def build(self, source):
        return build(source)
