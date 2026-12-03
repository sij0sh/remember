"""Pick the GraphProvider for one invocation."""
from .builtin import BuiltinGraphProvider


def resolve_provider(root, cache=None):
    return BuiltinGraphProvider(root, cache)
