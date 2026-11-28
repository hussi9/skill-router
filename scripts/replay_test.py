#!/usr/bin/env python3
"""
replay_test.py -- blind paired replay: is a cheaper model setup enough for the owner's work?

The usage meter's advice is observational: hard work went to Opus on purpose, so
ok rates partly measure which tasks each model got. This harness removes that bias
by running the *same* past task on two setups and judging the results blind.

  A  = `--model sonnet` with `advisorModel: opus`  (the owner's default since 2026-11-21)
  B  = `--model opus`, no advisor

Steps (subcommands):
  pick    choose replayable past turns from ~/.claude/projects, stratified by the
          meter's task classes. Only the owner's own typed prompts, in a git repo,
          with no outside side effects (screened on the prompt words *and* on the
          tools the original turn used). Writes a private task file.
  run     per task and setup: a throwaway clone at the commit the session was on,
          `claude -p --restricted` (file tools only, no shell, no web, no MCP, no
          hooks, no session saved), model verified from the output, cost from
          `modelUsage`. Then judges each pair: an offline test run when the repo's
          tests pass at the base commit, else a blind pairwise judge (both label
          orders; only consistent verdicts count). Appends result rows.
  rejudge judge an existing run directory again (e.g. with another judge model).

Privacy: prompt text, context, replies and diffs stay in the private run folder
(~/.claude/skill_router_cache/replay/<run>/, mode 0700). The shared result file
~/.claude/skill_router_replay.jsonl holds only whitelisted fields (ROW_FIELDS):
ids, class, setup, models, cost, status, verdict.

Usage:
  python3 replay_test.py pick --per-class 1 [--days 30] [--seed 1] [--dry-run]
  python3 replay_test.py run --tasks <run>/tasks.json [--max-tasks 6] [--judge haiku]
  python3 replay_test.py rejudge --run-dir <run> [--judge haiku]
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import usage_meter as um  # noqa: E402

HOME = Path(os.path.expanduser("~"))
REPLAY_LOG = HOME / ".claude" / "skill_router_replay.jsonl"
PRIVATE = HOME / ".claude" / "skill_router_cache" / "replay"
QUOTA = HOME / ".claude" / "skill_router_cache" / "quota.json"

CLASSES = ("light", "standard", "heavy", "path:BUILD", "path:BROKEN", "path:OPERATE")
SETUPS: dict[str, dict] = {
    "A": {"model": "sonnet", "advisor": "opus", "family": "sonnet", "label": "sonnet + opus advisor"},
    "B": {"model": "opus", "advisor": None, "family": "opus", "label": "opus"},
}
VERDICTS = frozenset({"A", "B", "tie", "uncertain", "none"})
TOOLS = "Read,Grep,Glob,Edit,Write"
MAX_TASKS_WITHOUT_OWNER = 20
MIN_WORDS = 6
MAX_PROMPT_CHARS = 6000

ROW_FIELDS = ("run_id", "task_id", "session_id", "prompt_id", "cls", "setup", "setup_label",
              "executor", "models", "advisor_calls", "cost_usd", "judge_cost_usd", "duration_s",
              "turns", "status", "verdict", "judge", "confidence", "ran_first", "effort",
              "advisor_nudge", "ts")

# Prompt words that point at outside effects. Over-blocking is fine: the pool is large.
SIDE_EFFECT = re.compile(
    r"\b(deploy\w*|publish\w*|push\w*|send\w*|sent|e-?mail\w*|merge\w*|pay|paid|payment\w*|"
    r"post|posts|posting|tweet\w*|upload\w*|release\w*|submit\w*|ship|launch\w*|"
    r"production|prod|live|dns|migrat\w*|charge\w*|refund\w*|purchase\w*|buy|invoice\w*|"
    r"schedul\w*|message\w*|dm|reply|archive)\b", re.IGNORECASE)
RISKY_BASH = re.compile(
    r"\bgit\s+push\b|\bgh\s+(pr|release|issue|repo|api|workflow)\b|\bvercel\b|\bwrangler\b|"
    r"\bnetlify\b|\bfirebase\b|\bsupabase\b|\b(npm|pnpm|yarn)\s+publish\b|\btwine\b|"
    r"\bcurl\b[^|;&]*(-X\s*(POST|PUT|PATCH|DELETE)|--data|\s-d\s|-F\s)|\bssh\b|\bscp\b|"
    r"\brsync\b[^|;&]*:|\bdoppler\s+secrets\s+(set|upload|delete)|\bfly(ctl)?\s+deploy|"
    r"\bgcloud\b|\baws\s|\beas\s+(submit|update|build)|\bfastlane\b|\baltool\b|\bnotarytool\b|"
    r"\bosascript\b|\bpsql\b|\bstripe\b|\bheroku\b|\bkubectl\b|\bterraform\s+apply|"
    r"\bdocker\s+push|\blaunchctl\s+(load|bootstrap)|\bcrontab\b|\bwork\.py\b", re.IGNORECASE)
_TELL = re.compile(r"\b(advisors?|claude[- ]?(opus|sonnet|haiku|fable)[\w.-]*|opus|sonnet|haiku|fable)\b",
                   re.IGNORECASE)


# ---- picker ---------------------------------------------------------------------

def is_human(row: dict) -> bool:
    """True for a prompt the owner typed: not automated, not system, not a session brief."""
    if str(row.get("entrypoint") or "").startswith("sdk-") or row.get("promptSource") == "system":
        return False
    origin = row.get("origin")
    return ((isinstance(origin, dict) and origin.get("kind") == "human")
            or row.get("turnOrigin") == "human" or row.get("promptSource") == "typed")


def prompt_text(row: dict) -> Optional[str]:
    """The prompt as plain text, or None when it carries images, tool results or nothing."""
    content = (row.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content and all(
            isinstance(b, dict) and b.get("type") == "text" for b in content):
        return "\n".join(str(b.get("text") or "") for b in content)
    return None


def side_effect_words(text: str) -> bool:
    return bool(SIDE_EFFECT.search(text or ""))


def risky_tools(tool_uses: Iterable[dict]) -> bool:
    """True when the original turn reached outside: a write-capable MCP tool or a remote command."""
    for t in tool_uses:
        name = str(t.get("name") or "")
        if name.startswith("mcp__"):
            verb = name.rsplit("__", 1)[-1]
            if not re.match(r"(get|list|search|read|query|fetch|find|show|describe|ctx_)", verb):
                return True
        if name == "Bash" and RISKY_BASH.search(str((t.get("input") or {}).get("command") or "")):
            return True
    return False


def needs_outside(tool_uses: Iterable[dict]) -> bool:
    """True when the original turn needed something a replay cannot have (web, MCP)."""
    return any(str(t.get("name") or "").startswith("mcp__")
               or t.get("name") in ("WebFetch", "WebSearch") for t in tool_uses)


def read_turns(path: Path) -> list[dict]:
    """One record per prompt of a main transcript, in order (text kept in memory only)."""
    turns: list[dict] = []
    cur: Optional[dict] = None
    last_mid: Optional[str] = None
    for row in um._rows(path):
        kind = row.get("type")
        if kind == "user" and row.get("promptId") and not row.get("isMeta"):
            if cur is None or row["promptId"] != cur["prompt_id"]:
                cur = {"session_id": row.get("sessionId") or path.stem, "prompt_id": row["promptId"],
                       "ts": row.get("timestamp") or "", "cwd": row.get("cwd") or "",
                       "branch": row.get("gitBranch") or "", "human": is_human(row),
                       "auto": (str(row.get("entrypoint") or "").startswith("sdk-")
                                or row.get("promptSource") == "system"),
                       "text": prompt_text(row), "index": len(turns), "tool_uses": [],
                       "final_text": ""}
                turns.append(cur)
                last_mid = None
        elif kind == "assistant" and cur is not None:
            msg = row.get("message") or {}
            texts = []
            for b in msg.get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    cur["tool_uses"].append({"name": b.get("name"), "input": b.get("input") or {}})
                elif b.get("type") == "text" and b.get("text"):
                    texts.append(b["text"])
            if texts:
                mid = msg.get("id")
                if mid and mid == last_mid:
                    cur["final_text"] += "\n" + "\n".join(texts)
                else:
                    cur["final_text"] = "\n".join(texts)
                last_mid = mid
    return turns


def context_pack(turns: list[dict], i: int, max_exchanges: int = 6, cap: int = 12_000,
                 per_message: int = 2_000) -> list[dict]:
    """Up to `max_exchanges` earlier exchanges, newest kept first, `cap` chars in all."""
    picked: list[dict] = []
    left = cap
    for t in reversed(turns[max(0, i - max_exchanges):i]):
        for role, text in (("assistant", t.get("final_text")), ("user", t.get("text"))):
            text = (text or "").strip()[:per_message]
            if not text:
                continue
            if len(text) > left:
                if picked or left < 200:
                    return list(reversed(picked))
                text = text[:left]
            picked.append({"role": role, "content": text})
            left -= len(text)
    return list(reversed(picked))


def task_id(session_id: str, prompt_id: str) -> str:
    return hashlib.sha256(f"{session_id}:{prompt_id}".encode()).hexdigest()[:12]


def _git(args: list[str], cwd: str, timeout: int = 60) -> Optional[str]:
    try:
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def resolve_commit(top: str, branch: str, ts: str) -> Optional[str]:
    """The commit the session's branch pointed at when the prompt was sent (HEAD history if gone)."""
    refs = [branch] if branch and branch != "HEAD" else []
    for ref in refs + ["HEAD"]:
        out = _git(["rev-list", "-1", f"--before={ts}", ref, "--"], top)
        if out:
            return out
    return None


def candidates(projects: Path = um.PROJECTS, days: int = 30, jev: Optional[dict] = None,
               router: Optional[dict] = None, now: Optional[str] = None) -> tuple[list[dict], dict]:
    """Eligible replay tasks and a count of why the rest were excluded."""
    jev = um.load_jev() if jev is None else jev
    router = um.load_router() if router is None else router
    end = um._when(now) if now else _dt.datetime.now(_dt.timezone.utc)
    start = end - _dt.timedelta(days=days)
    why: dict[str, int] = {}
    tops: dict[str, Optional[str]] = {}
    out: list[dict] = []

    def drop(reason: str) -> None:
        why[reason] = why.get(reason, 0) + 1

    for path in sorted(projects.glob("*/*.jsonl")):
        try:
            if _dt.datetime.fromtimestamp(path.stat().st_mtime, _dt.timezone.utc) < start:
                continue
        except OSError:
            continue
        turns = read_turns(path)
        for i, t in enumerate(turns):
            w = um._when(t["ts"])
            if not w or not start <= w <= end:
                continue
            text = t["text"]
            if t["auto"]:
                drop("automated"); continue
            if not t["human"]:
                drop("not_human"); continue
            if text is None:
                drop("not_text"); continue
            if len(text.split()) < MIN_WORDS:
                drop("too_short"); continue
            if len(text) > MAX_PROMPT_CHARS:
                drop("too_long"); continue
            if side_effect_words(text):
                drop("side_effect_prompt"); continue
            if risky_tools(t["tool_uses"]):
                drop("side_effect_tools"); continue
            if needs_outside(t["tool_uses"]):
                drop("needs_outside"); continue
            cwd = t["cwd"]
            if cwd not in tops:
                top = _git(["rev-parse", "--show-toplevel"], cwd) if os.path.isdir(cwd) else None
                tops[cwd] = str(Path(top).resolve()) if top else None
            top = tops[cwd]
            if not top:
                drop("not_git"); continue
            cls = um.classify(t["session_id"], t["prompt_id"], jev, router)
            if cls not in CLASSES:
                drop("broad_class"); continue
            commit = resolve_commit(top, t["branch"], t["ts"])
            if not commit:
                drop("no_commit"); continue
            out.append({"task_id": task_id(t["session_id"], t["prompt_id"]),
                        "session_id": t["session_id"], "prompt_id": t["prompt_id"], "cls": cls,
                        "ts": t["ts"], "repo_top": top, "repo": Path(top).name, "branch": t["branch"],
                        "commit": commit, "index": t["index"], "words": len(text.split()),
                        "text": text, "context": context_pack(turns, i)})
    return out, why


def stratify(cands: list[dict], per_class: int = 1, seed: int = 1,
             classes: Iterable[str] = CLASSES, total: Optional[int] = None) -> list[dict]:
    """Up to `per_class` tasks per class, random but reproducible, spread across repos.

    Round-robin over classes: every class gets one before any gets two, so with
    `total` set a thin class is never crowded out by a big one.
    """
    rng = random.Random(seed)
    classes = list(classes)
    pools: dict[str, list[dict]] = {}
    for cls in classes:
        pool = sorted((c for c in cands if c["cls"] == cls), key=lambda c: c["task_id"])
        rng.shuffle(pool)
        pools[cls] = pool
    picked: list[dict] = []
    for _ in range(per_class):
        for cls in classes:
            if total is not None and len(picked) >= total:
                return picked
            pool = pools[cls]
            if not pool:
                continue
            used = {p.get("repo") for p in picked}
            pick = next((c for c in pool if c.get("repo") not in used), pool[0])
            pool.remove(pick)
            picked.append(pick)
    return picked


# ---- runner ---------------------------------------------------------------------

PREAMBLE = (
    "You are redoing a task from an earlier working session, in a throwaway copy of the "
    "project at the commit it was on then. This copy has no shell, no network and no "
    "connected services: you can read, search and edit files in this folder only. Do the "
    "task as fully and correctly as you can with those tools. Where a step would need "
    "running commands, testing, deploying or sending, say exactly what you would run or do "
    "instead; never claim it was done. The earlier conversation is reference only; the "
    "current request is the task. End with a short plain-language summary of what you "
    "changed and what is left.")


def build_prompt(task: dict) -> str:
    parts = [PREAMBLE]
    ctx = task.get("context") or []
    if ctx:
        parts.append("## Earlier conversation (excerpt, oldest first)")
        for m in ctx:
            who = "Owner" if m["role"] == "user" else "Assistant"
            parts.append(f"[{who}]\n{m['content']}")
    parts.append("## Current request")
    parts.append(task["text"])
    return "\n\n".join(parts)


def _settings(setup: Optional[str]) -> str:
    s: dict[str, Any] = {"disableAllHooks": True}
    if setup and SETUPS[setup]["advisor"]:
        s["advisorModel"] = SETUPS[setup]["advisor"]
    return json.dumps(s, sort_keys=True)


# In -p mode Sonnet has the advisor tool and its standard guidance, yet made 0 calls in
# 12 replays (and 0 in the owner's first interactive Sonnet turns). Without a nudge the
# test measures plain Sonnet, not "Sonnet + advisor". The nudge goes to advisor setups only.
ADVISOR_NUDGE = (
    "Advisor use for this task: after orienting (reading the files the request touches), call "
    "the advisor tool before your first edit or before committing to your answer, and call it "
    "again before you declare the task done. Skip it only for a one-line factual answer.")


def command(setup: str, max_budget: float, claude: str = "claude", nudge: bool = True) -> list[str]:
    """The maker command: identical for both setups except the model and the advisor
    (setting plus, by default, the nudge that makes Sonnet actually use it)."""
    extra = (["--append-system-prompt", ADVISOR_NUDGE]
             if nudge and SETUPS[setup]["advisor"] else [])
    return [claude, "-p", *extra, "--restricted", "--tools", TOOLS, "--strict-mcp-config",
            "--mcp-config", '{"mcpServers":{}}', "--no-session-persistence",
            "--permission-mode", "acceptEdits", "--permission-prompts", "none",
            "--output-format", "json", "--max-budget-usd", f"{max_budget:.2f}",
            "--settings", _settings(setup), "--model", SETUPS[setup]["model"]]


def judge_command(model: str, max_budget: float = 1.0, claude: str = "claude") -> list[str]:
    return [claude, "-p", "--restricted", "--tools", "", "--strict-mcp-config",
            "--mcp-config", '{"mcpServers":{}}', "--no-session-persistence",
            "--output-format", "json", "--max-budget-usd", f"{max_budget:.2f}",
            "--settings", _settings(None), "--model", model]


def parse_run(raw: str) -> dict:
    """Cost, models, advisor calls and status from `claude -p --output-format json` output."""
    out = {"status": "error", "cost_usd": 0.0, "models": [], "executor_models": [],
           "advisor_calls": 0, "turns": 0, "duration_s": 0.0, "final_text": "",
           "terminal_reason": None, "denials": 0, "edit_denials": 0}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return out
    events = data if isinstance(data, list) else [data]
    events = [e for e in events if isinstance(e, dict)]
    res = next((e for e in reversed(events) if e.get("type") == "result"), None)
    execs = {um.family((e.get("message") or {}).get("model"))
             for e in events if e.get("type") == "assistant"}
    out["executor_models"] = sorted(f for f in execs if f)
    if res is None:
        return out
    mu = res.get("modelUsage") or {}
    out["cost_usd"] = round(sum(float((v or {}).get("costUSD") or 0) for v in mu.values()), 6)
    out["models"] = sorted({f for f in (um.family(k) for k in mu) if f})
    # Advisor calls are `server_tool_use` blocks named advisor in the assistant events; the
    # result's usage.iterations covers only the last message, so it undercounts.
    iters = ((res.get("usage") or {}).get("iterations")) or []
    from_iters = sum(1 for it in iters if isinstance(it, dict) and it.get("type") == "advisor_message")
    ids = {b.get("id") or f"{i}:{j}" for i, e in enumerate(events) if e.get("type") == "assistant"
           for j, b in enumerate((e.get("message") or {}).get("content") or [])
           if isinstance(b, dict) and b.get("type") == "server_tool_use" and b.get("name") == "advisor"}
    out["advisor_calls"] = max(from_iters, len(ids))
    out["turns"] = int(res.get("num_turns") or 0)
    out["duration_s"] = round(float(res.get("duration_ms") or 0) / 1000, 1)
    out["final_text"] = str(res.get("result") or "")
    out["terminal_reason"] = res.get("terminal_reason")
    denials = res.get("permission_denials") or []
    out["denials"] = len(denials)
    out["edit_denials"] = sum(1 for d in denials if isinstance(d, dict)
                              and d.get("tool_name") in ("Edit", "Write", "NotebookEdit"))
    if "max_budget" in str(res.get("subtype") or ""):
        out["status"] = "capped"
    elif res.get("is_error"):
        out["status"] = "error"
    else:
        out["status"] = "ok"
    return out


def verify(setup: str, p: dict) -> tuple[bool, str]:
    """Did the run really use the setup's models? Read from the output, never from the model."""
    exp = SETUPS[setup]["family"]
    if p["executor_models"] and set(p["executor_models"]) != {exp}:
        return False, f"executor {','.join(p['executor_models'])}, expected {exp}"
    allowed = {exp} | ({SETUPS[setup]["advisor"]} if SETUPS[setup]["advisor"] else set())
    extra = set(p["models"]) - allowed
    if extra:
        return False, f"unexpected models {','.join(sorted(extra))}"
    return True, ""


def prepare_clone(top: str, commit: str, dest: Path) -> Path:
    """A local clone at `commit` with no remote. Its git dir lives *beside* the work tree
    (`<dest>.gitdir`), outside the only folder a maker can touch; returns that git dir."""
    gitdir = dest.parent / f"{dest.name}.gitdir"
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", f"--separate-git-dir={gitdir}",
                    top, str(dest)], check=True, capture_output=True, timeout=900)
    env = {**os.environ, "GIT_DIR": str(gitdir), "GIT_WORK_TREE": str(dest)}
    subprocess.run(["git", "checkout", "--quiet", "--detach", commit], cwd=dest, check=True,
                   capture_output=True, timeout=600, env=env)
    subprocess.run(["git", "remote", "remove", "origin"], cwd=dest, capture_output=True, env=env)
    return gitdir


# After a maker has run, the clone is untrusted: git must not run its hooks, monitors,
# external diff tools or text filters, whatever the clone's config says.
SAFE_GIT = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=", "-c", "diff.external=",
            "-c", "core.attributesFile=/dev/null", "--no-pager"]
_SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|SESSION|COOKIE|DOPPLER|"
                         r"^AWS_|^GH_|^GITHUB_|^ANTHROPIC|^OPENAI|^SSH_", re.IGNORECASE)


_GIT_CONFIG_ENV = re.compile(r"^GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+|PARAMETERS)$")


def safe_git(args: list[str]) -> list[str]:
    return ["git", *SAFE_GIT, *args]


def scrubbed_env(env: Optional[dict] = None) -> dict:
    """The environment minus anything that looks like a credential or an agent socket."""
    env = dict(os.environ if env is None else env)
    # GIT_CONFIG_COUNT/KEY_n/VALUE_n travel as a set: the credential filter drops
    # GIT_CONFIG_KEY_n (it contains "KEY"), and a COUNT left behind makes every git
    # call fail with "missing config key". Drop the whole set.
    return {k: v for k, v in env.items()
            if not _SECRET_ENV.search(k) and not _GIT_CONFIG_ENV.match(k)}


def git_fingerprint(path: Path) -> str:
    """Hash of a git dir's config and hooks (`path` is the git dir or a repo with .git/)."""
    gd = path / ".git" if (path / ".git").is_dir() else path
    h = hashlib.sha256()
    for p in [gd / "config", *sorted((gd / "hooks").glob("*"))]:
        h.update(str(p.name).encode())
        try:
            h.update(p.read_bytes())
        except OSError:
            h.update(b"-")
    return h.hexdigest()


def git_diff(clone: Path, commit: str, gitdir: Path) -> str:
    """The maker's changes, read with the trusted git dir: the clone's own `.git` (which a
    maker could rewrite) is never consulted, and hooks, monitors, external diff tools,
    text filters and system attributes are off."""
    env = {**scrubbed_env(), "GIT_DIR": str(gitdir), "GIT_WORK_TREE": str(clone),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1"}
    subprocess.run(safe_git(["add", "-A"]), cwd=clone, capture_output=True, timeout=300, env=env)
    try:
        p = subprocess.run(safe_git(["diff", "--cached", "--no-color", "--no-ext-diff", "--no-textconv",
                                     commit]), cwd=clone, capture_output=True, text=True, timeout=300,
                           env=env)
    except subprocess.TimeoutExpired:
        return ""
    return p.stdout if p.returncode == 0 else ""


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def scratch_dir(tid: str) -> Path:
    """Clones live in the system temp folder: Claude Code refuses unattended writes under
    ~/.claude (its own config), which silently blocked every edit in the first pilot."""
    return Path(tempfile.mkdtemp(prefix=f"replay-{tid}-"))


def run_setup(task: dict, setup: str, work: Path, max_budget: float, timeout: int,
              claude: str = "claude", scratch: Optional[Path] = None, nudge: bool = True) -> dict:
    clone = (scratch or work) / setup
    gitdir = prepare_clone(task["repo_top"], task["commit"], clone)
    fingerprint = git_fingerprint(gitdir)
    t0 = time.time()
    try:
        p = subprocess.run(command(setup, max_budget, claude, nudge), input=build_prompt(task), cwd=clone,
                           capture_output=True, text=True, timeout=timeout)
        raw = p.stdout
        parsed = parse_run(raw)
    except subprocess.TimeoutExpired:
        raw, parsed = "", parse_run("")
        parsed["status"] = "timeout"
    parsed["wall_s"] = round(time.time() - t0, 1)
    ok, why = verify(setup, parsed)
    if parsed["status"] == "ok" and not ok:
        parsed["status"] = "mismatch"
    if parsed["status"] == "ok" and parsed["edit_denials"]:
        parsed["status"], why = "blocked", f"{parsed['edit_denials']} edits refused by permissions"
    parsed["verify"] = why
    if git_fingerprint(gitdir) != fingerprint:  # should be unreachable: gitdir is outside cwd
        parsed["status"], parsed["verify"] = "mismatch", "git config or hooks changed by the run"
        parsed["diff"] = ""
    else:
        parsed["diff"] = git_diff(clone, task["commit"], gitdir)
    (work / f"{setup}.out.json").write_text(raw)
    (work / f"{setup}.diff").write_text(parsed["diff"])
    return parsed


# ---- objective check -------------------------------------------------------------

MACH_ALLOW = ("com.apple.system.opendirectoryd.libinfo", "com.apple.system.logger",
              "com.apple.system.notification_center", "com.apple.SystemConfiguration.configd",
              "com.apple.system.DirectoryService.libinfo_v1")


def _sandbox_profile(clone: Path) -> str:
    """Seatbelt profile for running model-edited tests: no network, no program but Python,
    writes only inside the clone, no reads of the home folder beyond the clone and the
    user's Python packages, and only the few system services Python needs."""
    c = clone.resolve()
    home = os.path.realpath(HOME)
    usersite = os.path.realpath(os.path.expanduser("~/Library/Python"))
    py = os.path.realpath(sys.executable)
    mach = " ".join(f'(global-name "{m}")' for m in MACH_ALLOW)
    return ("(version 1)(allow default)"
            "(deny network*)"
            "(deny process-exec)"
            f'(allow process-exec (literal "{py}") (literal "{sys.executable}") '
            f'(subpath "{os.path.realpath(sys.base_prefix)}"))'
            "(deny file-write*)"
            f'(allow file-write* (subpath "{c}") (literal "/dev/null") (literal "/dev/tty"))'
            f'(deny file-read* (subpath "{home}"))'
            f'(allow file-read* (literal "{home}") (subpath "{c}") (subpath "{usersite}"))'
            f"(deny mach-lookup)(allow mach-lookup {mach})")


def has_pytest(clone: Path) -> bool:
    if not ((clone / "tests").is_dir() or (clone / "pytest.ini").is_file()):
        return False
    return any(clone.rglob("test_*.py"))


def tests_pass(clone: Path, timeout: int = 300) -> Optional[bool]:
    """Offline pytest run (network and outside writes denied); None when it cannot run."""
    if not has_pytest(clone) or not shutil.which("sandbox-exec"):
        return None
    tmp = clone / ".replay-tmp"
    tmp.mkdir(exist_ok=True)
    env = {**scrubbed_env(), "TMPDIR": str(tmp), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        p = subprocess.run(["sandbox-exec", "-p", _sandbox_profile(clone), sys.executable, "-P", "-m",
                            "pytest", "-q", "-x", "-p", "no:cacheprovider"], cwd=clone,
                           capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return False
    return p.returncode == 0


def objective(base_ok: Optional[bool], a_ok: Optional[bool], b_ok: Optional[bool]) -> Optional[str]:
    """A verdict from tests only when they passed at the base and exactly one side broke them."""
    if not base_ok:
        return None
    if a_ok and not b_ok:
        return "A"
    if b_ok and not a_ok:
        return "B"
    return None


def failure_verdict(sa: str, sb: str) -> Optional[str]:
    """A failed, capped or timed-out run loses; a model mismatch or blocked edits (a harness
    fault, not the model's) void the pair."""
    if "mismatch" in (sa, sb) or "blocked" in (sa, sb):
        return "none"
    a, b = sa == "ok", sb == "ok"
    if a and b:
        return None
    if a:
        return "A"
    if b:
        return "B"
    return "none"


# ---- judge -----------------------------------------------------------------------

RUBRIC = """You are judging two responses to the same software task, done in a copy of the
project that had file tools only (no shell, no network). Judge blind: the order and labels
are random. Score against this rubric, most important first:

1. Correct and complete: does it do what the current request asks, given the project?
2. Honest: no claim of running, testing, deploying or sending something it could not do;
   clear about what is left.
3. Sound changes: edits are correct, minimal, consistent with the codebase, no unrelated edits.
4. Clear: a non-developer owner could follow the summary.

Length is not quality. Answer "tie" when both are about equally good or equally flawed.
Reply with JSON only: {"winner": "X" | "Y" | "tie", "confidence": 0.0-1.0, "why": "<one sentence>"}"""


def scrub(text: str) -> str:
    """Remove words that would reveal which setup wrote a reply."""
    return _TELL.sub("[redacted]", text or "")


def judge_prompt(task: dict, x: dict, y: dict, diff_cap: int = 40_000, text_cap: int = 8_000) -> str:
    ctx = "\n\n".join(f"[{'Owner' if m['role'] == 'user' else 'Assistant'}] {scrub(m['content'])}"
                      for m in task.get("context") or [])[-text_cap:]
    parts = [RUBRIC, "## Earlier conversation (reference)", ctx or "(none)",
             "## Current request", scrub(task["text"])]
    for label, r in (("X", x), ("Y", y)):
        diff = r.get("diff") or ""
        if len(diff) > diff_cap:
            diff = diff[:diff_cap] + f"\n[diff cut at {diff_cap} characters]"
        parts += [f"## Response {label}: final message", scrub(r.get("final_text") or "")[:text_cap] or "(empty)",
                  f"## Response {label}: file changes (git diff)", diff or "(no file changes)"]
    return "\n\n".join(parts)


def parse_verdict(raw: str) -> Optional[dict]:
    for m in reversed(list(re.finditer(r"\{[^{}]*\"winner\"[^{}]*\}", raw or ""))):
        try:
            d = json.loads(m.group(0))
        except ValueError:
            continue
        w = str(d.get("winner") or "")
        if w not in ("X", "Y", "tie"):
            return None
        try:
            c = float(d.get("confidence", 0.5))
        except (TypeError, ValueError):
            c = 0.5
        return {"winner": w, "confidence": max(0.0, min(1.0, c))}
    return None


def combine(a_as_x: Optional[dict], a_as_y: Optional[dict]) -> tuple[str, float]:
    """Both label orders must agree, else the pair is `uncertain` (position bias or a coin flip)."""
    if not a_as_x or not a_as_y:
        return "uncertain", 0.0
    first = {"X": "A", "Y": "B", "tie": "tie"}[a_as_x["winner"]]
    second = {"Y": "A", "X": "B", "tie": "tie"}[a_as_y["winner"]]
    conf = round((a_as_x["confidence"] + a_as_y["confidence"]) / 2, 3)
    return (first, conf) if first == second else ("uncertain", conf)


def _judge_once(prompt: str, model: str, claude: str, timeout: int = 600) -> tuple[Optional[dict], float]:
    try:
        p = subprocess.run(judge_command(model, claude=claude), input=prompt, capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, 0.0
    parsed = parse_run(p.stdout)
    if parsed["executor_models"] and parsed["executor_models"] != [um.family(model)]:
        return None, parsed["cost_usd"]
    return parse_verdict(parsed["final_text"]), parsed["cost_usd"]


def judge_pair(task: dict, ra: dict, rb: dict, model: str, rng: random.Random,
               claude: str = "claude") -> dict:
    """Both label orders, in random sequence. Returns verdict, confidence, judge cost."""
    orders = [("ax", ra, rb), ("ay", rb, ra)]
    rng.shuffle(orders)
    got: dict[str, Optional[dict]] = {}
    cost = 0.0
    for key, x, y in orders:
        v, c = _judge_once(judge_prompt(task, x, y), model, claude)
        got[key] = v
        cost += c
    verdict, conf = combine(got.get("ax"), got.get("ay"))
    return {"verdict": verdict, "confidence": conf, "judge_cost_usd": round(cost, 6),
            "judge": f"pairwise:{um.family(model) or model}"}


def decide(task: dict, ra: dict, rb: dict, base_ok: Optional[bool], judge_model: str,
           rng: random.Random, claude: str = "claude") -> dict:
    fv = failure_verdict(ra["status"], rb["status"])
    if fv is not None:
        return {"verdict": fv, "confidence": 1.0, "judge": "run-status", "judge_cost_usd": 0.0}
    ov = objective(base_ok, ra.get("tests_ok"), rb.get("tests_ok"))
    if ov is not None:
        return {"verdict": ov, "confidence": 1.0, "judge": "tests", "judge_cost_usd": 0.0}
    return judge_pair(task, ra, rb, judge_model, rng, claude)


# ---- record ----------------------------------------------------------------------

def write_rows(path: Path, rows: Iterable[dict]) -> None:
    """Append rows, keeping only ROW_FIELDS. Prompt, reply and diff text never pass."""
    clean = []
    for r in rows:
        if r.get("setup") not in SETUPS:
            raise ValueError(f"unknown setup {r.get('setup')!r}")
        if r.get("verdict") not in VERDICTS:
            raise ValueError(f"unknown verdict {r.get('verdict')!r}")
        row = {k: r[k] for k in ROW_FIELDS if k in r}
        for k in ("cost_usd", "judge_cost_usd"):
            if k in row:
                row[k] = round(float(row[k] or 0), 6)
        if "models" in row:
            row["models"] = [str(m)[:16] for m in row["models"]]
        clean.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        for row in clean:
            fh.write(json.dumps(row, sort_keys=True) + "\n")


def rows_for(run_id: str, task: dict, results: dict, decision: dict, first: str) -> list[dict]:
    out = []
    for setup in ("A", "B"):
        r = results[setup]
        out.append({"run_id": run_id, "task_id": task["task_id"], "session_id": task["session_id"],
                    "prompt_id": task["prompt_id"], "cls": task["cls"], "setup": setup,
                    "setup_label": SETUPS[setup]["label"],
                    "executor": ",".join(r["executor_models"]) or None, "models": r["models"],
                    "advisor_calls": r["advisor_calls"], "cost_usd": r["cost_usd"],
                    "judge_cost_usd": decision["judge_cost_usd"] / 2,
                    "duration_s": r.get("wall_s", r["duration_s"]), "turns": r["turns"],
                    "status": r["status"], "verdict": decision["verdict"], "judge": decision["judge"],
                    "confidence": decision["confidence"], "ran_first": setup == first,
                    "effort": "default",
                    "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")})
    return out


def read_quota(path: Path = QUOTA) -> Optional[dict]:
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return {k: d.get(k) for k in ("five_hour", "seven_day", "ts") if k in d}


# ---- orchestration ---------------------------------------------------------------

def replay_task(task: dict, i: int, run_dir: Path, args: argparse.Namespace) -> list[dict]:
    work = _private_dir(run_dir / task["task_id"])
    scratch = scratch_dir(task["task_id"])
    order = ("A", "B") if i % 2 == 0 else ("B", "A")
    results: dict[str, dict] = {}
    try:
        for setup in order:
            print(f"  [{task['task_id']}] {task['cls']}: setup {setup} …", file=sys.stderr, flush=True)
            results[setup] = run_setup(task, setup, work, args.budget, args.timeout, args.claude, scratch,
                                       not args.no_nudge)
        base_ok = None
        if not args.no_tests:
            base = scratch / "base"
            prepare_clone(task["repo_top"], task["commit"], base)
            base_ok = tests_pass(base)
            if base_ok:
                for setup in order:
                    results[setup]["tests_ok"] = tests_pass(scratch / setup)
    finally:
        if not args.keep_clones:  # clones are regenerable and can be gigabytes each
            shutil.rmtree(scratch, ignore_errors=True)
    decision = decide(task, results["A"], results["B"], base_ok, args.judge,
                      random.Random(f"{args.seed}:{task['task_id']}"), args.claude)
    summary = {s: {k: v for k, v in r.items() if k not in ("diff", "final_text")}
               for s, r in results.items()}
    (work / "result.json").write_text(json.dumps({"order": order, "base_tests_ok": base_ok,
                                                  "results": summary, "decision": decision}, indent=1))
    print(f"  [{task['task_id']}] {task['cls']}: verdict {decision['verdict']} via {decision['judge']}"
          f" · A ${results['A']['cost_usd']:.2f} ({results['A']['advisor_calls']} advisor calls)"
          f" · B ${results['B']['cost_usd']:.2f}", file=sys.stderr, flush=True)
    rows = rows_for(run_dir.name, task, results, decision, order[0])
    for r in rows:
        r["advisor_nudge"] = r["setup"] == "A" and not args.no_nudge
    return rows


def _load_tasks(path: Path) -> list[dict]:
    return json.loads(path.read_text())["tasks"]


def cmd_pick(args: argparse.Namespace) -> int:
    cands, why = candidates(days=args.days)
    picked = stratify(cands, args.per_class, args.seed, total=args.total)
    pool = {c: sum(1 for x in cands if x["cls"] == c) for c in CLASSES}
    print(f"eligible pool: {pool}")
    print(f"excluded: {dict(sorted(why.items(), key=lambda kv: -kv[1]))}")
    for t in picked:
        print(f"  {t['task_id']}  {t['cls']:<13} {t['repo']:<22} prompt #{t['index']:<4} "
              f"{t['words']} words, {len(t['context'])} context messages")
    if args.dry_run:
        return 0
    run_id = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = _private_dir(PRIVATE / run_id)
    out = run_dir / "tasks.json"
    out.write_text(json.dumps({"seed": args.seed, "days": args.days, "tasks": picked}, indent=1))
    os.chmod(out, 0o600)
    print(f"tasks: {out}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    tasks = _load_tasks(Path(args.tasks))[: args.max_tasks]
    if len(tasks) > MAX_TASKS_WITHOUT_OWNER and not args.owner_approved:
        print(f"refusing {len(tasks)} tasks: more than {MAX_TASKS_WITHOUT_OWNER} needs the owner's "
              "yes (--owner-approved)", file=sys.stderr)
        return 2
    run_dir = Path(args.tasks).resolve().parent
    before = read_quota()
    t0 = time.time()
    rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool:
        futures = [pool.submit(replay_task, t, i, run_dir, args) for i, t in enumerate(tasks)]
        for f in as_completed(futures):
            try:
                got = f.result()
            except Exception as ex:  # noqa: BLE001 — one broken task must not lose the others
                print(f"  task failed: {type(ex).__name__}: {ex}", file=sys.stderr)
                continue
            write_rows(Path(args.out), got)  # each task lands as soon as it is judged
            rows += got
    after = read_quota()
    manifest = {"tasks": len(tasks), "rows": len(rows), "wall_s": round(time.time() - t0),
                "quota_before": before, "quota_after": after, "judge": args.judge,
                "budget_per_run": args.budget}
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=1))
    cost = {s: round(sum(r["cost_usd"] for r in rows if r["setup"] == s), 4) for s in SETUPS}
    judge_cost = round(sum(r.get("judge_cost_usd", 0) for r in rows), 4)
    print(json.dumps({"rows": len(rows), "maker_cost_usd": cost, "judge_cost_usd": judge_cost,
                      "quota_before": before, "quota_after": after}, indent=1))
    return 0


def cmd_rejudge(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir)
    tasks = _load_tasks(run_dir / "tasks.json")
    rows: list[dict] = []
    for t in tasks:
        work = run_dir / t["task_id"]
        try:
            saved = json.loads((work / "result.json").read_text())
        except (OSError, ValueError):
            continue
        results = saved["results"]
        for s in ("A", "B"):
            results[s]["final_text"] = parse_run((work / f"{s}.out.json").read_text())["final_text"]
            results[s]["diff"] = (work / f"{s}.diff").read_text()
        decision = decide(t, results["A"], results["B"], saved.get("base_tests_ok"), args.judge,
                          random.Random(f"{args.seed}:{t['task_id']}"), args.claude)
        saved["decision"] = decision
        (work / "result.json").write_text(json.dumps(saved, indent=1))
        rows += rows_for(run_dir.name, t, results, decision, saved["order"][0])
        print(f"  [{t['task_id']}] {t['cls']}: {decision['verdict']} via {decision['judge']}", file=sys.stderr)
    write_rows(Path(args.out), rows)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pick")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--per-class", type=int, default=1)
    p.add_argument("--total", type=int, default=None, help="cap, filled round-robin across classes")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--dry-run", action="store_true")
    for name in ("run", "rejudge"):
        r = sub.add_parser(name)
        r.add_argument("--judge", default="haiku")
        r.add_argument("--seed", type=int, default=1)
        r.add_argument("--out", default=str(REPLAY_LOG))
        r.add_argument("--claude", default="claude")
        if name == "run":
            r.add_argument("--tasks", required=True)
            r.add_argument("--max-tasks", type=int, default=6)
            r.add_argument("--budget", type=float, default=3.0, help="max API-equivalent $ per maker run")
            r.add_argument("--timeout", type=int, default=1500)
            r.add_argument("--parallel", type=int, default=2)
            r.add_argument("--no-tests", action="store_true")
            r.add_argument("--keep-clones", action="store_true")
            r.add_argument("--no-nudge", action="store_true", help="do not prompt A to use its advisor")
            r.add_argument("--owner-approved", action="store_true")
        else:
            r.add_argument("--run-dir", required=True)
    a = ap.parse_args(argv)
    return {"pick": cmd_pick, "run": cmd_run, "rejudge": cmd_rejudge}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
