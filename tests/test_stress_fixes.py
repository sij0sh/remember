"""Regressions from the 0.5.25 stress test (plan 03): preflight visibility, manifests, siblings, presets."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from graph_fixture import GraphCase  # noqa: E402
from support import invoke  # noqa: E402
from test_signals import Fixture, bash, call, user  # noqa: E402

from helper.graph import manifest_refs  # noqa: E402
from helper.graph import classify  # noqa: E402
from helper.facts.episode_links import path_tokens  # noqa: E402
from helper.core.graph_output import render_table  # noqa: E402
from helper.graph.queries import _domain_layer  # noqa: E402
from helper.ops.runtime import Runtime  # noqa: E402


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def commit_all(repo):
    git(repo, "init")
    git(repo, "config", "user.email", "t@e.com")
    git(repo, "config", "user.name", "T")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "init")


class UnitTests(unittest.TestCase):
    def test_workflow_list_items_with_path_keys_stay_in_their_block(self):
        text = ("name: launch\n"
                "canonical_extension_points:\n  - src/run/preflight.py\n"
                "cross_cutting_layers:\n  - path: src/cli.py\n  - path: src/setup.py\n"
                "historical_scars:\n  - \"keep the auth double-check\"\n")
        block, = manifest_refs._parse_yaml_blocks(text)
        self.assertEqual(block["cross_cutting_layers"], ["src/cli.py", "src/setup.py"])
        self.assertEqual(block["historical_scars"], ["keep the auth double-check"])
        files = [{"path": "architecture/workflows/launch.yaml", "text": text}]
        match, = manifest_refs.contract_matches(files, ["src/cli.py"])
        self.assertEqual(match["matched_fields"], ["cross_cutting_layers"])
        self.assertEqual(match["historical_scars"], ["keep the auth double-check"])

    def test_retired_invariant_paths_are_not_references(self):
        text = ("invariants:\n"
                "  - id: INV-1\n    status: active\n    code_paths:\n      - src/live.py\n"
                "  - id: INV-2\n    status: retired\n    code_paths: [src/gone.py]\n")
        targets = [r["target"] for r in manifest_refs.references(".harness/invariants.yaml", text)]
        self.assertEqual(targets, ["src/live.py"])

    def test_path_tokens_drop_error_families_and_versions(self):
        self.assertEqual(path_tokens([".md", "Command exited with code 1", "84.2", "0.1.2", "25/25",
                                      "auth.json", "scripts/verify"]), ["auth.json", "scripts/verify"])
        self.assertEqual(path_tokens('["src/a.py", "TypeError"]'), ["src/a.py"])

    def test_is_test_covers_rust_modules_and_js_variants(self):
        for path in ("ui/src/app/tests.rs", "src/parse_test.rs", "web/a.test.tsx", "lib/b.spec.mjs"):
            self.assertTrue(classify.is_test(path), path)
        for path in ("src/testing.rs", "src/contest.ts", "src/app.rs"):
            self.assertFalse(classify.is_test(path), path)

    def test_domain_is_relative_to_target(self):
        target = "src/pkg/runner/preflight.py"
        self.assertEqual(_domain_layer("src/pkg/runner/pier.py", target), "runner")
        self.assertEqual(_domain_layer("src/pkg/agent/service.py", target), "agent")
        self.assertEqual(_domain_layer("src/pkg/cli.py", target), "cli.py")
        self.assertEqual(_domain_layer("api/handler.py", "core.py"), "api")
        self.assertEqual(_domain_layer("x.py", "core.py"), "root")

    def test_scars_need_target_and_rank_invariants_first(self):
        leads = [
            {"categories": ["pitfall"], "kinds": ["failed_operation"], "match_bases": ["repo_context"],
             "excerpt": "bash failed: KeyError in <stdin>"},
            {"categories": ["pitfall"], "kinds": ["failed_operation"], "match_bases": ["path"],
             "excerpt": "bash failed: Working directory does not exist"},
            {"categories": ["pitfall"], "kinds": ["failed_operation"], "match_bases": ["path"],
             "excerpt": "pytest failed on core.py"},
            {"categories": ["pitfall"], "kinds": ["assistant_finding"], "match_bases": ["goal"],
             "excerpt": "root cause: core.py caches the lock"},
            {"categories": ["invariant"], "kinds": ["limit"], "match_bases": ["goal"], "excerpt": "never bypass"},
        ]
        got = [lead["excerpt"] for lead in Runtime._scar_leads(leads, ["core.py"])]
        self.assertEqual(got, ["never bypass", "root cause: core.py caches the lock", "pytest failed on core.py"])

    def test_inspect_table_shows_preflight_and_lead_excerpts(self):
        out = {"operation": "inspect", "status": "ok", "results": [
            {"section": "source", "path": "core.py", "line": 1, "text": "def save():", "ref": "source:x"},
            {"section": "preflight", "kind": "historical_scar", "categories": ["pitfall"],
             "excerpt": "save lock was load-bearing", "ref": "s@1#abc"},
            {"section": "relationships", "kind": "verification", "test": {"kind": "file", "path": "tests/t.py"}},
        ]}
        table = render_table(out)
        self.assertIn("save lock was load-bearing", table)
        self.assertIn("s@1#abc", table)
        self.assertIn("tests/t.py", table)


class InspectTests(GraphCase):
    def inspect(self, *args):
        return self.cli("inspect", *args, "--no-sessions", "--limit", "500", "--max-bytes", "200000")

    def test_siblings_skip_dependencies_and_same_domain(self):
        self.write("core/save.py", "from core.util import helper\ndef save():\n    return helper()\n")
        self.write("core/util.py", "def helper():\n    return 1\n")
        self.write("core/peer.py", "from core.save import save\n")
        self.write("api/handler.py", "from core.save import save\n")
        out = self.inspect("core/save.py", "--intent", "change")
        siblings = {r["path"] for r in out["results"] if r.get("kind") == "cross_cutting_sibling"}
        self.assertEqual(siblings, {"api/handler.py"})
        sections = [(r["section"], r.get("kind")) for r in out["results"]]
        risk = sections.index(("relationships", "risk_profile"))
        self.assertLess(risk, sections.index(("relationships", "cross_cutting_sibling")))
        self.assertTrue(all(i > risk for i, s in enumerate(sections) if s == ("relationships", "verification")
                            or s[1] in ("file", "external")))

    def test_changed_orders_modified_first_and_reports_deletions(self):
        self.write("a.py", "def a():\n    return 1\n")
        self.write("b.py", "def b():\n    return 1\n")
        self.write("flags.json", json.dumps({"f": {"owner": "x", "code_paths": ["b.py"]}}))
        commit_all(self.repo)
        self.write("new.py", "x = 1\n")
        self.write("a.py", "def a():\n    return 2\n")
        git(self.repo, "rm", "-q", "b.py")
        out = self.inspect("--changed")
        self.assertEqual(out["target"]["path"], "a.py")
        targets = {r["path"]: r["state"] for r in out["results"] if r["section"] == "target"}
        self.assertEqual(targets, {"a.py": "primary", "b.py": "deleted", "new.py": "untracked"})
        self.assertTrue(any(r.get("kind") == "manifest_contract" and r["id"] == "f" for r in out["results"]))
        sources = [r["path"] for r in out["results"] if r["section"] == "source"]
        self.assertEqual(sources, ["a.py", "new.py"])

    def test_changed_with_only_a_deletion_is_not_reported_clean(self):
        self.write("b.py", "def b():\n    return 1\n")
        self.write("flags.json", json.dumps({"f": {"owner": "x", "code_paths": ["b.py"]}}))
        commit_all(self.repo)
        git(self.repo, "rm", "-q", "b.py")
        out = self.inspect("--changed")
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["coverage"]["target"]["reason"], "no_resolvable_paths")
        self.assertIn({"section": "target", "path": "b.py", "state": "deleted"}, out["results"])
        self.assertTrue(any(r.get("kind") == "manifest_contract" for r in out["results"]))


class WeakeningPresetTests(Fixture):
    def query(self, preset):
        p = invoke(["query", "--preset", preset, "--repo", str(self.repo), "--cache", str(self.cache)],
                   env=self.env())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.json()["results"]

    def weaken(self, sid, extra=()):
        self.session(sid, [
            user("u1", None, "Make test_a.py pass"),
            *bash("t1", "u1", "python3 -m pytest tests/test_a.py", error="AssertionError: bad"),
            *extra,
            {"type": "message", "id": "e1", "parentId": "t1r", "message": {"role": "assistant", "content": [
                {"type": "toolCall", "id": "e1c", "name": "edit", "arguments": {"path": "tests/test_a.py"}}]}},
            {"type": "message", "id": "e1r", "parentId": "e1", "message": {
                "role": "toolResult", "toolCallId": "e1c", "toolName": "edit", "isError": False,
                "details": {"patch": "@@ -1,3 +1,1 @@\n-def test_x():\n-    assert 1 == 1\n+pass\n"},
                "content": [{"type": "text", "text": "ok"}]}},
        ], "2026-03-03T00:00:00Z")

    def setUp(self):
        super().setUp()
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_a.py").write_text("def test_x():\n    assert 1 == 1\n")
        (self.repo / "README.md").write_text("# readme\n")

    def test_preset_matches_signal_rule(self):
        self.weaken("w1", extra=call("d1", "t1r", "write", "README.md", content="# notes\n"))
        rows = self.query("test_weakening_sessions")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["failed_commands_before_edit"], 1)
        # A docs edit is not production: the signal still fires.
        out = invoke(["signals", "tests/test_a.py", "--repo", str(self.repo), "--cache", str(self.cache),
                      "--max-bytes", "60000"], env=self.env()).json()
        self.assertEqual(out["views"]["test_edited_after_failure"]["state"], "leads_found")

    def test_preset_skips_refactor_with_production_edit(self):
        self.weaken("w2", extra=call("p1", "t1r", "write", "a.py", content="fixed = 2\n"))
        self.assertEqual(self.query("test_weakening_sessions"), [])


if __name__ == "__main__":
    unittest.main()
