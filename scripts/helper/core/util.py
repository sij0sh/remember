"""Dependency-free primitives shared by every layer: hashing, path spelling, Git exec, payload text."""
import hashlib
import json
import subprocess
from pathlib import Path

from .budget import timeout


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def canonical_path(name):
    """One spelling for one file: compare paths after resolve(), not literally.

    Symlinked roots (/var vs /private/var, macOS tempdirs) and NTFS short names
    or junctions make the same file spell differently mid-run: argv helpers resolve
    paths while recorded refs keep the harness spelling. Absolute fallback keeps
    the comparison total for paths whose ancestors are unreadable or missing.
    """
    try:
        return str(Path(name).expanduser().resolve())
    except OSError:
        return str(Path(name).absolute())


def git_exec(root, *args):
    try:
        p = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args],
                           capture_output=True, timeout=timeout(30))
        return p.stdout.decode("utf-8", "surrogateescape") if p.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def content_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(str(x.get("text", "")) for x in value if isinstance(x, dict) and x.get("type") in ("text", "input_text", "output_text"))
    return ""


def value_text(value):
    """Plain text from a recorded payload value without losing container text."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        text = content_text(value)
        if text:
            return text
        parts = []
        for item in value:
            if isinstance(item, dict):
                inner = item.get("content")
                if isinstance(inner, str):
                    parts.append(inner)
                elif isinstance(inner, list):
                    parts.append(content_text(inner))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=True)
    return "" if value is None else str(value)
