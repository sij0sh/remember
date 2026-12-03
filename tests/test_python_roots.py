"""Declared Python import roots (pytest/setuptools config, literal sys.path edits) and unknown preset counts."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from graph_fixture import GraphCase  # noqa: E402
from support import TS_PARSER  # noqa: E402
from test_import_targets import imp, resolve  # noqa: E402
from test_stress_fixes import commit_all  # noqa: E402

from helper.graph import python_roots  # noqa: E402

BOOT_FORMS = {
    'ROOT = Path(__file__).resolve().parents[1]\nsys.path.insert(0, str(ROOT / "scripts"))\n': ["scripts"],
    'sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))\n': ["scripts"],
    'sys.path.append(os.path.join(os.path.dirname(__file__), "..", "scripts"))\n': ["scripts"],
    'HERE = os.path.dirname(os.path.abspath(__file__))\nsys.path.insert(0, os.path.join(HERE, "..", "lib"))\n': ["lib"],
    'sys.path.insert(0, os.environ["X"])\n': [],                       # not static
    'sys.path.insert(0, str(Path(__file__).parents[5] / "x"))\n': [],  # above the repository
    'paths = ["sys.path"]\n': [],                                    # mention only
}


class RootTests(unittest.TestCase):
    def test_literal_sys_path_forms(self):
        for text, want in BOOT_FORMS.items():
            self.assertEqual(python_roots.file_roots("tests/support.py", text), want, text)

    def test_config_roots(self):
        files = {
            "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["app", "."]\n'
                              '[tool.setuptools]\npackage-dir = {"" = "src"}\n',
            "sub/pytest.ini": "[pytest]\npythonpath = lib\n",
            "setup.cfg": "[options]\npackage_dir =\n    =pkgsrc\n",
        }
        roots = sorted(root for root, _ in python_roots.config_roots(list(files), files.get))
        self.assertEqual(roots, ["", "app", "pkgsrc", "src", "sub/lib"])

    def test_declared_root_resolves_after_conventional_roots(self):
        paths = ["scripts/engine/__init__.py", "scripts/engine/prompts.py", "tests/support.py",
                 "tests/test_cli.py", "other/test_x.py", "engine2/x.py"]
        files = {"tests/support.py": 'import sys\nfrom pathlib import Path\n'
                                     'sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))\n'}
        got, _ = resolve(paths, [
            imp("tests/test_cli.py", "python", "engine.prompts"),
            imp("other/test_x.py", "python", "engine.prompts"),  # outside the bootstrapped tree
            imp("tests/test_cli.py", "python", "engine2.x"),     # conventional root wins
        ], files)
        self.assertEqual(got, [("scripts/engine/prompts.py", "resolved", "python_declared_root"),
                               (None, "not_in_repo", "python_module"),
                               ("engine2/x.py", "resolved", "python_module")])


class PresetTests(GraphCase):
    def test_bootstrapped_tests_link_to_code(self):
        self.write("scripts/engine/__init__.py", "")
        self.write("scripts/engine/prompts.py", "def render():\n    return 1\n")
        self.write("tests/support.py", "import sys\nfrom pathlib import Path\n"
                                       "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))\n")
        self.write("tests/test_prompts.py", "import support\nfrom engine.prompts import render\n")
        orphans = self.cli("query", "--preset", "orphan_tests")["results"]
        self.assertNotIn("tests/test_prompts.py", {r["path"] for r in orphans})

    @unittest.skipIf(TS_PARSER, "TypeScript grammar installed: no parser gap to report")
    def test_unparsed_files_report_unknown_not_zero(self):
        self.write("src/relay.ts", "export const relay = 1;\n")
        self.write("src/caller.ts", "import { relay } from './relay';\n")
        self.write("test/relay.test.ts", "import { relay } from '../src/relay';\n")
        commit_all(self.repo)
        hot = {r["path"]: r for r in self.cli("query", "--preset", "untested_hotspots")["results"]}
        self.assertEqual(hot["src/relay.ts"]["test_edges"], "unknown")
        self.assertEqual(hot["src/relay.ts"]["fan_in"], "unknown")
        orphans = {r["path"] for r in self.cli("query", "--preset", "orphan_tests")["results"]}
        self.assertNotIn("test/relay.test.ts", orphans)  # unknown and low churn: not listed as orphan


if __name__ == "__main__":
    unittest.main()
