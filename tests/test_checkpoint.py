"""checkpoint: emits retcon's CuratedCheckpoint v2 (vendored schema is the contract)."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from schema_check import SCHEMAS, validate
from support import invoke


class SchemaTests(unittest.TestCase):
    def test_validator_agrees_with_retcon_fixtures(self):
        for path in sorted((SCHEMAS / "fixtures").glob("*.json")):
            errs = validate(json.loads(path.read_text(encoding="utf-8")))
            self.assertEqual(not errs, path.name.startswith("valid-"), (path.name, errs))


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo, self.cache = self.home / "repo", self.home / "cache"
        files = {"package.json": json.dumps({"scripts": {"test": "node --test"}}),
                 "src/core.py": "def compute(x):\n    return x + 1\n",
                 "src/api.py": "from src.core import compute\n\ndef run():\n    return compute(1)\n",
                 "tests/test_core.py": "from src.core import compute\n\nassert compute(1) == 2\n"}
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text, encoding="utf-8")

    def git_init(self):
        for args in (("init", "-q"), ("add", "."), ("commit", "-qm", "initial")):
            subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=T", "-c", "user.email=t@example.com",
                            *args], check=True)

    def run_checkpoint(self, *args):
        p = invoke(["checkpoint", *args, "--no-sessions", "--repo", self.repo, "--cache", self.cache])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        doc = p.json()
        self.assertEqual(validate(doc), [])
        return doc

    def test_emits_valid_v2_with_impact_ordering(self):
        self.git_init()
        doc = self.run_checkpoint("Update", "compute", "behavior", "--path", "src/core.py")
        self.assertEqual(doc["recommended_thinking"], "low")
        self.assertEqual(doc["baseline_cmd"], "npm test")
        self.assertEqual(doc["files"][0], "src/core.py")
        self.assertIn("tests/test_core.py", doc["files"])
        self.assertIn("src/api.py", doc["files"])
        self.assertIs(doc["repo"]["dirty"], False)
        self.assertRegex(doc["repo"]["head"], r"^[0-9a-f]{40}$")
        self.assertIn("think", doc["closing_anchor"])
        self.assertNotIn("verified_invariants", doc)

    def test_thinking_off_and_flags(self):
        self.git_init()
        doc = self.run_checkpoint("Refactor", "compute", "--path", "src/core.py", "--write-path", "src/core.py",
                                  "--thinking", "off", "--prompt-style", "contract", "--no-baseline",
                                  "--max-read-bytes", "32000")
        self.assertNotIn("orient_think", doc)
        self.assertNotIn("think", doc["closing_anchor"])
        self.assertNotIn("baseline_cmd", doc)
        self.assertEqual(doc["task"]["write_paths"], ["src/core.py"])
        self.assertEqual(doc["options"], {"maxReadBytes": 32000, "prompt_style": "contract"})

    def test_non_git_directory_omits_repo(self):
        doc = self.run_checkpoint("Adjust", "compute", "--path", "src/core.py", "--baseline", "make test")
        self.assertNotIn("repo", doc)
        self.assertEqual(doc["baseline_cmd"], "make test")
        self.assertEqual(doc["files"][0], "src/core.py")

    def test_generic_goal_still_succeeds(self):
        self.git_init()
        p = invoke(["checkpoint", "add", "--path", "src/core.py", "--repo", self.repo, "--cache", self.cache,
                    "--recordings", self.home / "none.jsonl"])
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(validate(p.json()), [])

    def test_goal_required(self):
        p = invoke(["checkpoint", "--repo", self.repo, "--cache", self.cache, "--no-sessions"])
        self.assertEqual(p.returncode, 2)
        self.assertIn("GOAL", p.json()["error"])

    def test_curated_and_workflow_tables_removed(self):
        names = {row["name"] for row in invoke(["describe", "--format", "json", "--max-bytes", "200000"]).json()
                 ["results"] if row.get("kind") == "table"}
        self.assertIn("sessions", names)
        self.assertFalse(names & {"notes", "assets", "workflow_runs", "workflow_decisions", "recon_snapshots"})


if __name__ == "__main__":
    unittest.main()
