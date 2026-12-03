"""Filesystem anchors for the skill; the only module that locates files relative to the package."""
from pathlib import Path

HELPER_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = HELPER_ROOT.parent
SKILL_ROOT = SCRIPTS_ROOT.parent
PROFILES_DIR = SCRIPTS_ROOT / "profiles"
ENTRYPOINT = SCRIPTS_ROOT / "remember.py"
DEFAULT_SETTINGS = SKILL_ROOT / "settings.json"
