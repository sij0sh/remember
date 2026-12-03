"""Shared text features: paths, SHAs and error signatures in recorded text; correction openers."""
import os
import re

from . import error_signatures
from ..core.util import canonical_path

# A follow-up that opens by rejecting or redirecting the prior work. A lead to expand, not a verdict.
CORRECTION = re.compile(r"^\W*(no\b|nope\b|wrong\b|revert|undo\b|stop\b|actually\b|instead\b|that'?s not|not what|"
                        r"why did you|don'?t\b|do not\b|this (broke|breaks|is broken)|still (fail|broken|wrong|not))"
                        r"|\b(doesn'?t|didn'?t|does not|did not) work\b|\bbroke (it|the)\b|\bregress", re.IGNORECASE)
_TOKEN = re.compile(r"[\w.~/@+-]+")
_EXT = re.compile(r"\.[A-Za-z0-9]{1,8}$")
_SHA = re.compile(r"\b(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")


def _path(token, root):
    token = token.strip("'\"()[]{}<>").rstrip(".,:;/")
    if "://" in token or not token or token.startswith("@"):
        return None
    if "/" not in token and not _EXT.search(token):
        return None
    if token.startswith(("/", "~")):
        if not root:
            return None
        expanded = os.path.expanduser(token)
        if expanded.startswith("~"):
            return None  # unknown user (~name): never a repository path
        full = canonical_path(expanded).replace(os.sep, "/")
        base = canonical_path(root).replace(os.sep, "/").rstrip("/") + "/"
        return full[len(base):] if full.startswith(base) and len(full) > len(base) else None
    token = token[2:] if token.startswith("./") else token
    return token if token and not token.startswith("../") else None


def features(text, root=None):
    """set[(kind, value)] of paths, SHAs and error signatures in one text."""
    text = str(text or "")
    out = set()
    for token in _TOKEN.findall(text):
        if ("/" in token or "." in token) and not _SHA.fullmatch(token):
            path = _path(token, root)
            if path:
                out.add(("path", path))
    out.update(("sha", sha) for sha in _SHA.findall(text.lower()))
    for exact, family in error_signatures.signature(text):
        out.add(("error_exact", exact))
        out.add(("error_family", family))
    return out
