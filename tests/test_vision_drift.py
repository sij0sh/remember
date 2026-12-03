"""vision_drift_tests: revision paths, harness-injected replies and empty-result diagnostics."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import invoke  # noqa: E402
from test_signals import Fixture, call, say, user  # noqa: E402

from helper.facts.episode_links import HARNESS_CONTEXT, revision_paths  # noqa: E402


class UnitTests(unittest.TestCase):
    def test_revision_paths_drop_agent_state_and_non_paths(self):
        self.assertEqual(revision_paths({".agents/decision.json", ".agents", "0.1.2", "25/25", "relay.ts",
                                         "src/a.py", ".claude/settings.json"}), ["relay.ts", "src/a.py"])

    def test_harness_context_is_not_a_reply(self):
        for text in ("<task-notification> <task-id>x</task-id>", "<command-name>/model</command-name>",
                     "  <system-reminder>x"):
            self.assertTrue(HARNESS_CONTEXT.match(text), text)
        self.assertFalse(HARNESS_CONTEXT.match("no, use the other approach"))


def stamped(rows, stamp):
    """Give each row a timestamp so episodes across recordings order by time."""
    return [{**row, "timestamp": stamp} for row in rows]


class PresetTests(Fixture):
    def query(self):
        p = invoke(["query", "--preset", "vision_drift_tests", "--repo", str(self.repo), "--cache", str(self.cache)],
                   env=self.env())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.json()

    def test_empty_result_says_why(self):
        out = self.query()
        self.assertEqual(out["results"], [])
        self.assertEqual(out["scope"]["assessment"]["empty_reason"], "no_revisions_recorded")

    def test_tests_under_a_revised_decision(self):
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_a.py").write_text("from a import A\n\ndef test_a():\n    assert A\n")
        self.session("d1", stamped([
            user("u1", None, "Make the parser in a.py strict"),
            say("p1", "u1", "I decided to make a.py reject unknown keys instead of ignoring them."),
            *call("w1", "p1", "write", "a.py", content="class A:\n    strict = True\n"),
            *call("w2", "w1r", "write", "tests/test_a.py", content="from a import A\n\ndef test_a():\n    assert A.strict\n"),
            user("u2", "w2r", "<task-notification> <task-id>t1</task-id> done </task-notification>"),
        ], "2026-04-01T00:00:00Z"), "2026-04-01T00:00:00Z")
        self.session("d2", stamped([
            user("v1", None, "Unknown keys broke imports"),
            say("q1", "v1", "We'll go with a lenient a.py instead: unknown keys are ignored again."),
        ], "2026-04-05T00:00:00Z"), "2026-04-05T00:00:00Z")
        out = self.query()
        links = invoke(["query", "SELECT relation FROM episode_links", "--repo", str(self.repo),
                        "--cache", str(self.cache)], env=self.env()).json()["results"]
        # The harness notification after the proposal is not the person's reply.
        self.assertNotIn("proposal_response", {r["relation"] for r in links})
        bases = {(r["test_path"], r["basis"]) for r in out["results"]}
        self.assertIn(("tests/test_a.py", "tests_revised_file"), bases)
        self.assertIn(("tests/test_a.py", "edited_with_revised_file"), bases)
        self.assertTrue(all(r["target_path"] == "a.py" for r in out["results"]))


if __name__ == "__main__":
    unittest.main()
