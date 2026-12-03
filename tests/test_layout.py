import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
ENTRYPOINTS = {"remember.py"}
# Downward-only imports between helper subpackages (references/architecture.md).
ALLOWED_DEPS = {
    "core": set(),
    "ingest": {"core"},
    "git": {"core"},
    "graph": {"core"},
    "facts": {"core", "ingest", "git", "graph"},
    "query": {"core", "ingest", "git", "graph", "facts"},
    "ops": {"core", "ingest", "git", "graph", "facts", "query"},
}


def helper_imports(path):
    """Subpackages of `helper` that one module imports, lazy imports included."""
    package = path.relative_to(SCRIPTS).with_suffix("").parts[:-1]  # ("helper", pkg)
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = list(package[:len(package) - node.level + 1])
                parts = base + (node.module.split(".") if node.module else [])
                targets = [parts + [alias.name] for alias in node.names] if len(parts) == 1 else [parts]
            else:
                targets = [(node.module or "").split(".")]
        elif isinstance(node, ast.Import):
            targets = [alias.name.split(".") for alias in node.names]
        else:
            continue
        found |= {t[1] for t in targets if len(t) > 1 and t[0] == "helper"}
    return found


class LayoutTests(unittest.TestCase):
    def test_only_direct_clis_are_executable(self):
        found = {path.relative_to(SCRIPTS).as_posix() for path in SCRIPTS.rglob("*.py")
                 if '__name__ == "__main__"' in path.read_text()}
        self.assertEqual(found, ENTRYPOINTS)

    def test_reference_leaves_stay_small(self):
        leaves = {path.name: path.stat().st_size for path in (ROOT / "references").glob("*.md")}
        self.assertEqual(set(leaves), {"reader.md", "runtime.md", "graph.md", "history.md", "architecture.md"})
        limits = {"history.md": 8 * 1024}  # D153: new evidence behavior needs words; guard still pins regrowth
        for name, size in leaves.items():
            self.assertLessEqual(size, limits.get(name, 6 * 1024), name)
        self.assertLessEqual(sum(leaves.values()), 24 * 1024)

    def test_helper_packages_form_a_dag(self):
        helper = SCRIPTS / "helper"
        self.assertEqual({p.name for p in helper.glob("*.py")}, {"__init__.py"})
        self.assertEqual({p.name for p in helper.iterdir() if p.is_dir() and p.name != "__pycache__"},
                         set(ALLOWED_DEPS))
        violations = []
        for path in sorted(helper.rglob("*.py")):
            pkg = path.relative_to(helper).parts[0]
            if pkg == "__init__.py":
                continue
            for dep in sorted(helper_imports(path) - ALLOWED_DEPS[pkg] - {pkg}):
                violations.append(f"{path.relative_to(SCRIPTS)} imports helper.{dep}")
        self.assertEqual(violations, [])

    def test_helpers_are_a_package(self):
        self.assertTrue((SCRIPTS / "helper" / "__init__.py").is_file())
        self.assertFalse(any("__main__" in path.read_text()
                             for path in (SCRIPTS / "helper").rglob("*.py")))
        for folder in (SCRIPTS / "helper").iterdir():
            if folder.is_dir() and folder.name != "__pycache__":
                self.assertTrue((folder / "__init__.py").is_file(), folder.name)


if __name__ == "__main__":
    unittest.main()
