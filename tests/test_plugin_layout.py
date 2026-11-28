"""The repo is a valid Claude Code plugin + marketplace, and its hooks are portable."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _json(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text())


def test_manifest_matches_version_file():
    m = _json(".claude-plugin/plugin.json")
    assert m["name"] == "skill-router"
    assert m["version"] == (ROOT / "VERSION").read_text().strip()
    assert m["repository"] == "https://github.com/hussi9/skill-router"
    assert m["author"]["name"]


def test_marketplace_lists_the_plugin_at_root():
    mk = _json(".claude-plugin/marketplace.json")
    entry = next(p for p in mk["plugins"] if p["name"] == "skill-router")
    assert entry["source"] == "./"
    assert entry["version"] == _json(".claude-plugin/plugin.json")["version"]


def test_plugin_skill_lives_under_skills_dir():
    text = (ROOT / "skills" / "skill-router" / "SKILL.md").read_text()
    assert re.search(r"(?m)^name: skill-router$", text)
    desc = re.search(r"(?m)^description: (.*)$", text).group(1)
    assert len(desc) <= 1536


def test_legacy_skill_md_is_generated_from_plugin_skill():
    rc = subprocess.run([sys.executable, str(ROOT / "scripts" / "sync_skill_md.py"), "--check"])
    assert rc.returncode == 0
    assert "${CLAUDE_PLUGIN_ROOT}" not in (ROOT / "SKILL.md").read_text()


def test_hooks_use_plugin_root_and_reference_real_scripts():
    hooks = _json("hooks/hooks.json")["hooks"]
    commands = [h["command"] for groups in hooks.values() for g in groups for h in g["hooks"]]
    assert commands
    for c in commands:
        assert "/Users/" not in c and "$HOME" not in c and "~/.claude/skills" not in c, c
    for c in commands:
        for rel in re.findall(r"scripts/([\w.-]+\.(?:py|sh))", c):
            assert (ROOT / "scripts" / rel).is_file(), rel


def test_hooks_cover_every_required_event_once():
    sys.path.insert(0, str(ROOT / "scripts"))
    import doctor  # type: ignore[import-not-found]
    hooks = _json("hooks/hooks.json")["hooks"]
    assert set(doctor.REQUIRED_EVENTS) <= set(hooks)
    router_cmds = [h["command"] for g in hooks["UserPromptSubmit"] for h in g["hooks"]
                   if "router.py" in h["command"]]
    task_brief = [h for g in hooks["PreToolUse"] for h in g["hooks"] if "task_brief.py" in h["command"]]
    assert len(router_cmds) == 1 and len(task_brief) == 1


def test_third_party_attribution_present():
    d = ROOT / "third_party" / "skill-discovery"
    assert (d / "LICENSE").is_file() and (d / "NOTICE").is_file()
    assert "Apache" in (d / "LICENSE").read_text()[:200]
    assert "skill-discovery" in (ROOT / "scripts" / "skill_safety.py").read_text()[:600]
