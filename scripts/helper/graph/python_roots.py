"""Python import roots a project declares, read statically; nothing is imported or executed.

Two sources, both repo-relative:

- Build/test configuration: pytest ``pythonpath`` (``pyproject.toml``, ``pytest.ini``,
  ``setup.cfg``), setuptools ``package-dir`` ("" key) and ``packages.find.where``.
  These apply to every file.
- Literal ``sys.path.insert(i, EXPR)`` / ``sys.path.append(EXPR)`` in test files, where
  EXPR is built only from ``__file__``, ``Path``/``os.path`` calls, ``.parent``/``.parents[N]``,
  ``/`` and string constants (module-level names assigned that way count too). Such a root
  applies to files under the declaring file's folder (the test tree it bootstraps).

Anything else (environment variables, computed strings, site-packages) is ignored.
"""
import ast
import configparser
import posixpath

try:
    import tomllib
except ImportError:  # pragma: no cover - Python < 3.11 is unsupported at runtime
    tomllib = None

CONFIGS = ("pyproject.toml", "pytest.ini", "setup.cfg")
MAX_TEXT = 512 * 1024
# A sys.path edit sits in a bootstrap file; scanning only files that mention it keeps this cheap.
MARKER = "sys.path"


def _norm(base, rel):
    joined = posixpath.normpath(posixpath.join(base, rel)) if rel not in ("", ".") else posixpath.normpath(base or ".")
    if joined == ".":
        return ""
    return None if joined == ".." or joined.startswith("../") or joined.startswith("/") else joined


def _strings(value):
    if isinstance(value, str):
        return value.split()
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def config_roots(paths, read):
    """[(root, source)] from build/test configuration files anywhere in the worktree."""
    out = []
    for path in sorted(p for p in paths if posixpath.basename(p) in CONFIGS):
        text = read(path)
        if not text or len(text) > MAX_TEXT:
            continue
        base = posixpath.dirname(path)
        values = []
        if path.endswith("pyproject.toml") and tomllib:
            try:
                data = tomllib.loads(text)
            except (tomllib.TOMLDecodeError, ValueError):
                continue
            tool = data.get("tool") or {}
            values += _strings(((tool.get("pytest") or {}).get("ini_options") or {}).get("pythonpath"))
            setuptools = tool.get("setuptools") or {}
            package_dir = setuptools.get("package-dir")
            if isinstance(package_dir, dict) and isinstance(package_dir.get(""), str):
                values.append(package_dir[""])
            find = (setuptools.get("packages") or {}).get("find") if isinstance(setuptools.get("packages"), dict) else None
            values += _strings((find or {}).get("where"))
        else:
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read_string(text)
            except configparser.Error:
                continue
            section = "pytest" if path.endswith("pytest.ini") else "tool:pytest"
            if parser.has_option(section, "pythonpath"):
                values += parser.get(section, "pythonpath").split()
            if path.endswith("setup.cfg") and parser.has_option("options", "package_dir"):
                for line in parser.get("options", "package_dir").splitlines():
                    key, sep, value = line.partition("=")
                    if sep and not key.strip():
                        values.append(value.strip())
        for value in values:
            root = _norm(base, value)
            if root is not None:
                out.append((root, path))
    return out


class _Eval:
    """Static evaluation of path expressions to ('file'|'dir', repo-relative path) or None."""

    def __init__(self, path):
        self.path = path
        self.names = {}

    def value(self, node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return ("str", node.value)
        if isinstance(node, ast.Name):
            if node.id == "__file__":
                return ("file", self.path)
            return self.names.get(node.id)
        if isinstance(node, ast.Attribute):
            inner = self.value(node.value)
            if node.attr == "parent" and inner and inner[0] in ("file", "dir"):
                return ("dir", posixpath.dirname(inner[1]))
            return None
        if isinstance(node, ast.Subscript):
            inner = node.value
            index = node.slice
            if (isinstance(inner, ast.Attribute) and inner.attr == "parents"
                    and isinstance(index, ast.Constant) and isinstance(index.value, int) and index.value >= 0):
                base = self.value(inner.value)
                if base and base[0] in ("file", "dir"):
                    folder = posixpath.dirname(base[1]) if base[0] == "file" else base[1]
                    for _ in range(index.value):
                        if not folder:
                            return None
                        folder = posixpath.dirname(folder)
                    return ("dir", folder)
            return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left, right = self.value(node.left), self.value(node.right)
            if left and right and left[0] in ("file", "dir") and right[0] == "str":
                joined = _norm(left[1] if left[0] == "dir" else posixpath.dirname(left[1]), right[1])
                return ("dir", joined) if joined is not None else None
            return None
        if isinstance(node, ast.Call):
            return self.call(node)
        return None

    def call(self, node):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
        args = [self.value(a) for a in node.args]
        if name in ("resolve", "absolute", "expanduser") and isinstance(func, ast.Attribute) and not node.args:
            return self.value(func.value)
        if name in ("Path", "PurePath", "PosixPath", "str", "abspath", "realpath", "normpath", "fspath") \
                and len(args) == 1:
            return args[0]
        if name == "dirname" and len(args) == 1 and args[0] and args[0][0] in ("file", "dir"):
            return ("dir", posixpath.dirname(args[0][1]))
        if name in ("join", "joinpath") and args:
            parts = args if name == "join" else [self.value(func.value), *args]
            head, *rest = parts
            if not head or head[0] not in ("file", "dir") or not all(p and p[0] == "str" for p in rest):
                return None
            folder = head[1] if head[0] == "dir" else posixpath.dirname(head[1])
            joined = _norm(folder, posixpath.join(*[p[1] for p in rest])) if rest else folder
            return ("dir", joined) if joined is not None else None
        return None


def _is_sys_path_edit(node):
    func = node.func
    return (isinstance(func, ast.Attribute) and func.attr in ("insert", "append")
            and isinstance(func.value, ast.Attribute) and func.value.attr == "path"
            and isinstance(func.value.value, ast.Name) and func.value.value.id == "sys")


def file_roots(path, text):
    """Repo-relative roots one file adds to sys.path with literal expressions."""
    if not text or MARKER not in text or len(text) > MAX_TEXT:
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    ev = _Eval(path)
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            found = ev.value(stmt.value)
            if found:
                ev.names[stmt.targets[0].id] = found
    roots = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_sys_path_edit(node) and node.args:
            found = ev.value(node.args[-1])
            if found and found[0] == "dir" and found[1] is not None and found[1] not in roots:
                roots.append(found[1])
    return roots


def declared(paths, read, is_test):
    """[(scope_dir, root, source)]; scope '' means the whole worktree."""
    out = [("", root, source) for root, source in config_roots(paths, read)]
    for path in sorted(p for p in paths if p.endswith(".py") and is_test(p)):
        for root in file_roots(path, read(path)):
            out.append((posixpath.dirname(path), root, path))
    return out
