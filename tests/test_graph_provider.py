"""GraphProvider seam: an external --graph-cmd indexer is interchangeable with the built-in producer."""
import json
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from support import ROOT, invoke
from helper.graph.builtin import BuiltinGraphProvider
from helper.graph.external import SubprocessGraphProvider
from helper.graph.protocol import GraphProvider, validate_snapshot_body
from helper.graph.resolve import resolve_provider

# Rebuilds the capture from the request + live files and runs the built-in producer:
# output must be indistinguishable from --graph-cmd-less runs.
MIRROR = textwrap.dedent("""
    import hashlib, json, sys
    from pathlib import Path
    sys.path.insert(0, sys.argv[1])
    from helper.graph.build import build
    req = json.load(sys.stdin)
    files = []
    for row in req["files"]:
        row = dict(row, text=None)
        if row["state"] == "read":
            data = Path(row["path"]).read_bytes()
            assert hashlib.sha256(data).hexdigest() == row["digest"]
            row["text"] = data.decode("utf-8")
        files.append(row)
    source = {"root": req["root"], "files": files, "inventory": req["inventory"], "git": req["git"]}
    out = build(source)
    out["producer"] = {"name": "mirror", "version": "1"}
    json.dump(out, sys.stdout)
""")

# File/directory nodes only; honestly reports what it cannot derive.
MINIMAL = textwrap.dedent("""
    import json, sys
    req = json.load(sys.stdin)
    root = {"id": "dir:.", "kind": "directory", "key": ".", "path": ".", "name": "."}
    nodes, edges = [root], []
    for row in req["files"]:
        ident = "file:" + row["path"]
        nodes.append({"id": ident, "kind": "file", "key": row["path"], "path": row["path"],
                      "name": row["path"].rsplit("/", 1)[-1], "is_test": "test" in row["path"],
                      "state": row["state"], "digest": row["digest"]})
        edges.append({"id": "edge:" + row["path"], "source": "dir:.", "predicate": "CONTAINS", "target": ident,
                      "rule": "inventory", "resolution": "resolved", "evidence": None})
    gaps = [{"area": "parser", "reason": "parser_unavailable", "path": None, "language": "all"}]
    json.dump({"nodes": nodes, "edges": edges, "gaps": gaps,
               "coverage": {"limitations": ["no IMPORTS, CALLS_STATIC or TESTS edges"]}}, sys.stdout)
""")

BROKEN = {
    "exit": "import sys; sys.stderr.write('index failed'); sys.exit(3)",
    "json": "print('not json')",
    "keys": "import json; json.dump({'nodes': [], 'edges': []}, open(1, 'w'))",
    "predicate": ("import json; json.dump({'nodes': [{'id': 'a', 'kind': 'file', 'key': 'a', 'path': 'a'}],"
                  " 'edges': [{'id': 'e', 'source': 'a', 'target': 'a', 'predicate': 'USES'}], 'gaps': [],"
                  " 'coverage': {}}, open(1, 'w'))"),
    "dangling": ("import json; json.dump({'nodes': [{'id': 'a', 'kind': 'file', 'key': 'a', 'path': 'a'}],"
                 " 'edges': [{'id': 'e', 'source': 'a', 'target': 'b', 'predicate': 'IMPORTS'}], 'gaps': [],"
                 " 'coverage': {}}, open(1, 'w'))"),
}
EXPECTED = {"exit": "exited 3", "json": "invalid JSON", "keys": "missing keys: gaps, coverage",
            "predicate": "predicate", "dangling": "unknown node"}
SNAPSHOT = re.compile(r"snapshot:[0-9a-f]{64}")


class ExternalProviderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo, self.cache, self.tools = self.home / "repo", self.home / "cache", self.home / "tools"
        self.tools.mkdir()
        files = {"package.json": json.dumps({"scripts": {"test": "node --test"}}),
                 "src/core.py": "def compute(x):\n    return x + 1\n",
                 "src/api.py": "from src.core import compute\n\ndef run():\n    return compute(1)\n",
                 "src/big.py": "".join(f"def f{i}(x):\n    return x + {i}\n" for i in range(40)),
                 "tests/test_core.py": "from src.core import compute\n\nassert compute(1) == 2\n"}
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text, encoding="utf-8")
        for args in (("init", "-q"), ("add", "."), ("commit", "-qm", "initial")):
            subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=T", "-c", "user.email=t@example.com",
                            *args], check=True)

    def tool(self, name, code, *extra):
        path = self.tools / f"idx_{name}.py"
        path.write_text(code, encoding="utf-8")
        return " ".join([sys.executable, str(path), *extra])

    def run_cli(self, *args, graph_cmd=None, code=0):
        argv = [*args, "--repo", self.repo, "--cache", self.cache]
        if graph_cmd:
            argv += ["--graph-cmd", graph_cmd]
        proc = invoke(argv, env={"REMEMBER_GRAPH_CMD": None})
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc

    def normalized(self, proc):
        text = SNAPSHOT.sub("snapshot:X", proc.stdout)
        text = text.replace('"producer":{"name":"mirror","version":"1"},', "")
        return re.sub(r"\b\d+[smhd] ", "N ", text)  # relative commit ages in the map primer

    def test_providers_satisfy_protocol(self):
        self.assertIsInstance(BuiltinGraphProvider(self.repo, self.cache), GraphProvider)
        external = resolve_provider(self.repo, self.cache, "indexer --flag")
        self.assertIsInstance(external, SubprocessGraphProvider)
        self.assertIsInstance(external, GraphProvider)
        self.assertEqual(external.command, ["indexer", "--flag"])

    def test_mirror_indexer_matches_builtin(self):
        mirror = self.tool("mirror", MIRROR, str(ROOT / "scripts"))
        cases = [("map",), ("map", "--format", "json"), ("find", "compute"),
                 ("inspect", "src/core.py", "--no-sessions"),
                 ("query", "SELECT kind, path, name FROM nodes ORDER BY id"),
                 ("query", "SELECT predicate, COUNT(*) AS n FROM edges GROUP BY predicate ORDER BY predicate"),
                 ("query", "--preset", "untested_hotspots"),
                 ("checkpoint", "Update", "compute", "--path", "src/core.py", "--no-sessions")]
        for case in cases:
            with self.subTest(case=case):
                builtin = self.normalized(self.run_cli(*case))
                external = self.normalized(self.run_cli(*case, graph_cmd=mirror))
                self.assertEqual(external, builtin)

    def test_external_snapshot_is_cached_and_pinnable(self):
        counter = self.home / "calls"
        mirror = self.tool("counting", f"open({str(counter)!r}, 'a').write('x')\n" + MIRROR, str(ROOT / "scripts"))
        provider = resolve_provider(self.repo, self.cache, mirror)
        key, body = provider.snapshot()
        again, _ = provider.snapshot()
        self.assertEqual(key, again)
        self.assertEqual(counter.read_text(), "x")
        self.assertEqual(body["producer"]["provider"], "external")
        self.assertEqual(body["coverage"]["producer"], {"name": "mirror", "version": "1"})
        validate_snapshot_body(provider.load(key))
        self.assertEqual(provider.freshness(body)["state"], "unchanged_in_scope")
        builtin_key, _ = BuiltinGraphProvider(self.repo, self.cache).snapshot()
        self.assertNotEqual(builtin_key, key)
        # A pinned external snapshot is served without re-running the indexer.
        doc = self.run_cli("map", "--format", "json", "--snapshot", key, graph_cmd=mirror).stdout
        self.assertIn(key, doc)
        self.assertEqual(counter.read_text(), "x")

    def test_environment_selects_external_provider(self):
        minimal = self.tool("minimal", MINIMAL)
        proc = invoke(["query", "SELECT COUNT(*) AS n FROM edges WHERE predicate = 'IMPORTS'",
                       "--repo", self.repo, "--cache", self.cache], env={"REMEMBER_GRAPH_CMD": minimal})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.json()["results"], [{"n": 0}])

    def test_minimal_indexer_degrades_honestly(self):
        minimal = self.tool("minimal", MINIMAL)
        nodes = json.loads(self.run_cli("query", "SELECT kind, COUNT(*) AS n FROM nodes GROUP BY kind ORDER BY kind",
                                        graph_cmd=minimal).stdout)["results"]
        self.assertEqual(nodes, [{"kind": "directory", "n": 1}, {"kind": "file", "n": 5}])
        gaps = json.loads(self.run_cli("query", "SELECT area, reason FROM gaps", graph_cmd=minimal).stdout)["results"]
        self.assertEqual(gaps, [{"area": "parser", "reason": "parser_unavailable"}])
        found = json.loads(self.run_cli("find", "compute", graph_cmd=minimal).stdout)
        self.assertEqual(found["gaps"]["incomplete"], 1)  # the parser gap marks find incomplete
        self.run_cli("map", graph_cmd=minimal)

    def test_broken_indexers_fail_with_exit_2(self):
        for name, code in BROKEN.items():
            with self.subTest(name=name):
                proc = self.run_cli("map", "--format", "json", graph_cmd=self.tool(name, code), code=2)
                self.assertIn(EXPECTED[name], proc.stdout + proc.stderr)
        proc = self.run_cli("map", graph_cmd=str(self.home / "missing-indexer"), code=2)
        self.assertIn("could not start", proc.stdout + proc.stderr)

    def test_failure_never_falls_back_to_builtin(self):
        provider = SubprocessGraphProvider(self.repo, self.cache, [sys.executable, "-c", "import sys; sys.exit(1)"])
        with self.assertRaises(ValueError):
            provider.snapshot()
        self.assertFalse(any(self.cache.rglob("snapshot-*.json")))


if __name__ == "__main__":
    unittest.main()
