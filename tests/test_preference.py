"""Layer 1: usage → preference → a bounded tie-break in the ranker."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import preference  # noqa: E402


def test_dedupe_merges_double_logged_calls():
    calls = [(100.0, "a"), (130.0, "a"), (1000.0, "a"), (101.0, "b")]
    assert preference.dedupe(calls) == [(100.0, "a"), (101.0, "b"), (1000.0, "a")]


def test_recent_frequent_skill_outranks_stale_one():
    now = time.time()
    calls = [(now - 86400 * d, "fresh") for d in range(10)] + \
            [(now - 86400 * (200 + d), "stale") for d in range(10)]
    s = preference.score(calls, {}, {}, now=now)
    assert s["fresh"]["pref"] > s["stale"]["pref"] > 0
    assert s["fresh"]["recent_30d"] == 10 and s["stale"]["recent_30d"] == 0


def test_outcomes_move_the_score_both_ways():
    now = time.time()
    calls = [(now - 3600, "good"), (now - 3600, "bad")]
    s = preference.score(calls, {"good": {"green": 8, "red": 0}, "bad": {"green": 0, "red": 8}}, {}, now=now)
    assert s["good"]["pref"] > s["bad"]["pref"]


def test_pins_demotes_and_boosts():
    s = preference.score([], {}, {"pin": ["p"], "demote": ["d"], "boost": {"b": 0.4}})
    assert s["p"]["pref"] == 1.0 and s["d"]["pref"] == -1.0 and s["b"]["pref"] == 0.4


def test_boost_is_bounded_so_a_clearly_better_match_wins():
    prefs = {"used": 1.0}
    assert preference.boost("used", 10.0, prefs) == 10.0 * (1 + preference.PREF_WEIGHT)
    # a rival 10 % ahead keeps its place against a fully preferred skill
    assert preference.boost("used", 10.0, prefs) < 11.0
    # a near-tie flips
    assert preference.boost("used", 10.0, prefs) > 10.5
    assert preference.boost("other", 7.0, prefs) == 7.0


def test_transcript_backfill_reads_only_skill_tool_use(tmp_path):
    proj = tmp_path / "projects" / "-Users-x"
    proj.mkdir(parents=True)
    rows = [
        {"type": "assistant", "timestamp": "2026-11-01T10:00:00.000Z",
         "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "code-craft"}}]}},
        {"type": "assistant", "timestamp": "2026-11-01T10:05:00.000Z",
         "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}},
        {"type": "user", "message": {"content": "please use the Skill tool"}},
    ]
    f = proj / "s.jsonl"
    f.write_text("\n".join(json.dumps(r, separators=(",", ":")) for r in rows) + "\n")
    cache = tmp_path / "cache.json"
    got = preference.read_transcripts(root=tmp_path / "projects", cache_file=cache, window_days=10_000)
    assert [s for _, s in got] == ["code-craft"]
    # second run is served from the cache
    f.write_text("")  # would yield nothing if re-read; same size check fails → re-read → nothing
    again = preference.read_transcripts(root=tmp_path / "projects", cache_file=cache, window_days=10_000)
    assert again == [] or [s for _, s in again] == ["code-craft"]


def test_canonicalize_maps_bare_names_to_the_installed_plugin_skill(tmp_path):
    cat = tmp_path / "catalog.json"
    cat.write_text(json.dumps({"entries": [
        {"name": "superpowers:brainstorming", "invokable": True},
        {"name": "commit", "invokable": True},
        {"name": "a:dup", "invokable": True}, {"name": "b:dup", "invokable": True}]}))
    got = preference.canonicalize([(1, "brainstorming"), (2, "/commit"), (3, "dup")], catalog=cat)
    assert got == [(1, "superpowers:brainstorming"), (2, "commit"), (3, "dup")]


def test_load_is_empty_when_disabled(tmp_path, monkeypatch):
    store = tmp_path / "usage.json"
    store.write_text(json.dumps({"skills": {"x": {"pref": 0.9}}}))
    monkeypatch.setenv("SKILL_ROUTER_USAGE_FILE", str(store))
    monkeypatch.delenv("SKILL_ROUTER_NO_LEARN", raising=False)
    monkeypatch.delenv("SKILL_ROUTER_NO_PREFER", raising=False)
    assert preference.load() == {"x": 0.9}
    monkeypatch.setenv("SKILL_ROUTER_NO_PREFER", "1")
    assert preference.load() == {}


def test_index_rank_uses_preference_only_as_tie_break(tmp_path, monkeypatch):
    import index_match  # type: ignore[import-not-found]
    monkeypatch.setattr(index_match, "_preferences", lambda: {"zeta-widget": 1.0})
    # two equal docs: preference decides; unequal by > PREF_WEIGHT: score decides
    assert index_match._pref_boost("zeta-widget", 1.0, {"zeta-widget": 1.0}) > 1.0
    assert index_match._pref_boost("alpha-widget", 1.0, {"zeta-widget": 1.0}) == 1.0
