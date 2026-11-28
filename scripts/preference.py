#!/usr/bin/env python3
"""
preference.py — layer 1 of discovery: which installed skills *you* reach for.

The index ranks skills by what their text says. It cannot know that you load
`code-craft` every day and have not touched `3d-web-experience` since spring.
This module turns real usage into one number per skill, ``pref`` in [-1, 1],
and the ranker uses it only to break near-ties (see ``boost``): a skill you use
can move ahead of a rival that scored within a few percent, never past a
clearly better match.

Evidence (all local, read-only):
  ~/.claude/skill_usage.log                 one line per Skill call (legacy + statusline)
  ~/.claude/skill_router_log.jsonl          `invoke` events (session + prompt ids)
  ~/.claude/projects/**/*.jsonl             Claude Code transcripts: every Skill tool_use,
                                            including the months before the router logged
  ~/.claude/skill_router_outcomes.jsonl     `loaded` then `tests_green` / `tests_red`
                                            signals in the same prompt → success rate
  ~/.claude/skill_router_prefs.json         optional, hand-written:
                                            {"pin": ["code-craft"], "demote": ["old-skill"],
                                             "boost": {"youtube-manager": 0.5}}

Output: ~/.claude/skill_router_usage.json (regenerated; safe to delete).
Transcript scanning is incremental: per-file results are cached by size+mtime
in ~/.claude/skill_router_cache/transcript_skills.json, so only new or grown
transcripts are read after the first run.

Score:
  recency-weighted frequency  f = Σ 0.5^(age_days / HALF_LIFE_DAYS)  over deduped calls
  saturation                  s = 1 - exp(-f / SATURATION)          (0..1; ~0.63 at f=SATURATION=8)
  outcome factor              o = 0.75 + 0.5 · (green+1)/(green+red+2)   (0.75..1.25)
  pref                        min(1, s · o); pin → 1.0; demote → -1.0; boost adds, clamped

Usage:
    python3 scripts/preference.py              # rebuild, print the top 20
    python3 scripts/preference.py --quiet      # rebuild silently (SessionStart)
    python3 scripts/preference.py --show [N]   # print the current store
    python3 scripts/preference.py --no-transcripts   # skip the transcript backfill
Privacy: only skill names and timestamps are read from transcripts; prompt and
message text is never parsed or stored.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

HALF_LIFE_DAYS = 30.0
SATURATION = 8.0
WINDOW_DAYS = 365
DEDUP_SECONDS = 120          # the same skill logged by two hooks within 2 min is one call
# Ranking: a fully preferred skill gains at most PREF_WEIGHT of its own score.
# Any rival that leads by more than that keeps its place, by construction.
PREF_WEIGHT = 0.08
TRANSCRIPT_NEEDLE = b'"name":"Skill","input"'


def _claude() -> Path:
    return Path.home() / ".claude"


def store_path() -> Path:
    return Path(os.environ.get("SKILL_ROUTER_USAGE_FILE") or _claude() / "skill_router_usage.json")


def prefs_path() -> Path:
    return Path(os.environ.get("SKILL_ROUTER_PREFS_FILE") or _claude() / "skill_router_prefs.json")


def _epoch(value) -> Optional[float]:
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    s = value.strip()
    try:
        if s.endswith("Z"):
            return datetime.fromisoformat(s[:-1]).replace(tzinfo=timezone.utc).timestamp()
        dt = datetime.fromisoformat(s.replace(" ", "T", 1))
        return dt.timestamp()   # naive → local time, as the hooks write it
    except ValueError:
        return None


# ---- evidence readers ---------------------------------------------------------

def read_usage_log(path: Optional[Path] = None) -> list[tuple[float, str]]:
    path = path or _claude() / "skill_usage.log"
    out: list[tuple[float, str]] = []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split("\t") if "\t" in line else line.rsplit(" ", 1)
        if len(parts) != 2:
            continue
        ts, skill = _epoch(parts[0]), parts[1].strip()
        if ts and skill:
            out.append((ts, skill))
    return out


def read_router_log(path: Optional[Path] = None) -> list[tuple[float, str]]:
    path = path or _claude() / "skill_router_log.jsonl"
    out: list[tuple[float, str]] = []
    try:
        fh = path.open("rb")
    except OSError:
        return out
    with fh:
        for raw in fh:
            if b'"invoke"' not in raw:
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if e.get("type") == "invoke" and e.get("skill"):
                ts = _epoch(e.get("ts"))
                if ts:
                    out.append((ts, str(e["skill"])))
    return out


def _scan_transcript(path: Path) -> list[tuple[float, str]]:
    found: list[tuple[float, str]] = []
    try:
        fh = path.open("rb")
    except OSError:
        return found
    with fh:
        for raw in fh:
            if TRANSCRIPT_NEEDLE not in raw:
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            msg = e.get("message") if isinstance(e, dict) else None
            content = msg.get("content") if isinstance(msg, dict) else None
            if not isinstance(content, list):
                continue
            ts = _epoch(e.get("timestamp"))
            for c in content:
                if (isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "Skill"
                        and isinstance(c.get("input"), dict)):
                    skill = c["input"].get("skill")
                    if ts and isinstance(skill, str) and skill.strip():
                        found.append((ts, skill.strip().lstrip("/")))
    return found


def read_transcripts(root: Optional[Path] = None, cache_file: Optional[Path] = None,
                     window_days: float = WINDOW_DAYS, budget_s: float = 600.0) -> list[tuple[float, str]]:
    """Every Skill tool_use in Claude Code transcripts, incrementally cached."""
    root = root or _claude() / "projects"
    cache_file = cache_file or _claude() / "skill_router_cache" / "transcript_skills.json"
    try:
        cache = json.loads(cache_file.read_text())
        if not isinstance(cache, dict):
            cache = {}
    except (OSError, ValueError):
        cache = {}
    files = cache.get("files") if isinstance(cache.get("files"), dict) else {}
    cutoff = time.time() - window_days * 86400
    started = time.monotonic()
    seen: set[str] = set()
    if root.is_dir():
        for path in root.rglob("*.jsonl"):
            try:
                st = path.stat()
            except OSError:
                continue
            if st.st_mtime < cutoff:
                continue
            key = str(path)
            seen.add(key)
            prev = files.get(key)
            if prev and prev.get("size") == st.st_size and prev.get("mtime") == int(st.st_mtime):
                continue
            if time.monotonic() - started > budget_s:
                continue   # finish next run; keep what we have
            files[key] = {"size": st.st_size, "mtime": int(st.st_mtime),
                          "calls": [[round(t, 1), s] for t, s in _scan_transcript(path)]}
    # Deleted transcripts keep their evidence: history is history.
    cache = {"version": 1, "files": files}
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache))
        os.replace(tmp, cache_file)
    except OSError:
        pass
    out: list[tuple[float, str]] = []
    for rec in files.values():
        for t, s in rec.get("calls", []):
            out.append((float(t), str(s)))
    return out


def read_outcomes(path: Optional[Path] = None) -> dict[str, dict[str, int]]:
    """Per skill: how often a prompt that loaded it later went green or red."""
    path = Path(os.environ.get("SKILL_ROUTER_OUTCOMES_FILE") or path or _claude() / "skill_router_outcomes.jsonl")
    loaded: dict[str, set[str]] = {}
    verdict: dict[str, str] = {}
    try:
        fh = path.open("rb")
    except OSError:
        return {}
    with fh:
        for raw in fh:
            if b'"signal"' not in raw:
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            pid = str(e.get("prompt_id") or "")
            if not pid:
                continue
            kind = e.get("kind")
            if kind == "loaded" and e.get("skill"):
                loaded.setdefault(pid, set()).add(str(e["skill"]))
            elif kind in ("tests_green", "tests_red"):
                verdict[pid] = kind          # last verdict of the prompt wins
    out: dict[str, dict[str, int]] = {}
    for pid, skills in loaded.items():
        v = verdict.get(pid)
        if not v:
            continue
        for s in skills:
            rec = out.setdefault(s, {"green": 0, "red": 0})
            rec["green" if v == "tests_green" else "red"] += 1
    return out


def read_prefs(path: Optional[Path] = None) -> dict:
    try:
        data = json.loads((path or prefs_path()).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ---- scoring ------------------------------------------------------------------

def dedupe(calls: Iterable[tuple[float, str]], window: float = DEDUP_SECONDS) -> list[tuple[float, str]]:
    out: list[tuple[float, str]] = []
    last: dict[str, float] = {}
    for ts, skill in sorted(calls):
        if skill in last and ts - last[skill] < window:
            continue
        last[skill] = ts
        out.append((ts, skill))
    return out


def score(calls: list[tuple[float, str]], outcomes: dict, prefs: dict,
          now: Optional[float] = None) -> dict[str, dict]:
    now = now or time.time()
    per: dict[str, dict] = {}
    for ts, skill in calls:
        age = max(0.0, (now - ts) / 86400)
        if age > WINDOW_DAYS:
            continue
        rec = per.setdefault(skill, {"count": 0, "recent_30d": 0, "weight": 0.0, "last_used": 0.0})
        rec["count"] += 1
        rec["recent_30d"] += 1 if age <= 30 else 0
        rec["weight"] += 0.5 ** (age / HALF_LIFE_DAYS)
        rec["last_used"] = max(rec["last_used"], ts)
    for skill, oc in outcomes.items():
        per.setdefault(skill, {"count": 0, "recent_30d": 0, "weight": 0.0, "last_used": 0.0})
    pins = {str(s) for s in prefs.get("pin", []) if s}
    demotes = {str(s) for s in prefs.get("demote", []) if s}
    boosts = prefs.get("boost") if isinstance(prefs.get("boost"), dict) else {}
    for s in pins | demotes | set(boosts):
        per.setdefault(s, {"count": 0, "recent_30d": 0, "weight": 0.0, "last_used": 0.0})
    for skill, rec in per.items():
        oc = outcomes.get(skill, {})
        g, r = int(oc.get("green", 0)), int(oc.get("red", 0))
        success = (g + 1) / (g + r + 2)
        sat = 1 - math.exp(-rec["weight"] / SATURATION)
        pref = min(1.0, sat * (0.75 + 0.5 * success))
        try:
            pref += float(boosts.get(skill, 0) or 0)
        except (TypeError, ValueError):
            pass
        if skill in pins:
            pref, rec["pinned"] = 1.0, True
        if skill in demotes:
            pref, rec["demoted"] = -1.0, True
        rec.update(weight=round(rec["weight"], 3), green=g, red=r, success=round(success, 3),
                   pref=round(max(-1.0, min(1.0, pref)), 3),
                   last_used=(datetime.fromtimestamp(rec["last_used"]).isoformat(timespec="seconds")
                              if rec["last_used"] else None))
    return per


def canonicalize(calls: list[tuple[float, str]], catalog: Optional[Path] = None) -> list[tuple[float, str]]:
    """Map logged names onto the names the router ranks.

    Older logs and transcripts carry bare names ("brainstorming", "/commit") for
    skills that are installed today only as plugin skills ("superpowers:brainstorming").
    A bare name is rewritten when it is not installed bare and exactly one installed
    plugin skill ends with it; anything else is kept as logged."""
    try:
        entries = json.loads((catalog or _claude() / "skill_router_catalog.json").read_text()).get("entries", [])
    except (OSError, ValueError, AttributeError):
        return calls
    names = {e.get("name") for e in entries if isinstance(e, dict) and e.get("invokable")}
    by_tail: dict[str, set[str]] = {}
    for n in names:
        if n and ":" in n:
            by_tail.setdefault(n.split(":", 1)[1], set()).add(n)
    out = []
    for ts, s in calls:
        s = s.strip().lstrip("/")
        if s not in names and ":" not in s and len(by_tail.get(s, ())) == 1:
            s = next(iter(by_tail[s]))
        out.append((ts, s))
    return out


def build(transcripts: bool = True, now: Optional[float] = None) -> dict:
    calls = read_usage_log() + read_router_log()
    sources = {"usage_log+router_log": len(calls)}
    if transcripts:
        t = read_transcripts()
        sources["transcripts"] = len(t)
        calls += t
    calls = dedupe(canonicalize(calls))
    skills = score(calls, read_outcomes(), read_prefs(), now=now)
    return {"version": 1, "generated_at": datetime.now().isoformat(timespec="seconds"),
            "half_life_days": HALF_LIFE_DAYS, "pref_weight": PREF_WEIGHT,
            "sources": sources, "calls": len(calls), "skills": skills}


def write(store: dict, path: Optional[Path] = None) -> None:
    path = path or store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(store, indent=1, sort_keys=True))
    os.replace(tmp, path)


# ---- ranking API (hot path: one small JSON read, cached per process) --------------

_CACHE: dict = {}


def load(path: Optional[Path] = None) -> dict[str, float]:
    """{skill: pref}. Empty when disabled, missing or unreadable — the ranker then is unchanged."""
    if os.environ.get("SKILL_ROUTER_NO_PREFER") == "1" or os.environ.get("SKILL_ROUTER_NO_LEARN") == "1":
        return {}
    path = path or store_path()
    key = str(path)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    hit = _CACHE.get(key)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        data = json.loads(path.read_text())
        prefs = {k: float(v.get("pref", 0)) for k, v in (data.get("skills") or {}).items()
                 if isinstance(v, dict)}
    except (OSError, ValueError, AttributeError, TypeError):
        prefs = {}
    _CACHE[key] = (mtime, prefs)
    return prefs


def boost(name: str, base: float, prefs: Optional[dict] = None) -> float:
    """base score adjusted by preference: at most ±PREF_WEIGHT of itself."""
    prefs = load() if prefs is None else prefs
    p = prefs.get(name)
    if not p:
        return base
    return base * (1 + PREF_WEIGHT * max(-1.0, min(1.0, p)))


def top(n: int = 20, prefs: Optional[dict] = None) -> list[tuple[str, float]]:
    prefs = load() if prefs is None else prefs
    return sorted(((k, v) for k, v in prefs.items() if v > 0), key=lambda kv: (-kv[1], kv[0]))[:n]


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Rank installed skills by real usage (layer 1).")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--show", nargs="?", const=20, type=int, metavar="N")
    ap.add_argument("--no-transcripts", action="store_true")
    a = ap.parse_args(argv)
    if a.show:
        try:
            data = json.loads(store_path().read_text())
        except (OSError, ValueError):
            print("no usage store yet — run scripts/preference.py")
            return 1
        rows = sorted(data.get("skills", {}).items(), key=lambda kv: -kv[1].get("pref", 0))[:a.show]
        for name, r in rows:
            print(f"{r.get('pref', 0):6.3f}  {r.get('count', 0):4d} calls  {r.get('recent_30d', 0):3d}/30d  "
                  f"last {r.get('last_used') or '-':19}  {name}")
        return 0
    store = build(transcripts=not a.no_transcripts)
    write(store)
    if not a.quiet:
        print(f"usage store: {len(store['skills'])} skills from {store['calls']} deduped calls "
              f"({store['sources']}) → {store_path()}")
        for name, p in top(20, {k: v['pref'] for k, v in store['skills'].items()}):
            r = store["skills"][name]
            print(f"  {p:5.3f}  {r['count']:4d} calls  last {r['last_used']}  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
