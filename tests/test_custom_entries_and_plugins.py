"""Tests for schema-agnostic custom_entries ingestion and lazy Fact-Plugin protocol."""
import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from support import invoke


SAMPLE_PLUGIN = textwrap.dedent("""
    import json, os, sys
    sentinel = os.environ.get("PLUGIN_SENTINEL")
    if sentinel:
        with open(sentinel, "a", encoding="utf-8") as fh:
            fh.write("spawned\\n")
    req = json.load(sys.stdin)
    rows = []
    leads = []
    hint_files = []
    hint_pitfalls = []
    for entry in req.get("entries", []):
        payload = entry.get("payload") or {}
        for item in payload.get("items", []):
            rows.append({
                "id": item["id"],
                "kind": item["kind"],
                "status": item["status"],
                "text": item["text"],
                "paths": item.get("paths", []),
                "cite": entry.get("cite"),
            })
            leads.append({
                "category": item["kind"],
                "status": item["status"],
                "text": item["text"],
                "paths": item.get("paths", []),
                "cite": entry.get("cite"),
                "timestamp": entry.get("timestamp"),
            })
            if item["kind"] == "pitfall" and item["status"] == "active":
                hint_pitfalls.append({
                    "text": item["text"],
                    "paths": item.get("paths", []),
                    "timestamp": entry.get("timestamp"),
                })
        hint_files.extend(payload.get("files", []))
    json.dump({
        "schema_version": 1,
        "tables": {
            "ext_items": {
                "columns": {"id": "TEXT", "kind": "TEXT", "status": "TEXT", "text": "TEXT", "paths": "JSON", "cite": "TEXT"},
                "rows": rows,
            }
        },
        "leads": leads,
        "checkpoint_hints": {
            "files": hint_files,
            "verified_pitfalls": hint_pitfalls,
            "topics": ["ext-topic"],
        },
    }, sys.stdout)
""")


def _git(repo, *args, env=None):
    import os
    merged = {**os.environ, **(env or {})}
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=merged)


def _write_pi_session(path, cwd, records):
    header = {
        "type": "session",
        "version": 3,
        "id": path.stem,
        "timestamp": "2026-12-01T10:00:00Z",
        "cwd": str(cwd),
    }
    lines = [json.dumps(header)] + [json.dumps(r) for r in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class CustomEntriesAndPluginsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo = self.home / "repo"
        self.cache = self.home / "cache"
        self.sessions = self.home / "sessions"
        self.repo.mkdir()
        self.sessions.mkdir()
        (self.repo / "src").mkdir()
        (self.repo / "src" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
        (self.repo / "src" / "helper.py").write_text("def assist():\n    return 2\n", encoding="utf-8")
        _git(self.repo, "init")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "initial commit",
             env={"GIT_AUTHOR_DATE": "2026-11-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-11-01T00:00:00Z"})

        self.plugin_script = self.home / "sample_plugin.py"
        self.plugin_script.write_text(SAMPLE_PLUGIN, encoding="utf-8")
        self.plugin_descriptor = json.dumps({
            "name": "sample-ext",
            "custom_types": ["sample.ext.v1"],
            "command": [sys.executable, str(self.plugin_script)],
            "tables": ["ext_items"],
        })

        self.session_with_custom = self.sessions / "s1.jsonl"
        _write_pi_session(self.session_with_custom, self.repo, [
            {
                "type": "message",
                "id": "m1",
                "parentId": None,
                "timestamp": "2026-12-01T10:00:01Z",
                "message": {"role": "user", "content": [{"type": "text", "text": "Fix app runner"}]},
            },
            {
                "type": "custom",
                "id": "c1",
                "parentId": "m1",
                "timestamp": "2026-12-01T10:05:00Z",
                "customType": "sample.ext.v1",
                "data": {
                    "items": [
                        {
                            "id": "D1",
                            "kind": "decision",
                            "status": "superseded",
                            "text": "Old JSON store",
                            "paths": ["src/app.py"],
                        },
                        {
                            "id": "D2",
                            "kind": "decision",
                            "status": "active",
                            "text": "Use in-memory SQLite for runner",
                            "paths": ["src/app.py"],
                        },
                        {
                            "id": "P1",
                            "kind": "pitfall",
                            "status": "active",
                            "text": "Never mutate shared dict in src/app.py",
                            "paths": ["src/app.py"],
                        },
                    ],
                    "files": ["src/helper.py"],
                },
            },
        ])

        self.session_without_custom = self.sessions / "s2.jsonl"
        _write_pi_session(self.session_without_custom, self.repo, [
            {
                "type": "message",
                "id": "m1",
                "parentId": None,
                "timestamp": "2026-12-01T11:00:01Z",
                "message": {"role": "user", "content": [{"type": "text", "text": "Inspect app"}]},
            },
        ])

    def _base(self, session_file):
        return ["--repo", str(self.repo), "--cache", str(self.cache), "--recordings", str(session_file)]

    def test_custom_entries_table_without_any_plugin(self):
        """Removability gate: core captures custom_entries opaquely with zero plugins configured."""
        res = invoke([
            "query",
            "SELECT custom_type, entry_id, json_extract(payload, '$.files[0]') AS f0 FROM custom_entries",
            *self._base(self.session_with_custom),
        ])
        doc = res.json()
        self.assertEqual(res.returncode, 0, doc)
        self.assertEqual(len(doc["results"]), 1)
        row = doc["results"][0]
        self.assertEqual(row["custom_type"], "sample.ext.v1")
        self.assertEqual(row["entry_id"], "c1")
        self.assertEqual(row["f0"], "src/helper.py")

    def test_lazy_activation_never_spawns_when_unmatched(self):
        """Plugin subprocess must NOT start if no matching custom_type exists in recordings."""
        sentinel = self.home / "spawned.txt"
        env = {"PLUGIN_SENTINEL": str(sentinel)}
        res = invoke([
            "investigate", "runner",
            *self._base(self.session_without_custom),
            "--plugin", self.plugin_descriptor,
        ], env=env)
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertFalse(sentinel.exists(), "Plugin should not spawn when no matching custom_entries exist")

        res2 = invoke([
            "query", "SELECT COUNT(*) AS n FROM sessions",
            *self._base(self.session_with_custom),
            "--plugin", self.plugin_descriptor,
        ], env=env)
        self.assertEqual(res2.returncode, 0, res2.stdout)
        self.assertFalse(sentinel.exists(), "Plugin should not spawn when SQL does not reference its tables")

    def test_describe_and_query_plugin_table(self):
        res = invoke(["describe", "ext_items", "--plugin", self.plugin_descriptor])
        desc = res.json()
        self.assertEqual(res.returncode, 0, desc)
        self.assertEqual(desc["results"][0]["name"], "ext_items")
        self.assertEqual(desc["results"][0]["provider"], "plugin:sample-ext")

        res = invoke([
            "query",
            "SELECT id, status, text FROM ext_items ORDER BY id",
            *self._base(self.session_with_custom),
            "--plugin", self.plugin_descriptor,
        ])
        doc = res.json()
        self.assertEqual(res.returncode, 0, doc)
        self.assertEqual([r["id"] for r in doc["results"]], ["D1", "D2", "P1"])
        self.assertEqual(doc["results"][0]["status"], "superseded")

    def test_investigate_merges_active_leads_and_suppresses_inactive(self):
        res = invoke([
            "investigate", "runner",
            "--path", "src/app.py",
            *self._base(self.session_with_custom),
            "--plugin", self.plugin_descriptor,
        ])
        doc = res.json()
        self.assertEqual(res.returncode, 0, doc)
        plugin_leads = [r for r in doc["results"] if r.get("evidence") == "plugin:sample-ext"]
        excerpts = [r["excerpt"] for r in plugin_leads]
        self.assertTrue(any("Use in-memory SQLite for runner" in e for e in excerpts), excerpts)
        self.assertTrue(any("Never mutate shared dict" in e for e in excerpts), excerpts)
        self.assertFalse(any("Old JSON store" in e for e in excerpts), "Superseded lead must be suppressed")
        suppressed = doc["coverage"]["selection"]["suppressed"]
        self.assertGreaterEqual(suppressed.get("plugin_superseded", 0), 1)

    def test_checkpoint_consumes_hints_and_verifies_pitfalls(self):
        res = invoke([
            "checkpoint", "runner",
            "--path", "src/app.py",
            "--include-pitfalls",
            *self._base(self.session_with_custom),
            "--plugin", self.plugin_descriptor,
        ])
        doc = res.json()
        self.assertEqual(res.returncode, 0, doc)
        self.assertEqual(doc["schema_version"], 2)
        self.assertIn("src/app.py", doc["files"])
        self.assertIn("src/helper.py", doc["files"])
        self.assertIn("verified_pitfalls", doc)
        self.assertTrue(any("Never mutate shared dict" in p for p in doc["verified_pitfalls"]))

    def test_broken_plugin_fails_strictly(self):
        bad_descriptor = json.dumps({
            "name": "broken",
            "custom_types": ["sample.ext.v1"],
            "command": [sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(4)"],
            "tables": ["broken_t"],
        })
        res = invoke([
            "query", "SELECT * FROM broken_t",
            *self._base(self.session_with_custom),
            "--plugin", bad_descriptor,
        ])
        doc = res.json()
        self.assertEqual(res.returncode, 2, doc)
        self.assertIn("exited 4", doc.get("error", ""))


if __name__ == "__main__":
    unittest.main()
