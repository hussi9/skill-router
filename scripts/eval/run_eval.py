#!/usr/bin/env python3
"""run_eval.py — one-command, reproducible routing eval with a markdown + JSON scorecard.

    python3 scripts/eval/run_eval.py                    # public fixture (what CI runs)
    python3 scripts/eval/run_eval.py --live             # your own ~/.claude skills, read-only
    python3 scripts/eval/run_eval.py --live --mine 150  # + prompts mined from your transcripts
    python3 scripts/eval/run_eval.py --compare docs/eval/v2.4.0-before/scorecard.json

Every prompt goes through the real UserPromptSubmit hook (`scripts/router.py`, hook mode)
as a subprocess, inside a throwaway HOME built from the fixture (or a read-only copy of
your ~/.claude state). Nothing in your real ~/.claude is written. The deterministic path
is measured: Jev and the LLM tie-break are off, the embedder is off, holdout is off,
network is off — so two runs on the same commit give the same scorecard (latency aside).

Measured:
  * routing top-1 / top-3 — what the hook actually shows (card steps, then the
    "Maybe relevant" names), against labels in cases*.jsonl; with and without layer 1
  * ranker top-1 / top-3 — index_match.rank alone, with and without layer 1
  * silent rate on chat/questions (a card there is noise)
  * external suggestions — useful rate on prompts nothing installed covers, and the
    false-suggestion rate on prompts where an installed skill fits or nothing is needed
  * hook latency p50 / p95 / max (wall clock, subprocess incl. Python start-up)
  * skill-listing characters before / after listing_plan.py
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent
FIX = HERE / "fixtures"
REAL = Path.home() / ".claude"

DETERMINISTIC_ENV = {
    "SKILL_ROUTER_HOOK_MODE": "1", "SKILL_ROUTER_JEV": "0", "SKILL_ROUTER_LLM": "0",
    "SKILL_ROUTER_NO_EMBED": "1", "SKILL_ROUTER_EMBED": "0", "SKILL_ROUTER_HOLDOUT": "0",
    "SKILL_ROUTER_OFFLINE": "1", "SKILL_ROUTER_KIMI": "0", "PYTHONDONTWRITEBYTECODE": "1",
}


# ---- sandbox --------------------------------------------------------------------------

def _gz(name: str):
    with gzip.open(FIX / name, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def _stub_skills(claude: Path, names) -> None:
    for n in names:
        if ":" in n:
            plugin, skill = n.split(":", 1)
            d = claude / "plugins" / "cache" / "eval" / plugin / "0" / "skills" / skill
        else:
            d = claude / "skills" / n
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(f"---\nname: {n.split(':')[-1]}\ndescription: eval stub\n---\n")


def make_sandbox(live: bool) -> Path:
    home = Path(tempfile.mkdtemp(prefix="sr-eval-"))
    claude = home / ".claude"
    claude.mkdir()
    (claude / "skill_router_cache").mkdir()
    if live:
        for f in ("skill_index.json", "skill_router_catalog.json", "skill_router_usage.json",
                  "skill_router_prefs.json", "skill_router_online_catalog.json",
                  "skill_router_skills_sh.json", "skill_router_learned.json"):
            if (REAL / f).is_file():
                shutil.copy2(REAL / f, claude / f)
        personal = REAL / "skill-router" / "SKILL.personal.md"
        if personal.is_file():
            (claude / "skill-router").mkdir()
            shutil.copy2(personal, claude / "skill-router" / "SKILL.personal.md")
    else:
        (claude / "skill_index.json").write_text(json.dumps(_gz("skill_index.json.gz")))
        (claude / "skill_router_catalog.json").write_text(json.dumps(_gz("catalog.json.gz")))
        (claude / "skill_router_online_catalog.json").write_text(json.dumps(_gz("online_catalog.json.gz")))
        (claude / "skill_router_skills_sh.json").write_text(json.dumps(_gz("skills_sh.json.gz")))
        shutil.copy2(FIX / "usage.json", claude / "skill_router_usage.json")
    idx = json.loads((claude / "skill_index.json").read_text())
    _stub_skills(claude, [e["name"] for e in idx.get("entries", []) if e.get("name")])
    env = _env(home)
    subprocess.run([sys.executable, str(SCRIPTS / "external_discovery.py"), "--rebuild", "--quiet"],
                   env=env, capture_output=True, timeout=600)
    return home


EXTRA_ENV: dict = {}


def _env(home: Path, prefer: bool = True) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("SKILL_ROUTER_")}
    env.update(DETERMINISTIC_ENV)
    env.update(EXTRA_ENV)
    env["HOME"] = str(home)
    if not prefer:
        env["SKILL_ROUTER_NO_PREFER"] = "1"
    return env


# ---- running the hook -------------------------------------------------------------------

_STEP = re.compile(r"^▶\s+(.+?)\s{2}\(")
_SHORT = re.compile(r"Maybe relevant \([^)]*\):\s*(.+)$")
_LEARNED = re.compile(r"usually use ([\w:.-]+)")
_EXT = re.compile(r"Consider installing `([^`]+)`")


def parse(out: str) -> dict:
    card, short, ext = [], [], []
    for line in out.splitlines():
        line = line.strip()
        m = _STEP.match(line)
        if m:
            card += [s.strip() for s in m.group(1).split(" + ") if s.strip()]
            continue
        m = _SHORT.search(line)
        if m:
            short += [s.strip() for s in re.split(r"\s+·\s+|,\s*", m.group(1)) if s.strip()]
            continue
        m = _LEARNED.search(line)
        if m:
            short.append(m.group(1))
        ext += _EXT.findall(line)
    shown = list(dict.fromkeys(card + short))
    return {"card": card, "shortlist": short, "shown": shown, "external": ext}


def run_hook(home: Path, prompt: str, sid: str, prefer: bool) -> tuple[dict, float]:
    payload = json.dumps({"prompt": prompt, "session_id": sid, "cwd": str(home),
                          "hook_event_name": "UserPromptSubmit", "transcript_path": ""})
    t0 = time.perf_counter()
    p = subprocess.run([sys.executable, str(SCRIPTS / "router.py")], input=payload, text=True,
                       capture_output=True, env=_env(home, prefer), cwd=str(home), timeout=60)
    ms = (time.perf_counter() - t0) * 1000
    return parse(p.stdout), ms


# ---- worker: in-process diagnostics inside the sandbox ------------------------------------

def worker(kind: str, cases_file: str) -> int:
    sys.path.insert(0, str(SCRIPTS))
    if kind == "rank":
        import index_match
        import preference
        cases = [json.loads(l) for l in Path(cases_file).read_text().splitlines() if l.strip()]
        out = {}
        for prefer in (True, False):
            if prefer:
                os.environ.pop("SKILL_ROUTER_NO_PREFER", None)
            else:
                os.environ["SKILL_ROUTER_NO_PREFER"] = "1"
            preference._CACHE.clear()
            out["on" if prefer else "off"] = {
                c["id"]: [m.name for m in index_match.rank(c["prompt"], limit=5)
                          if m.kind not in ("meta",)] for c in cases}
        print(json.dumps(out))
    elif kind == "listing":
        import listing_plan
        print(json.dumps({k: v for k, v in listing_plan.plan().items()
                          if k in ("budget_chars", "listing_chars_now", "listing_chars_after",
                                   "user_skills")} | {"name_only": len(listing_plan.plan()["name_only"])}))
    return 0


def run_worker(home: Path, kind: str, cases_file: Path) -> dict:
    p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--_worker", kind, str(cases_file)],
                       env=_env(home), capture_output=True, text=True, timeout=600, cwd=str(home))
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(p.stderr[-2000:], file=sys.stderr)
        return {}


# ---- transcript mining (live only, never committed) ----------------------------------------

def mine(n: int) -> list[dict]:
    """User prompts followed in the same turn by a Skill call. Behavioural labels: the
    skill that was actually loaded. Biased toward whatever the router showed then."""
    import glob
    rows: list[tuple[float, dict]] = []
    files = sorted(glob.glob(str(REAL / "projects" / "**" / "*.jsonl"), recursive=True),
                   key=lambda f: os.path.getmtime(f), reverse=True)[:400]
    for f in files:
        prompt, ts = None, 0.0
        try:
            lines = Path(f).read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            msg = ev.get("message") or {}
            if ev.get("type") == "user" and isinstance(msg.get("content"), str):
                t = msg["content"].strip()
                harness = t.startswith(("/", "<", "[", "(")) or "Your response above was cut off" in t
                prompt = t if 15 <= len(t) <= 400 and not harness else None
                ts = os.path.getmtime(f)
            elif ev.get("type") == "assistant" and prompt:
                for b in msg.get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Skill":
                        s = str((b.get("input") or {}).get("skill") or "")
                        if s and s.split(":")[-1].lower() not in prompt.lower() and "skill-router" not in s:
                            rows.append((ts, {"prompt": prompt, "expect": [s]}))
                        prompt = None
                        break
    seen, out = set(), []
    for _, r in sorted(rows, key=lambda x: -x[0]):
        if r["prompt"] in seen:
            continue
        seen.add(r["prompt"])
        out.append({"id": f"mined-{len(out) + 1:03d}", "type": "installed", "prompt": r["prompt"],
                    "expect": r["expect"], "by": "transcript-behaviour"})
        if len(out) >= n:
            break
    return out


# ---- scoring -------------------------------------------------------------------------------

def _norm(s: str) -> str:
    return s.split(":")[-1].lower()


def _hit(names: list[str], expect: list[str], k: int) -> bool:
    want = {_norm(e) for e in expect}
    return any(_norm(n) in want for n in names[:k])


def _pct(a: int, b: int) -> float | None:
    return round(100.0 * a / b, 1) if b else None


def score(cases: list[dict], runs: dict, ranks: dict) -> dict:
    res: dict = {}
    for cfg in ("on", "off"):
        r = runs[cfg]
        inst = [c for c in cases if c["type"] == "installed"]
        res[f"routing_pref_{cfg}"] = {
            "n": len(inst),
            "top1": _pct(sum(_hit(r[c["id"]]["shown"], c["expect"], 1) for c in inst), len(inst)),
            "top3": _pct(sum(_hit(r[c["id"]]["shown"], c["expect"], 3) for c in inst), len(inst)),
            "silent": _pct(sum(not r[c["id"]]["shown"] for c in inst), len(inst)),
        }
        rk = ranks.get(cfg, {})
        res[f"ranker_pref_{cfg}"] = {
            "n": len(inst),
            "top1": _pct(sum(_hit(rk.get(c["id"], []), c["expect"], 1) for c in inst), len(inst)),
            "top3": _pct(sum(_hit(rk.get(c["id"], []), c["expect"], 3) for c in inst), len(inst)),
        }
    r = runs["on"]
    none = [c for c in cases if c["type"] == "none"]
    ext = [c for c in cases if c["type"] == "external"]
    inst = [c for c in cases if c["type"] == "installed"]
    useful = [c for c in ext if any(re.search(c["expect_external"], n, re.I) for n in r[c["id"]]["external"])]
    wrong_ext = [c for c in ext if r[c["id"]]["external"] and c not in useful]
    false_inst = [c for c in inst if r[c["id"]]["external"]]
    false_none = [c for c in none if r[c["id"]]["external"]]
    shown_total = len(useful) + len(wrong_ext) + len(false_inst) + len(false_none)
    groups: dict = {}
    for c in inst:
        groups.setdefault(c.get("by", "?"), []).append(c)
    res["by_labeler"] = {g: {"n": len(cs),
                             "top1": _pct(sum(_hit(r[c["id"]]["shown"], c["expect"], 1) for c in cs), len(cs)),
                             "top3": _pct(sum(_hit(r[c["id"]]["shown"], c["expect"], 3) for c in cs), len(cs))}
                         for g, cs in sorted(groups.items())}
    lines = [c for c in cases if r[c["id"]]["shortlist"]]
    good = [c for c in lines if c["type"] == "installed" and _hit(r[c["id"]]["shortlist"], c["expect"], 3)]
    res["shortlist"] = {"lines": len(lines), "precision": _pct(len(good), len(lines)),
                        "on_chat": sum(1 for c in lines if c["type"] == "none")}
    res["silent_on_chat"] = {"n": len(none), "silent": _pct(sum(not r[c["id"]]["shown"] for c in none), len(none))}
    res["external"] = {
        "n_needed": len(ext), "useful": _pct(len(useful), len(ext)),
        "false_when_installed_fits": _pct(len(false_inst), len(inst)),
        "false_on_chat": _pct(len(false_none), len(none)),
        "precision": _pct(len(useful), shown_total),
        "prompts_with_suggestion": shown_total,
        "false_examples": [{"id": c["id"], "prompt": c["prompt"], "suggested": r[c["id"]]["external"]}
                           for c in (false_inst + false_none + wrong_ext)][:10],
    }
    return res


def render_md(card: dict) -> str:
    s, m = card["scores"], card["meta"]
    def f(v):
        return "–" if v is None else f"{v:.1f}%"
    L = [f"# skill-router eval — {m['label']}", "",
         f"- commit `{m['commit']}` · mode **{m['mode']}** · {m['date']}",
         f"- cases: {m['n_cases']} ({m['by_type']}) · labels: {', '.join(m['labelers'])}",
         "- deterministic hook path: Jev/LLM off, embedder off, holdout off, offline", "",
         "| metric | layer 1 on | layer 1 off |", "|---|---|---|"]
    for key, label in (("routing", "routing top-1 (what the hook shows)"),
                       ("routing", "routing top-3"), ("ranker", "ranker top-1 (index_match alone)"),
                       ("ranker", "ranker top-3")):
        k = "top1" if "top-1" in label else "top3"
        L.append(f"| {label} | {f(s[key + '_pref_on'][k])} | {f(s[key + '_pref_off'][k])} |")
    L.append(f"| silent on installed-fit prompts (miss) | {f(s['routing_pref_on']['silent'])} | {f(s['routing_pref_off']['silent'])} |")
    e = s["external"]
    L += ["", "| external suggestions | value |", "|---|---|",
          f"| useful when nothing installed fits (n={e['n_needed']}) | {f(e['useful'])} |",
          f"| false suggestion when an installed skill fits | {f(e['false_when_installed_fits'])} |",
          f"| false suggestion on chat/questions | {f(e['false_on_chat'])} |",
          f"| precision (useful / all prompts with a suggestion, n={e['prompts_with_suggestion']}) | {f(e['precision'])} |",
          f"| silent on chat/questions (no card, no list) | {f(s['silent_on_chat']['silent'])} |"]
    sl = s.get("shortlist") or {}
    if sl:
        L += ["", f"**\"Maybe relevant\" lines**: {sl['lines']} shown · precision {f(sl['precision'])} "
              f"(line names a labelled skill) · {sl['on_chat']} on chat/questions"]
    if len(s.get("by_labeler", {})) > 1:
        L += ["", "| label set (layer 1 on) | n | top-1 | top-3 |", "|---|---|---|---|"]
        L += [f"| {g} | {v['n']} | {f(v['top1'])} | {f(v['top3'])} |" for g, v in s["by_labeler"].items()]
    lat = card["latency_ms"]
    L += ["", f"**Hook latency** (n={lat['n']}, subprocess wall clock incl. Python start-up): "
          f"p50 {lat['p50']:.0f} ms · p95 {lat['p95']:.0f} ms · max {lat['max']:.0f} ms"]
    lp = card.get("listing") or {}
    if lp:
        L += ["", f"**Skill listing** (1% of a 1M-token context = {lp.get('budget_chars', 0):,} chars): "
              f"{lp.get('listing_chars_now', 0):,} chars now → {lp.get('listing_chars_after', 0):,} after "
              f"listing_plan ({lp.get('name_only', 0)} of {lp.get('user_skills', 0)} user skills name-only)"]
    if e["false_examples"]:
        L += ["", "False / off-target suggestions:"] + [
            f"- `{x['id']}` {x['prompt']!r} → {', '.join(x['suggested'])}" for x in e["false_examples"]]
    if card.get("misses"):
        L += ["", f"Routing misses (layer 1 on), first {len(card['misses'])}:"] + [
            f"- `{x['id']}` {x['prompt']!r} → shown {x['shown'][:3] or 'nothing'}; expected one of {x['expect'][:4]}"
            for x in card["misses"]]
    if card.get("compare"):
        L += ["", "## Before → after", "", "| metric | before | after |", "|---|---|---|"]
        L += [f"| {k} | {a} | {b} |" for k, (a, b) in card["compare"].items()]
    return "\n".join(L) + "\n"


def _flat(card: dict) -> dict:
    s, out = card["scores"], {}
    for k in ("routing_pref_on", "routing_pref_off", "ranker_pref_on", "ranker_pref_off"):
        out[f"{k}.top1"] = s[k]["top1"]
        out[f"{k}.top3"] = s[k]["top3"]
    for k in ("useful", "false_when_installed_fits", "false_on_chat", "precision"):
        out[f"external.{k}"] = s["external"][k]
    out["silent_on_chat"] = s["silent_on_chat"]["silent"]
    if s.get("shortlist"):
        out["shortlist.lines"] = s["shortlist"]["lines"]
        out["shortlist.precision"] = s["shortlist"]["precision"]
    out["latency.p50"] = round(card["latency_ms"]["p50"])
    out["latency.p95"] = round(card["latency_ms"]["p95"])
    if card.get("listing"):
        out["listing.after"] = card["listing"].get("listing_chars_after")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--live", action="store_true", help="use a read-only copy of your ~/.claude")
    ap.add_argument("--cases", action="append", default=[], help="extra cases .jsonl (repeatable)")
    ap.add_argument("--mine", type=int, default=0, help="add N prompts mined from transcripts (live)")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", default="", help="directory for scorecard.md/json (default: print)")
    ap.add_argument("--compare", default="", help="earlier scorecard.json to diff against")
    ap.add_argument("--min-top3", type=float, default=0.0, help="exit 1 if routing top-3 (layer 1 on) is lower")
    ap.add_argument("--max-false-ext", type=float, default=100.0,
                    help="exit 1 if false-suggestion rate on installed-fit prompts is higher")
    ap.add_argument("--env", action="append", default=[], metavar="K=V",
                    help="extra environment for the hook (experiments, e.g. SKILL_ROUTER_SHORTLIST=on)")
    ap.add_argument("--_worker", nargs=2, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a._worker:
        return worker(*a._worker)
    for kv in a.env:
        k, _, v = kv.partition("=")
        EXTRA_ENV[k] = v

    files = [HERE / "cases.public.jsonl"] + [Path(c) for c in a.cases]
    personal = REAL / "skill-router" / "eval" / "cases.personal.jsonl"
    if a.live and personal.is_file() and str(personal) not in a.cases:
        files.append(personal)
    cases = [json.loads(l) for f in files for l in f.read_text().splitlines() if l.strip()]
    if a.mine:
        cases += mine(a.mine)
    home = make_sandbox(a.live)
    try:
        cfile = home / "cases.jsonl"
        cfile.write_text("".join(json.dumps(c) + "\n" for c in cases))
        runs: dict = {"on": {}, "off": {}}
        lat: list[float] = []
        for cfg in ("on", "off"):
            for c in cases:
                parsed, ms = run_hook(home, c["prompt"], f"eval-{cfg}-{c['id']}", prefer=(cfg == "on"))
                runs[cfg][c["id"]] = parsed
                if cfg == "on":
                    lat.append(ms)
        ranks = run_worker(home, "rank", cfile)
        listing = run_worker(home, "listing", cfile)
    finally:
        shutil.rmtree(home, ignore_errors=True)
    lat.sort()
    commit = os.environ.get("SR_EVAL_COMMIT") or subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = "" if os.environ.get("SR_EVAL_COMMIT") else subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
        capture_output=True, text=True).stdout.strip()
    by_type: dict = {}
    for c in cases:
        by_type[c["type"]] = by_type.get(c["type"], 0) + 1
    scores = score(cases, runs, ranks)
    misses = [{"id": c["id"], "prompt": c["prompt"], "shown": runs["on"][c["id"]]["shown"],
               "expect": c["expect"]} for c in cases
              if c["type"] == "installed" and not _hit(runs["on"][c["id"]]["shown"], c["expect"], 3)]
    card = {
        "meta": {"label": a.label or ("live" if a.live else "public fixture"),
                 "commit": commit + ("+dirty" if dirty else ""), "mode": "live" if a.live else "fixture",
                 "date": time.strftime("%Y-%m-%d %H:%M %Z"), "n_cases": len(cases), "by_type": by_type,
                 "labelers": sorted({c.get("by", "?") for c in cases})},
        "scores": scores,
        "latency_ms": {"n": len(lat), "p50": statistics.median(lat),
                       "p95": lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))], "max": lat[-1]},
        "listing": listing, "misses": misses[:25],
        "per_case": {cid: runs["on"][cid] for cid in runs["on"]} if not a.live else {},
    }
    if a.compare:
        before = _flat(json.loads(Path(a.compare).read_text()))
        after = _flat(card)
        card["compare"] = {k: (before.get(k), after.get(k)) for k in after}
    md = render_md(card)
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "scorecard.json").write_text(json.dumps(card, indent=1, ensure_ascii=False) + "\n")
        (out / "scorecard.md").write_text(md)
        print(f"wrote {out}/scorecard.md and scorecard.json")
    print(md)
    s = scores
    if s["routing_pref_on"]["top3"] is not None and s["routing_pref_on"]["top3"] < a.min_top3:
        print(f"FAIL: routing top-3 {s['routing_pref_on']['top3']} < {a.min_top3}", file=sys.stderr)
        return 1
    fe = s["external"]["false_when_installed_fits"]
    if fe is not None and fe > a.max_false_ext:
        print(f"FAIL: false external {fe} > {a.max_false_ext}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
