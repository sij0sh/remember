"""Read-through curation: opt-in gates, atomic cooldown, and a stdlib detached spawn."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from helper import curate_trigger, discovery  # noqa: E402
from helper.graph_store import Store  # noqa: E402

FAKE_CURATOR = """
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
packet = json.loads(Path(args[args.index("--packet") + 1]).read_text())
seen = {"argv": args, "packet": packet,
        "no_curate": os.environ.get("REMEMBER_NO_CURATE"),
        "session_dir": os.environ.get("PI_CODING_AGENT_SESSION_DIR"),
        "cwd": os.getcwd()}
Path(os.environ["FAKE_OUT"]).write_text(json.dumps(seen))
"""


def config(**overrides):
    base = {"enabled": True, "model": "commandcode/deepseek/deepseek-v4.1-flash", "thinking": "low",
            "command": None, "cooldown_seconds": 1800, "timeout_seconds": 60}
    base.update(overrides)
    return base


def note(freshness="current", lifecycle="active", cites=(), kind="scar"):
    return {"cite": "curate-1@3#abcdef123456", "kind": kind, "freshness": freshness, "lifecycle": lifecycle,
            "source_cites": list(cites), "bound_paths": ["src/app.py"]}


def lead(ref="coding-1@2#abcdef123456", category="pitfall", evidence="human"):
    return {"ref": ref, "categories": [category], "evidence": evidence, "excerpt": "lock order", "kinds": []}


class GateTests(unittest.TestCase):
    def test_recursion_guard_opt_in_and_operation_are_blockers(self):
        guarded = curate_trigger.evaluate("investigate", ("raw", "notes"), [note()], [], [lead()],
                                          config(), {"REMEMBER_NO_CURATE": "1"})
        self.assertEqual((guarded["eligible"], guarded["reasons"]), (False, ["recursion_guard"]))
        disabled = curate_trigger.evaluate("investigate", ("raw", "notes"), [note()], [], [lead()],
                                           config(enabled=False), {})
        self.assertIn("disabled", disabled["reasons"])
        for operation in ("map", "query", "signals"):
            verdict = curate_trigger.evaluate(operation, ("raw", "notes"), [note()], [], [lead()], config(), {})
            self.assertFalse(verdict["eligible"])
            self.assertIn("operation_not_view", verdict["reasons"])

    def test_raw_only_layer_is_never_curated(self):
        verdict = curate_trigger.evaluate("investigate", ("raw",), [note("stale")], [], [lead(), lead("b@1#000000000000")],
                                          config(), {})
        self.assertEqual((verdict["eligible"], verdict["triggers"]), (False, []))
        self.assertIn("raw_only", verdict["reasons"])

    def test_stale_hit_fires_on_drifted_or_stale_entries(self):
        for freshness in ("drifted", "stale"):
            verdict = curate_trigger.evaluate("investigate", ("raw", "notes"), [note(freshness)], [], [], config(), {})
            self.assertEqual((verdict["eligible"], verdict["triggers"]), (True, ["stale_hit"]))
        fresh = curate_trigger.evaluate("investigate", ("raw", "notes"), [note("current")], [], [], config(), {})
        self.assertEqual((fresh["eligible"], fresh["triggers"]), (False, []))
        # A superseded row is history: its freshness never triggers work.
        retired = note("stale", lifecycle="superseded")
        self.assertEqual(curate_trigger.evaluate("investigate", ("notes",), [retired], [], [], config(), {})["triggers"], [])

    def test_uncurated_signal_cluster_needs_two_uncovered_leads(self):
        two = [lead("a@1#111111111111", "pitfall"), lead("b@2#222222222222", "decision", "assistant_claim")]
        verdict = curate_trigger.evaluate("investigate", ("raw", "notes"), [], [], two, config(), {})
        self.assertEqual(verdict["triggers"], ["uncurated_signal_cluster"])
        self.assertFalse(curate_trigger.evaluate("investigate", ("raw", "notes"), [], [], two[:1], config(), {})["eligible"])
        cited = [note(cites=[item["ref"] for item in two])]
        self.assertEqual(curate_trigger.evaluate("investigate", ("raw", "notes"), cited, [], two, config(), {})["triggers"], [])
        curated = [lead("c@3#333333333333", "pitfall", "curated_note")]
        self.assertFalse(curate_trigger.evaluate("investigate", ("raw", "notes"), [], [], curated, config(), {})["eligible"])


class ConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.settings = self.home / "settings.json"
        self.patch = mock.patch.object(discovery, "SETTINGS", self.settings)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def write(self, block):
        self.settings.write_text(json.dumps({"journal": block}))

    def test_defaults_ship_disabled_at_low_thinking(self):
        cfg = curate_trigger.settings()
        self.assertEqual((cfg["enabled"], cfg["thinking"]), (False, "low"))
        self.assertEqual(cfg["model"], "commandcode/deepseek/deepseek-v4.1-flash")
        self.assertEqual(cfg["command"], None)

    def test_settings_block_and_env_overrides(self):
        self.write({"enabled": True, "model": "other/model-x", "thinking": "high", "cooldown_seconds": 5,
                    "command": "node /opt/curate.mjs"})
        cfg = curate_trigger.settings()
        self.assertEqual((cfg["enabled"], cfg["model"], cfg["thinking"], cfg["cooldown_seconds"]),
                         (True, "other/model-x", "high", 5))
        self.assertEqual(cfg["command"], ["node", "/opt/curate.mjs"])
        with mock.patch.dict(os.environ, {"REMEMBER_CURATE": "0", "REMEMBER_CURATOR_MODEL": "env/model",
                                           "REMEMBER_CURATOR_THINKING": "minimal",
                                           "REMEMBER_CURATOR_CMD": "python3 /tmp/fake.py"}, clear=False):
            env_cfg = curate_trigger.config()
        self.assertEqual((env_cfg["enabled"], env_cfg["model"], env_cfg["thinking"]),
                         (False, "env/model", "minimal"))
        self.assertEqual(env_cfg["command"], ["python3", "/tmp/fake.py"])

    def test_default_command_is_the_shipped_runner(self):
        self.assertEqual(curate_trigger.command(curate_trigger.settings()),
                         ["node", str(ROOT / "scripts" / "curate.mjs")])


class CooldownTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo, self.cache = self.home / "repo", self.home / "cache"
        self.repo.mkdir()
        (self.repo / "src").mkdir()
        (self.repo / "src" / "app.py").write_text("x = 1" + chr(10))
        self.store = Store(self.repo, self.cache)

    def test_lock_lives_in_the_cache_and_is_atomic(self):
        cfg = config()
        self.assertTrue(curate_trigger.claim(self.store, "goal", "a" * 40, cfg))
        lock = curate_trigger.lock_path(self.store, "goal", "a" * 40)
        self.assertTrue(lock.is_file())
        self.assertTrue(str(lock).startswith(str(self.store.path)))
        # A second request at the same (target, HEAD) inside the window is skipped, not queued.
        self.assertFalse(curate_trigger.claim(self.store, "goal", "a" * 40, cfg))
        self.assertFalse(curate_trigger.cooling(self.store, "goal", "b" * 40, cfg))
        self.assertTrue(curate_trigger.cooling(self.store, "goal", "a" * 40, cfg))
        self.assertFalse(curate_trigger.cooling(self.store, "goal", "a" * 40, cfg, now=time.time() + 4000))
        # Nothing was written inside the analyzed repository.
        self.assertEqual(sorted(p.name for p in self.repo.rglob("*")), ["app.py", "src"])


class SpawnTests(CooldownTests):
    def setUp(self):
        super().setUp()
        self.script = self.home / "fake_curate.py"
        self.script.write_text(FAKE_CURATOR)
        self.out = self.home / "seen.json"
        self.sessions = self.home / "sessions"
        self.sessions.mkdir()
        settings = self.home / "settings.json"
        settings.write_text(json.dumps({"recordings": {"pi": [str(self.sessions)]}, "journal": {"enabled": True}}))
        self.patch = mock.patch.object(discovery, "SETTINGS", settings)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.env = {"FAKE_OUT": str(self.out)}
        self.cfg = config(command=[sys.executable, str(self.script)])

    def tearDown(self):
        # Detached children exit on their own; let them finish so the interpreter reaps them quietly.
        time.sleep(0.3)

    def seen(self, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.out.is_file():
                return json.loads(self.out.read_text())
            time.sleep(0.05)
        self.fail("the fake curator never ran")

    def test_spawn_passes_the_bounded_packet_and_child_environment(self):
        decision = curate_trigger.maybe_spawn(self.store, "investigate", ("raw", "notes"), cfg=self.cfg,
                                              env=self.env, goal="export lock order", paths=["src/app.py"],
                                              head="a" * 40, notes=[note("stale")], leads=[lead()])
        self.assertTrue(decision["eligible"], decision)
        seen = self.seen()
        argv = seen["argv"]
        self.assertEqual(argv[argv.index("--repo") + 1], str(self.store.root))
        self.assertEqual(argv[argv.index("--model") + 1], "commandcode/deepseek/deepseek-v4.1-flash")
        self.assertEqual(argv[argv.index("--thinking") + 1], "low")
        self.assertEqual(argv[argv.index("--timeout") + 1], "60")
        self.assertEqual(argv[argv.index("--packet") + 1], decision["packet"])
        self.assertEqual(seen["no_curate"], "1")
        self.assertEqual(seen["session_dir"],
                         str(self.sessions / "_journal" / ("--" + str(self.repo).strip(os.sep).replace(os.sep, "-") + "--")))
        self.assertEqual(seen["packet"]["schema"], "remember_curate_packet/v1")
        self.assertEqual(seen["packet"]["goal"], "export lock order")
        self.assertEqual(len(seen["packet"]["notes"]), 1)

    def test_packet_stays_under_the_byte_cap(self):
        many = [lead(f"coding-{index}@2#abcdef12345{index}", "pitfall") for index in range(200)]
        text = curate_trigger.packet("investigate", ("notes",), "export", ["src/app.py"], [],
                                     "a" * 40, [note()], [], many)
        self.assertLessEqual(len(text.encode("utf-8")), curate_trigger.MAX_PACKET_BYTES)
        self.assertLessEqual(len(json.loads(text)["leads"]), curate_trigger.MAX_LEADS)

    def test_a_failing_curator_never_blocks_the_foreground(self):
        broken = self.home / "boom.py"
        broken.write_text("raise SystemExit(3)\n")
        started = time.time()
        decision = curate_trigger.maybe_spawn(self.store, "inspect", ("raw", "notes"),
                                              cfg=config(command=[sys.executable, str(broken)]), env={},
                                              goal="src/app.py", paths=["src/app.py"], head="b" * 40,
                                              notes=[note("stale")])
        self.assertLess(time.time() - started, 5.0)
        self.assertTrue(decision["eligible"], decision)
        self.assertIsInstance(decision["spawned"], int)
        self.assertEqual(sorted(p.name for p in self.repo.rglob("*")), ["app.py", "src"])

    def test_cooldown_blocks_the_second_identical_spawn(self):
        first = curate_trigger.maybe_spawn(self.store, "investigate", ("raw", "notes"), cfg=self.cfg,
                                           env=self.env, goal="export", head="a" * 40, notes=[note("stale")])
        self.assertTrue(first["eligible"])
        second = curate_trigger.maybe_spawn(self.store, "investigate", ("raw", "notes"), cfg=self.cfg,
                                            env=self.env, goal="export", head="a" * 40, notes=[note("stale")])
        self.assertEqual((second["eligible"], second["reasons"]), (False, ["cooldown"]))
        moved = curate_trigger.maybe_spawn(self.store, "investigate", ("raw", "notes"), cfg=self.cfg,
                                           env=self.env, goal="export", head="c" * 40, notes=[note("stale")])
        self.assertTrue(moved["eligible"])
        self.seen()


class HookTests(unittest.TestCase):
    """The runtime hook: curation runs only through the gates, and only after the answer is built."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo, self.cache, self.archive = self.home / "repo", self.home / "cache", self.home / "archive"
        self.repo.mkdir()
        self.archive.mkdir()
        self.sessions = self.home / "sessions"
        self.sessions.mkdir()
        (self.repo / "ui").mkdir()
        (self.repo / "ui" / "export-button.tsx").write_text("export function ExportButton() {}\n")
        for args in (("init", "-q", "."), ("add", "-A"), ("commit", "-qm", "Add export button")):
            subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=T", "-c", "user.email=t@e", *args],
                           check=True, capture_output=True)
        rows = [{"type": "session", "id": "coding-1", "cwd": str(self.repo), "version": "3",
                 "timestamp": "2026-12-01T09:00:00Z"}]
        turns = [("user", "Add a CSV export for the table"),
                 ("fail", "npm test -- export", "TypeError: blob is not a function"),
                 ("assistant", "I patched the export with a polyfill."),
                 ("user", "No, revert that polyfill; it breaks Safari.")]
        for index, turn in enumerate(turns):
            stamp = f"2026-12-01T09:00:{index:02d}Z"
            if turn[0] == "user":
                message = {"role": "user", "content": turn[1]}
            elif turn[0] == "assistant":
                message = {"role": "assistant", "content": [{"type": "text", "text": turn[1]}]}
            else:
                message = {"role": "assistant", "content": [{"type": "toolCall", "id": f"c{index}", "name": "bash",
                                                           "arguments": {"command": turn[1]}}]}
            rows.append({"type": "message", "id": f"m{index}", "parentId": None if index == 0 else f"m{index - 1}",
                         "timestamp": stamp, "message": message})
            if turn[0] == "fail":
                rows.append({"type": "message", "id": f"m{index}r", "parentId": f"m{index}", "timestamp": stamp,
                             "message": {"role": "toolResult", "toolCallId": f"c{index}", "toolName": "bash",
                                         "isError": True, "content": [{"type": "text", "text": turn[2]}]}})
        (self.archive / "coding-1.jsonl").write_text("".join(json.dumps(row) + chr(10) for row in rows))
        self.settings = self.home / "settings.json"
        self.settings.write_text(json.dumps({"recordings": {"pi": [str(self.sessions)]},
                                             "journal": {"enabled": False}}))
        self.script = self.home / "fake_curate.py"
        self.script.write_text(FAKE_CURATOR)
        self.out = self.home / "seen.json"

    def investigate(self, env):
        from support import invoke
        return invoke(["investigate", "export", "--repo", str(self.repo), "--cache", str(self.cache),
                       "--recordings", str(self.archive), "--max-bytes", "60000", "--format", "json"],
                      env={"TRACE_SESSIONS_SETTINGS": str(self.settings), "FAKE_OUT": str(self.out), **env})

    def test_disabled_curation_never_spawns(self):
        p = self.investigate({"REMEMBER_CURATE": "0"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("curation", p.json()["scope"])
        time.sleep(0.2)
        self.assertFalse(self.out.exists())

    def test_enabled_curation_spawns_once_after_the_answer(self):
        p = self.investigate({"REMEMBER_CURATE": "1",
                              "REMEMBER_CURATOR_CMD": f"{sys.executable} {self.script}"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = p.json()
        self.assertIn("uncurated_signal_cluster", out["scope"]["curation"]["triggers"])
        deadline = time.time() + 8
        while not self.out.exists() and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.out.exists(), "the curator never ran")
        seen = json.loads(self.out.read_text())
        self.assertEqual(seen["packet"]["operation"], "investigate")
        self.assertTrue(seen["packet"]["leads"])
        self.assertEqual(seen["no_curate"], "1")
        # The recursion guard: a curator session never triggers another curator.
        p = self.investigate({"REMEMBER_CURATE": "1", "REMEMBER_NO_CURATE": "1",
                              "REMEMBER_CURATOR_CMD": f"{sys.executable} {self.script}"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("curation", p.json()["scope"])
        time.sleep(0.3)

class RunnerSyntaxTests(unittest.TestCase):
    """A runner syntax error would otherwise ship green: CI only runs ruff and unittest."""

    def test_shipped_runner_passes_node_check(self):
        if shutil.which("node") is None:
            self.skipTest("node is not installed")
        runner = ROOT / "scripts" / "curate.mjs"
        proc = subprocess.run(["node", "--check", str(runner)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_runner_requires_a_packet(self):
        if shutil.which("node") is None:
            self.skipTest("node is not installed")
        proc = subprocess.run(["node", str(ROOT / "scripts" / "curate.mjs")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("packet", proc.stderr)


if __name__ == "__main__":
    unittest.main()
