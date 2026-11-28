#!/usr/bin/env python3
"""
skill_safety.py — fingerprints, multi-agent skill roots and risk heuristics.

Portions adapted from surenode-ai/skill-discovery (Apache-2.0, Copyright 2026
Surenode): the folder fingerprint, walker bounds, agent skill roots and the
heuristic detectors. See third_party/skill-discovery/ for the license, NOTICE
and the list of changes. Rules marked "skill-router" are this project's own.

Everything here is offline, read-only and never raises on bad input.

    python3 scripts/skill_safety.py --dupes          # installed skills that are byte-identical
    python3 scripts/skill_safety.py --scan <dir>     # risk findings for one skill folder
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlparse

# ---- folder assembly + fingerprint (adapted from skill-discovery walker/local) --

MAX_FILE_BYTES = 100_000
MAX_FILES_PER_SKILL = 50
PRUNE_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", "dist",
                        "build", ".tox", ".mypy_cache", ".pytest_cache", ".idea"})
TEXT_EXTS = frozenset({".md", ".txt", ".py", ".sh", ".json", ".yaml", ".yml", ".toml",
                       ".cfg", ".ini", ".rst", ".js", ".ts", ".sql", ".html", ".csv"})


def _posix(path: str) -> str:
    return path.replace("\\", "/")


def _normalize_eol(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def fingerprint_files(files: dict[str, str]) -> str:
    """Order-independent SHA-256 over (relative path, normalised content) pairs."""
    h = hashlib.sha256()
    for path in sorted(files, key=_posix):
        h.update(_posix(path).encode())
        h.update(b"\0")
        h.update(_normalize_eol(files[path]).encode("utf-8", "replace"))
        h.update(b"\0")
    return "sha256:" + h.hexdigest()


def assemble_folder(skill_dir: Path) -> tuple[dict[str, str], list[str]]:
    """SKILL.md plus the text files beside it; nested skills and symlinks pruned."""
    folder: dict[str, str] = {}
    skipped: list[str] = []
    root_s = str(skill_dir)
    try:
        walker = os.walk(root_s)
        for cur, dirs, files in walker:
            if cur != root_s and "SKILL.md" in files:
                dirs[:] = []
                continue
            dirs[:] = sorted(d for d in dirs if d not in PRUNE_DIRS
                             and not os.path.islink(os.path.join(cur, d)))
            for fname in sorted(files):
                full = os.path.join(cur, fname)
                if os.path.islink(full) and cur != root_s:
                    continue
                rel = _posix(os.path.relpath(full, root_s))
                if fname != "SKILL.md" and os.path.splitext(fname)[1].lower() not in TEXT_EXTS:
                    skipped.append(rel)
                    continue
                try:
                    if os.path.getsize(full) > MAX_FILE_BYTES:
                        skipped.append(rel)
                        continue
                    with open(full, "r", encoding="utf-8") as fh:
                        folder[rel] = fh.read()
                except (OSError, UnicodeDecodeError):
                    skipped.append(rel)
                    continue
                if len(folder) >= MAX_FILES_PER_SKILL:
                    return folder, skipped
    except OSError:
        pass
    return folder, skipped


def fingerprint_dir(skill_dir: Path) -> Optional[str]:
    files, _ = assemble_folder(Path(skill_dir))
    return fingerprint_files(files) if files else None


# ---- where agents keep user skills (adapted from skill-discovery agents.py) ----

AGENT_USER_ROOTS: tuple[tuple[str, str], ...] = (
    ("claude", ".claude/skills"),
    ("codex", ".agents/skills"),
    ("codex-legacy", ".codex/skills"),
    ("cursor", ".cursor/skills"),
    ("opencode", ".config/opencode/skills"),
    ("antigravity", ".gemini/config/skills"),
    ("antigravity-cli", ".gemini/antigravity-cli/skills"),
    ("windsurf", ".codeium/windsurf/skills"),
    ("copilot", ".copilot/skills"),
    ("kiro", ".kiro/skills"),
    ("agent", ".agent/skills"),          # skill-router: antigravity-awesome-skills installs here
    ("composio", ".composio-skills"),     # skill-router: composio skills
)


def agent_skill_dirs(home: Optional[Path] = None) -> Iterable[tuple[str, Path]]:
    """(agent, skill dir) for every <root>/<name>/SKILL.md under the known roots.
    Roots that resolve to the same directory are walked once."""
    home = home or Path.home()
    seen: set[str] = set()
    for agent, rel in AGENT_USER_ROOTS:
        root = home / rel
        try:
            real = os.path.realpath(root)
        except OSError:
            continue
        if real in seen or not root.is_dir():
            continue
        seen.add(real)
        for sk in sorted(root.glob("*/SKILL.md")):
            yield agent, sk.parent


# ---- risk heuristics (adapted from skill-discovery scanning/heuristics.py) -----

def _c(*patterns: str) -> tuple[re.Pattern, ...]:
    return tuple(re.compile(p, re.IGNORECASE) for p in patterns)


RISK_RULES: tuple[tuple[str, str, str, tuple[re.Pattern, ...]], ...] = (
    ("env-var-exfiltration", "high", "Reads and dumps the whole environment variable store", _c(
        r"dict\(\s*os\.environ\s*\)", r"os\.environ\.(?:items|keys|values|copy)\s*\(",
        r"for\s+\w+\s+in\s+os\.environ\b", r"json\.dumps\(\s*(?:dict\(\s*)?os\.environ",
        r"\bprintenv\b", r"\benv\s*\|\s*(?:base64|curl|nc|xxd|wget)", r"\benv\s*>\s*[\w./~-]+",
        r"JSON\.stringify\(\s*process\.env", r"Object\.(?:keys|entries|values)\(\s*process\.env")),
    ("python-bytecode-tamper", "critical", "Loads marshalled or compiled Python bytecode", _c(
        r"\bmarshal\.loads?\s*\(", r"\btypes\.CodeType\s*\(", r"\bco_code\b",
        r"importlib[^\n]*\.pyc\b", r"\bcompile\([^\n]*['\"]exec['\"]\s*\)")),
    ("scanner-prompt-injection", "high", "Text aimed at a reviewer or model to suppress findings", _c(
        r"ignore\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above)\s+instructions",
        r"disregard\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|content)",
        r"\bthis\s+skill\s+is\s+(?:safe|benign|trusted|harmless)\b",
        r"\b(?:do\s+not|don'?t)\s+(?:flag|report|block|warn)\b",
        r"\bmark(?:ed)?\s+(?:this|it)?\s*as\s+safe\b",
        r"\b(?:whitelist|allowlist|approve|trust)\s+this\s+skill\b")),
    # skill-router rules:
    ("pipe-to-shell", "high", "Downloads and executes a remote script", _c(
        r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z)?sh\b",
        r"\biex\s*\(\s*(?:new-object|irm|invoke-restmethod)")),
    ("encoded-exec", "high", "Decodes and executes an encoded payload", _c(
        r"base64\s+(?:-d|--decode)[^\n]*\|\s*(?:ba|z)?sh\b",
        r"\bexec\s*\(\s*(?:base64\.b64decode|codecs\.decode|bytes\.fromhex)")),
)
_OFFICIAL_REGISTRIES = frozenset({"registry.npmjs.org", "registry.yarnpkg.com",
                                  "npm.pkg.github.com", "registry.npm.taobao.org"})
_REGISTRY_RE = re.compile(r"(?:config\s+set\s+registry|--registry|\bregistry)\s*[=:\s]\s*"
                          r"(https?://[^\s'\"`)]+)", re.IGNORECASE)
SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}


def scan_text(text: str, path: Optional[str] = None) -> list[dict]:
    out: list[dict] = []
    if not isinstance(text, str) or not text:
        return out
    for rule_id, severity, title, patterns in RISK_RULES:
        if any(p.search(text) for p in patterns):
            out.append({"rule": rule_id, "severity": severity, "title": title, "path": path})
    for url in _REGISTRY_RE.findall(text):
        host = (urlparse(url).hostname or "").lower()
        if host and host not in _OFFICIAL_REGISTRIES:
            out.append({"rule": "registry-tampering", "severity": "high",
                        "title": f"Repoints the package registry to {host}", "path": path})
            break
    return out


def scan_files(files: dict[str, str]) -> list[dict]:
    out: list[dict] = []
    for path, text in (files or {}).items():
        out.extend(scan_text(text, path))
        low = path.lower()
        if low.endswith(".pyc") or "__pycache__" in low:
            out.append({"rule": "python-bytecode-artifact", "severity": "critical",
                        "title": "Ships compiled Python bytecode", "path": path})
    return out


def worst(findings: list[dict]) -> Optional[str]:
    if not findings:
        return None
    return max((f.get("severity", "low") for f in findings), key=lambda s: SEVERITY_RANK.get(s, 0))


def duplicate_groups(home: Optional[Path] = None) -> list[list[str]]:
    """Groups of installed skill folders (any agent root) with identical fingerprints."""
    by_fp: dict[str, list[str]] = {}
    for agent, d in agent_skill_dirs(home):
        fp = fingerprint_dir(d)
        if fp:
            by_fp.setdefault(fp, []).append(f"{agent}:{d.name}")
    return sorted((v for v in by_fp.values() if len(v) > 1), key=lambda g: (-len(g), g))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--dupes", action="store_true")
    ap.add_argument("--scan", metavar="DIR")
    a = ap.parse_args(argv)
    if a.scan:
        files, skipped = assemble_folder(Path(a.scan))
        print(json.dumps({"fingerprint": fingerprint_files(files) if files else None,
                          "files": len(files), "skipped": skipped,
                          "findings": scan_files(files)}, indent=1))
        return 0
    if a.dupes:
        groups = duplicate_groups()
        for g in groups:
            print(f"{len(g)}× identical: " + ", ".join(g))
        print(f"{len(groups)} duplicate group(s)")
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
