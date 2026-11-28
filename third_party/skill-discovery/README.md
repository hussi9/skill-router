# Third-party: surenode-ai/skill-discovery

Source: https://github.com/surenode-ai/skill-discovery (Apache License 2.0,
Copyright 2026 Surenode). The full license and the upstream NOTICE are in this
directory.

Adapted (not vendored) into `scripts/skill_safety.py`:

- `fingerprint_files()` — the order-independent SHA-256 folder fingerprint from
  `discovery/local.py::_fingerprint` (paths sorted in POSIX form, CRLF/CR
  normalised, NUL separators), and the folder assembly bounds and prune list
  from `discovery/walker.py`.
- `RISK_RULES` / `scan_text()` — the offline detectors from
  `discovery/scanning/heuristics.py` (environment-store exfiltration, Python
  bytecode tampering, scanner-directed prompt injection, package-registry
  tampering), with patterns kept as upstream wrote them. skill-router adds
  two rules of its own (`pipe-to-shell`, `encoded-exec`), marked as such.
- The multi-agent user skill roots from `discovery/agents.py` (Claude Code,
  Codex/`.agents`, Cursor, OpenCode, Antigravity, Windsurf, Copilot, Kiro).

Changes: rewritten as one dependency-free module (no PyYAML, no dataclasses
from upstream), findings are plain dicts, and severities are strings.
