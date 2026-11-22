#!/usr/bin/env python3
"""
live_dashboard.py — a local, live "mission-control" page for skill-router and Jev.

    python3 scripts/cli.py dashboard [--port 8790] [--days 7]

Serves one self-contained HTML page (inline CSS/JS, no CDN, no fonts),
GET /api/stream, a server-sent-events feed of each routing stage as the hook logs it
(see "stream" below), and GET /api/state, a JSON aggregate of the logs the installed
skill already writes:

    ~/.claude/skill_router_log.jsonl                     routes, loads (keyword lists ignored)
    ~/.claude/skill_router_cache/jev-decisions.jsonl     Jev confidence, latency, cache hits
    ~/.claude/skill_router_outcomes.jsonl                shown / loaded / tests / held out
    ~/.claude/skill_router_cache/listing/*.json          measured /context listing
    ~/.claude/skill_router_cache/visibility-summary.json visibility plans

GET /api/usage?days=1|7|30 returns the usage meter (scripts/usage_meter.py: API-equivalent
cost by model, task class and session, plus model advice) and the statusline's plan-limit
snapshot (skill_router_cache/quota.json). A scan takes 10-30 s, so it runs in a background
thread, is cached per window for 10 minutes and answers {"status": "computing"} until ready;
it never holds up /api/state or the stream.

Read-only. Binds 127.0.0.1 and rejects requests whose Host header is not local
(DNS rebinding). No prompt text leaves this module: only skill names, counts,
confidences, latencies and timestamps. State is recomputed at most every 3 s;
the skill audit (no Jev) runs in a background thread at most every 10 minutes.
"""
from __future__ import annotations

import json
import os
import queue
import statistics
import sys
import threading
import time
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard_insights as di  # noqa: E402
import listing_probe  # noqa: E402
import outcomes as outcomes_mod  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
GATE = 0.80
EVENTS_MAX = 40
TOP_MAX = 10
STATE_TTL_S = 3.0
AUDIT_EVERY_S = 600.0
LOAD_DEDUPE_S = 10.0
LOCAL_HOSTS = ("127.0.0.1", "localhost")
USAGE_DAYS = (1, 7, 30)
USAGE_DEFAULT_DAYS = 7
USAGE_TTL_S = 600.0
USAGE_RETRY_S = 30.0
QUOTA_STALE_S = 15 * 60


def _claude() -> Path:
    return Path.home() / ".claude"


@dataclass(frozen=True)
class Paths:
    router_log: Path = field(default_factory=lambda: _claude() / "skill_router_log.jsonl")
    jev_log: Path = field(default_factory=lambda: _claude() / "skill_router_cache" / "jev-decisions.jsonl")
    outcomes: Path = field(default_factory=outcomes_mod.outcomes_path)
    index: Path = field(default_factory=lambda: _claude() / "skill_index.json")
    listing_dir: Path = field(default_factory=lambda: _claude() / "skill_router_cache" / "listing")
    visibility: Path = field(default_factory=lambda: _claude() / "skill_router_cache" / "visibility-summary.json")
    catalog: Path = field(default_factory=lambda: _claude() / "skill_router_catalog.json")
    projects: Path = field(default_factory=lambda: _claude() / "projects")
    quota: Path = field(default_factory=lambda: _claude() / "skill_router_cache" / "quota.json")


# ---- readers -------------------------------------------------------------------

def _jsonl(path: Path) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def _json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _iso_ts(ts: Any) -> Optional[float]:
    try:
        return time.mktime(time.strptime(str(ts).strip(), "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError, OverflowError):
        return None


def _names(values: Any) -> list[str]:
    return [v for v in (values or []) if isinstance(v, str) and v][:5]


def _version() -> str:
    try:
        return (ROOT / "VERSION").read_text().strip()[:20]
    except OSError:
        return ""


@contextmanager
def _outcomes_file(path: Path) -> Iterator[None]:
    """Point scripts/outcomes.py at `path` for one call (it reads its env override)."""
    with _ENV_LOCK:
        old = os.environ.get("SKILL_ROUTER_OUTCOMES_FILE")
        os.environ["SKILL_ROUTER_OUTCOMES_FILE"] = str(path)
        try:
            yield
        finally:
            if old is None:
                os.environ.pop("SKILL_ROUTER_OUTCOMES_FILE", None)
            else:
                os.environ["SKILL_ROUTER_OUTCOMES_FILE"] = old


_ENV_LOCK = threading.Lock()


# ---- sections ------------------------------------------------------------------

def _installed(index_path: Path) -> int:
    from skill_audit import _routable
    data = _json(index_path)
    return len(_routable((data or {}).get("entries") or []))


def _percentile(sorted_vals: list[float], q: float) -> float:
    k = max(0, min(len(sorted_vals) - 1, int(round(q * len(sorted_vals) + 0.5)) - 1))
    return sorted_vals[k]


def _jev(rows: list[dict]) -> Optional[dict]:
    if not rows:
        return None
    hist = [0] * 10
    confs = []
    lat = []
    for e in rows:
        c = _num(e.get("confidence"))
        if c is not None and 0.0 <= c <= 1.0:
            confs.append(c)
            hist[min(9, int(c * 10))] += 1
        ms = _num(e.get("elapsed_ms"))
        if ms is not None and e.get("provider_attempted") and not e.get("cache_hit"):
            lat.append(ms)
    lat.sort()
    hits = sum(1 for e in rows if e.get("cache_hit") is True)
    tiers: dict[str, int] = {}
    for e in rows:
        t = e.get("work_tier")
        if isinstance(t, str) and t in ("light", "standard", "heavy"):
            tiers[t] = tiers.get(t, 0) + 1
    return {
        "decisions": len(rows),
        "cache_hit_rate": hits / len(rows),
        "median_ms": statistics.median(lat) if lat else None,
        "p90_ms": _percentile(lat, 0.9) if lat else None,
        "histogram": hist,
        "route_rate": (sum(1 for c in confs if c >= GATE) / len(confs)) if confs else None,
        "failures": sum(1 for e in rows if e.get("failure")),
        "tiers": tiers,
        "gate": GATE,
        "last_ts": max((_num(e.get("timestamp")) or 0.0) for e in rows),
    }


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _routing(out_rows: list[dict], days: int, now: float) -> Optional[dict]:
    shown = {}
    turns = {}
    for e in out_rows:
        key = (e.get("session_id"), e.get("prompt_id"))
        if e.get("type") == "shown":
            shown[key] = e
        elif e.get("type") == "turn":
            turns[key] = e
    if not shown and not turns:
        return None
    per = {_day(now - i * 86400): {"cards": 0, "shortlists": 0, "silent": 0, "held_out": 0}
           for i in range(days - 1, -1, -1)}
    tot = {"cards": 0, "shortlists": 0, "silent": 0, "held_out": 0}

    def bump(t: float, k: str) -> None:
        tot[k] += 1
        d = per.get(_day(t))
        if d is not None:
            d[k] += 1

    for key, e in shown.items():
        t = _num(e.get("ts")) or now
        if e.get("held_out"):
            bump(t, "held_out")
        elif _names(e.get("card")):
            bump(t, "cards")
        elif _names(e.get("shortlist")):
            bump(t, "shortlists")
        else:
            bump(t, "silent")
    for key, e in turns.items():
        if key not in shown:
            bump(_num(e.get("ts")) or now, "silent")
    return {**tot, "per_day": [{"day": d, **v} for d, v in per.items()]}


def _events(out_rows: list[dict], router_rows: list[dict], jev_conf: dict, since: float) -> list[dict]:
    ev: list[dict] = []
    for e in out_rows:
        t = _num(e.get("ts"))
        if t is None:
            continue
        key = (e.get("session_id"), e.get("prompt_id"))
        if e.get("type") == "shown":
            card, short = _names(e.get("card")), _names(e.get("shortlist"))
            if e.get("held_out"):
                kind, skills = "held_out", []
            elif card:
                kind, skills = "route", card
            elif short:
                kind, skills = "shortlist", short
            else:
                kind, skills = "silent", []
            mode = e.get("source") if e.get("source") in ("jev", "keyless") else None
            ev.append({"ts": t, "kind": kind, "skills": skills, "jev_conf": jev_conf.get(key), "mode": mode})
        elif e.get("type") == "signal" and e.get("kind") in ("loaded", "tests_green", "tests_red"):
            skills = _names([e.get("skill")]) if e.get("kind") == "loaded" else []
            ev.append({"ts": t, "kind": e["kind"], "skills": skills, "jev_conf": None, "mode": None})
    loads = [(x["ts"], x["skills"][0]) for x in ev if x["kind"] == "loaded" and x["skills"]]
    for e in router_rows:
        if e.get("type") != "invoke" or not isinstance(e.get("skill"), str) or not e["skill"]:
            continue
        t = _iso_ts(e.get("ts"))
        if t is None or t < since:
            continue
        if any(s == e["skill"] and abs(t - lt) <= LOAD_DEDUPE_S for lt, s in loads):
            continue
        ev.append({"ts": t, "kind": "loaded", "skills": [e["skill"]], "jev_conf": None, "mode": None})
    ev.sort(key=lambda x: x["ts"], reverse=True)
    return ev[:EVENTS_MAX]


def _top_skills(router_rows: list[dict], out_rows: list[dict], since: float) -> list[dict]:
    counts: dict[str, dict[str, int]] = {}

    def add(name: Any, k: str) -> None:
        if isinstance(name, str) and name:
            counts.setdefault(name, {"routed": 0, "loaded": 0})[k] += 1

    for e in router_rows:
        t = _iso_ts(e.get("ts"))
        if t is None or t < since:
            continue
        if e.get("type") == "prompt" and isinstance(e.get("route"), str):
            add(e["route"], "routed")
        elif e.get("type") == "invoke":
            add(e.get("skill"), "loaded")
    if not counts:   # no router log: fall back to the outcomes log
        for e in out_rows:
            if e.get("type") == "shown" and not e.get("held_out"):
                for n in _names(e.get("card")):
                    add(n, "routed")
            elif e.get("type") == "signal" and e.get("kind") == "loaded":
                add(e.get("skill"), "loaded")
    ranked = sorted(counts.items(), key=lambda kv: (-(kv[1]["routed"] + kv[1]["loaded"]), kv[0]))
    return [{"name": n[:80], **c} for n, c in ranked[:TOP_MAX]]


def _listing(listing_dir: Path, now: float) -> Optional[dict]:
    try:
        files = sorted(listing_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None
    for f in files:
        m = _json(f)
        if not m or not isinstance(m.get("entries"), list):
            continue
        described, total = listing_probe.counts(m)
        return {"entries": total, "described": described, "name_only": total - described,
                "skills_tok": int(_num(m.get("skills_tokens")) or 0),
                "context_window": int(_num(m.get("context_window")) or 0) or None,
                "age_s": max(0.0, now - (_num(m.get("measured_at")) or now)),
                "fresh": listing_probe.is_fresh(m), "line": listing_probe.line(m)}
    return None


def _visibility(path: Path, now: float) -> Optional[dict]:
    v = _json(path)
    if not v or not isinstance(v.get("projects"), dict):
        return None
    projects = [p for p in v["projects"].values() if isinstance(p, dict)]
    worth = sum(1 for p in projects if any(isinstance(m, dict) and m.get("worthwhile") for m in p.values()))
    upd = _num(v.get("updated"))
    return {"projects": len(projects), "worthwhile": worth,
            "unused_skills": int(_num(v.get("unused_skills")) or 0),
            "age_s": max(0.0, now - upd) if upd else None}


def _outcomes(path: Path, days: int) -> Optional[dict]:
    with _outcomes_file(path):
        s = outcomes_mod.summarize(days)
        if not s["shown"] and not s["held_out"]:
            return None
        return {"summary": s, "lift": outcomes_mod.lift(days), "median_chars": outcomes_mod.median_chars(days)}


# ---- aggregate -----------------------------------------------------------------

def aggregate(paths: Paths, days: int, now: float, audit_state: Optional[dict] = None) -> dict:
    """Everything the page shows, from local logs. Pure apart from reading files."""
    since = now - days * 86400
    router_rows = _jsonl(paths.router_log)
    jev_rows = [e for e in _jsonl(paths.jev_log) if (_num(e.get("timestamp")) or 0) >= since]
    out_rows = [e for e in _jsonl(paths.outcomes) if (_num(e.get("ts")) or 0) >= since]
    jev_conf = {}
    for e in jev_rows:
        c = _num(e.get("confidence"))
        if c is not None and e.get("prompt_id"):
            jev_conf[(e.get("session_id"), e.get("prompt_id"))] = round(c, 3)
    events = _events(out_rows, router_rows, jev_conf, since)
    recent: dict[str, str] = {}
    for e in events:
        for n in e["skills"]:
            if n not in recent:
                recent[n] = "loaded" if e["kind"] == "loaded" else "routed"
    last_router = max((_iso_ts(e.get("ts")) or 0.0 for e in router_rows), default=0.0)
    jev = _jev(jev_rows)
    audit = None
    if audit_state:
        audit = {**audit_state, "age_s": max(0.0, now - audit_state.get("at", now))}
        audit.pop("at", None)
    state = {
        "header": {"version": _version(), "installed": _installed(paths.index), "days": days,
                   "now": now, "gate": GATE,
                   "last_activity": max(last_router, (events[0]["ts"] if events else 0.0),
                                        (jev or {}).get("last_ts") or 0.0) or None},
        "events": events,
        "recent_skills": recent,
        "jev": jev,
        "routing": _routing(out_rows, days, now),
        "outcomes": _outcomes(paths.outcomes, days),
        "listing": _listing(paths.listing_dir, now),
        "visibility": _visibility(paths.visibility, now),
        "audit": audit,
        "top_skills": _top_skills(router_rows, out_rows, since),
    }
    router_ev = _router_events(router_rows, since)
    ign = di.ignored(out_rows + router_ev, days, now=now, jev_conf=jev_conf, limit=None)
    mis = di.missed(out_rows + router_ev, days, now=now, limit=None)
    state["skill_files"] = _skill_files(paths.catalog, [x["skill"] for x in ign[:1] + mis[:1]])
    state.update({"insights": di.insights(state), "actions": di.actions(state, ign, mis),
                  "ignored": ign[:di.LIST_MAX], "ignored_total": len(ign),
                  "missed": mis[:di.LIST_MAX], "missed_total": len(mis),
                  "confidence": di.confidence(state)})
    return state


def _skill_files(catalog: Path, names: list[str]) -> dict[str, dict]:
    """Where each named skill's SKILL.md lives (home shortened to ~), and whether a plugin owns it."""
    want = {n for n in names if n}
    if not want:
        return {}
    data = _json(catalog) or {}
    home = str(Path.home())
    out: dict[str, dict] = {}
    for e in data.get("entries") or []:
        if not isinstance(e, dict) or e.get("name") not in want or e["name"] in out:
            continue
        src = e.get("source_path")
        path = None
        if isinstance(src, str) and src:
            path = src if src.endswith("SKILL.md") else src.rstrip("/") + "/SKILL.md"
            path = "~" + path[len(home):] if path.startswith(home + "/") else path
        plugin = e.get("type") == "plugin-skill" or str(e.get("source") or "").startswith("plugin")
        out[e["name"]] = {"path": None if plugin else path, "plugin": plugin}
    return out


def _router_events(router_rows: list[dict], since: float) -> list[dict]:
    """Router-log rows in outcomes shape, keys only: Skill-tool loads become `loaded` signals,
    routed prompts become `prompt` events (the router logs one only when it did not stand down)."""
    out = []
    for e in router_rows:
        typ = e.get("type")
        if typ not in ("invoke", "prompt"):
            continue
        t = _iso_ts(e.get("ts"))
        if t is None or t < since:
            continue
        key = {"session_id": e.get("session_id"), "prompt_id": e.get("prompt_id"), "ts": t}
        if typ == "prompt":
            out.append({"type": "prompt", **key})
        elif isinstance(e.get("skill"), str) and e["skill"]:
            out.append({"type": "signal", "kind": "loaded", "skill": e["skill"], **key})
    return out


def _thin_names(skills: list[dict]) -> list[str]:
    """Routable skills whose description has too few distinct words to match well."""
    import index_match
    import skill_audit as sa
    return sorted(e["name"] for e in skills
                  if len(set(index_match.tokenize(sa._desc(e)))) < sa.KEYWORD_OVERLAP_MIN_TOKENS
                  and sa.SAFE_NAME.fullmatch(e["name"]))


def _jev_duplicates(names: set[str], labels: Path) -> list[list[str]]:
    """Installed pairs Jev already judged to do the same job (cached overlap labels, no call)."""
    import skill_audit as sa
    out: list[list[str]] = []
    for e in _jsonl(labels):
        a, b, p = e.get("a"), e.get("b"), _num(e.get("jev"))
        if (isinstance(a, str) and isinstance(b, str) and a in names and b in names
                and p is not None and p >= sa.JEV_OVERLAP_AT
                and sa.SAFE_NAME.fullmatch(a) and sa.SAFE_NAME.fullmatch(b)):
            pair = sorted([a, b])
            if pair not in out:
                out.append(pair)
    return out


def run_audit() -> dict:
    """Skill doctor without Jev (no network); counts plus the names the to-do list needs."""
    import calibrate_overlap
    import skill_audit
    catalog, usage, history_days, outs, skills_sh = skill_audit.load_inputs()
    r = skill_audit.audit(catalog, usage, history_days, outs, skills_sh, jev=None)
    skills = skill_audit._routable(catalog)
    return {"score": r.score, "skills": r.skills, "unused": len(r.unused_90d),
            "overlaps": len(r.overlaps), "thin": r.thin_descriptions,
            "flagged": len(r.flagged), "thin_names": _thin_names(skills)[:20],
            "duplicates": _jev_duplicates({e["name"] for e in skills}, calibrate_overlap.labels_path()),
            "at": time.time()}


# ---- stream --------------------------------------------------------------------
#
# GET /api/stream is a server-sent-events feed that replays the routing pipeline as
# it happens. One background thread tails the three logs the hook appends to: it
# stats each file every STREAM_POLL_S, reads only the bytes appended since the last
# tick, and turns each new line into a compact stage event. No prompt text: events
# are built from an allow-list of fields (skill names, confidence, latency, mode).
#
#   outcomes  turn              -> prompt_in
#   jev log   choose decision   -> jev_read   (ms, jev_conf, mode jev|cache|failed)
#   outcomes  shown             -> decision   (kind route|shortlist|silent|held_out)
#   router    prompt            -> decision   (mode router; the page merges it with `shown`)
#   router    invoke / outcomes signal loaded -> loaded
#   outcomes  signal tests_green|tests_red|correction -> outcome

STREAM_POLL_S = 0.5
STREAM_REPLAY = 16          # recent events sent to a new client so the page can show the last run
STREAM_SEED_BYTES = 65536   # read once at start-up, from each file's tail, to fill the replay
STREAM_MAX_CLIENTS = 16
STREAM_PING_S = 15.0
OUTCOME_KINDS = ("tests_green", "tests_red", "correction")
STAGE_ORDER = {"prompt_in": 0, "jev_read": 1, "decision": 2, "loaded": 3, "outcome": 4}


def _stage_key(ev: dict) -> tuple:
    """Router-log times are whole seconds: inside one second, order by pipeline stage."""
    return (int(ev["ts"]), STAGE_ORDER.get(ev["stage"], 9), ev["ts"])


def _ev(ts: Optional[float], stage: str, *, kind: Optional[str] = None, skills: Any = None,
        jev_conf: Any = None, ms: Any = None, mode: Optional[str] = None) -> dict:
    conf, lat = _num(jev_conf), _num(ms)
    return {"ts": ts if ts is not None else time.time(), "stage": stage, "kind": kind,
            "skills": _names(skills), "jev_conf": round(conf, 3) if conf is not None else None,
            "ms": int(lat) if lat is not None else None, "mode": mode}


def stream_event(source: str, row: dict) -> Optional[dict]:
    """One appended log row -> one stage event (or None when the row is not a stage)."""
    if source == "outcomes":
        t, typ = _num(row.get("ts")), row.get("type")
        if typ == "turn":
            return _ev(t, "prompt_in")
        if typ == "shown":
            card, short = _names(row.get("card")), _names(row.get("shortlist"))
            mode = row.get("source") if row.get("source") in ("jev", "keyless") else None
            if row.get("held_out"):
                return _ev(t, "decision", kind="held_out", mode=mode)
            if card:
                return _ev(t, "decision", kind="route", skills=card, mode=mode)
            if short:
                return _ev(t, "decision", kind="shortlist", skills=short, mode=mode)
            return _ev(t, "decision", kind="silent", mode=mode)
        if typ == "signal" and row.get("kind") == "loaded":
            return _ev(t, "loaded", skills=[row.get("skill")])
        if typ == "signal" and row.get("kind") in OUTCOME_KINDS:
            return _ev(t, "outcome", kind=row["kind"])
        return None
    if source == "jev":
        if row.get("operation") not in (None, "choose"):
            return None
        mode = "failed" if row.get("failure") else "cache" if row.get("cache_hit") else "jev"
        return _ev(_num(row.get("timestamp")), "jev_read", jev_conf=row.get("confidence"),
                   ms=row.get("elapsed_ms"), mode=mode)
    if source == "router":
        t = _iso_ts(row.get("ts"))
        if row.get("type") == "invoke" and isinstance(row.get("skill"), str) and row["skill"]:
            return _ev(t, "loaded", skills=[row["skill"]])
        if row.get("type") == "prompt":   # the router's own verdict; the page merges it with `shown`
            route = row.get("route")
            if isinstance(route, str) and route:
                return _ev(t, "decision", kind="route", skills=[route], mode="router")
            return _ev(t, "decision", kind="silent", mode="router")
    return None


class LogTail:
    """Follows one append-only JSONL file from its current end: reads only new bytes."""

    def __init__(self, path: Path, source: str) -> None:
        self.path, self.source = path, source
        self.offset = self._size()
        self.partial = b""

    def _size(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    def seed(self, max_bytes: int = STREAM_SEED_BYTES) -> list[dict]:
        """Rows from the last `max_bytes` before the start offset (read once, at start-up)."""
        start = max(0, self.offset - max_bytes)
        try:
            with self.path.open("rb") as f:
                f.seek(start)
                chunk = f.read(self.offset - start)
        except OSError:
            return []
        lines = chunk.split(b"\n")
        if start:
            lines = lines[1:]   # the first line is probably cut
        return self._rows(lines)

    def poll(self) -> list[dict]:
        size = self._size()
        if size < self.offset:          # truncated or replaced: start over from the top
            self.offset, self.partial = 0, b""
        if size == self.offset:
            return []
        try:
            with self.path.open("rb") as f:
                f.seek(self.offset)
                chunk = f.read(size - self.offset)
        except OSError:
            return []
        self.offset += len(chunk)
        lines = (self.partial + chunk).split(b"\n")
        self.partial = lines.pop()      # an unterminated last line waits for its newline
        return self._rows(lines)

    @staticmethod
    def _rows(lines: list[bytes]) -> list[dict]:
        out = []
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                row = json.loads(raw.decode("utf-8", errors="ignore"))
            except ValueError:
                continue
            if isinstance(row, dict):
                out.append(row)
        return out


class Stream:
    """One tailing thread fanned out to every connected /api/stream client."""

    def __init__(self, paths: Paths, stop: threading.Event) -> None:
        self.tails = [LogTail(paths.outcomes, "outcomes"), LogTail(paths.jev_log, "jev"),
                      LogTail(paths.router_log, "router")]
        self.lock = threading.Lock()
        self.clients: list[queue.Queue] = []
        self.stop = stop
        seeded = [ev for t in self.tails for ev in self._events(t, t.seed())]
        seeded.sort(key=_stage_key)
        self.recent: list[dict] = seeded[-STREAM_REPLAY:]
        threading.Thread(target=self._loop, daemon=True).start()

    @staticmethod
    def _events(tail: LogTail, rows: list[dict]) -> list[dict]:
        return [ev for ev in (stream_event(tail.source, r) for r in rows) if ev]

    def tick(self) -> list[dict]:
        new = [ev for t in self.tails for ev in self._events(t, t.poll())]
        new.sort(key=_stage_key)
        if new:
            with self.lock:
                self.recent = (self.recent + new)[-STREAM_REPLAY:]
                for q in self.clients:
                    for ev in new:
                        q.put(ev)
        return new

    def _loop(self) -> None:
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 — a bad read must not kill the feed
                print(f"dashboard: stream tick failed ({type(e).__name__})", file=sys.stderr)
            self.stop.wait(STREAM_POLL_S)

    def subscribe(self) -> Optional[queue.Queue]:
        with self.lock:
            if len(self.clients) >= STREAM_MAX_CLIENTS:
                return None
            q: queue.Queue = queue.Queue()
            for ev in self.recent:
                q.put({**ev, "replay": True})
            self.clients.append(q)
            return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)


# ---- usage ---------------------------------------------------------------------
#
# GET /api/usage?days=1|7|30. The meter reads every transcript in the window (about 11 s
# for 7 days, 30 s for 30), so one background thread per window computes it, results are
# cached for USAGE_TTL_S, and after that the old result is served while a new one is
# computed. Scans run one at a time. Nothing here touches _State.lock.

def parse_usage_days(query: str, default: int = USAGE_DEFAULT_DAYS) -> Optional[int]:
    """The `days` query value when it is one of USAGE_DAYS, the default when absent, else None."""
    vals = urllib.parse.parse_qs(query or "", keep_blank_values=True).get("days")
    if vals is None:
        return default
    if len(vals) != 1 or not vals[0].isdigit() or int(vals[0]) not in USAGE_DAYS:
        return None
    return int(vals[0])


def read_quota(path: Path, now: float) -> Optional[dict]:
    """The statusline's plan-limit snapshot: percent used per window, model, age. No session id."""
    d = _json(path)
    if not d:
        return None

    def pct(k: str) -> Optional[float]:
        v = _num(d.get(k))
        return round(max(0.0, min(100.0, v)), 1) if v is not None else None

    model = d.get("model") or d.get("model_id")
    ts = _num(d.get("ts"))
    out = {"five_hour": pct("five_hour"), "seven_day": pct("seven_day"),
           "model": model[:40] if isinstance(model, str) and model else None,
           "age_s": max(0.0, now - ts) if ts else None}
    if out["five_hour"] is None and out["seven_day"] is None and not out["model"]:
        return None
    out["stale"] = out["age_s"] is None or out["age_s"] > QUOTA_STALE_S
    return out


class UsageCache:
    """Per-window usage results computed off the request thread, one scan at a time."""

    def __init__(self, builder: Any, ttl: float = USAGE_TTL_S, retry: float = USAGE_RETRY_S,
                 clock: Any = time.time) -> None:
        self.builder, self.ttl, self.retry, self.clock = builder, ttl, retry, clock
        self.lock = threading.Lock()
        self.scan_lock = threading.Lock()
        self.entries: dict[int, dict] = {}

    def get(self, days: int) -> dict:
        """Never blocks on a scan: ready (maybe refreshing), computing, or error."""
        now = self.clock()
        with self.lock:
            e = self.entries.setdefault(days, {"data": None, "at": 0.0, "error": None,
                                               "error_at": 0.0, "running": False})
            fresh = e["data"] is not None and now - e["at"] < self.ttl
            waiting = e["error"] is not None and now - e["error_at"] < self.retry
            if not e["running"] and not fresh and not waiting:
                e["running"] = True
                threading.Thread(target=self._run, args=(days,), daemon=True).start()
            if e["data"] is not None:
                out = {"status": "ready", "days": days, "computed_at": e["at"],
                       "age_s": max(0.0, now - e["at"]), "refreshing": e["running"],
                       "usage": e["data"]}
                if e["error"]:
                    out["last_error"] = e["error"]
                return out
            if e["error"] is not None and not e["running"]:
                return {"status": "error", "days": days, "error": e["error"]}
            return {"status": "computing", "days": days}

    def _run(self, days: int) -> None:
        data, err = None, None
        with self.scan_lock:
            try:
                data = self.builder(days)
            except Exception as ex:  # noqa: BLE001 — a failed scan becomes an error state, never a hang
                err = type(ex).__name__
                print(f"dashboard: usage scan failed ({err})", file=sys.stderr)
        with self.lock:
            e = self.entries[days]
            e["running"] = False
            if err:
                e["error"], e["error_at"] = err, self.clock()
            else:
                e["data"], e["at"], e["error"] = data, self.clock(), None


def _usage_builder(paths: Paths) -> Any:
    def build(days: int) -> dict:
        import usage_meter
        return usage_meter.build(days=days, projects=paths.projects,
                                 router_log=paths.router_log, jev_log=paths.jev_log)
    return build


# ---- page ----------------------------------------------------------------------

def _safe_json(obj: Any) -> str:
    """JSON safe to embed in a <script> element."""
    return (json.dumps(obj).replace("&", "\\u0026").replace("<", "\\u003c")
            .replace(">", "\\u003e").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def page(state: dict) -> str:
    return HTML.replace("/*__STATE__*/null", _safe_json(state))


# ---- server --------------------------------------------------------------------

class _State:
    def __init__(self, paths: Paths, days: int, audit: bool, usage_builder: Any = None) -> None:
        self.paths, self.days = paths, days
        self.usage = UsageCache(usage_builder or _usage_builder(paths))
        self.lock = threading.Lock()
        self.cached: Optional[dict] = None
        self.cached_at = 0.0
        self.audit_state: Optional[dict] = None
        self.stop = threading.Event()
        self.stream = Stream(paths, self.stop)
        if audit:
            threading.Thread(target=self._audit_loop, daemon=True).start()

    def _audit_loop(self) -> None:
        while not self.stop.is_set():
            try:
                self.audit_state = run_audit()
            except Exception as e:  # noqa: BLE001 — a broken input means no audit panel
                print(f"dashboard: audit skipped ({type(e).__name__})", file=sys.stderr)
            self.stop.wait(AUDIT_EVERY_S)

    def get(self) -> dict:
        with self.lock:
            now = time.time()
            if self.cached is None or now - self.cached_at >= STATE_TTL_S:
                self.cached = aggregate(self.paths, self.days, now, self.audit_state)
                self.cached_at = now
            return self.cached


class _Handler(BaseHTTPRequestHandler):
    server_version = "skill-router-dashboard"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 — quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "connect-src 'self'; img-src data:")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in LOCAL_HOSTS:
            self._send(403, b"forbidden", "text/plain")
            return
        st: _State = self.server.state  # type: ignore[attr-defined]
        path = self.path.split("?", 1)[0]
        if path == "/api/state":
            self._send(200, json.dumps(st.get()).encode(), "application/json")
        elif path == "/api/stream":
            self._stream(st.stream)
        elif path == "/api/usage":
            self._usage(st)
        elif path in ("/", "/index.html"):
            self._send(200, page(st.get()).encode(), "text/html; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def _usage(self, st: "_State") -> None:
        days = parse_usage_days(self.path.split("?", 1)[1] if "?" in self.path else "")
        if days is None:
            body = {"status": "error", "error": "days must be one of " + ", ".join(map(str, USAGE_DAYS))}
            self._send(400, json.dumps(body).encode(), "application/json")
            return
        body = {**st.usage.get(days), "quota": read_quota(st.paths.quota, time.time())}
        self._send(200, json.dumps(body).encode(), "application/json")

    def _stream(self, stream: Stream) -> None:
        q = stream.subscribe()
        if q is None:
            self._send(503, b"too many streams", "text/plain")
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(b"retry: 2000\n: connected\n\n")
            self.wfile.flush()
            while not stream.stop.is_set():
                try:
                    ev = q.get(timeout=STREAM_PING_S)
                    msg = b"data: " + json.dumps(ev, separators=(",", ":")).encode() + b"\n\n"
                except queue.Empty:
                    msg = b": ping\n\n"
                self.wfile.write(msg)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            stream.unsubscribe(q)


def make_server(port: int, days: int, host: str = "127.0.0.1",
                paths: Optional[Paths] = None, audit: bool = True,
                usage_builder: Any = None) -> ThreadingHTTPServer:
    if host != "127.0.0.1":
        raise ValueError("the dashboard binds 127.0.0.1 only")
    srv = ThreadingHTTPServer((host, port), _Handler)
    srv.daemon_threads = True
    srv.state = _State(paths or Paths(), max(1, days), audit, usage_builder)  # type: ignore[attr-defined]
    return srv


def serve(port: int = 8790, days: int = 7) -> int:
    try:
        srv = make_server(port, days)
    except OSError as e:
        print(f"error: cannot listen on 127.0.0.1:{port} ({e.strerror or e})")
        return 1
    print(f"skill-router dashboard: http://127.0.0.1:{srv.server_address[1]}  (Ctrl-C stops it)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.state.stop.set()  # type: ignore[attr-defined]
        srv.server_close()
    return 0


HTML = (Path(__file__).resolve().parent / "live_dashboard.html").read_text(encoding="utf-8") \
    if (Path(__file__).resolve().parent / "live_dashboard.html").is_file() else ""


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--days", type=int, default=7)
    a = ap.parse_args()
    sys.exit(serve(a.port, a.days))
