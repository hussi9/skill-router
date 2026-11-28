#!/usr/bin/env python3
"""
usage_meter.py -- what each kind of task costs, per model, and which model is enough.

Reads Claude Code transcripts (~/.claude/projects/<dir>/<session_id>.jsonl plus
<session_id>/subagents/agent-*.jsonl) and prices every assistant message at
published API rates. Subscriptions are not billed per token, so the result is
**API-equivalent dollars**: a relative weight for comparing models and task
kinds, never a bill.

Each turn (one owner prompt, keyed by promptId) is joined to the router's own
records by (session_id, prompt_id):
  - Jev decisions give the work tier (light / standard / heavy) -> task class;
  - router prompt rows give the next prompt's keywords -> correction signal.

A turn is "ok" when the owner's next prompt does not read as a correction and
the turn did not hit repeated tool errors. `advise()` then names, per task
class, the cheapest model whose ok rate is within `margin` of the best one,
and only when every compared model has at least `min_n` turns. Thin evidence
gives no advice: unsure means inherit.

Privacy: only ids, timestamps, model names, token counts and router keywords
are kept. Prompt and reply text is never read into the result.

Usage:
  python3 usage_meter.py [--days 7] [--json]
"""
from __future__ import annotations

import argparse
import ast
import datetime as _dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Iterable, Optional

HOME = Path(os.path.expanduser("~"))
PROJECTS = HOME / ".claude" / "projects"
ROUTER_LOG = HOME / ".claude" / "skill_router_log.jsonl"
JEV_LOG = HOME / ".claude" / "skill_router_cache" / "jev-decisions.jsonl"

# USD per million tokens, platform.claude.com/docs/en/about-claude/pricing,
# read 2026-11-21. (input, output, cache-read multiplier of input)
PRICES: dict[str, tuple[float, float, float]] = {
    "fable": (8.0, 40.0, 0.025),
    "opus": (4.0, 20.0, 0.05),
    "sonnet": (2.0, 10.0, 0.05),
    "haiku": (0.10, 0.50, 0.10),
}
HAIKU_LONG = (0.50, 2.50, 0.10)  # prompts over 100K tokens
HAIKU_LONG_AT = 100_000
CACHE_WRITE_5M = 1.25
CACHE_WRITE_1H = 2.0

# Words in the owner's next prompt that read as "the last turn did not land".
CORRECTION = frozenset({
    "wrong", "broke", "broken", "revert", "undo", "still", "again", "mistake",
    "incorrect", "worse", "redo", "didnt", "doesnt", "isnt", "failed",
})
# Catch-all classes mix unrelated work; comparing models across them would
# mostly measure which tasks each model happened to get.
BROAD_CLASSES = frozenset({"unknown", "path:SKIP"})
TOOL_ERROR_LIMIT = 3
TIER_CONF = 0.6

# Replay evidence (scripts/replay_test.py): the same past task run on two setups and
# judged blind. It outranks observational ok rates once a class has REPLAY_MIN_N
# judged tasks. Setup A is the cheaper default, B the stronger one.
REPLAY_NAME = "skill_router_replay.jsonl"   # lives next to the router log
REPLAY_MIN_N = 10
REPLAY_NOT_WORSE = 0.8
REPLAY_SETUPS = {"A": {"family": "sonnet", "label": "sonnet + opus advisor"},
                 "B": {"family": "opus", "label": "opus"}}


def family(model: Optional[str]) -> Optional[str]:
    """Map a model id such as ``claude-opus-5-5`` to its price family."""
    m = (model or "").lower()
    for fam in PRICES:
        if fam in m:
            return fam
    return None


def _write_tokens(u: dict) -> tuple[int, int]:
    cc = u.get("cache_creation") or {}
    w5 = int(cc.get("ephemeral_5m_input_tokens") or 0)
    w1 = int(cc.get("ephemeral_1h_input_tokens") or 0)
    if not cc and u.get("cache_creation_input_tokens"):
        w5 = int(u["cache_creation_input_tokens"])  # older rows: no split
    return w5, w1


def price(model: Optional[str], u: dict) -> float:
    """API-equivalent USD for one usage block. Unknown models cost 0."""
    fam = family(model)
    if fam is None:
        return 0.0
    inp = int(u.get("input_tokens") or 0)
    out = int(u.get("output_tokens") or 0)
    cr = int(u.get("cache_read_input_tokens") or 0)
    w5, w1 = _write_tokens(u)
    pin, pout, read_x = PRICES[fam]
    if fam == "haiku" and inp + cr + w5 + w1 > HAIKU_LONG_AT:
        pin, pout, read_x = HAIKU_LONG
    usd = (inp * pin + out * pout + cr * pin * read_x
           + w5 * pin * CACHE_WRITE_5M + w1 * pin * CACHE_WRITE_1H)
    return usd / 1e6


def _split_usage(model: str, u: dict) -> tuple[float, float, int, dict]:
    """(executor cost, advisor cost, advisor calls, executor tokens)."""
    iters = u.get("iterations")
    if not isinstance(iters, list) or not iters:
        iters = [dict(u, type="message")]
    exec_cost = adv_cost = 0.0
    calls = 0
    tok = {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}
    for it in iters:
        if not isinstance(it, dict):
            continue
        if it.get("type") == "advisor_message":
            calls += 1
            adv_cost += price(it.get("model"), it)
            continue
        exec_cost += price(model, it)
        w5, w1 = _write_tokens(it)
        tok["in"] += int(it.get("input_tokens") or 0)
        tok["out"] += int(it.get("output_tokens") or 0)
        tok["cache_read"] += int(it.get("cache_read_input_tokens") or 0)
        tok["cache_write"] += w5 + w1
    return exec_cost, adv_cost, calls, tok


def _rows(path: Path) -> Iterable[dict]:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        return


def _tool_errors(content: Any) -> int:
    if not isinstance(content, list):
        return 0
    return sum(1 for b in content
               if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"))


def parse_session(path: Path) -> dict[str, dict]:
    """Turns of one main transcript, keyed by promptId, in order."""
    turns: dict[str, dict] = {}
    seen: set[str] = set()
    pid: Optional[str] = None
    sid = path.stem
    for row in _rows(path):
        kind = row.get("type")
        if kind == "user":
            if row.get("promptId"):
                pid = row["promptId"]
            if pid is None:
                continue
            t = turns.setdefault(pid, _new_turn(sid, pid, row.get("timestamp")))
            if not t["_origin"] and row.get("promptId") and not row.get("isMeta"):
                t["_origin"] = True
                t["interactive"] = not str(row.get("entrypoint") or "").startswith("sdk-")
                t["owner"] = row.get("promptSource") != "system"
            t["tool_errors"] += _tool_errors((row.get("message") or {}).get("content"))
        elif kind == "assistant" and pid is not None:
            msg = row.get("message") or {}
            mid, model, usage = msg.get("id"), msg.get("model"), msg.get("usage")
            if not mid or mid in seen or not isinstance(usage, dict) or family(model) is None:
                continue
            seen.add(mid)
            t = turns.setdefault(pid, _new_turn(sid, pid, row.get("timestamp")))
            ec, ac, calls, tok = _split_usage(model, usage)
            t["cost"] += ec + ac
            t["advisor_cost"] += ac
            t["advisor_calls"] += calls
            t["messages"] += 1
            t["_models"][model] = t["_models"].get(model, 0) + 1
            for k, v in tok.items():
                t["tokens"][k] += v
    for t in turns.values():
        t.pop("_origin")
        models = t.pop("_models")
        t["model"] = max(models, key=models.get) if models else None
    return turns


def _new_turn(sid: str, pid: str, ts: Optional[str]) -> dict:
    return {"session_id": sid, "prompt_id": pid, "ts": ts or "", "model": None,
            "messages": 0, "cost": 0.0, "advisor_cost": 0.0, "advisor_calls": 0,
            "tool_errors": 0, "tokens": {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0},
            "interactive": True, "owner": True, "_origin": False, "_models": {}}


def parse_subagents(session_dir: Path) -> list[dict]:
    """One record per sub-agent transcript: agent type, main model, cost."""
    out: list[dict] = []
    sub = session_dir / "subagents"
    if not sub.is_dir():
        return out
    for path in sorted(sub.glob("agent-*.jsonl")):
        meta_path = path.with_name(path.stem + ".meta.json")
        agent = "unknown"
        try:
            agent = json.loads(meta_path.read_text()).get("agentType") or "unknown"
        except (OSError, ValueError):
            pass
        seen: set[str] = set()
        models: dict[str, int] = {}
        rec = {"session_id": session_dir.name, "agent": agent, "model": None,
               "cost": 0.0, "advisor_cost": 0.0, "messages": 0, "ts": ""}
        for row in _rows(path):
            if row.get("type") != "assistant":
                continue
            msg = row.get("message") or {}
            mid, model, usage = msg.get("id"), msg.get("model"), msg.get("usage")
            if not mid or mid in seen or not isinstance(usage, dict) or family(model) is None:
                continue
            seen.add(mid)
            ec, ac, _, _ = _split_usage(model, usage)
            rec["cost"] += ec + ac
            rec["advisor_cost"] += ac
            rec["messages"] += 1
            rec["ts"] = rec["ts"] or row.get("timestamp") or ""
            models[model] = models.get(model, 0) + 1
        if rec["messages"]:
            rec["model"] = max(models, key=models.get)
            out.append(rec)
    return out


def _when(ts: str) -> Optional[_dt.datetime]:
    try:
        d = _dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)


def scan(projects: Path = PROJECTS, days: int = 7, now: Optional[str] = None) -> dict:
    """All turns and sub-agent runs whose start falls inside the window."""
    end = _when(now) if now else _dt.datetime.now(_dt.timezone.utc)
    start = end - _dt.timedelta(days=days)
    turns: list[dict] = []
    agents: list[dict] = []
    for path in sorted(projects.glob("*/*.jsonl")):
        try:
            if _dt.datetime.fromtimestamp(path.stat().st_mtime, _dt.timezone.utc) < start:
                continue
        except OSError:
            continue
        for t in parse_session(path).values():
            w = _when(t["ts"])
            if w and start <= w <= end and t["messages"]:
                t["project"] = path.parent.name
                turns.append(t)
        for a in parse_subagents(path.with_suffix("")):
            w = _when(a["ts"])
            if w and start <= w <= end:
                a["project"] = path.parent.name
                agents.append(a)
    turns.sort(key=lambda t: (t["session_id"], t["ts"]))
    return {"window_days": days, "turns": turns, "agents": agents}


def load_router(path: Path = ROUTER_LOG) -> dict[tuple[str, str], dict]:
    """(session_id, prompt_id) -> {path, route, tokens} from router prompt rows."""
    out: dict[tuple[str, str], dict] = {}
    for row in _rows(path):
        if row.get("type") == "prompt" and row.get("session_id") and row.get("prompt_id"):
            out[(row["session_id"], row["prompt_id"])] = {
                "path": row.get("path"), "route": row.get("route"),
                "tokens": [str(x).lower() for x in row.get("tokens") or []]}
    return out


def load_jev(path: Path = JEV_LOG) -> dict[tuple[str, str], dict]:
    """(session_id, prompt_id) -> {work_tier, tier_conf} from Jev decisions."""
    out: dict[tuple[str, str], dict] = {}
    for row in _rows(path):
        sid, pid, tier = row.get("session_id"), row.get("prompt_id"), row.get("work_tier")
        if not (sid and pid and tier):
            continue
        cbq = row.get("confidence_by_question")
        if isinstance(cbq, str):
            try:
                cbq = ast.literal_eval(cbq)
            except (ValueError, SyntaxError):
                cbq = None
        conf = (cbq or {}).get("tier") if isinstance(cbq, dict) else None
        out[(sid, pid)] = {"work_tier": tier,
                           "tier_conf": float(conf if conf is not None else row.get("confidence") or 0)}
    return out


def classify(sid: str, pid: str, jev: dict, router: dict) -> str:
    """Task class: a confident Jev work tier, else the router path, else unknown."""
    j = jev.get((sid, pid))
    if j and j["tier_conf"] >= TIER_CONF:
        return j["work_tier"]
    r = router.get((sid, pid))
    if r and r.get("path"):
        return f"path:{r['path']}"
    return "unknown"


def mark_quality(turns: list[dict], router: dict) -> list[dict]:
    """Set `corrected` and `ok` on each turn (turns sorted by session, ts)."""
    for i, t in enumerate(turns):
        nxt = next((n for n in turns[i + 1:]
                    if n["session_id"] != t["session_id"] or n.get("owner", True)), None)
        corrected = False
        if nxt and nxt["session_id"] == t["session_id"]:
            words = set((router.get((nxt["session_id"], nxt["prompt_id"])) or {}).get("tokens") or [])
            corrected = bool(words & CORRECTION)
        t["corrected"] = corrected
        t["ok"] = not corrected and t.get("tool_errors", 0) < TOOL_ERROR_LIMIT
    return turns


def load_replay(path: Path) -> list[dict]:
    """Replay rows, the latest one per (task_id, setup)."""
    latest: dict[tuple[str, str], dict] = {}
    for row in _rows(path):
        if row.get("task_id") and row.get("setup") in REPLAY_SETUPS and row.get("cls"):
            latest[(row["task_id"], row["setup"])] = row
    return list(latest.values())


def replay_summary(rows: list[dict], min_n: int = REPLAY_MIN_N,
                   not_worse: float = REPLAY_NOT_WORSE) -> dict[str, dict]:
    """Per class: paired verdicts, not-worse rate of A, mean cost per setup, and advice.

    A task counts as judged when its verdict is A, B or tie; `uncertain` (the judge
    disagreed with itself across label orders) and `none` (void pair) are reported
    but not counted. Advice needs `min_n` judged tasks: when A is not worse in at
    least `not_worse` of them, the cheaper setup by measured cost wins (the advisor
    can make A dearer); otherwise B.
    """
    tasks: dict[str, dict] = {}
    for r in rows:
        t = tasks.setdefault(r["task_id"], {"cls": r["cls"], "verdict": "none", "cost": {},
                                            "advisor_calls": 0})
        t["verdict"] = r.get("verdict") or t["verdict"]
        t["cost"][r["setup"]] = float(r.get("cost_usd") or 0)
        if r["setup"] == "A":
            t["advisor_calls"] = int(r.get("advisor_calls") or 0)
    by: dict[str, list[dict]] = {}
    for t in tasks.values():
        by.setdefault(t["cls"], []).append(t)
    out: dict[str, dict] = {}
    for cls, ts in sorted(by.items()):
        count = {v: sum(1 for t in ts if t["verdict"] == v) for v in ("A", "B", "tie", "uncertain", "none")}
        judged = count["A"] + count["B"] + count["tie"]
        paired = [t for t in ts if "A" in t["cost"] and "B" in t["cost"]]
        cost_a = sum(t["cost"]["A"] for t in paired) / len(paired) if paired else None
        cost_b = sum(t["cost"]["B"] for t in paired) / len(paired) if paired else None
        rate = (count["A"] + count["tie"]) / judged if judged else None
        e = {"tasks": len(ts), "judged": judged, "a_better": count["A"], "b_better": count["B"],
             "ties": count["tie"], "uncertain": count["uncertain"], "void": count["none"],
             "not_worse_rate": round(rate, 3) if rate is not None else None,
             "cost_a": round(cost_a, 4) if cost_a is not None else None,
             "cost_b": round(cost_b, 4) if cost_b is not None else None,
             "advisor_calls_a": round(sum(t["advisor_calls"] for t in ts) / len(ts), 2),
             "advice": None, "reason": ""}
        if judged < min_n:
            e["reason"] = f"replay: {judged} of {min_n} judged tasks needed"
        elif rate >= not_worse:
            pick = "A" if (cost_a or 0) <= (cost_b or 0) else "B"
            e["advice"] = REPLAY_SETUPS[pick]["family"]
            e["reason"] = (f"replay: {REPLAY_SETUPS['A']['label']} not worse in {rate:.0%} of "
                           f"{judged} tasks; {REPLAY_SETUPS[pick]['label']} is cheaper")
        else:
            e["advice"] = REPLAY_SETUPS["B"]["family"]
            e["reason"] = (f"replay: {REPLAY_SETUPS['A']['label']} not worse in only {rate:.0%} of "
                           f"{judged} tasks (need {not_worse:.0%})")
        out[cls] = e
    return out


def advise(rows: list[dict], min_n: int = 30, margin: float = 0.05,
           replay: Optional[dict[str, dict]] = None) -> dict[str, dict]:
    """Per class: model stats and the cheapest model that is good enough, if any.

    `replay` (from replay_summary) is stronger evidence: a class with replay advice
    takes it (`source: "replay"`); below the replay threshold the observed advice
    and reason stay as they are and the replay counts ride along under `replay`.
    """
    by: dict[str, dict[str, list[dict]]] = {}
    for r in rows:
        fam = family(r.get("model"))
        if fam and r.get("interactive", True) and r.get("owner", True):
            by.setdefault(r["cls"], {}).setdefault(fam, []).append(r)
    out: dict[str, dict] = {}
    for cls, models in by.items():
        stats = {}
        for fam, rs in models.items():
            n = len(rs)
            stats[fam] = {"n": n, "ok_rate": round(sum(1 for r in rs if r["ok"]) / n, 3),
                          "cost_per_turn": round(sum(r["cost"] for r in rs) / n, 4)}
        solid = {f: s for f, s in stats.items() if s["n"] >= min_n}
        entry = {"models": stats, "advice": None, "reason": ""}
        if cls in BROAD_CLASSES:
            entry["reason"] = "class too broad to compare models (mixed tasks)"
        elif len(stats) < 2:
            entry["reason"] = "only one model observed; nothing to compare"
        elif len(solid) < len(stats):
            thin = ", ".join(f"{f} n={s['n']}" for f, s in stats.items() if s["n"] < min_n)
            entry["reason"] = f"insufficient evidence ({thin}; need {min_n} each)"
        else:
            best = max(s["ok_rate"] for s in solid.values())
            good = [f for f, s in solid.items() if s["ok_rate"] >= best - margin]
            pick = min(good, key=lambda f: solid[f]["cost_per_turn"])
            entry["advice"] = pick
            entry["reason"] = (f"{pick} ok {solid[pick]['ok_rate']:.0%} vs best {best:.0%} "
                               f"at ${solid[pick]['cost_per_turn']:.3f}/turn")
        out[cls] = entry
    for entry in out.values():
        entry["source"] = "observed" if entry["advice"] else None
    for cls, rp in (replay or {}).items():
        entry = out.setdefault(cls, {"models": {}, "advice": None, "source": None,
                                     "reason": "no turns of your own in this class in the window"})
        entry["replay"] = rp
        if rp.get("advice"):
            entry["advice"], entry["source"] = rp["advice"], "replay"
    return out


def project_label(folder: str, home: Path = HOME) -> str:
    """Transcript folder name without the encoded home prefix: ``-Users-me-a-b`` -> ``a-b``."""
    enc = str(home).replace("/", "-")
    if folder == enc:
        return "~"
    if folder.startswith(enc + "-"):
        return folder[len(enc) + 1:]
    return folder


def daily(turns: list[dict], agents: list[dict], start: _dt.datetime,
          end: _dt.datetime) -> list[dict]:
    """Cost per UTC day, every day of the window, by model family.

    Main turns count their executor cost under the turn's model family and their
    advisor cost under ``advisor``; a sub-agent run counts under its own family.
    ``total`` = sum(by_model) + advisor.
    """
    out: dict[str, dict] = {}
    day = start.astimezone(_dt.timezone.utc).date()
    last = end.astimezone(_dt.timezone.utc).date()
    while day <= last:
        out[day.isoformat()] = {"day": day.isoformat(), "total": 0.0, "advisor": 0.0, "by_model": {}}
        day += _dt.timedelta(days=1)

    def add(ts: str, fam: str, cost: float, adv: float = 0.0) -> None:
        w = _when(ts)
        e = out.get(w.astimezone(_dt.timezone.utc).date().isoformat()) if w else None
        if e is None:
            return
        if cost:
            e["by_model"][fam] = e["by_model"].get(fam, 0.0) + cost
        e["advisor"] += adv
        e["total"] += cost + adv

    for t in turns:
        add(t["ts"], family(t["model"]) or "other", t["cost"] - t["advisor_cost"], t["advisor_cost"])
    for a in agents:
        add(a["ts"], family(a["model"]) or "other", a["cost"])
    return [{"day": e["day"], "total": round(e["total"], 2), "advisor": round(e["advisor"], 2),
             "by_model": {k: round(v, 2) for k, v in sorted(e["by_model"].items())}}
            for e in out.values()]


def top_sessions(turns: list[dict], agents: list[dict], limit: int = 10,
                 home: Path = HOME) -> list[dict]:
    """The costliest sessions: ids, project folder, turns, cost split, main model family."""
    by: dict[str, dict] = {}
    for t in turns:
        s = by.setdefault(t["session_id"], {"session_id": t["session_id"],
                                            "project": project_label(t.get("project") or "", home),
                                            "turns": 0, "main_cost": 0.0, "subagent_cost": 0.0,
                                            "advisor_cost": 0.0, "_fam": {}})
        s["turns"] += 1
        s["main_cost"] += t["cost"]
        s["advisor_cost"] += t.get("advisor_cost", 0.0)
        fam = family(t.get("model")) or "other"
        s["_fam"][fam] = s["_fam"].get(fam, 0.0) + t["cost"] - t.get("advisor_cost", 0.0)
    for a in agents:
        if a["session_id"] in by:
            by[a["session_id"]]["subagent_cost"] += a["cost"]
    rows = []
    for s in by.values():
        fams = s.pop("_fam")
        s["model"] = max(fams, key=fams.get) if fams else None
        s["cost"] = round(s["main_cost"] + s["subagent_cost"], 2)
        for k in ("main_cost", "subagent_cost", "advisor_cost"):
            s[k] = round(s[k], 2)
        rows.append(s)
    rows.sort(key=lambda s: (-s["cost"], s["session_id"]))
    return rows[:limit]


def build(days: int = 7, projects: Path = PROJECTS, router_log: Path = ROUTER_LOG,
          jev_log: Path = JEV_LOG, now: Optional[str] = None,
          min_n: int = 30, margin: float = 0.05, home: Path = HOME,
          replay_log: Optional[Path] = None) -> dict:
    """Scan, classify, mark quality and advise: the meter's full result.

    Dashboard fields (additive): ``cost.total``, ``cost.by_model_all`` (main executor
    plus sub-agent cost by family; main advisor cost stays in ``cost.advisor``),
    ``daily``, ``top_sessions``, ``advisor_calls``, ``min_n`` and ``replay`` (paired
    replay evidence from ``replay_log``, default ``skill_router_replay.jsonl`` next to
    the router log; all runs so far, not limited to the window).
    """
    res = scan(projects, days, now)
    win_end = _when(now) if now else _dt.datetime.now(_dt.timezone.utc)
    win_start = win_end - _dt.timedelta(days=days)
    router, jev = load_router(router_log), load_jev(jev_log)
    turns = mark_quality(res["turns"], router)
    for t in turns:
        t["cls"] = classify(t["session_id"], t["prompt_id"], jev, router)
    by_model: dict[str, float] = {}
    advisor = 0.0
    for t in turns:
        fam = family(t["model"]) or "other"
        by_model[fam] = by_model.get(fam, 0.0) + t["cost"] - t["advisor_cost"]
        advisor += t["advisor_cost"]
    agents_cost: dict[str, dict] = {}
    for a in res["agents"]:
        key = f"{a['agent']} ({family(a['model'])})"
        e = agents_cost.setdefault(key, {"runs": 0, "cost": 0.0})
        e["runs"] += 1
        e["cost"] += a["cost"]
    classes: dict[str, dict] = {}
    for t in turns:
        c = classes.setdefault(t["cls"], {"turns": 0, "cost": 0.0, "ok": 0})
        c["turns"] += 1
        c["cost"] += t["cost"]
        c["ok"] += int(t["ok"])
    replay_rows = load_replay(replay_log or router_log.parent / REPLAY_NAME)
    replay = replay_summary(replay_rows)
    main_cost = sum(t["cost"] for t in turns)
    sub_cost = sum(a["cost"] for a in res["agents"])
    by_model_all = dict(by_model)
    for a in res["agents"]:
        fam = family(a["model"]) or "other"
        by_model_all[fam] = by_model_all.get(fam, 0.0) + a["cost"]
    return {
        "window_days": days,
        "turns": len(turns),
        "sessions": len({t["session_id"] for t in turns}),
        "cost": {"main": round(main_cost, 2), "subagents": round(sub_cost, 2),
                 "advisor": round(advisor, 2),
                 "by_model": {k: round(v, 2) for k, v in sorted(by_model.items())},
                 "total": round(main_cost + sub_cost, 2),
                 "by_model_all": {k: round(v, 2) for k, v in sorted(by_model_all.items())}},
        "daily": daily(turns, res["agents"], win_start, win_end),
        "top_sessions": top_sessions(turns, res["agents"], home=home),
        "advisor_calls": sum(t["advisor_calls"] for t in turns),
        "min_n": min_n,
        "classes": {k: {"turns": v["turns"], "cost": round(v["cost"], 2),
                        "ok_rate": round(v["ok"] / v["turns"], 3)}
                    for k, v in sorted(classes.items(), key=lambda kv: -kv[1]["cost"])},
        "agents": {k: {"runs": v["runs"], "cost": round(v["cost"], 2)}
                   for k, v in sorted(agents_cost.items(), key=lambda kv: -kv[1]["cost"])},
        "automated_cost": round(sum(t["cost"] for t in turns if not t["interactive"]), 2),
        "advice": advise([{k: t[k] for k in ("cls", "model", "ok", "cost", "interactive", "owner")}
                          for t in turns], min_n=min_n, margin=margin, replay=replay),
        "replay": {"tasks": len({r["task_id"] for r in replay_rows}),
                   "judged": sum(c["judged"] for c in replay.values()),
                   "runs": len(replay_rows), "min_n": REPLAY_MIN_N, "not_worse": REPLAY_NOT_WORSE,
                   "setups": {k: v["label"] for k, v in REPLAY_SETUPS.items()},
                   "cost": {s: round(sum(float(r.get("cost_usd") or 0) for r in replay_rows
                                         if r["setup"] == s), 4) for s in REPLAY_SETUPS},
                   "judge_cost": round(sum(float(r.get("judge_cost_usd") or 0) for r in replay_rows), 4),
                   "classes": replay},
    }


def render(m: dict) -> str:
    """Plain-text report."""
    c = m["cost"]
    total = c["main"] + c["subagents"]
    lines = [f"Usage, last {m['window_days']} days (API-equivalent $, a weight, not a bill)",
             f"  {m['turns']} turns in {m['sessions']} sessions; total ${total:.2f}"
             f" = main ${c['main']:.2f} + sub-agents ${c['subagents']:.2f}",
             f"  automated (sdk) runs ${m['automated_cost']:.2f}; advice uses your own prompts only",
             f"  advisor ${c['advisor']:.2f}"
             + (f" ({c['advisor'] / total:.0%} of total)" if total else ""),
             "  by model: " + ", ".join(f"{k} ${v:.2f}" for k, v in c["by_model"].items()),
             "", "By task class (turns, $, $/turn, ok):"]
    for k, v in list(m["classes"].items())[:10]:
        per = v["cost"] / v["turns"] if v["turns"] else 0
        lines.append(f"  {k:<16} {v['turns']:>5}  ${v['cost']:>8.2f}  ${per:>6.3f}  {v['ok_rate']:.0%}")
    if m["agents"]:
        lines += ["", "Sub-agents (runs, $):"]
        for k, v in list(m["agents"].items())[:8]:
            lines.append(f"  {k:<32} {v['runs']:>4}  ${v['cost']:>8.2f}")
    lines += ["", "Model advice (cheapest model that is good enough):"]
    for k, v in m["advice"].items():
        src = " (replay)" if v.get("source") == "replay" else ""
        lines.append(f"  {k:<16} {v['advice'] or '-':<7} {v['reason']}{src}")
    rp = m.get("replay") or {}
    if rp.get("tasks"):
        lines += ["", f"Replay test (same task on both setups, judged blind; "
                      f"A = {rp['setups']['A']}, B = {rp['setups']['B']}):"]
        for k, c in rp["classes"].items():
            rate = f"{c['not_worse_rate']:.0%}" if c["not_worse_rate"] is not None else "-"
            ca = f"${c['cost_a']:.2f}" if c["cost_a"] is not None else "-"
            cb = f"${c['cost_b']:.2f}" if c["cost_b"] is not None else "-"
            lines.append(f"  {k:<16} n={c['judged']}/{c['tasks']}  A better {c['a_better']}, tie {c['ties']}, "
                         f"B better {c['b_better']}, unsure {c['uncertain']}  A not worse {rate}  "
                         f"A {ca} vs B {cb}/task  {c['reason']}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    m = build(days=a.days)
    print(json.dumps(m, indent=2) if a.json else render(m))
    return 0


if __name__ == "__main__":
    sys.exit(main())
