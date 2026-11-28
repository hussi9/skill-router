#!/usr/bin/env python3
"""Regenerate the legacy root SKILL.md from the plugin skill.

skills/skill-router/SKILL.md is the source of truth (the plugin loads it and
Claude Code substitutes ${CLAUDE_PLUGIN_ROOT}). The root SKILL.md exists only
for the legacy install, a checkout symlinked to ~/.claude/skills/skill-router,
where that variable is not substituted, so its paths are rewritten.

    python3 scripts/sync_skill_md.py          # write SKILL.md
    python3 scripts/sync_skill_md.py --check  # exit 1 if it is out of date
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "skills" / "skill-router" / "SKILL.md"
LEGACY = ROOT / "SKILL.md"
BANNER = ("<!-- Generated from skills/skill-router/SKILL.md by scripts/sync_skill_md.py "
          "for legacy ~/.claude/skills/skill-router installs. Edit the source, not this file. -->\n")


def render() -> str:
    text = SOURCE.read_text(encoding="utf-8")
    text = text.replace("${CLAUDE_PLUGIN_ROOT}", "~/.claude/skills/skill-router")
    head, sep, body = text.partition("\n---\n")
    return head + sep + BANNER + body


def main() -> int:
    want = render()
    if "--check" in sys.argv:
        ok = LEGACY.is_file() and LEGACY.read_text(encoding="utf-8") == want
        if not ok:
            print("SKILL.md is out of date: run python3 scripts/sync_skill_md.py", file=sys.stderr)
        return 0 if ok else 1
    LEGACY.write_text(want, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
