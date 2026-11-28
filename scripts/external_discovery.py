#!/usr/bin/env python3
"""
external_discovery.py — layer 2 of discovery: skills you do not have yet.

One flow, offline on the hot path:

  background  (SessionStart, async)   refresh()  — refetch the online catalogs when stale
              (antigravity + Anthropic mirrors weekly via online_catalog_fetcher.py,
              skills.sh leaderboard weekly via skills_sh_catalog.py), then rebuild a
              compact BM25 index of *uninstalled* candidates with risk flags:
              ~/.claude/skill_router_cache/external_index.json
  hot path    (UserPromptSubmit)      suggest()  — only when no installed skill clears
              the routing bar for a work prompt: BM25 over the cached index, at most
              MAX_SUGGESTIONS lines, each with its source URL and install command,
              never repeated within a session, never installed automatically.

Why the v4 path did not work (measured on the owner's machine, Nov 2026):
  * it fired whenever the router was silent — including discussion turns — and it
    used raw token overlap, so generic words ("app", "check", "local") produced the
    same irrelevant suggestions over and over (thousands of times in transcripts);
  * it was suppressed whenever a keyword shortlist printed, i.e. exactly when the
    installed coverage was weakest;
  * the skills.sh cache was never refreshed by any hook (one manual run);
  * antigravity/Anthropic entries were suggested with no risk screening at all.

Risk screening: candidate text (name, description, any cached SKILL.md) goes
through skill_safety.scan_text (heuristics adapted from surenode-ai/skill-discovery).
High/critical findings and skills.sh audit "flagged" entries are never suggested.
A suggestion is not an endorsement: review the source before installing.

    python3 scripts/external_discovery.py --refresh [--force]   # background job
    python3 scripts/external_discovery.py --rebuild             # index only, no network
    python3 scripts/external_discovery.py "deploy helm charts to eks"   # try a prompt
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

MAX_SUGGESTIONS = 2
STALE_DAYS = 7
BM25_K1, BM25_B = 1.2, 0.75
GENERIC_WEIGHT = 0.3          # index_match.GENERIC words count, but barely
MIN_MATCHED = 2               # informative query terms a candidate must contain
MIN_SCORE = 6.0               # BM25 floor (raw), tuned on real prompts — see tests
MIN_COVER = 0.34              # share of the prompt's informative weight the candidate covers
BEAT_INSTALLED = 1.25         # external must out-score the best installed skill by 25 %
REPEAT_TTL_S = 12 * 3600      # a name shown in a session is not shown again for 12 h


def _claude() -> Path:
    return Path.home() / ".claude"


def index_path() -> Path:
    return Path(os.environ.get("SKILL_ROUTER_EXTERNAL_INDEX")
                or _claude() / "skill_router_cache" / "external_index.json")


def _online_file() -> Path:
    return _claude() / "skill_router_online_catalog.json"


def _skills_sh_file() -> Path:
    return Path(os.environ.get("SKILL_ROUTER_SKILLS_SH_FILE") or _claude() / "skill_router_skills_sh.json")


def _local_catalog() -> Path:
    return _claude() / "skill_router_catalog.json"


# ---- tokenization ---------------------------------------------------------------

try:
    import index_match as _im  # type: ignore[import-not-found]
    _STOP = _im.STOPWORDS
    _GENERIC = _im.GENERIC
except Exception:  # pragma: no cover - index_match ships beside this file
    _STOP, _GENERIC = frozenset(), frozenset()
_WORD = re.compile(r"[a-z0-9][a-z0-9+#.-]*")


def _stem(t: str) -> str:
    for suf in ("ing", "ies", "es", "s"):
        if len(t) > len(suf) + 3 and t.endswith(suf):
            return t[: -len(suf)] + ("y" if suf == "ies" else "")
    return t


def tokens(text: str) -> list[str]:
    out = []
    for raw in _WORD.findall((text or "").lower()):
        raw = raw.strip(".-")
        if len(raw) < 3 or raw in _STOP or raw.isdigit():
            continue
        out.append(_stem(raw))
    return out


_GENERIC_STEMS: frozenset = frozenset(_stem(g) for g in _GENERIC)


def term_weight(term: str) -> float:
    return GENERIC_WEIGHT if term in _GENERIC_STEMS else 1.0


# ---- index build ------------------------------------------------------------------

def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def installed_names() -> set[str]:
    names: set[str] = set()
    for e in _read(_local_catalog()).get("entries", []) or []:
        n = e.get("name") if isinstance(e, dict) else None
        if n:
            names.add(n.lower())
            names.add(n.split(":")[-1].lower())
    return names


def _candidates() -> list[dict]:
    """Uninstalled entries from both caches, normalised. Trust follows the file."""
    out: list[dict] = []
    online = _read(_online_file())
    for cat, entries in (online.get("catalogs") or {}).items():
        for e in entries if isinstance(entries, list) else []:
            if not isinstance(e, dict) or not e.get("name") or e.get("installed"):
                continue
            out.append({"name": str(e["name"]), "description": str(e.get("description") or "")[:400],
                        "tags": [str(t) for t in (e.get("tags") or []) if t][:8],
                        "source": str(e.get("source") or f"online:{cat}"),
                        "source_url": str(e.get("source_url") or ""),
                        "install_command": str(e.get("install_command") or ""),
                        "installs": 0, "audit": "unaudited"})
    sh = _read(_skills_sh_file())
    try:
        import skills_sh_catalog as _sh  # type: ignore[import-not-found]
    except Exception:
        _sh = None
    for e in (sh.get("catalogs") or {}).get("skills.sh", []) or []:
        if not isinstance(e, dict) or not e.get("name") or not e.get("description"):
            continue
        if _sh is not None and not _sh.safe_ids(e.get("author"), e.get("name")):
            continue
        desc = _sh.clean_text(e["description"]) if _sh is not None else str(e["description"])[:300]
        cmd = _sh.install_command(e["author"], e["name"]) if _sh is not None else ""
        out.append({"name": str(e["name"]), "description": desc,
                    "tags": [str(t) for t in (e.get("tags") or []) if t][:8],
                    "source": "skills.sh", "source_url": str(e.get("source_url") or ""),
                    "install_command": cmd, "installs": int(e.get("installs") or 0),
                    "audit": str(e.get("audit") or "unaudited")})
    return out


def _cached_skill_text(entry: dict) -> str:
    """SKILL.md text skills_sh_catalog cached for this entry, if any (risk scan input)."""
    url = entry.get("source_url") or ""
    if "skills.sh/" not in url:
        return ""
    sid = url.split("skills.sh/", 1)[1].replace("/", "_")
    p = _claude() / "skill_router_cache" / "skills_sh" / f"{sid}.json"
    data = _read(p)
    return str(data.get("description") or data.get("text") or "")[:20000]


def build_index() -> dict:
    import skill_safety  # type: ignore[import-not-found]
    have = installed_names()
    seen: dict[str, int] = {}
    docs: list[dict] = []
    for e in _candidates():
        key = e["name"].lower()
        if key in have or key.split(":")[-1] in have:
            continue
        findings = skill_safety.scan_text(" ".join([e["name"], e["description"], _cached_skill_text(e)]))
        risk = skill_safety.worst(findings)
        if e["audit"] == "flagged":
            risk = "high"
            findings.append({"rule": "skills-sh-audit-flagged", "severity": "high",
                             "title": "Flagged by a skills.sh audit partner", "path": None})
        toks = tokens(" ".join([e["name"].replace("-", " "), e["name"].replace("-", " "),
                                e["description"], " ".join(e["tags"])]))
        if not toks:
            continue
        doc = dict(e, terms=toks, risk=risk, findings=findings[:3])
        # Same skill listed by two catalogs: keep the one with the better evidence.
        dedup = key + "|" + " ".join(tokens(e["description"])[:12])
        if dedup in seen:
            old = docs[seen[dedup]]
            if (doc["installs"], doc["source"] == "skills.sh") > (old["installs"], old["source"] == "skills.sh"):
                docs[seen[dedup]] = doc
            continue
        seen[dedup] = len(docs)
        docs.append(doc)
    # Installed skills share the index (same tokenizer, same df) so the hot path can
    # ask the only question that matters: does an uninstalled skill fit this prompt
    # clearly better than the best one you already have?
    # v2.4 (eval-driven): an installed skill competes with the same evidence the router
    # uses for it — its enriched triggers and keywords from skill_index.json, not just the
    # first 400 description chars. Without them "build a voice agent that answers phone
    # calls" suggested an uninstalled phone skill over the installed voice-ai-development.
    enriched = {}
    for e in _read(_claude() / "skill_index.json").get("entries", []) or []:
        if isinstance(e, dict) and e.get("name"):
            enriched[e["name"]] = " ".join([str(x) for x in (e.get("use_when") or [])]
                                           + [str(x) for x in (e.get("keywords") or [])])
    for e in _read(_local_catalog()).get("entries", []) or []:
        if not isinstance(e, dict) or not e.get("invokable") or not e.get("name"):
            continue
        toks = tokens(" ".join([e["name"].split(":")[-1].replace("-", " ")] * 2
                               + [str(e.get("description") or "")[:400], enriched.get(e["name"], "")]))
        if toks:
            docs.append({"name": e["name"], "installed": True, "terms": toks})
    df: dict[str, int] = {}
    for d in docs:
        for t in set(d["terms"]):
            df[t] = df.get(t, 0) + 1
    avgdl = sum(len(d["terms"]) for d in docs) / max(1, len(docs))
    return {"version": 2, "built_at": time.time(), "n": len(docs), "avgdl": round(avgdl, 2),
            "df": df, "docs": docs,
            "inputs": {str(p): _mtime(p) for p in (_online_file(), _skills_sh_file(), _local_catalog())}}


def _mtime(p: Path) -> Optional[float]:
    try:
        return p.stat().st_mtime
    except OSError:
        return None


def write_index(idx: dict) -> Path:
    path = index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(idx))
    os.replace(tmp, path)
    return path


def _stale(p: Path, days: float = STALE_DAYS) -> bool:
    m = _mtime(p)
    return m is None or time.time() - m > days * 86400


def refresh(force: bool = False, timeout: float = 150.0, network: bool = True) -> dict:
    """Background job: refetch stale catalogs, rebuild the index when inputs moved."""
    steps = []
    deadline = time.monotonic() + timeout
    if network and os.environ.get("SKILL_ROUTER_OFFLINE") != "1":
        jobs = []
        if force or _stale(_online_file()):
            jobs.append(("online", [sys.executable, str(HERE / "online_catalog_fetcher.py")]))
        if force or _stale(_skills_sh_file()):
            jobs.append(("skills.sh", [sys.executable, str(HERE / "skills_sh_catalog.py")]
                         + (["--force"] if force else [])))
        for name, cmd in jobs:
            left = deadline - time.monotonic()
            if left <= 1:
                steps.append({"step": name, "status": "skipped-deadline"})
                continue
            try:
                rc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=left).returncode
                steps.append({"step": name, "status": "ok" if rc == 0 else f"exit {rc}"})
            except (subprocess.TimeoutExpired, OSError) as exc:
                steps.append({"step": name, "status": type(exc).__name__})
    current = _read(index_path())
    inputs = {str(p): _mtime(p) for p in (_online_file(), _skills_sh_file(), _local_catalog())}
    if force or current.get("inputs") != inputs or not current.get("docs"):
        idx = build_index()
        write_index(idx)
        steps.append({"step": "index", "status": "rebuilt", "docs": idx["n"]})
    else:
        steps.append({"step": "index", "status": "unchanged", "docs": current.get("n")})
    return {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": steps}


# ---- hot path ---------------------------------------------------------------------

_IDX: dict = {}


def load_index() -> Optional[dict]:
    path = index_path()
    m = _mtime(path)
    if m is None:
        return None
    if _IDX.get("mtime") == m:
        return _IDX["data"]
    data = _read(path)
    if not data.get("docs"):
        return None
    _IDX.update(mtime=m, data=data)
    return data


def search(prompt: str, k: int = MAX_SUGGESTIONS, idx: Optional[dict] = None,
           allow_risky: bool = False, beat: Optional[float] = None) -> list[dict]:
    """Uninstalled candidates that clear every gate AND beat your best installed skill."""
    return rank(prompt, k=k, idx=idx, allow_risky=allow_risky, beat=beat)[0]


def rank(prompt: str, k: int = MAX_SUGGESTIONS, idx: Optional[dict] = None,
         allow_risky: bool = False, beat: Optional[float] = None) -> tuple[list[dict], dict]:
    """BM25 over installed + uninstalled docs. Returns (external candidates, best installed)."""
    idx = idx if idx is not None else load_index()
    best_installed: dict = {"name": None, "score": 0.0}
    if not idx:
        return [], best_installed
    q = list(dict.fromkeys(tokens(prompt)))
    if not q:
        return [], best_installed
    n, avgdl, df = idx.get("n", 0) or 1, idx.get("avgdl", 10) or 10, idx.get("df", {})
    idf = {t: math.log(1 + (n - df.get(t, 0) + 0.5) / (df.get(t, 0) + 0.5)) * term_weight(t)
           for t in q if df.get(t)}
    if not idf:
        return [], best_installed
    total = sum(idf.values())
    scored = []
    for d in idx.get("docs", []):
        terms = d.get("terms") or []
        tf: dict[str, int] = {}
        for t in terms:
            if t in idf:
                tf[t] = tf.get(t, 0) + 1
        if not tf:
            continue
        dl = len(terms)
        s = sum(idf[t] * tf[t] * (BM25_K1 + 1) / (tf[t] + BM25_K1 * (1 - BM25_B + BM25_B * dl / avgdl))
                for t in tf)
        if d.get("installed"):
            if s > best_installed["score"]:
                best_installed = {"name": d["name"], "score": round(s, 2)}
            continue
        informative = [t for t in tf if term_weight(t) == 1.0]
        if len(informative) < MIN_MATCHED:
            continue
        cover = sum(idf[t] for t in tf) / total
        if s < MIN_SCORE or cover < MIN_COVER:
            continue
        if not allow_risky and d.get("risk") in ("high", "critical"):
            continue
        scored.append((s, cover, d.get("installs", 0), d, sorted(tf)))
    scored.sort(key=lambda x: (-x[0], -x[2], x[3].get("name", "")))
    # Only a clearly better fit than what you already have is worth a line.
    floor = best_installed["score"] * (beat or BEAT_INSTALLED)
    scored = [x for x in scored if x[0] > floor]
    out = []
    names = set()
    for s, cover, _, d, matched in scored:
        if d["name"] in names:
            continue
        names.add(d["name"])
        out.append({k2: d.get(k2) for k2 in ("name", "description", "source", "source_url",
                                             "install_command", "installs", "audit", "risk")}
                   | {"score": round(s, 2), "cover": round(cover, 2), "matched": matched[:6]})
        if len(out) >= k:
            break
    return out, best_installed


def installed_coverage(prompt: str) -> dict:
    """Best installed skill for the prompt on the external index's BM25 scale."""
    return rank(prompt)[1]


def _shown_file() -> Path:
    return _claude() / "skill_router_cache" / "external_shown.json"


def not_recently_shown(session_id: str, names: list[str], record: bool = True) -> list[str]:
    path = _shown_file()
    data = _read(path)
    now = time.time()
    data = {k: v for k, v in data.items() if isinstance(v, dict) and now - v.get("at", 0) < REPEAT_TTL_S}
    key = session_id or "-"
    seen = set(data.get(key, {}).get("names", []))
    fresh = [n for n in names if n not in seen]
    if record and fresh:
        data[key] = {"at": now, "names": sorted(seen | set(fresh))}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            os.replace(tmp, path)
        except OSError:
            pass
    return fresh


def render(cands: list[dict]) -> str:
    if not cands:
        return ""
    lines = []
    for c in cands[:MAX_SUGGESTIONS]:
        facts = []
        if c.get("installs"):
            facts.append(f"{int(c['installs']):,} installs")
        if c.get("audit") and c.get("audit") != "unaudited":
            facts.append(f"audit: {c['audit']}")
        if c.get("risk"):
            facts.append(f"risk: {c['risk']}")
        desc = (c.get("description") or "").strip().replace("\n", " ")
        desc = desc[:90] + ("…" if len(desc) > 90 else "")
        where = c.get("source_url") or c.get("source") or "online"
        lines.append(f"[skill-router] Consider installing `{c['name']}` ({c.get('source')}"
                     + (f", {', '.join(facts)}" if facts else "") + f"): {desc} — {where}")
        if c.get("install_command"):
            lines.append(f"[skill-router]   install (review the source first): {c['install_command']}")
    lines.append("[skill-router] Not installed, not enforced — suggestion only; nothing installs automatically.")
    return "\n".join(lines)


def suggest(prompt: str, session_id: str = "", record: bool = True,
            beat: Optional[float] = None) -> str:
    """The rendered suggestion block for a prompt the installed skills do not cover, or ""."""
    if os.environ.get("SKILL_ROUTER_EXTERNAL", "1") in ("0", "off", "false"):
        return ""
    cands = search(prompt, beat=beat)
    if not cands:
        return ""
    fresh = set(not_recently_shown(session_id, [c["name"] for c in cands], record=record))
    return render([c for c in cands if c["name"] in fresh])


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="External skill discovery (layer 2).")
    ap.add_argument("prompt", nargs="?")
    ap.add_argument("--refresh", action="store_true", help="refetch stale catalogs + rebuild (background)")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--rebuild", action="store_true", help="rebuild the index from caches, no network")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.refresh or a.rebuild:
        res = refresh(force=a.force or a.rebuild, network=a.refresh)
        if not a.quiet:
            print(json.dumps(res))
        return 0
    if a.prompt:
        cands, best = rank(a.prompt)
        if a.json:
            print(json.dumps({"best_installed": best, "candidates": cands}, indent=1))
        else:
            print(f"best installed: {best['name']} ({best['score']})")
            print(render(cands) or "(no external candidate clears the bar)")
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
