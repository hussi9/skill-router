#!/usr/bin/env python3
"""build_fixture.py — freeze a *public* snapshot of a real skill setup for the eval.

The eval must run the same way on a laptop and in CI, so it needs a frozen skill
index, catalog and online catalogs. This script copies them out of ~/.claude, keeping
only skills that are provably public:

  * plugin and built-in skills, and
  * user skills whose name also appears in a public catalog (skills.sh or the
    online catalog the router already caches).

Personal skills, project aliases, file paths, bodies and anything matching the
repo's .hygiene-patterns are dropped. The online catalogs are stripped to the
fields external_discovery.py reads. Output is gzip'd JSON in scripts/eval/fixtures/.

    python3 scripts/eval/build_fixture.py            # rebuild the fixture
"""
from __future__ import annotations

import gzip
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = HERE / "fixtures"
CLAUDE = Path.home() / ".claude"

INDEX_FIELDS = ("name", "kind", "owner", "type", "description", "use_when", "keywords",
                "gates", "memory", "hub")
CATALOG_FIELDS = ("name", "description", "invokable", "source", "type", "duplicate_of")
ONLINE_FIELDS = ("name", "description", "tags", "source", "source_url", "install_command")
SH_FIELDS = ("name", "author", "description", "tags", "source_url", "installs", "audit")


def _patterns() -> list[re.Pattern]:
    p = ROOT / ".hygiene-patterns"
    if not p.is_file():
        return []
    return [re.compile(re.escape(l.strip()), re.I) for l in p.read_text().splitlines()
            if l.strip() and not l.startswith("#")]


def _names(obj) -> set[str]:
    out: set[str] = set()

    def walk(x):
        if isinstance(x, dict):
            n = x.get("name")
            if isinstance(n, str):
                out.add(n.lower())
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(obj)
    return out


def _clean(e: dict, fields, bad) -> dict | None:
    d = {k: e[k] for k in fields if k in e}
    if any(p.search(json.dumps(d)) for p in bad):
        return None
    return d


def _dump(name: str, data) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with gzip.open(OUT / name, "wt", encoding="utf-8", compresslevel=9) as fh:
        json.dump(data, fh, sort_keys=True, separators=(",", ":"))
    with gzip.open(OUT / name, "rb") as fh:  # mtime-free re-write for stable diffs
        raw = fh.read()
    (OUT / name).write_bytes(gzip.compress(raw, compresslevel=9, mtime=0))


def main() -> int:
    bad = _patterns()
    index = json.loads((CLAUDE / "skill_index.json").read_text())
    catalog = json.loads((CLAUDE / "skill_router_catalog.json").read_text())
    online = json.loads((CLAUDE / "skill_router_online_catalog.json").read_text())
    sh = json.loads((CLAUDE / "skill_router_skills_sh.json").read_text())
    public = _names(online) | _names(sh)

    def is_public(e: dict) -> bool:
        owner = e.get("owner") or e.get("source") or ""
        return str(owner).startswith(("plugin", "builtin")) or e.get("name", "").lower() in public

    entries = [c for c in (_clean(e, INDEX_FIELDS, bad) for e in index["entries"] if is_public(e)) if c]
    keep = {e["name"] for e in entries}
    cat = [c for c in (_clean(e, CATALOG_FIELDS, bad) for e in catalog.get("entries", [])
                       if e.get("name") in keep or str(e.get("source", "")).startswith(("plugin", "builtin")))
           if c]
    on_cats = {}
    for k, v in (online.get("catalogs") or {}).items():
        on_cats[k] = [c for c in (_clean(e, ONLINE_FIELDS, bad) for e in v if isinstance(e, dict)) if c]
    sh_cats = {"skills.sh": [c for c in (_clean(e, SH_FIELDS, bad)
                                         for e in (sh.get("catalogs") or {}).get("skills.sh", [])
                                         if isinstance(e, dict)) if c]}
    _dump("skill_index.json.gz", {"version": index.get("version"), "total": len(entries),
                                  "projects": {}, "agents": [], "entries": entries})
    _dump("catalog.json.gz", {"version": catalog.get("version"), "entries": cat, "agents": []})
    _dump("online_catalog.json.gz", {"catalogs": on_cats, "metadata": {"fixture": True}})
    _dump("skills_sh.json.gz", {"catalogs": sh_cats, "metadata": {"fixture": True}})
    usage = {}
    try:
        u = json.loads((CLAUDE / "skill_router_usage.json").read_text())
        for name, rec in (u.get("skills") or {}).items():
            if name in keep or name.split(":")[-1] in keep:
                if isinstance(rec, dict) and "pref" in rec:
                    usage[name] = {"pref": rec["pref"]}
        usage = {"version": u.get("version", 1), "skills": usage, "fixture": True}
    except (OSError, ValueError):
        usage = {"version": 1, "skills": {}, "fixture": True}
    (OUT / "usage.json").write_text(json.dumps(usage, indent=1, sort_keys=True) + "\n")
    print(f"fixture: {len(entries)} public skills of {len(index['entries'])}, "
          f"{len(cat)} catalog entries, {sum(len(v) for v in on_cats.values())} online + "
          f"{len(sh_cats['skills.sh'])} skills.sh candidates, {len(usage['skills'])} preferences")
    return 0


if __name__ == "__main__":
    sys.exit(main())
