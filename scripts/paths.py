"""paths.py — where skill-router's code, personal config and state live.

The router can run from three places, and must find the same files from each:

  plugin       ~/.claude/plugins/cache/<marketplace>/skill-router/<version>/
               (or the source checkout, for a marketplace added from a local path)
  legacy       ~/.claude/skills/skill-router/   (a copy or a symlink to a checkout)
  checkout     wherever the repository is cloned (tests, development)

Code is found from this file's own location, never from a hard-coded home path.
State is never written next to the code: a plugin's root changes with every
version and Claude Code may delete old version directories. Durable state stays
in ~/.claude/skill_router_* (unchanged since v1, so upgrading keeps history and
learned data). ``CLAUDE_PLUGIN_DATA`` is deliberately not used for learned state
because Claude Code deletes it on uninstall.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent


def claude_dir() -> Path:
    return Path.home() / ".claude"


def is_plugin_install(root: Path = ROOT) -> bool:
    """True when this copy runs as a Claude Code plugin (manifest beside it)."""
    return (root / ".claude-plugin" / "plugin.json").is_file() and (
        bool(os.environ.get("CLAUDE_PLUGIN_ROOT"))
        or "/plugins/cache/" in str(root).replace(os.sep, "/")
        or plugin_enabled()
    )


def plugin_enabled(settings: Optional[dict] = None) -> bool:
    """Is a skill-router plugin enabled in the user's settings.json?"""
    if settings is None:
        import json
        try:
            settings = json.loads((claude_dir() / "settings.json").read_text())
        except (OSError, ValueError):
            return False
    enabled = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    if not isinstance(enabled, dict):
        return False
    return any(k.split("@", 1)[0] == "skill-router" and v is True for k, v in enabled.items())


def personal_file() -> Path:
    """SKILL.personal.md — project routes, chains, projects. Personal, never shipped.

    Resolution order (first that exists wins):
      1. $SKILL_ROUTER_PERSONAL_FILE
      2. ~/.claude/skill-router/SKILL.personal.md   (survives plugin updates)
      3. <root>/SKILL.personal.md                    (legacy copy / checkout)
      4. ~/.claude/skills/skill-router/SKILL.personal.md (legacy install)
    When none exists, returns (2) so writers create it in the durable place.
    """
    env = os.environ.get("SKILL_ROUTER_PERSONAL_FILE")
    if env:
        return Path(env).expanduser()
    durable = claude_dir() / "skill-router" / "SKILL.personal.md"
    for cand in (durable, ROOT / "SKILL.personal.md",
                 claude_dir() / "skills" / "skill-router" / "SKILL.personal.md"):
        if cand.is_file():
            return cand
    return durable


def script(name: str) -> str:
    """Absolute path of one of the router's scripts, for messages the model reads."""
    return str(SCRIPTS / name)
