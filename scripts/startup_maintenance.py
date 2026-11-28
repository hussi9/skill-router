#!/usr/bin/env python3
"""Change-aware local metadata maintenance; no daemon or startup network work.

Normal startup: startup_maintenance.py --hook (native async SessionStart/startup).
Explicit maintenance: startup_maintenance.py --force [--enrich] [--learn]
    [--refresh-online] [--refresh-env] [--repair-deps] [--timeout 120]

Credential rotation: run --refresh-env after rotating keys or when the existing
cache is stale/unusable. Startup retains the last cache, never reads its values,
and does not make credential-network requests. The original environment loader
remains independent. Online discovery, enrichment and package repair are opt-in.
History compaction is intentionally absent: active appenders are not coordinated.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import build_catalog
import build_index
from catalog_store import atomic_json, read_json

HERE = Path(__file__).resolve().parent


def fingerprint() -> str:
    """Metadata of effective sources, not generated files or settings secrets."""
    files: set[Path] = set()
    for root in (build_catalog.CLAUDE_SKILLS, build_catalog.AGENT_SKILLS, build_catalog.COMPOSIO_SKILLS):
        if root.is_dir():
            files.update(root.glob("*/SKILL.md"))
    for root in (build_catalog.CLAUDE_COMMANDS, build_catalog.CLAUDE_AGENTS):
        if root.is_dir():
            files.update(root.glob("*.md"))
    cache = build_catalog.PLUGINS_CACHE
    off = build_catalog.disabled_plugins()
    if cache.is_dir():
        for owner in cache.iterdir():
            if not owner.is_dir():
                continue
            for plugin in owner.iterdir():
                if not plugin.is_dir() or not build_catalog.plugin_enabled(plugin.name, owner.name, off):
                    continue
                newest = build_catalog._newest_version_dir(plugin)
                if newest:
                    for prefix in (newest, newest / ".claude"):
                        files.update((prefix / "skills").glob("*/SKILL.md"))
                        files.update((prefix / "commands").glob("*.md"))
                        files.update((prefix / "agents").glob("*.md"))
    files.update([build_index.PERSONAL, build_index.MEMORY_INDEX,
                  HERE.parent / "references/routing-descriptions.json"])
    files.update(HERE / name for name in ("build_catalog.py", "build_index.py", "catalog_store.py",
                                        "startup_maintenance.py", "routing_descriptions.py"))
    records = []
    for path in sorted(files):
        try:
            st = path.stat()
            records.append((str(path), st.st_size, st.st_mtime_ns))
        except OSError:
            records.append((str(path), None, None))
    enabled = read_json(build_catalog.SETTINGS).get("enabledPlugins", {})
    payload = json.dumps([records, enabled if isinstance(enabled, dict) else {}], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


@contextmanager
def bounded(seconds: float):
    def expired(signum, frame):
        raise TimeoutError("maintenance deadline")
    previous = signal.signal(signal.SIGALRM, expired)
    previous_timer = signal.setitimer(signal.ITIMER_REAL, max(.01, seconds))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, *previous_timer)
        signal.signal(signal.SIGALRM, previous)


def run_command(command: list[str], deadline: float) -> int:
    """Bound the entire process group and never retain output containing keys."""
    if time.monotonic() >= deadline:
        raise TimeoutError("maintenance deadline")
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True)
    try:
        return process.wait(timeout=max(.01, deadline - time.monotonic()))
    except (subprocess.TimeoutExpired, TimeoutError):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        raise TimeoutError("maintenance deadline") from None


def record(cache: Path, result: dict) -> dict:
    """Small append-only metadata records: no prompts, commands or key values."""
    event = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), **result}
    try:
        fd = os.open(cache / "maintenance.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as stream:
            stream.write(json.dumps(event) + "\n")
    except OSError:
        pass
    return result


def maintain(home: Path | None = None, force: bool = False, enrich: bool = False,
             timeout: float = 30, refresh_env: bool = False, learn: bool = False,
             refresh_online: bool = False, repair_deps: bool = False) -> dict:
    home = home or Path.home()
    cache = home / ".claude/skill_router_cache"
    cache.mkdir(parents=True, exist_ok=True)
    cache.chmod(0o700)
    state_path = cache / "maintenance-state.json"
    started = time.monotonic()
    deadline = started + timeout
    with (cache / "maintenance.lock").open("a") as lock:
        os.chmod(lock.name, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return record(cache, {"status": "locked", "elapsed_ms": round((time.monotonic()-started)*1000)})
        temporary: Path | None = None
        try:
            with bounded(timeout):
                before = fingerprint()
                previous = read_json(state_path)
                optional = enrich or refresh_env or learn or refresh_online or repair_deps
                catalog_path = home / ".claude/skill_router_catalog.json"
                index_path = home / ".claude/skill_index.json"
                valid = (isinstance(read_json(catalog_path).get("entries"), list)
                         and read_json(catalog_path).get("cwd") is None
                         and isinstance(read_json(index_path).get("entries"), list))
                if not force and not optional and previous.get("fingerprint") == before and valid:
                    return record(cache, {"status": "unchanged", "elapsed_ms": round((time.monotonic()-started)*1000)})
                temporary = Path(tempfile.mkdtemp(prefix=".maintenance-", dir=cache))
                catalog = build_catalog.build(cwd=None)
                staged_catalog = temporary / "catalog.json"
                atomic_json(staged_catalog, catalog)
                index = build_index.build(catalog_path=staged_catalog, enrich=enrich)
                staged_index = temporary / "index.json"
                atomic_json(staged_index, index)
                if fingerprint() != before:
                    return record(cache, {"status": "inputs_changed", "elapsed_ms": round((time.monotonic()-started)*1000)})
                # Both are fully built before publication. Defer our deadline signal
                # across the two atomic renames so it cannot split this short step.
                old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
                try:
                    staged_catalog.replace(catalog_path)
                    staged_index.replace(index_path)
                    atomic_json(state_path, {"version": 1, "fingerprint": before,
                                            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
                finally:
                    signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
                steps = []
                commands = []
                if refresh_env:
                    commands.append(("refresh-env", [sys.executable, str(HERE / "refresh_env.py")]))
                if learn or refresh_online:
                    commands.append(("learn", [sys.executable, str(HERE / "learn.py"), "--quiet"]
                                     + (["--refresh-online"] if refresh_online else [])))
                if repair_deps:
                    commands.append(("repair-deps", ["bash", str(HERE / "ensure-plugin-deps.sh")]))
                for name, command in commands:
                    step_started = time.monotonic()
                    status = run_command(command, deadline)
                    steps.append({"step": name, "exit_code": status,
                                  "elapsed_ms": round((time.monotonic()-step_started)*1000)})
                    if status:
                        return record(cache, {"status": "step_error", "steps": steps,
                                              "elapsed_ms": round((time.monotonic()-started)*1000)})
                return record(cache, {"status": "updated", "catalog_entries": catalog["total"],
                                      "index_entries": index["total"], "steps": steps,
                                      "elapsed_ms": round((time.monotonic()-started)*1000)})
        except TimeoutError:
            return record(cache, {"status": "timeout", "elapsed_ms": round((time.monotonic()-started)*1000)})
        except Exception as exc:
            return record(cache, {"status": "error", "error_type": type(exc).__name__,
                                  "elapsed_ms": round((time.monotonic()-started)*1000)})
        finally:
            if temporary:
                shutil.rmtree(temporary, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hook", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--enrich", action="store_true")
    parser.add_argument("--refresh-env", action="store_true")
    parser.add_argument("--learn", action="store_true")
    parser.add_argument("--refresh-online", action="store_true")
    parser.add_argument("--repair-deps", action="store_true")
    parser.add_argument("--timeout", type=float, default=30)
    args = parser.parse_args()
    if args.hook:
        try:
            payload = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            return 0
        if not isinstance(payload, dict) or payload.get("source") != "startup":
            return 0
    result = maintain(force=args.force, enrich=args.enrich, timeout=max(.01, args.timeout),
                      refresh_env=args.refresh_env, learn=args.learn,
                      refresh_online=args.refresh_online, repair_deps=args.repair_deps)
    if not args.hook:
        print(json.dumps(result))
    elif result["status"] in ("error", "timeout", "step_error"):
        print("[skill-router] Local maintenance could not refresh; retained readable routing metadata. "
              "See ~/.claude/skill_router_cache/maintenance.jsonl.", file=sys.stderr)
    return 0 if args.hook or result["status"] not in ("error", "timeout", "step_error") else 1


if __name__ == "__main__":
    sys.exit(main())
