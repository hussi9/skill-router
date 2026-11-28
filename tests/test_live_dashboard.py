"""Live dashboard: aggregation from synthetic logs, privacy, escaping, localhost-only server."""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import live_dashboard as ld  # type: ignore[import-not-found]  # noqa: E402

SECRET_WORD = "zebrafjordquux"   # a prompt keyword that must never surface


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


def _jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def _paths(tmp: Path) -> "ld.Paths":
    return ld.Paths(
        router_log=tmp / "router.jsonl",
        jev_log=tmp / "cache" / "jev-decisions.jsonl",
        outcomes=tmp / "outcomes.jsonl",
        index=tmp / "index.json",
        listing_dir=tmp / "cache" / "listing",
        visibility=tmp / "cache" / "visibility-summary.json",
    )


def _fixture(tmp: Path, now: float) -> "ld.Paths":
    p = _paths(tmp)
    p.index.write_text(json.dumps({"entries": [
        {"name": "alpha-skill", "type": "skill", "description": "a"},
        {"name": "beta-skill", "type": "skill", "description": "b"},
        {"name": "gamma-skill", "type": "skill", "description": "c"},
    ]}))
    _jsonl(p.router_log, [
        {"ts": _iso(now - 60), "type": "prompt", "path": "BUILD", "route": "alpha-skill",
         "tokens": [SECRET_WORD, "other"], "session_id": "s", "prompt_id": "p1"},
        {"ts": _iso(now - 50), "type": "invoke", "skill": "alpha-skill", "session_id": "s"},
        {"ts": _iso(now - 40), "type": "prompt", "path": "SKIP", "route": None, "tokens": [SECRET_WORD]},
    ])
    confs = [0.05, 0.15, 0.85, 0.95, 0.91]
    _jsonl(p.jev_log, [
        {"timestamp": now - 100 + i, "operation": "choose", "cache_hit": i == 0,
         "provider_attempted": i != 0, "elapsed_ms": 100 * (i + 1), "confidence": c,
         "failure": "", "session_id": "s", "prompt_id": f"p{i + 1}",
         "input": {"request": {"sha256": "x", "chars": 10}}}
        for i, c in enumerate(confs)
    ] + [{"timestamp": now - 30 * 86400, "operation": "choose", "confidence": 0.5,
          "elapsed_ms": 9, "cache_hit": False, "provider_attempted": True}])  # outside window
    _jsonl(p.outcomes, [
        {"ts": now - 60, "type": "turn", "session_id": "s", "prompt_id": "p1"},
        {"ts": now - 60, "type": "shown", "session_id": "s", "prompt_id": "p1",
         "card": ["alpha-skill"], "shortlist": [], "source": "jev", "chars": 300},
        {"ts": now - 55, "type": "turn", "session_id": "s", "prompt_id": "p2"},
        {"ts": now - 55, "type": "shown", "session_id": "s", "prompt_id": "p2",
         "card": [], "shortlist": ["beta-skill", "gamma-skill"], "source": "jev", "chars": 200},
        {"ts": now - 50, "type": "signal", "session_id": "s", "prompt_id": "p1",
         "kind": "loaded", "skill": "alpha-skill"},
        {"ts": now - 45, "type": "signal", "session_id": "s", "prompt_id": "p1", "kind": "tests_green"},
        {"ts": now - 44, "type": "turn", "session_id": "s", "prompt_id": "p3"},
        {"ts": now - 44, "type": "shown", "session_id": "s", "prompt_id": "p3",
         "card": [], "shortlist": [], "source": "jev", "held_out": True},
        {"ts": now - 43, "type": "signal", "session_id": "s", "prompt_id": "p3", "kind": "tests_red"},
        {"ts": now - 42, "type": "turn", "session_id": "s", "prompt_id": "p4"},
    ])
    return p


def test_aggregate_counts_and_histogram(tmp_path: Path) -> None:
    now = time.time()
    s = ld.aggregate(_fixture(tmp_path, now), days=7, now=now)
    j = s["jev"]
    assert j["decisions"] == 5
    assert j["cache_hit_rate"] == pytest.approx(0.2)
    assert sum(j["histogram"]) == 5 and len(j["histogram"]) == 10
    assert j["histogram"][0] == 1 and j["histogram"][1] == 1 and j["histogram"][9] == 2
    assert j["route_rate"] == pytest.approx(0.6)
    assert j["median_ms"] == pytest.approx(350)       # attempted calls only: 200..500
    r = s["routing"]
    assert (r["cards"], r["shortlists"], r["silent"], r["held_out"]) == (1, 1, 1, 1)
    assert sum(d["cards"] for d in r["per_day"]) == 1
    kinds = [e["kind"] for e in s["events"]]
    assert {"route", "shortlist", "held_out", "loaded", "tests_green", "tests_red"} <= set(kinds)
    route = next(e for e in s["events"] if e["kind"] == "route")
    assert route["skills"] == ["alpha-skill"] and route["jev_conf"] == pytest.approx(0.05)
    assert route["mode"] == "jev"
    assert s["events"][0]["ts"] >= s["events"][-1]["ts"]   # newest first
    assert s["header"]["installed"] == 3
    assert s["top_skills"][0]["name"] == "alpha-skill"
    assert s["outcomes"]["summary"]["shown"] == 2
    assert s["outcomes"]["lift"]["routed"]["known"] == 1
    assert "alpha-skill" in s["recent_skills"]


def test_empty_sources_say_no_data(tmp_path: Path) -> None:
    s = ld.aggregate(_paths(tmp_path), days=7, now=time.time())
    assert s["jev"] is None
    assert s["routing"] is None
    assert s["outcomes"] is None
    assert s["listing"] is None and s["visibility"] is None
    assert s["events"] == [] and s["top_skills"] == []
    assert s["header"]["installed"] == 0
    assert "no data yet" in ld.page(s)


def test_no_prompt_text_in_state(tmp_path: Path) -> None:
    now = time.time()
    s = ld.aggregate(_fixture(tmp_path, now), days=7, now=now)
    blob = json.dumps(s)
    assert SECRET_WORD not in blob
    assert "sha256" not in blob and "tokens" not in blob


def test_state_has_insights(tmp_path: Path) -> None:
    now = time.time()
    p = _fixture(tmp_path, now)
    audit = {"score": 70, "skills": 3, "unused": 1, "overlaps": 0, "thin": 1, "flagged": 0,
             "thin_names": ["gamma-skill"], "duplicates": [], "at": now}
    s = ld.aggregate(p, days=7, now=now, audit_state=audit)
    assert set(s["insights"]) == {"jev", "routing", "outcomes", "listing", "audit", "visibility"}
    assert "(1 of 2)" in s["insights"]["outcomes"] and s["insights"]["outcomes"].endswith("too early.")
    assert s["confidence"]["outcomes"] == {"n": 2, "loads": 1, "badge": "too early"}
    assert s["ignored_total"] == 0 and s["missed_total"] == 0
    assert s["confidence"]["jev"]["n"] == 5
    assert 1 <= len(s["actions"]) <= 6
    assert s["ignored"] == []                          # nothing shown 3 times
    # beta and gamma were shortlisted on p2, Claude loaded alpha there instead → missed
    _jsonl(p.router_log, [{"ts": _iso(now - 54), "type": "invoke", "skill": "alpha-skill",
                           "session_id": "s", "prompt_id": "p2"}])
    s = ld.aggregate(p, days=7, now=now)
    assert s["missed"] == [{"skill": "alpha-skill", "times": 1}]
    html = ld.page(s)
    assert "DO THIS NEXT" in html.upper() and "IGNORED" in html.upper()


def test_no_prompt_text(tmp_path: Path) -> None:
    now = time.time()
    p = _fixture(tmp_path, now)
    _jsonl(p.router_log, [{"ts": _iso(now - 54), "type": "invoke", "skill": "gamma-skill",
                           "session_id": "s", "prompt_id": "p2", "tokens": [SECRET_WORD]}])
    s = ld.aggregate(p, days=7, now=now)
    blob = json.dumps({k: s[k] for k in ("insights", "actions", "ignored", "missed", "confidence")})
    assert SECRET_WORD not in blob and "tokens" not in blob


def test_binds_localhost_only() -> None:
    with pytest.raises(ValueError):
        ld.make_server(0, 7, host="0.0.0.0")
    srv = ld.make_server(0, 7)
    try:
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()


def test_html_escapes_skill_names(tmp_path: Path) -> None:
    now = time.time()
    p = _fixture(tmp_path, now)
    bad = "</script><img src=x onerror=alert(1)>"
    p.index.write_text(json.dumps({"entries": [{"name": bad, "type": "skill"}]}))
    _jsonl(p.outcomes, [{"ts": now - 5, "type": "shown", "session_id": "s", "prompt_id": "q",
                         "card": [bad], "shortlist": [], "source": "jev"}])
    html = ld.page(ld.aggregate(p, days=7, now=now))
    assert bad not in html and "<img" not in html
    assert "\\u003c/script\\u003e" in html


def _append(path: Path, rows: list[dict]) -> None:
    with path.open("a") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))


def _read_events(resp, want: int, timeout: float = 8.0) -> list[dict]:
    """Read `data:` events from an open SSE response until `want` live ones arrived."""
    out, deadline = [], time.time() + timeout
    while len([e for e in out if not e.get("replay")]) < want and time.time() < deadline:
        line = resp.readline()
        if not line:
            break
        if line.startswith(b"data: "):
            out.append(json.loads(line[6:]))
    return out


def test_stream_emits_appended_lines(tmp_path: Path) -> None:
    now = time.time()
    p = _fixture(tmp_path, now)
    srv = ld.make_server(0, 7, paths=p, audit=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        resp = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/stream", timeout=10)
        assert resp.headers["Content-Type"].startswith("text/event-stream")
        assert resp.readline().startswith(b"retry:")          # connected: the tail is armed
        _append(p.outcomes, [{"ts": now, "type": "turn", "session_id": "s", "prompt_id": "p9"}])
        _append(p.jev_log, [{"timestamp": now + .1, "operation": "choose", "cache_hit": False,
                             "provider_attempted": True, "elapsed_ms": 412, "confidence": 0.91,
                             "failure": "", "prompt_id": "p9",
                             "input": {"request": {"sha256": SECRET_WORD, "chars": 10}}}])
        _append(p.outcomes, [{"ts": now + .2, "type": "shown", "session_id": "s", "prompt_id": "p9",
                              "card": ["alpha-skill"], "shortlist": [], "source": "jev", "chars": 9}])
        _append(p.router_log, [{"ts": _iso(now + 3), "type": "prompt", "route": "alpha-skill",
                                "tokens": [SECRET_WORD]},
                               {"ts": _iso(now + 4), "type": "invoke", "skill": "alpha-skill",
                                "tokens": [SECRET_WORD]}])
        _append(p.outcomes, [{"ts": now + 6, "type": "signal", "kind": "tests_green", "prompt_id": "p9"}])
        events = _read_events(resp, 6)
        resp.close()
        live = [e for e in events if not e.get("replay")]
        assert [e["stage"] for e in live] == ["prompt_in", "jev_read", "decision", "decision", "loaded", "outcome"]
        assert live[3]["mode"] == "router" and live[3]["skills"] == ["alpha-skill"]
        jr, dec = live[1], live[2]
        assert jr["ms"] == 412 and jr["jev_conf"] == 0.91 and jr["mode"] == "jev"
        assert dec["kind"] == "route" and dec["skills"] == ["alpha-skill"]
        assert live[5]["kind"] == "tests_green"
        assert set(live[0]) == {"ts", "stage", "kind", "skills", "jev_conf", "ms", "mode"}
        assert any(e.get("replay") for e in events)            # the last run is replayed on connect
        blob = json.dumps(events)
        assert SECRET_WORD not in blob and "tokens" not in blob and "sha256" not in blob
    finally:
        srv.shutdown()
        srv.server_close()
        srv.state.stop.set()


def test_log_tail_reads_only_new_bytes(tmp_path: Path) -> None:
    f = tmp_path / "x.jsonl"
    f.write_text(json.dumps({"type": "turn", "ts": 1}) + "\n")
    t = ld.LogTail(f, "outcomes")
    assert t.poll() == []                                      # starts at the end
    with f.open("a") as h:
        h.write('{"type": "turn", "ts": 2}\n{"type": "tu')     # second line not finished yet
    assert [r["ts"] for r in t.poll()] == [2]
    with f.open("a") as h:
        h.write('rn", "ts": 3}\n')
    assert [r["ts"] for r in t.poll()] == [3]
    f.write_text(json.dumps({"type": "turn", "ts": 4}) + "\n")   # truncated and rewritten
    assert [r["ts"] for r in t.poll()] == [4]
    assert ld.stream_event("outcomes", {"type": "signal", "kind": "correction", "ts": 5})["stage"] == "outcome"
    assert ld.stream_event("router", {"type": "prompt", "ts": "x", "route": None})["kind"] == "silent"
    assert ld.stream_event("router", {"type": "note", "ts": "x"}) is None
    assert ld.stream_event("jev", {"operation": "overlap", "timestamp": 1}) is None


def test_state_endpoint_json(tmp_path: Path) -> None:
    now = time.time()
    p = _fixture(tmp_path, now)
    srv = ld.make_server(0, 7, paths=p, audit=False)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5) as r:
            assert r.headers["Content-Type"].startswith("application/json")
            data = json.loads(r.read())
        assert data["jev"]["decisions"] == 5
        assert SECRET_WORD not in json.dumps(data)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
            assert b"SKILL-ROUTER" in r.read()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/state",
                                     headers={"Host": "evil.example"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 403
    finally:
        srv.shutdown()
        srv.server_close()


# ---- /api/usage: background usage meter, per-window cache, quota chip ------------------

def _wait(pred, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_usage_days_validation() -> None:
    assert ld.parse_usage_days("days=1") == 1
    assert ld.parse_usage_days("days=7") == 7
    assert ld.parse_usage_days("days=30") == 30
    assert ld.parse_usage_days("") == 7            # missing: the default window
    assert ld.parse_usage_days("other=1") == 7
    for bad in ("days=2", "days=abc", "days=-7", "days=7&days=30", "days="):
        assert ld.parse_usage_days(bad) is None, bad


def test_usage_cache_computes_in_background_once() -> None:
    gate, calls = threading.Event(), []

    def builder(days: int) -> dict:
        calls.append(days)
        gate.wait(5)
        return {"window_days": days, "turns": 3}

    c = ld.UsageCache(builder)
    assert c.get(7) == {"status": "computing", "days": 7}   # returns at once, never waits
    assert c.get(7)["status"] == "computing"
    gate.set()
    assert _wait(lambda: c.get(7)["status"] == "ready")
    r = c.get(7)
    assert r["usage"] == {"window_days": 7, "turns": 3}
    assert r["refreshing"] is False and r["age_s"] >= 0 and r["computed_at"] > 0
    assert calls == [7]                                       # one compute per window


def test_usage_cache_serves_stale_while_refreshing() -> None:
    clock = [1000.0]
    gate = threading.Event()
    n = [0]

    def builder(days: int) -> dict:
        n[0] += 1
        if n[0] > 1:
            gate.wait(5)
        return {"n": n[0]}

    c = ld.UsageCache(builder, ttl=600, clock=lambda: clock[0])
    c.get(30)
    assert _wait(lambda: c.get(30)["status"] == "ready")
    clock[0] += 601                                           # past the TTL
    r = c.get(30)
    assert r["status"] == "ready" and r["usage"] == {"n": 1} and r["refreshing"] is True
    gate.set()
    assert _wait(lambda: c.get(30)["usage"] == {"n": 2})


def test_usage_cache_reports_errors_and_retries() -> None:
    clock = [0.0]
    fail = [True]

    def builder(days: int) -> dict:
        if fail[0]:
            raise OSError("disk")
        return {"ok": True}

    c = ld.UsageCache(builder, retry=30, clock=lambda: clock[0])
    c.get(1)
    assert _wait(lambda: c.get(1)["status"] == "error")
    assert c.get(1) == {"status": "error", "days": 1, "error": "OSError"}   # type only, no message
    fail[0] = False
    assert c.get(1)["status"] == "error"                      # inside the retry wait
    clock[0] += 31
    assert c.get(1)["status"] == "computing"
    assert _wait(lambda: c.get(1)["status"] == "ready")


def test_quota_reader(tmp_path: Path) -> None:
    q = tmp_path / "quota.json"
    assert ld.read_quota(q, now=100.0) is None                # missing
    q.write_text("{not json")
    assert ld.read_quota(q, now=100.0) is None                # malformed
    q.write_text(json.dumps({"ts": 90.0, "model_id": "claude-sonnet-5-5", "model": "Sonnet 5.5",
                             "five_hour": 42.04, "seven_day": 180, "session_id": "secret-session"}))
    r = ld.read_quota(q, now=100.0)
    assert r == {"five_hour": 42.0, "seven_day": 100.0, "model": "Sonnet 5.5", "age_s": 10.0, "stale": False}
    assert "secret-session" not in json.dumps(r)
    r = ld.read_quota(q, now=90.0 + 7 * 86400)
    assert r["stale"] is True and r["age_s"] == 7 * 86400
    q.write_text(json.dumps({"ts": 90.0, "model": "Sonnet 5.5", "five_hour": None, "seven_day": None}))
    r = ld.read_quota(q, now=100.0)
    assert r["five_hour"] is None and r["seven_day"] is None and r["model"] == "Sonnet 5.5"


def test_usage_endpoint(tmp_path: Path) -> None:
    now = time.time()
    p = _fixture(tmp_path, now)
    p = ld.Paths(**{**p.__dict__, "quota": tmp_path / "quota.json", "projects": tmp_path / "projects"})
    p.quota.write_text(json.dumps({"ts": now, "model": "Opus 5.5", "five_hour": 12.5, "seven_day": 3.0}))
    gate = threading.Event()

    def builder(days: int) -> dict:
        gate.wait(10)
        return {"window_days": days, "turns": 0}

    srv = ld.make_server(0, 7, paths=p, audit=False, usage_builder=builder)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def get(path: str) -> dict:
        with urllib.request.urlopen(base + path, timeout=5) as r:
            assert r.headers["Content-Type"].startswith("application/json")
            return json.loads(r.read())

    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/api/usage?days=2", timeout=5)
        assert e.value.code == 400
        assert json.loads(e.value.read())["status"] == "error"
        r = get("/api/usage?days=7")
        assert r["status"] == "computing" and r["days"] == 7
        assert r["quota"]["five_hour"] == 12.5
        t0 = time.time()
        assert get("/api/state")["jev"]["decisions"] == 5     # state is served while usage computes
        assert time.time() - t0 < 2
        gate.set()
        assert _wait(lambda: get("/api/usage?days=7")["status"] == "ready")
        assert get("/api/usage?days=7")["usage"]["window_days"] == 7
        req = urllib.request.Request(base + "/api/usage?days=7", headers={"Host": "evil.example"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 403
    finally:
        gate.set()
        srv.shutdown()
        srv.server_close()


def test_paths_default_usage_sources() -> None:
    p = ld.Paths()
    assert p.projects.name == "projects" and p.quota.name == "quota.json"


def test_page_has_usage_view_and_keeps_every_panel() -> None:
    html = ld.HTML
    for sid in ("todo", "jev", "sphere", "engine", "outcomes", "events",
                "routing", "listing", "audit", "top", "ignored"):
        assert f'id="{sid}"' in html, sid
    assert 'id="usage-view"' in html and "/api/usage?days=" in html
    assert "a weight, not a bill" in html


def test_page_renders_replay_evidence_in_advice_cards() -> None:
    html = ld.HTML
    # rendering hooks introduced for the blind replay test
    assert "function replayRow(" in html and "function replayBanner(" in html
    assert "us-replay" in html and "us-rseg" in html
    assert "u.replay" in html and "a.replay" in html and "a.source" in html
    # plain-language explanation, min_n meter, verdict wording
    assert "judged blind" in html and "replay only" in html
    assert "min_n" in html and "per task" in html
    # older API without u.replay must stay safe
    assert "u.replay &&" in html


def test_replay_addition_keeps_every_existing_panel_and_id() -> None:
    html = ld.HTML
    for sid in ("todo", "jev", "sphere", "engine", "outcomes", "events",
                "routing", "listing", "audit", "top", "ignored",
                "usage-view", "us-advice", "us-ad-tag", "us-ad-body",
                "us-classes", "us-daily", "us-quota"):
        assert f'id="{sid}"' in html, sid
    assert "a weight, not a bill" in html
    assert "gathering evidence" in html and "one model seen" in html
    assert "A reading, not a switch" in html
