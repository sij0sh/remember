"""Journal provider: Layer 2 notes and Layer 3 assets projected from accepted curator tool results."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from helper import journal  # noqa: E402
from support import invoke  # noqa: E402

ENV_DROP = ("PI_SESSION_FILE", "PI_SESSION_ID", "CODEX_THREAD_ID", "CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID",
            "DSH_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                    *args], text=True).strip()


class JournalCase(unittest.TestCase):
    """A real Git checkout, a cache outside it, and curator sessions under an archive."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo, self.cache, self.archive = self.home / "repo", self.home / "cache", self.home / "archive"
        self.repo.mkdir()
        self.archive.mkdir()
        (self.repo / "src").mkdir()
        (self.repo / "src" / "app.py").write_text("def main():\n    return 1\n")
        self.git("init", "-q", ".")
        self.commit("Initial app")
        self.identity = os.path.realpath(self.git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        self.clock = 0

    def git(self, *args):
        return git(self.repo, *args)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def digest(self, path):
        return hashlib.sha256((self.repo / path).read_bytes()).hexdigest()

    def stamp(self):
        self.clock += 1
        return f"2026-12-01T10:{self.clock // 60:02d}:{self.clock % 60:02d}Z"

    def session(self, entries, name="curate-1", directory="_journal/--work-lock-demo--"):
        """Curator session rows: one assistant tool call and its accepted tool result per entry."""
        rows = [{"type": "session", "id": name, "cwd": str(self.repo), "version": "3",
                 "timestamp": "2026-12-01T09:59:00Z"}]
        parent = None
        for index, entry in enumerate(entries):
            tool = entry.get("tool", "journal_note")
            stamp = entry.get("created_at") or self.stamp()
            details = {"schema": f"{tool}/v1", "repo_id": self.identity, "head_sha": "a" * 40,
                       "created_at": stamp, "bound_path_digests": entry.get("digests", {})}
            details.update(entry.get("details") or {})
            mid = f"a{index}"
            rows.append({"type": "message", "id": mid, "parentId": parent, "timestamp": stamp,
                         "message": {"role": "assistant", "content": [
                             {"type": "toolCall", "id": f"c{index}", "name": tool, "arguments": entry["args"]}]}})
            rows.append({"type": "message", "id": f"r{index}", "parentId": mid, "timestamp": stamp,
                         "message": {"role": "toolResult", "toolCallId": f"c{index}", "toolName": tool,
                                     "isError": bool(entry.get("error")), "content": [{"type": "text", "text": "stored"}],
                                     "details": details}})
            parent = f"r{index}"
        path = self.archive / directory / f"2026-12-01_{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path

    def note(self, title="Lock order", kind="scar", paths=("src/app.py",), cites=("s1@2.0#abcdef123456",),
             error=False, **extra):
        args = {"kind": kind, "title": title, "summary": f"{title} summary", "rule": f"Rule: {title}",
                "proof": "observed twice", "trap": "reverse order", "bound_paths": list(paths),
                "source_cites": list(cites)}
        args.update(extra)
        return {"tool": "journal_note", "args": args, "error": error,
                "digests": {path: self.digest(path) for path in paths if (self.repo / path).is_file()}}

    def asset(self, name="lock-guide", kind="guide", body="How to change the lock order safely. " * 8, **extra):
        args = {"kind": kind, "name": name, "trigger_when": "changing lock order", "summary": f"{name} summary",
                "body": body, "bound_paths": ["src/app.py"], "source_cites": ["s1@2.0#abcdef123456"]}
        args.update(extra)
        return {"tool": "journal_asset", "args": args,
                "digests": {path: self.digest(path) for path in args["bound_paths"]
                            if (self.repo / path).is_file()}}

    def run_cli(self, *args, ok=True, env=None):
        p = invoke([*args, "--repo", str(self.repo), "--cache", str(self.cache)],
                   env=env or {name: None for name in ENV_DROP})
        if ok:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.json()

    def query(self, sql, env=None):
        return self.run_cli("query", sql, "--recordings", str(self.archive), "--format", "json", env=env)

    def table(self, sql, env=None):
        return self.query(sql, env)["results"]

    def journal_dir(self):
        return self.archive / "_journal" / "--work-lock-demo--"


class JournalProjectionTests(JournalCase):
    def test_tables_project_from_explicit_recordings(self):
        self.session([self.note(), self.asset()])
        out = self.query("SELECT * FROM notes")
        self.assertEqual(out["status"], "ok")
        # The journal provider is independent of graph and recordings (D167).
        self.assertEqual(out["scope"]["providers"], ["journal"])
        self.assertEqual(out["coverage"]["journal"]["complete"], True)
        note = out["results"][0]
        self.assertEqual((note["kind"], note["lifecycle"], note["freshness"]), ("scar", "active", "current"))
        self.assertEqual(json.loads(note["bound_paths"]), ["src/app.py"])
        self.assertEqual(json.loads(note["source_cites"]), ["s1@2.0#abcdef123456"])
        self.assertIn("@", note["cite"])
        self.assertEqual(note["ref"]["file"], str(self.journal_dir() / "2026-12-01_curate-1.jsonl"))
        asset = self.table("SELECT * FROM assets")[0]
        self.assertEqual((asset["name"], asset["kind"], asset["trigger_when"]),
                         ("lock-guide", "guide", "changing lock order"))
        self.assertIn("lock order safely", asset["body"])

    def test_describe_reports_provider_and_retention(self):
        row = self.run_cli("describe", "notes", "--format", "json")["results"][0]
        self.assertEqual((row["name"], row["provider"], row["retention"]), ("notes", "journal", "transient"))
        self.assertEqual((row["dependencies"], row["keys"]), ([], ["cite"]))
        self.assertEqual(self.run_cli("describe", "assets", "--format", "json")["results"][0]["provider"], "journal")

    def test_unaccepted_results_are_never_projected(self):
        bad_schema = self.note(title="Wrong schema")
        bad_schema["details"] = {"schema": "journal_note/v2"}
        foreign = self.note(title="Another repository")
        foreign["details"] = {"repo_id": "/somewhere/else"}
        self.session([self.note(title="Kept"), self.note(title="Failed", error=True), bad_schema, foreign])
        self.assertEqual([row["title"] for row in self.table("SELECT title FROM notes")], ["Kept"])
        self.assertEqual(self.query("SELECT title FROM notes")["coverage"]["journal"]["cross_repo_rejected"], 1)

    def test_journal_sessions_stay_out_of_event_scans(self):
        self.session([self.note()])
        out = self.query("SELECT count(*) AS n FROM events")
        self.assertEqual(out["results"], [{"n": 0}])

    def test_absent_journal_directory_is_complete_and_ok(self):
        out = self.query("SELECT cite FROM notes")
        self.assertEqual((out["status"], out["results"]), ("ok", []))
        self.assertEqual(out["coverage"]["journal"]["complete"], True)
        self.assertEqual(out["coverage"]["journal"]["active_notes"], 0)

    def test_configured_pi_journal_tree_needs_no_recordings_flag(self):
        self.archive = self.repo.parent / "sessions"
        self.archive.mkdir()
        settings = self.home / "settings.json"
        settings.write_text(json.dumps({"recordings": {"pi": [str(self.archive)]}}))
        self.session([self.note(title="Second note")])
        env = {name: None for name in ENV_DROP}
        env["TRACE_SESSIONS_SETTINGS"] = str(settings)
        out = self.run_cli("query", "SELECT title FROM notes", "--format", "json", env=env)
        self.assertEqual(out["results"], [{"title": "Second note"}])

    def test_show_asset_cite_discloses_the_full_body(self):
        self.session([self.asset(body="BODY-" * 120)])
        cite = self.table("SELECT cite FROM assets")[0]["cite"]
        settings = self.home / "settings.json"
        settings.write_text(json.dumps({"recordings": {"pi": [str(self.archive)]}}))
        env = {name: None for name in ENV_DROP}
        env["TRACE_SESSIONS_SETTINGS"] = str(settings)
        out = self.run_cli("show", cite, "--format", "json", env=env)
        call = next(row for row in out["results"] if row["kind"] == "tool_call")
        self.assertGreater(len(call["text"]), 300)
        self.assertEqual(call["text_omitted"], 0)
        self.assertIn("BODY-", call["text"])


class JournalIdentityTests(JournalCase):
    def test_worktree_shares_the_repository_identity(self):
        worktree = self.home / "worktree"
        self.git("worktree", "add", "-q", str(worktree))
        self.session([self.note()])
        p = invoke(["query", "SELECT title FROM notes", "--recordings", str(self.archive), "--format", "json",
                    "--repo", str(worktree), "--cache", str(self.cache)], env={name: None for name in ENV_DROP})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.json()["results"], [{"title": "Lock order"}])

    def test_non_git_directory_uses_its_resolved_path(self):
        plain = self.home / "plain"
        (plain / "src").mkdir(parents=True)
        (plain / "src" / "app.py").write_text("x = 1\n")
        entry = self.note()
        entry["details"] = {"repo_id": os.path.realpath(plain)}
        self.session([entry])
        p = invoke(["query", "SELECT title FROM notes", "--recordings", str(self.archive), "--format", "json",
                    "--repo", str(plain), "--cache", str(self.cache)], env={name: None for name in ENV_DROP})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.json()["results"], [{"title": "Lock order"}])

    def test_repo_id_is_the_shared_git_common_directory(self):
        self.assertEqual(journal.repo_id(provider_resolver(), self.repo), self.identity)


def provider_resolver():
    from helper.git_resolve import GitResolver
    return GitResolver()


class FreshnessTests(JournalCase):
    def fresh(self, sql="SELECT title, freshness FROM notes"):
        rows = self.table(sql)
        return {(row.get("title") or row["name"]): row["freshness"] for row in rows}

    def test_changed_bound_paths_drift_then_go_stale(self):
        extra = ["src/one.py", "src/two.py", "src/three.py"]
        for path in extra:
            (self.repo / path).write_text("value = 1\n")
        self.commit("Add helpers")
        self.session([self.note(title="Single"), self.note(title="Many",
                                                          paths=tuple(["src/app.py", *extra]))])
        self.assertEqual(self.fresh(), {"Single": "current", "Many": "current"})
        (self.repo / "src" / "app.py").write_text("def main():\n    return 2\n")
        self.assertEqual(self.fresh(), {"Single": "drifted", "Many": "drifted"})
        (self.repo / "src" / "one.py").write_text("value = 2\n")
        (self.repo / "src" / "two.py").write_text("value = 2\n")
        self.assertEqual(self.fresh()["Many"], "stale")  # 2 of 4 bound files is over the 30% share
        (self.repo / "src" / "three.py").unlink()
        self.assertEqual(self.fresh()["Many"], "stale")  # a missing bound path is never current

    def test_empty_binding_is_unverified_and_gitignored_paths_stay_current(self):
        (self.repo / ".agents" / "tools").mkdir(parents=True)
        (self.repo / ".agents" / "tools" / "helper.py").write_text("print('hi')\n")
        (self.repo / ".gitignore").write_text(".agents/\n")
        self.session([self.note(title="Unbound", paths=()),
                      self.note(title="Bound", paths=(".agents/tools/helper.py",))])
        self.assertEqual(self.fresh(), {"Unbound": "unverified", "Bound": "current"})

    def test_micro_skill_entrypoint_reports_missing_and_modified(self):
        (self.repo / ".agents" / "tools").mkdir(parents=True)
        entry = self.repo / ".agents" / "tools" / "lint.py"
        entry.write_text("print('lint')\n")
        skill = self.asset(name="lint-runbook", kind="micro_skill", body="Run the linter.", bound_paths=[],
                           entrypoint=".agents/tools/lint.py")
        skill["details"] = {"entrypoint_sha256": self.digest(".agents/tools/lint.py")}
        self.session([skill])
        query = "SELECT name, freshness FROM assets"
        self.assertEqual(self.fresh(query), {"lint-runbook": "current"})
        entry.write_text("print('lint harder')\n")
        self.assertEqual(self.fresh(query), {"lint-runbook": "modified"})
        entry.unlink()
        self.assertEqual(self.fresh(query), {"lint-runbook": "missing"})


class LifecycleTests(JournalCase):
    def cite_of(self, title):
        return self.table(f"SELECT cite FROM notes WHERE title='{title}'")[0]["cite"]

    def states(self):
        return {row["title"]: (row["lifecycle"], row["superseded_by"])
                for row in self.table("SELECT title, lifecycle, superseded_by FROM notes")}

    def test_linear_chain_keeps_only_the_newest_active(self):
        self.session([self.note(title="A")])
        a = self.cite_of("A")
        self.session([self.note(title="B", supersedes=a)], name="curate-2")
        b = self.cite_of("B")
        self.session([self.note(title="C", supersedes=b)], name="curate-3")
        states = self.states()
        self.assertEqual(states["C"], ("active", None))
        self.assertEqual(states["B"], ("superseded", states["C"] and self.cite_of("C")))
        self.assertEqual(states["A"], ("superseded", self.cite_of("B")))

    def test_concurrent_fork_resolves_to_the_newest_winner(self):
        self.session([self.note(title="A")])
        a = self.cite_of("A")
        self.session([self.note(title="B", supersedes=a)], name="curate-2")
        self.session([self.note(title="C", supersedes=a)], name="curate-3")
        winner = self.cite_of("C")
        states = self.states()
        self.assertEqual(states["C"][0], "active")
        self.assertEqual(states["A"], ("superseded", winner))
        self.assertEqual(states["B"], ("superseded", winner))
        self.assertEqual(self.query("SELECT title FROM notes")["coverage"]["journal"]["forks_resolved"], 1)

    def test_tombstones_invalidate_themselves_and_their_target(self):
        self.session([self.note(title="A")])
        a = self.cite_of("A")
        self.session([self.note(title="Retired", supersedes=a, invalidate=True, paths=())], name="curate-2")
        self.session([self.asset(name="old-guide", deprecate=True, supersedes=a, bound_paths=[])],
                     name="curate-3")
        self.assertEqual({row["title"]: row["lifecycle"] for row in self.table("SELECT title, lifecycle FROM notes")},
                         {"A": "invalidated", "Retired": "invalidated"})
        self.assertEqual(self.table("SELECT lifecycle FROM assets")[0]["lifecycle"], "invalidated")

    def test_dangling_supersedes_is_counted_not_guessed(self):
        self.session([self.note(title="A", supersedes="ghost@1.0#000000000000")])
        self.assertEqual(self.states()["A"][0], "active")
        self.assertEqual(self.query("SELECT title FROM notes")["coverage"]["journal"]["unresolved_supersedes"], 1)


def row(cite, created, supersedes=None, tombstone=False):
    return {"cite": cite, "created_at": created, "supersedes": supersedes, "_tombstone": tombstone}


class LifecycleResolutionTests(unittest.TestCase):
    """Cycles and forks are decided by the append-only rows themselves, not by the recording read order."""

    def resolve(self, rows):
        coverage = {"cycles_broken": 0, "forks_resolved": 0, "unresolved_supersedes": 0}
        journal._resolve(rows, coverage)
        return {item["cite"]: (item["lifecycle"], item["superseded_by"]) for item in rows}, coverage

    def test_two_node_cycle_keeps_the_newest_active(self):
        states, coverage = self.resolve([row("a", "2026-01-01T00:00:02Z", "b"), row("b", "2026-01-01T00:00:01Z", "a")])
        self.assertEqual(states["a"], ("active", None))
        self.assertEqual(states["b"], ("superseded", "a"))
        self.assertEqual(coverage["cycles_broken"], 1)

    def test_three_node_cycle_keeps_the_newest_active(self):
        states, coverage = self.resolve([row("a", "2026-01-01T00:00:03Z", "b"), row("b", "2026-01-01T00:00:02Z", "c"),
                                         row("c", "2026-01-01T00:00:01Z", "a")])
        self.assertEqual(states["a"], ("active", None))
        self.assertEqual(states["c"], ("superseded", "b"))
        self.assertEqual(coverage["cycles_broken"], 1)

    def test_fork_yields_to_the_newest_winner(self):
        states, coverage = self.resolve([row("a", "2026-01-01T00:00:01Z"), row("b", "2026-01-01T00:00:02Z", "a"),
                                         row("c", "2026-01-01T00:00:03Z", "a")])
        self.assertEqual(states["a"], ("superseded", "c"))
        self.assertEqual(states["b"], ("superseded", "c"))
        self.assertEqual(states["c"], ("active", None))
        self.assertEqual(coverage["forks_resolved"], 1)


class RecallTests(JournalCase):
    """3-layer retrieval: curated notes join the four views, assets stay headers, --layer gates raw work."""

    def raw_session(self, turns, name="coding-1"):
        rows = [{"type": "session", "id": name, "cwd": str(self.repo), "version": "3",
                 "timestamp": "2026-12-01T09:00:00Z"}]
        parent = None
        for index, (role, text) in enumerate(turns):
            mid = f"m{index}"
            stamp = f"2026-12-01T09:{index // 60:02d}:{index % 60:02d}Z"
            content = text if role == "user" else [{"type": "text", "text": text}]
            rows.append({"type": "message", "id": mid, "parentId": parent, "timestamp": stamp,
                         "message": {"role": role, "content": content}})
            parent = mid
        path = self.archive / f"{name}.jsonl"
        path.write_text("".join(json.dumps(row) + chr(10) for row in rows))
        return path

    def investigate(self, *args, env=None):
        return self.run_cli("investigate", *args, "--recordings", str(self.archive), "--max-bytes", "60000", env=env)

    def leads(self, out, category=None):
        return [row for row in out["results"] if row["section"] == "lead"
                and (category is None or category in row["categories"])]

    def assets(self, out):
        return [row for row in out["results"] if row["section"] == "asset"]

    def test_curated_notes_join_the_four_views_and_assets_stay_headers(self):
        self.raw_session([("user", "Add the export button to the table toolbar.")])
        self.session([self.note(title="Export lock order", summary="Export holds the lock", kind="scar"),
                      self.asset(name="export-guide", trigger_when="changing the export")])
        out = self.investigate("export")
        self.assertEqual(set(out["views"]), {"pitfall", "invariant", "task", "decision"})
        self.assertEqual(out["views"]["pitfall"]["state"], "leads_found")
        curated = [row for row in self.leads(out, "pitfall") if row["evidence"] == "curated_note"]
        self.assertEqual(len(curated), 1)
        self.assertEqual((curated[0]["kinds"], curated[0]["freshness"]), (["curated_scar"], "current"))
        self.assertIn("@", curated[0]["ref"])
        asset = self.assets(out)[0]
        self.assertEqual((asset["name"], asset["kind"], asset["freshness"]),
                         ("export-guide", "guide", "current"))
        self.assertNotIn("body", asset)
        # Asset headers follow the first view round, never replace the evidence.
        self.assertLess(max(out["results"].index(row) for row in self.leads(out)), out["results"].index(asset))

    def test_layer_raw_keeps_curated_memory_out(self):
        self.raw_session([("user", "Add the export button to the table toolbar.")])
        self.session([self.note(title="Export lock order"), self.asset(name="export-guide")])
        out = self.investigate("export", "--layer", "raw")
        self.assertEqual(self.assets(out), [])
        self.assertEqual([row for row in self.leads(out) if row["evidence"] == "curated_note"], [])
        self.assertNotIn("journal", out["coverage"])
        self.assertEqual(out["scope"]["layers"], ["raw"])

    def test_layer_notes_assets_skips_raw_scans_and_prior_work(self):
        self.raw_session([("user", "Add the export button to the table toolbar.")])
        self.session([self.note(title="Export lock order")])
        out = self.investigate("export", "--layer", "notes,assets")
        self.assertEqual(out["scope"]["layers"], ["notes", "assets"])
        self.assertEqual([row for row in out["results"] if row["section"] == "prior_work"], [])
        self.assertEqual(out["views"]["task"]["state"], "not_searched")
        self.assertNotIn("recordings", out["coverage"])
        self.assertEqual(out["scope"]["providers"], ["journal"])
        self.assertEqual(len([row for row in self.leads(out) if row["evidence"] == "curated_note"]), 1)

    def test_layer_assets_returns_headers_only(self):
        self.session([self.asset(name="export-guide")])
        out = self.investigate("export", "--layer", "assets")
        self.assertEqual([row["section"] for row in out["results"]], ["asset"])
        self.assertEqual(out["scope"]["layers"], ["assets"])

    def test_invalid_layer_is_refused(self):
        p = invoke(["investigate", "export", "--layer", "notes,memories", "--repo", str(self.repo),
                    "--cache", str(self.cache)], env={name: None for name in ENV_DROP})
        self.assertEqual(p.returncode, 2)
        self.assertIn("--layer takes raw, notes, assets", p.stderr + p.stdout)

    def test_fresh_note_suppresses_the_raw_lead_it_cites(self):
        self.raw_session([("user", "The export endpoint must never return HTML.")])
        before = self.investigate("export")
        raw = self.leads(before, "invariant")[0]
        self.session([self.note(title="Export HTML ban", kind="invariant", cites=(raw["ref"],))])
        after = self.investigate("export")
        self.assertNotIn(raw["ref"], [row["ref"] for row in after["results"] if row["section"] == "lead"])
        self.assertEqual(after["coverage"]["selection"]["suppressed"].get("covered_by_note"), 1)

    def test_curated_note_outranks_a_bare_assistant_claim(self):
        self.raw_session([("user", "How should the export store settings?"),
                          ("assistant", "We will go with localStorage for the export settings.")])
        self.session([self.note(title="Export settings decision", kind="decision",
                                summary="Export keeps settings")])
        out = self.investigate("export")
        decisions = self.leads(out, "decision")
        self.assertEqual(decisions[0]["evidence"], "curated_note")
        claim = next(row for row in decisions if row["evidence"] == "assistant_claim")
        self.assertLess(out["results"].index(decisions[0]), out["results"].index(claim))

    def test_fresh_curated_scar_outranks_resolved_raw_lead(self):
        # Recipe A run-2 re-test (P1): the fresh scar ranked #21 of 23 because
        # match-tier sorted ahead of evidence-tier. A fresh (evidence tier 0)
        # curated scar with goal hits must place above a resolved-base raw lead.
        from helper import investigate as ranked
        curated = {"section": "lead", "id": "curated", "categories": ["pitfall"],
                   "kinds": ["curated_scar"], "excerpt": "Export deadlocks under load",
                   "evidence": "curated_note", "freshness": "current",
                   "applicability": "repository", "match_bases": ["goal"],
                   "matched": ["export"], "goal_hits": 1, "ref": "curated@1#aaa",
                   "relations": {}, "session": "curate", "timestamp": "2026-12-01T10:00:00Z"}
        raw = {"section": "lead", "id": "raw", "categories": ["pitfall"],
               "kinds": ["failed_operation"], "excerpt": "export failed: timeout",
               "evidence": "tool_observation", "applicability": "repository",
               "match_bases": ["resolved"], "matched": ["src/app.py"], "goal_hits": 1,
               "ref": "raw@1#bbb", "relations": {}, "session": "coding",
               "timestamp": "2026-12-01T09:00:00Z"}
        self.assertLess(ranked.rank_key(curated), ranked.rank_key(raw))
        self.assertEqual(ranked.order([raw, curated], [])[0]["id"], "curated")

    def test_inspect_preflight_lists_curated_memory_first(self):
        self.session([self.note(title="Export lock order"), self.asset(name="export-guide")])
        out = self.run_cli("inspect", "src/app.py", "--intent", "change", "--recordings", str(self.archive),
                           "--format", "json")
        preflight = [row for row in out["results"] if row["section"] == "preflight"]
        self.assertEqual([row["kind"] for row in preflight[:2]], ["curated_note", "curated_asset"])
        self.assertEqual(preflight[0]["freshness"], "current")

    def test_table_format_marks_drifted_notes(self):
        self.session([self.note(title="Export lock order"), self.asset(name="export-guide")])
        (self.repo / "src" / "app.py").write_text("def main():\n    return 3\n")
        p = invoke(["investigate", "export", "--recordings", str(self.archive), "--max-bytes", "60000",
                    "--format", "table", "--repo", str(self.repo), "--cache", str(self.cache)],
                   env={name: None for name in ENV_DROP})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("[drifted]", p.stdout)
        self.assertIn("export-guide", p.stdout)

    def test_operations_stay_ten(self):
        from helper.operations import OPERATIONS
        self.assertEqual(len(OPERATIONS), 10)


if __name__ == "__main__":
    unittest.main()
