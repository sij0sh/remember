"""Path classification shared by graph producers: tests and generated/vendored files."""
import re
from pathlib import PurePosixPath


def is_test(path):
    p = PurePosixPath(path)
    return bool(set(p.parts) & {"test", "tests", "__tests__"} or p.name.startswith("test_")
                or p.name == "tests.rs"  # Rust `mod tests;` split into its own file
                or p.name.endswith(("_test.py", "_test.go", "_test.rs"))
                or TEST_SUFFIX.search(p.name))


TEST_SUFFIX = re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$")


# Folders and names that hold built, bundled or third-party code, not project source.
GENERATED_DIRS = {"dist", "vendor", "vendored", "third_party", "third-party", "node_modules", "generated",
                  "__generated__", ".next", ".nuxt", "bower_components"}
GENERATED_NAMES = re.compile(r"(?:\.min\.[cm]?js|\.min\.css|\.bundle\.[cm]?js|_pb2(?:_grpc)?\.pyi?|\.pb\.go"
                             r"|\.generated\.\w+|\.g\.dart)$")
GENERATED_HEADER = re.compile(r"@generated|do not edit|code generated|auto-?generated|regenerate (?:it )?(?:with|by|using)",
                              re.I)
# Declaration files this long are host or library typings, not hand-written project types.
LARGE_DECLARATION = 1000


def generated(path, text):
    """Why a file is generated or vendored, or None; such files are left out of rankings."""
    p = PurePosixPath(path)
    folder = next((part for part in p.parts[:-1] if part in GENERATED_DIRS), None)
    if folder:
        return f"folder:{folder}"
    if GENERATED_NAMES.search(p.name):
        return "name"
    head = "\n".join((text or "").splitlines()[:10])
    if GENERATED_HEADER.search(head):
        return "header"
    if p.name.endswith((".d.ts", ".d.mts", ".d.cts")) and (text or "").count("\n") >= LARGE_DECLARATION:
        return "large_declaration_file"
    return None
