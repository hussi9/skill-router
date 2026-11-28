#!/usr/bin/env python3
"""
listing_plan.py — keep Claude Code's skill listing inside its budget.

Claude Code lists every skill name, but when the descriptions exceed the listing
budget (1 % of the context window by default, `skillListingBudgetFraction`) it
drops descriptions, so many skills become invisible to the model. Raising the
budget costs context on every turn. The better fix is the router's own design:
the router's skill stays fully described and routes on demand; your most-used
skills (layer 1, preference.py) stay described; the long tail is collapsed to
`"name-only"` with `skillOverrides`, still invocable by name and still indexed
by the router.

    python3 scripts/listing_plan.py                 # print the plan (changes nothing)
    python3 scripts/listing_plan.py --out plan.json # write {"skillOverrides": {...}}
    python3 scripts/listing_plan.py --apply         # merge into ~/.claude/settings.json (backup first)

Options: --context-tokens 1000000 (40,000 chars at 1 %, as measured with /doctor; use 200000 for 200k models), --fraction 0.01, --keep N (most-used
skills kept described regardless of budget, default 25).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

CHARS_PER_TOKEN = 4
DESC_CAP = 1536          # Claude Code truncates description + when_to_use here
ALWAYS_ON = {"skill-router"}


def _claude() -> Path:
    return Path.home() / ".claude"


def plan(context_tokens: int = 1_000_000, fraction: float = 0.01, keep: int = 25) -> dict:
    import preference  # type: ignore[import-not-found]
    try:
        catalog = json.loads((_claude() / "skill_router_catalog.json").read_text())
    except (OSError, ValueError):
        catalog = {}
    try:
        settings = json.loads((_claude() / "settings.json").read_text())
    except (OSError, ValueError):
        settings = {}
    current = settings.get("skillOverrides") if isinstance(settings.get("skillOverrides"), dict) else {}
    prefs = preference.load()
    budget = int(context_tokens * fraction * CHARS_PER_TOKEN)
    user = [e for e in catalog.get("entries", []) if isinstance(e, dict) and e.get("invokable")
            and e.get("source") == "user" and e.get("type") == "skill"]
    plugin_chars = sum(min(DESC_CAP, len(e.get("description") or "")) + len(e["name"]) + 4
                       for e in catalog.get("entries", []) if isinstance(e, dict) and e.get("invokable")
                       and str(e.get("source", "")).startswith(("plugin", "builtin")))
    def cost(e: dict) -> int:
        return min(DESC_CAP, len(e.get("description") or "")) + len(e["name"]) + 4
    ranked = sorted(user, key=lambda e: (e["name"] not in ALWAYS_ON, e.get("duplicate_of") is not None,
                                         -prefs.get(e["name"], 0.0), e["name"]))
    used = plugin_chars
    on, collapse = [], []
    # chars the remaining skills need even when collapsed to their name
    tail = [0] * (len(ranked) + 1)
    for j in range(len(ranked) - 1, -1, -1):
        tail[j] = tail[j + 1] + len(ranked[j]["name"]) + 4

    def names_left(i: int) -> int:
        return tail[i + 1]
    named = 0                            # chars of the names already collapsed
    for i, e in enumerate(ranked):
        c = cost(e)
        if current.get(e["name"]) in ("off", "user-invocable-only"):
            continue                      # the user already hid it; leave it alone
        if e["name"] in ALWAYS_ON or (i < keep and prefs.get(e["name"], 0) > 0) or \
                used + named + c + names_left(i) <= budget:
            on.append(e["name"])
            used += c
        else:
            collapse.append(e["name"])
            named += len(e["name"]) + 4
    total = plugin_chars + sum(cost(e) for e in user)
    # A name-only skill still lists its name (v2.4 fix: "after" used to leave these out).
    after = used + sum(len(n) + 4 for n in collapse)
    return {"budget_chars": budget, "listing_chars_now": total, "listing_chars_after": after,
            "user_skills": len(user), "kept_described": on, "name_only": collapse,
            "skillOverrides": {n: "name-only" for n in collapse}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--context-tokens", type=int, default=1_000_000)
    ap.add_argument("--fraction", type=float, default=0.01)
    ap.add_argument("--keep", type=int, default=25)
    ap.add_argument("--out")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    p = plan(a.context_tokens, a.fraction, a.keep)
    print(f"listing budget ≈ {p['budget_chars']:,} chars; descriptions now ≈ {p['listing_chars_now']:,}; "
          f"after plan ≈ {p['listing_chars_after']:,}")
    print(f"{p['user_skills']} user skills: keep {len(p['kept_described'])} described, "
          f"collapse {len(p['name_only'])} to name-only")
    print("kept: " + ", ".join(p["kept_described"][:30]) + (" …" if len(p["kept_described"]) > 30 else ""))
    if a.out:
        Path(a.out).write_text(json.dumps({"skillOverrides": p["skillOverrides"]}, indent=1))
        print(f"wrote {a.out}")
    if a.apply:
        settings_path = _claude() / "settings.json"
        settings = json.loads(settings_path.read_text())
        backup = _claude() / "backups" / f"settings.json.pre-listing-plan-{time.strftime('%Y%m%d-%H%M%S')}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(settings_path, backup)
        merged = dict(settings.get("skillOverrides") or {})
        merged.update(p["skillOverrides"])
        settings["skillOverrides"] = merged
        settings_path.write_text(json.dumps(settings, indent=2) + "\n")
        print(f"applied {len(p['skillOverrides'])} overrides; backup: {backup}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
