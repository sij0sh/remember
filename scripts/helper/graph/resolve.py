"""Pick the GraphProvider for one invocation: --graph-cmd, else $REMEMBER_GRAPH_CMD, else built-in."""
from .builtin import BuiltinGraphProvider
from .external import SubprocessGraphProvider, from_environment


def resolve_provider(root, cache=None, graph_cmd=None):
    env_cmd, provider_id = from_environment()
    command = graph_cmd or env_cmd
    if command:
        return SubprocessGraphProvider(root, cache, command, provider_id=provider_id)
    return BuiltinGraphProvider(root, cache)
