"""session_digests: one row per session with clipped prompts, commit messages and file effects."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from helper.facts.session_digests import PROMPT_CHARS, joined
from support import invoke
from test_file_observations import ENV_DROP, pi_call


class UnitTests(unittest.TestCase):
    def test_long_prompt_clipped_without_dropping_later_ones(self):
        text, clipped = joined(["x" * (PROMPT_CHARS + 50), "short tail"], PROMPT_CHARS, 10 * PROMPT_CHARS)
        self.assertEqual(clipped, 1)
        self.assertIn("[+50 chars]", text)
        self.assertTrue(text.endswith("short tail"))

    def test_total_cap(self):
        text, _ = joined(["a" * 90, "b" * 90], 100, 120)
        self.assertIn("…[+", text)
        self.assertLess(len(text), 140)


class DigestCliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.repo, self.cache, archive, empty = home / "repo", home / "cache", home / "rec", home / "empty"
        for d in (self.repo, archive, empty):
            d.mkdir()
        (self.repo / "a.py").write_text("x = 1\n")
        (self.repo / "old.py").write_text("y\n")
        git = ["git", "-C", str(self.repo), "-c", "user.name=T", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "base"], check=True)
        (self.repo / "new.py").write_text("z\n")
        subprocess.run([*git, "add", "new.py"], check=True)
        subprocess.run([*git, "commit", "-qm", "Add new module\n\nBody line."], check=True)
        sha = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        self.settings = home / "settings.json"
        self.settings.write_text(json.dumps({"recordings": {
            "pi": [str(archive)], **{h: [str(empty)] for h in ("codex", "claude-code", "dsh", "antigravity")}}}))
        rows = [{"type": "message", "id": "u1", "parentId": None,
                 "message": {"role": "user", "content": "Tidy a.py " + "p" * (PROMPT_CHARS + 10)}},
                *pi_call("r1", "u1", "read", {"path": "a.py"}, "x = 1\n"),
                *pi_call("e1", "r1r", "edit", {"path": "a.py", "oldText": "1", "newText": "2"}, "ok"),
                *pi_call("w1", "e1r", "write", {"path": "notes.md", "content": "n\n"}, "ok"),
                *pi_call("b1", "w1r", "bash", {"command": "rm old.py"}, ""),
                {"type": "message", "id": "u2", "parentId": "b1r",
                 "message": {"role": "user", "content": "now commit"}},
                *pi_call("g1", "u2", "bash", {"command": "git commit -m 'Add new module'"},
                         f"[main {sha[:7]}] Add new module\n 1 file changed")]
        head = {"type": "session", "id": "s1", "cwd": str(self.repo), "timestamp": "2026-01-01T00:00:00Z"}
        (archive / "s1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [head, *rows]))

    def test_digest_row(self):
        env = {"TRACE_SESSIONS_SETTINGS": str(self.settings), **{name: None for name in ENV_DROP}}
        p = invoke(["query", "SELECT * FROM session_digests", "--format", "json", "--max-bytes", "60000",
                    "--repo", self.repo, "--cache", self.cache], env=env)
        self.assertEqual(p.returncode, 0, p.stdout)
        [row] = p.json()["results"]
        self.assertEqual((row["session"], row["prompt_count"], row["prompts_clipped"]), ("s1", 2, 1))
        self.assertTrue(row["user_prompts"].endswith("now commit"))
        self.assertEqual(json.loads(row["files_modified"]), ["a.py", "new.py", "notes.md"])  # old.py deletion omitted
        self.assertNotIn("files_created", row)
        self.assertEqual(row["commit_count"], 1)
        self.assertIn("Add new module\n\nBody line.", row["commit_messages"])


if __name__ == "__main__":
    unittest.main()
