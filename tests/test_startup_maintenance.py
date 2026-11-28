"""Offline regression coverage for shared startup maintenance and project overlays."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import build_catalog
import build_index
import catalog_store
import startup_maintenance as maintenance


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="router-maintenance-")
        self.home = Path(self.tmp.name)
        self.claude = self.home / ".claude"
        self.claude.mkdir()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.multiple(build_catalog,
            HOME=self.home, OUTPUT=self.claude / "skill_router_catalog.json",
            CLAUDE_SKILLS=self.claude / "skills", CLAUDE_COMMANDS=self.claude / "commands",
            CLAUDE_AGENTS=self.claude / "agents", PLUGINS_CACHE=self.claude / "plugins/cache",
            AGENT_SKILLS=self.home / ".agent/skills", COMPOSIO_SKILLS=self.home / ".composio-skills",
            SETTINGS=self.claude / "settings.json"))
        self.stack.enter_context(patch.multiple(build_index,
            CATALOG=self.claude / "skill_router_catalog.json", OUTPUT=self.claude / "skill_index.json",
            CACHE_DIR=self.claude / "skill_router_cache/enrich",
            PERSONAL=self.claude / "skills/skill-router/SKILL.personal.md",
            MEMORY_INDEX=self.claude / "projects/-Users-someone/memory/MEMORY.md"))
        self.stack.enter_context(patch.dict(os.environ, {"SKILL_ROUTER_NO_ENRICH_CALLS": "1"}))
        self.skill(self.claude / "skills/common", "shared original")

    def skill(self, path, description):
        path.mkdir(parents=True, exist_ok=True)
        (path / "SKILL.md").write_text(f"---\nname: {path.name}\ndescription: {description}\n---\n")

    def run_maintenance(self, **kwargs):
        return maintenance.maintain(home=self.home, **kwargs)

    def snapshots(self):
        return {p.name: p.read_bytes() for p in [build_catalog.OUTPUT, build_index.OUTPUT]}

    def test_changed_once_then_unchanged_does_no_build_or_network(self):
        first = self.run_maintenance()
        self.assertEqual(first["status"], "updated")
        original = self.snapshots()
        with patch.object(build_catalog, "build", side_effect=AssertionError("unneeded build")), \
             patch.object(maintenance, "run_command", side_effect=AssertionError("network/install")):
            self.assertEqual(self.run_maintenance()["status"], "unchanged")
        self.assertEqual(self.snapshots(), original)

    def test_fresh_changed_and_warm_startups_never_call_optional_services(self):
        with patch.object(maintenance, "run_command", side_effect=AssertionError("optional service")), \
             patch.object(build_index, "enrich_one", side_effect=AssertionError("model request")):
            self.assertEqual(self.run_maintenance()["status"], "updated")
            self.skill(self.claude / "skills/new-skill", "new behavior")
            self.assertEqual(self.run_maintenance()["status"], "updated")
            self.assertEqual(self.run_maintenance()["status"], "unchanged")

    def test_changed_and_removed_skills_invalidate(self):
        self.run_maintenance()
        self.skill(self.claude / "skills/new-skill", "new behavior")
        self.assertEqual(self.run_maintenance()["status"], "updated")
        names = {e["name"] for e in json.loads(build_index.OUTPUT.read_text())["entries"]}
        self.assertIn("new-skill", names)
        (self.claude / "skills/new-skill/SKILL.md").unlink()
        self.assertEqual(self.run_maintenance()["status"], "updated")
        self.assertNotIn("new-skill", {e["name"] for e in json.loads(build_index.OUTPUT.read_text())["entries"]})

    def test_plugin_flags_invalidate_but_unrelated_env_does_not(self):
        self.skill(self.claude / "plugins/cache/test/plugin/1.0.0/skills/plugin-skill", "plugin behavior")
        settings = self.claude / "settings.json"
        settings.write_text(json.dumps({"enabledPlugins": {"plugin@test": True}}))
        self.run_maintenance()
        settings.write_text(json.dumps({"enabledPlugins": {"plugin@test": True}, "env": {"FAKE": "ignored"}}))
        self.assertEqual(self.run_maintenance()["status"], "unchanged")
        settings.write_text(json.dumps({"enabledPlugins": {"plugin@test": False}}))
        self.assertEqual(self.run_maintenance()["status"], "updated")
        self.assertNotIn("plugin:plugin-skill", {e["name"] for e in json.loads(build_index.OUTPUT.read_text())["entries"]})

    def test_failed_build_preserves_catalog_and_index(self):
        self.run_maintenance()
        original = self.snapshots()
        with patch.object(build_index, "build", side_effect=RuntimeError("test failure")):
            self.assertEqual(self.run_maintenance(force=True)["status"], "error")
        self.assertEqual(original, self.snapshots())
        for content in original.values():
            self.assertTrue(json.loads(content)["entries"])
        self.assertEqual(list((self.claude / "skill_router_cache").glob(".maintenance-*")), [])

    def test_lock_does_not_start_second_updater(self):
        lock = self.claude / "skill_router_cache/maintenance.lock"
        lock.parent.mkdir(parents=True)
        with lock.open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(build_catalog, "build", side_effect=AssertionError("duplicate updater")):
                self.assertEqual(self.run_maintenance()["status"], "locked")

    def test_concurrent_processes_update_once(self):
        env = {**os.environ, "HOME": str(self.home), "SKILL_ROUTER_NO_ENRICH_CALLS": "1"}
        processes = [subprocess.Popen([sys.executable, str(SCRIPTS / "startup_maintenance.py")],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(4)]
        results = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, stderr)
            results.append(json.loads(stdout))
        self.assertEqual(sum(r["status"] == "updated" for r in results), 1, results)
        self.assertTrue(all(r["status"] in ("updated", "locked", "unchanged") for r in results), results)

    @unittest.skip("project overlay (catalog_store.index_data) needs build_index.build(catalog=...), not on main yet")

    def test_project_overrides_isolated_for_default_and_explicit_consumers(self):
        self.run_maintenance()
        original = self.snapshots()
        a, b = self.home / "project-a", self.home / "project-b"
        self.skill(a / ".claude/skills/common", "project alpha behavior")
        self.skill(b / ".claude/skills/common", "project beta behavior")
        for project, description in ((a, "project alpha behavior"), (b, "project beta behavior")):
            raw = catalog_store.catalog_data(build_catalog.OUTPUT, cwd=project)
            self.assertEqual(next(e for e in raw["entries"] if e["name"] == "common")["description"], description)
            index = catalog_store.index_data(build_index.OUTPUT, cwd=project)
            self.assertEqual(next(e for e in index["entries"] if e["name"] == "common")["owner"], "project")
        self.assertEqual(original, self.snapshots())

    def test_removed_skill_filtered_before_async_refresh(self):
        self.run_maintenance()
        (self.claude / "skills/common/SKILL.md").unlink()
        raw = catalog_store.index_data(build_index.OUTPUT, cwd=self.home)
        self.assertNotIn("common", {e["name"] for e in raw["entries"]})

    def test_legacy_home_project_labels_keep_user_skills_until_refresh(self):
        self.run_maintenance()
        catalog = json.loads(build_catalog.OUTPUT.read_text())
        index = json.loads(build_index.OUTPUT.read_text())
        for entry in catalog["entries"]:
            if entry["name"] == "common":
                entry.update(source="project", type="project-skill")
        for entry in index["entries"]:
            if entry["name"] == "common":
                entry.update(owner="project", type="project-skill")
        build_catalog.OUTPUT.write_text(json.dumps(catalog))
        build_index.OUTPUT.write_text(json.dumps(index))
        effective = catalog_store.index_data(build_index.OUTPUT, cwd=self.home / "other-project")
        common = next(entry for entry in effective["entries"] if entry["name"] == "common")
        self.assertEqual(common["owner"], "user")

    def test_project_disabled_plugin_filtered_without_global_write(self):
        self.skill(self.claude / "plugins/cache/test/plugin/1.0.0/skills/plugin-skill", "plugin behavior")
        self.run_maintenance()
        project = self.home / "project"
        (project / ".claude").mkdir(parents=True)
        (project / ".claude/settings.local.json").write_text(json.dumps({"enabledPlugins": {"plugin@test": False}}))
        original = self.snapshots()
        self.assertNotIn("plugin:plugin-skill", {e["name"] for e in catalog_store.index_data(build_index.OUTPUT, cwd=project)["entries"]})
        self.assertEqual(original, self.snapshots())

    @unittest.skip("project overlay (catalog_store.index_data) needs build_index.build(catalog=...), not on main yet")

    def test_project_reenables_globally_disabled_plugin_without_global_write(self):
        self.skill(self.claude / "plugins/cache/test/plugin/1.0.0/skills/plugin-skill", "plugin behavior")
        (self.claude / "settings.json").write_text(json.dumps({"enabledPlugins": {"plugin@test": False}}))
        self.run_maintenance()
        self.assertNotIn("plugin:plugin-skill", {e["name"] for e in json.loads(build_index.OUTPUT.read_text())["entries"]})
        project = self.home / "project"
        (project / ".claude").mkdir(parents=True)
        (project / ".claude/settings.local.json").write_text(json.dumps({"enabledPlugins": {"plugin@test": True}}))
        original = self.snapshots()
        self.assertIn("plugin:plugin-skill", {e["name"] for e in catalog_store.index_data(build_index.OUTPUT, cwd=project)["entries"]})
        self.assertEqual(original, self.snapshots())

    def test_second_publish_failure_keeps_valid_files_and_retries(self):
        self.run_maintenance()
        self.skill(self.claude / "skills/new-skill", "new behavior")
        state = self.claude / "skill_router_cache/maintenance-state.json"
        previous_state = state.read_bytes()
        replace = Path.replace
        def fail_index(path, target):
            if path.name == "index.json":
                raise OSError("fixture failure publishing index")
            return replace(path, target)
        with patch.object(Path, "replace", fail_index):
            self.assertEqual(self.run_maintenance()["status"], "error")
        self.assertEqual(previous_state, state.read_bytes())
        for content in self.snapshots().values():
            self.assertTrue(json.loads(content)["entries"])
        self.assertEqual(self.run_maintenance()["status"], "updated")
        self.assertIn("new-skill", {e["name"] for e in json.loads(build_index.OUTPUT.read_text())["entries"]})

    def test_slow_child_deadline_and_private_diagnostics(self):
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            maintenance.run_command([sys.executable, "-c", "import time; print('SECRET'); time.sleep(10)"],
                deadline=time.monotonic() + .15)
        self.assertLess(time.monotonic() - started, 2)

    def test_interrupted_build_preserves_both_snapshots(self):
        self.run_maintenance()
        original = self.snapshots()
        def slow_build(*args, **kwargs):
            time.sleep(10)
        with patch.object(build_index, "build", side_effect=slow_build):
            started = time.monotonic()
            self.assertEqual(self.run_maintenance(force=True, timeout=.1)["status"], "timeout")
            self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(original, self.snapshots())

    def test_nonstartup_hook_payload_does_no_maintenance(self):
        for source in ("resume", "clear", "compact"):
            env = {**os.environ, "HOME": str(self.home)}
            result = subprocess.run([sys.executable, str(SCRIPTS / "startup_maintenance.py"), "--hook"],
                input=json.dumps({"source": source}), capture_output=True, text=True, env=env, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")
        self.assertFalse(build_catalog.OUTPUT.exists())


if __name__ == "__main__":
    unittest.main()
