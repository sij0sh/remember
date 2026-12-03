"""Per-file language detection and symbol/import rows: tree-sitter where available, else Python ast."""
import ast
import re
from pathlib import PurePosixPath

from . import code_symbols

LANGUAGES = {".py": "python", ".pyi": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
             ".jsx": "javascript", ".ts": "typescript", ".mts": "typescript", ".cts": "typescript",
             ".tsx": "typescript", ".go": "go", ".rs": "rust",
             ".java": "java", ".kt": "kotlin", ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp",
             ".hpp": "cpp", ".cs": "csharp", ".rb": "ruby", ".php": "php", ".swift": "swift",
             ".sh": "shell", ".bash": "shell", ".zsh": "shell", ".sql": "sql", ".md": "markdown",
             ".rst": "rst", ".txt": "text", ".json": "json", ".jsonl": "jsonl", ".yaml": "yaml",
             ".yml": "yaml", ".toml": "toml", ".ini": "ini", ".cfg": "ini", ".html": "html",
             ".css": "css", ".scss": "css", ".xml": "xml", ".csv": "csv", ".lua": "lua"}
# Interpreter token: (language, extension whose parser reads it, if any).
SHEBANGS = {"sh": ("shell", ".sh"), "bash": ("shell", ".sh"), "dash": ("shell", ".sh"), "zsh": ("shell", None),
            "python": ("python", None), "python3": ("python", None)}


def _shebang(data):
    """(language, parse extension) from an extensionless file's `#!` line; never executed."""
    line = data[:256].split(b"\n", 1)[0].decode("utf-8", "replace")
    if not line.startswith("#!"):
        return None
    return next((SHEBANGS[token] for token in re.split(r"[^A-Za-z0-9]+", line[2:]) if token in SHEBANGS), None)


def _symbols(text, repo_id, path, tree=None):
    """Definitions and imports from Python's ast; nested names are dotted qualnames."""
    tree = tree or ast.parse(text, filename=path)
    rows = []

    def visit(node, parents):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                kind = ("class" if isinstance(child, ast.ClassDef)
                        else "method" if parents and parents[-1][1] == "class"
                        else "async_function" if isinstance(child, ast.AsyncFunctionDef) else "function")
                names = [name for name, _ in parents] + [child.name]
                rows.append({"repo_id": repo_id, "path": path, "kind": kind, "name": child.name,
                             "qualname": ".".join(names), "parent": ".".join(names[:-1]) or None,
                             "module": None, "line": child.lineno, "end_line": child.end_lineno,
                             "parser": "python-ast", "language": "python",
                             "node_kind": type(child).__name__})
                visit(child, parents + [(child.name, "class" if kind == "class" else "function")])
            elif isinstance(child, (ast.Import, ast.ImportFrom)):
                module = child.module if isinstance(child, ast.ImportFrom) else None
                if isinstance(child, ast.ImportFrom) and child.level:
                    module = "." * child.level + (module or "")
                for alias in child.names:
                    rows.append({"repo_id": repo_id, "path": path, "kind": "import",
                                 "name": alias.asname or alias.name,
                                 "qualname": (module + alias.name if module.endswith(".") else f"{module}.{alias.name}")
                                             if module else alias.name,
                                 "parent": ".".join(name for name, _ in parents) or None,
                                 "module": module or alias.name, "line": child.lineno,
                                 "end_line": child.end_lineno, "parser": "python-ast",
                                 "language": "python", "node_kind": type(child).__name__})
            else:
                visit(child, parents)

    visit(tree, [])
    return rows


def parse_symbols(data, text, repo_id, path, language, parse_ext, keep=None):
    """(rows, parse_state, error) for one file's content; never raises for bad source.
    `keep(tree)` receives a successfully parsed Python ast so callers need not parse again."""
    if code_symbols.supported(parse_ext):
        try:
            found, error = code_symbols.symbols(data, repo_id, path, parse_ext)
        except code_symbols.ParserUnavailable as error:
            return [], "parser_unavailable", str(error)[:300]
        return found, "parsed_with_errors" if error else "parsed", error
    if language != "python":
        return [], "unsupported", None
    try:
        tree = ast.parse(text, filename=path)
        rows = _symbols(text, repo_id, path, tree)
        if keep:
            keep(tree)
        return rows, "parsed", None
    except (SyntaxError, ValueError, RecursionError) as error:
        return [], "syntax_error", str(error)[:300]


def language_of(path, data):
    """(language, parse extension) from the extension, or from a shebang when there is none."""
    ext = PurePosixPath(path).suffix.lower()
    if ext:
        return LANGUAGES.get(ext), ext
    return _shebang(data) or (None, None)
