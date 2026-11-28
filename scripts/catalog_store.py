"""Atomic generated files and read-only, per-project views of shared metadata.

Project overlays are merged in memory. They never replace the shared base, so
two Claude sessions in different projects cannot publish one another's skills.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=1)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def project_plugin_flags(cwd: Path) -> dict:
    """Only the plugin enable map is read; environment/credential blocks stay opaque."""
    import build_catalog
    flags = read_json(build_catalog.SETTINGS).get("enabledPlugins", {})
    flags = dict(flags) if isinstance(flags, dict) else {}
    for parent in reversed([cwd, *cwd.parents]):
        for name in ("settings.json", "settings.local.json"):
            additions = read_json(parent / ".claude" / name).get("enabledPlugins", {})
            if isinstance(additions, dict):
                flags.update(additions)
    return flags


def catalog_data(path: Path | None = None, cwd: Path | None = None) -> dict:
    import build_catalog
    cwd = (cwd or Path.cwd()).resolve()
    path = path or build_catalog.OUTPUT
    base = read_json(path)
    # Explicit fixture/custom files retain the caller's exact contents.
    if path != build_catalog.OUTPUT:
        return base
    flags = project_plugin_flags(cwd)
    def live(entry):
        source_path = entry.get("source_path")
        if source_path and source_path != "(built into Claude Code)" and not Path(source_path).is_file():
            return False
        if str(entry.get("source", "")).startswith("plugin:") and source_path:
            try:
                marketplace, plugin = Path(source_path).relative_to(build_catalog.PLUGINS_CACHE).parts[:2]
            except (ValueError, TypeError):
                pass
            else:
                if flags.get(f"{plugin}@{marketplace}") is False:
                    return False
        return True

    entries = []
    for entry in base.get("entries", []):
        if not isinstance(entry, dict):
            continue
        if entry.get("source") == "project":
            # Older home-cwd builds mislabeled the user skill/command roots
            # as project-local. Keep those usable until the first refresh.
            source = Path(entry.get("source_path") or "")
            if source.is_relative_to(build_catalog.CLAUDE_SKILLS):
                entry = {**entry, "source": "user", "type": "skill"}
            elif source.is_relative_to(build_catalog.CLAUDE_COMMANDS):
                entry = {**entry, "source": "user", "type": "command"}
            else:
                continue
        if live(entry):
            entries.append(entry)
    agents = [entry for entry in base.get("agents", []) if isinstance(entry, dict) and live(entry)]
    # Native project settings may explicitly re-enable a globally disabled
    # plugin. Its files were deliberately absent from the shared base.
    globally_disabled = build_catalog.disabled_plugins()
    if any(flags.get(name) is True for name in globally_disabled):
        enabled_skills, enabled_agents = build_catalog.scan_plugins(
            off=frozenset(name for name, enabled in flags.items() if enabled is False))
        known = {entry["name"] for entry in entries}
        entries.extend(entry for entry in enabled_skills if entry["name"] not in known)
        known_agents = {entry["name"] for entry in agents}
        agents.extend(entry for entry in enabled_agents if entry["name"] not in known_agents)
    # New/removed/changed local skills are visible immediately, independently
    # of the async updater's state or another project's startup.
    local = build_catalog.scan_project(cwd)
    overrides = {entry["name"] for entry in local}
    merged = local + [entry for entry in entries if entry.get("name") not in overrides]
    return {**base, "cwd": str(cwd), "entries": merged, "total": len(merged),
            "invokable": sum(bool(entry.get("invokable")) for entry in merged), "agents": agents}


def index_data(path: Path | None = None, cwd: Path | None = None) -> dict:
    import build_catalog
    import build_index
    path = path or build_index.OUTPUT
    base = read_json(path)
    if path != build_index.OUTPUT:
        return base
    catalog = catalog_data(build_catalog.OUTPUT, cwd=cwd)
    live = {entry["name"] for entry in catalog.get("entries", []) if entry.get("invokable")}
    existing = {entry.get("name") for entry in base.get("entries", []) if isinstance(entry, dict)}
    local = [entry for entry in catalog.get("entries", []) if entry.get("invokable")
             and (entry.get("source") == "project" or entry.get("name") not in existing)]
    local_index = build_index.build(enrich=False, projects=base.get("projects"),
                                   catalog={"entries": local, "agents": []}) if local else {}
    overrides = {entry["name"] for entry in local}
    by_name = {entry["name"]: entry for entry in catalog.get("entries", [])}
    entries = list(local_index.get("entries", []))
    for entry in base.get("entries", []):
        if not isinstance(entry, dict) or entry.get("name") not in live or entry.get("name") in overrides:
            continue
        if entry.get("owner") == "project":
            source = by_name.get(entry["name"], {})
            if source.get("source") == "project":
                continue
            entry = {**entry, "owner": "user", "type": source.get("type", entry.get("type"))}
        entries.append(entry)
    return {**base, "entries": entries, "total": len(entries)}
