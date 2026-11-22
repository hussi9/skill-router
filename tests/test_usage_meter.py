#!/usr/bin/env python3
"""usage_meter: transcript usage → API-equivalent cost, quality signals, advice.

Fixtures are synthetic transcripts written to a temp dir; nothing reads the
real ~/.claude. Run: python3 -m pytest tests/test_usage_meter.py -q
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import usage_meter as um  # noqa: E402

SECRET = "PROMPT-TEXT-MUST-NOT-LEAK"


def _user(pid, ts, text=SECRET, tool_error=False, sid="s1",
          entrypoint="claude-desktop", source="sdk"):
    if tool_error:
        content = [{"type": "tool_result", "is_error": True, "content": SECRET}]
    else:
        content = text
    return {"type": "user", "promptId": pid, "timestamp": ts, "sessionId": sid,
            "entrypoint": entrypoint, "promptSource": source,
            "message": {"role": "user", "content": content}}


def _asst(mid, ts, model="claude-sonnet-5-5", inp=10, out=100, cr=0, cw1=0,
          advisor=None):
    iters = [{"type": "message", "input_tokens": inp, "output_tokens": out,
              "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw1,
              "cache_creation": {"ephemeral_5m_input_tokens": 0,
                                 "ephemeral_1h_input_tokens": cw1}}]
    if advisor:
        iters.append({"type": "advisor_message", "model": advisor,
                      "input_tokens": 1_000_000, "output_tokens": 0,
                      "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0,
                      "cache_creation": {}})
    return {"type": "assistant", "timestamp": ts,
            "message": {"id": mid, "model": model, "role": "assistant",
                        "content": [{"type": "text", "text": SECRET}],
                        "usage": {"input_tokens": inp, "output_tokens": out,
                                  "cache_read_input_tokens": cr,
                                  "cache_creation_input_tokens": cw1,
                                  "iterations": iters}}}


def _write(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")


class Pricing(unittest.TestCase):
    def test_sonnet_input_output(self):
        # 1M input at $2 + 1M output at $10
        u = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
        self.assertAlmostEqual(um.price("claude-sonnet-5-5", u), 12.0)

    def test_cache_read_and_1h_write(self):
        u = {"cache_read_input_tokens": 1_000_000,
             "cache_creation": {"ephemeral_1h_input_tokens": 1_000_000,
                                "ephemeral_5m_input_tokens": 1_000_000}}
        # opus: read 0.05x4=0.20, 1h write 2x4=8, 5m write 1.25x4=5
        self.assertAlmostEqual(um.price("claude-opus-5-5", u), 13.2)

    def test_haiku_long_prompt_tier(self):
        short = {"input_tokens": 50_000}
        long = {"input_tokens": 200_000}
        self.assertAlmostEqual(um.price("claude-haiku-5-5", short), 0.005)
        self.assertAlmostEqual(um.price("claude-haiku-5-5", long), 0.10)

    def test_unknown_model_is_zero_and_flagged(self):
        self.assertEqual(um.price("mystery-model", {"input_tokens": 10}), 0.0)
        self.assertIsNone(um.family("mystery-model"))

    def test_family(self):
        self.assertEqual(um.family("claude-opus-5-5"), "opus")
        self.assertEqual(um.family("claude-sonnet-5-5"), "sonnet")
        self.assertEqual(um.family("claude-haiku-5-5"), "haiku")
        self.assertEqual(um.family("claude-fable-5-2"), "fable")


class Parse(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="um-"))
        self.proj = self.tmp / "projects" / "-x"

    def test_dedupes_message_id_and_splits_advisor(self):
        _write(self.proj / "s1.jsonl", [
            _user("p1", "2026-11-20T10:00:00Z"),
            _asst("m1", "2026-11-20T10:00:01Z", advisor="claude-opus-5-5"),
            _asst("m1", "2026-11-20T10:00:02Z", advisor="claude-opus-5-5"),
            _user("p1", "2026-11-20T10:00:03Z", tool_error=True),
            _asst("m2", "2026-11-20T10:00:04Z"),
        ])
        turns = um.parse_session(self.proj / "s1.jsonl")
        self.assertEqual(len(turns), 1)
        t = turns["p1"]
        self.assertEqual(t["messages"], 2)
        self.assertEqual(t["model"], "claude-sonnet-5-5")
        self.assertEqual(t["advisor_calls"], 1)
        self.assertEqual(t["tool_errors"], 1)
        # advisor: 1M opus input = $4, priced apart from the executor
        self.assertAlmostEqual(t["advisor_cost"], 4.0)
        exec_cost = 2 * (10 * 2 + 100 * 10) / 1e6
        self.assertAlmostEqual(t["cost"], exec_cost + 4.0)

    def test_turns_split_by_prompt_id(self):
        _write(self.proj / "s1.jsonl", [
            _user("p1", "2026-11-20T10:00:00Z"),
            _asst("m1", "2026-11-20T10:00:01Z"),
            _user("p2", "2026-11-20T10:05:00Z"),
            _asst("m2", "2026-11-20T10:05:01Z", model="claude-opus-5-5"),
        ])
        turns = um.parse_session(self.proj / "s1.jsonl")
        self.assertEqual(list(turns), ["p1", "p2"])
        self.assertEqual(turns["p2"]["model"], "claude-opus-5-5")

    def test_subagents_attributed_by_agent_type(self):
        _write(self.proj / "s1.jsonl", [_user("p1", "2026-11-20T10:00:00Z"),
                                        _asst("m1", "2026-11-20T10:00:01Z")])
        sub = self.proj / "s1" / "subagents"
        _write(sub / "agent-a1.jsonl", [_asst("m9", "2026-11-20T10:00:02Z",
                                              model="claude-haiku-5-5")])
        (sub / "agent-a1.meta.json").write_text(json.dumps({"agentType": "Explore"}))
        agents = um.parse_subagents(self.proj / "s1")
        self.assertEqual(len(agents), 1)
        self.assertEqual(agents[0]["agent"], "Explore")
        self.assertEqual(agents[0]["model"], "claude-haiku-5-5")

    def test_marks_automated_and_system_turns(self):
        _write(self.proj / "s1.jsonl", [
            _user("p1", "2026-11-20T10:00:00Z"), _asst("m1", "2026-11-20T10:00:01Z"),
            _user("p2", "2026-11-20T10:01:00Z", source="system"),
            _asst("m2", "2026-11-20T10:01:01Z"),
        ])
        _write(self.proj / "s2.jsonl", [
            _user("q1", "2026-11-20T10:00:00Z", entrypoint="sdk-ts"),
            _asst("n1", "2026-11-20T10:00:01Z", model="claude-haiku-5-5"),
        ])
        t1 = um.parse_session(self.proj / "s1.jsonl")
        t2 = um.parse_session(self.proj / "s2.jsonl")
        self.assertTrue(t1["p1"]["interactive"] and t1["p1"]["owner"])
        self.assertFalse(t1["p2"]["owner"])
        self.assertFalse(t2["q1"]["interactive"])

    def test_scan_window_and_no_text_leak(self):
        _write(self.proj / "s1.jsonl", [
            _user("old", "2026-10-01T10:00:00Z"), _asst("m0", "2026-10-01T10:00:01Z"),
            _user("new", "2026-11-20T10:00:00Z"), _asst("m1", "2026-11-20T10:00:01Z"),
        ])
        res = um.scan(self.tmp / "projects", days=7, now="2026-11-21T00:00:00Z")
        self.assertEqual([t["prompt_id"] for t in res["turns"]], ["new"])
        self.assertNotIn(SECRET, json.dumps(res))


class Quality(unittest.TestCase):
    def _turns(self):
        return [
            {"session_id": "s1", "prompt_id": "p1", "ts": "1", "tool_errors": 0},
            {"session_id": "s1", "prompt_id": "p2", "ts": "2", "tool_errors": 0},
            {"session_id": "s1", "prompt_id": "p3", "ts": "3", "tool_errors": 4},
        ]

    def test_correction_on_next_prompt_marks_previous_turn(self):
        router = {("s1", "p2"): {"tokens": ["still", "broken", "login"]}}
        out = um.mark_quality(self._turns(), router)
        self.assertFalse(out[0]["ok"])          # p1 was corrected by p2
        self.assertTrue(out[0]["corrected"])
        self.assertTrue(out[1]["ok"])           # p2 itself fine
        self.assertFalse(out[2]["ok"])          # repeated tool errors

    def test_system_turns_are_skipped_when_looking_for_correction(self):
        turns = [
            {"session_id": "s1", "prompt_id": "p1", "ts": "1", "tool_errors": 0, "owner": True},
            {"session_id": "s1", "prompt_id": "sys", "ts": "2", "tool_errors": 0, "owner": False},
            {"session_id": "s1", "prompt_id": "p2", "ts": "3", "tool_errors": 0, "owner": True},
        ]
        router = {("s1", "p2"): {"tokens": ["wrong"]}, ("s1", "sys"): {"tokens": []}}
        out = um.mark_quality(turns, router)
        self.assertTrue(out[0]["corrected"])

    def test_advice_ignores_automated_and_system_turns(self):
        rows = [{"cls": "light", "model": "claude-haiku-5-5", "ok": True, "cost": 0.01,
                 "interactive": False, "owner": True}] * 50
        rows += [{"cls": "light", "model": "claude-opus-5-5", "ok": True, "cost": 0.5,
                  "interactive": True, "owner": True}] * 50
        self.assertNotIn("haiku", um.advise(rows)["light"]["models"])

    def test_classify_uses_confident_jev_tier_then_path(self):
        jev = {("s1", "p1"): {"work_tier": "light", "tier_conf": 0.9},
               ("s1", "p2"): {"work_tier": "heavy", "tier_conf": 0.3}}
        router = {("s1", "p2"): {"path": "BUILD"}}
        self.assertEqual(um.classify("s1", "p1", jev, router), "light")
        self.assertEqual(um.classify("s1", "p2", jev, router), "path:BUILD")
        self.assertEqual(um.classify("s1", "p9", jev, router), "unknown")


class Advice(unittest.TestCase):
    def _rows(self, cls, model, n, ok, cost):
        return [{"cls": cls, "model": model, "ok": i < ok, "cost": cost}
                for i in range(n)]

    def test_cheapest_model_within_margin_wins(self):
        rows = (self._rows("light", "claude-opus-5-5", 40, 39, 0.50)
                + self._rows("light", "claude-sonnet-5-5", 40, 38, 0.20))
        adv = um.advise(rows, min_n=30, margin=0.05)["light"]
        self.assertEqual(adv["advice"], "sonnet")
        self.assertEqual(adv["models"]["sonnet"]["n"], 40)

    def test_quality_gap_keeps_stronger_model(self):
        rows = (self._rows("heavy", "claude-opus-5-5", 40, 38, 0.50)
                + self._rows("heavy", "claude-sonnet-5-5", 40, 30, 0.20))
        self.assertEqual(um.advise(rows)["heavy"]["advice"], "opus")

    def test_thin_evidence_gives_no_advice(self):
        rows = (self._rows("light", "claude-opus-5-5", 40, 40, 0.50)
                + self._rows("light", "claude-sonnet-5-5", 10, 10, 0.20))
        adv = um.advise(rows)["light"]
        self.assertIsNone(adv["advice"])
        self.assertIn("insufficient", adv["reason"])

    def test_broad_classes_get_no_advice(self):
        rows = (self._rows("path:SKIP", "claude-opus-5-5", 40, 39, 0.50)
                + self._rows("path:SKIP", "claude-haiku-5-5", 40, 38, 0.01))
        adv = um.advise(rows)["path:SKIP"]
        self.assertIsNone(adv["advice"])
        self.assertIn("too broad", adv["reason"])

    def test_single_model_cannot_be_compared(self):
        rows = self._rows("light", "claude-sonnet-5-5", 50, 50, 0.20)
        adv = um.advise(rows)["light"]
        self.assertIsNone(adv["advice"])


class DashboardFields(unittest.TestCase):
    """Additive build() fields the dashboard reads: daily, top_sessions, advisor_calls."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="um-dash-"))
        self.projects = self.tmp / "projects"
        self.home = Path("/home/tester")
        a = self.projects / "-home-tester-work-alpha"
        b = self.projects / "-home-tester"
        _write(a / "s1.jsonl", [
            _user("p1", "2026-11-19T10:00:00Z"),
            _asst("m1", "2026-11-19T10:00:01Z", model="claude-opus-5-5", out=1_000_000,
                  advisor="claude-opus-5-5"),
            _user("p2", "2026-11-20T10:00:00Z"),
            _asst("m2", "2026-11-20T10:00:01Z", model="claude-sonnet-5-5", out=100_000),
        ])
        _write(a / "s1" / "subagents" / "agent-x.jsonl", [
            _asst("x1", "2026-11-20T10:00:05Z", model="claude-haiku-5-5", out=1_000_000)])
        (a / "s1" / "subagents" / "agent-x.meta.json").write_text(json.dumps({"agentType": "Explore"}))
        _write(b / "s2.jsonl", [
            _user("q1", "2026-11-20T12:00:00Z"),
            _asst("n1", "2026-11-20T12:00:01Z", model="claude-sonnet-5-5", out=10_000),
        ])
        self.m = um.build(days=7, projects=self.projects, router_log=self.tmp / "none.jsonl",
                          jev_log=self.tmp / "none2.jsonl", now="2026-11-21T00:00:00Z",
                          home=self.home)

    def test_existing_fields_unchanged(self):
        for k in ("window_days", "turns", "sessions", "cost", "classes", "agents",
                  "automated_cost", "advice"):
            self.assertIn(k, self.m)
        self.assertEqual(set(self.m["cost"]) >= {"main", "subagents", "advisor", "by_model"}, True)
        self.assertEqual(self.m["turns"], 3)

    def test_advisor_calls_and_min_n(self):
        self.assertEqual(self.m["advisor_calls"], 1)
        self.assertEqual(self.m["min_n"], 30)

    def test_total_and_by_model_all_add_up(self):
        c = self.m["cost"]
        self.assertAlmostEqual(c["total"], c["main"] + c["subagents"], places=2)
        self.assertAlmostEqual(sum(c["by_model_all"].values()) + c["advisor"], c["total"], places=1)
        self.assertIn("haiku", c["by_model_all"])
        self.assertNotIn("haiku", c["by_model"])   # main-session view keeps its meaning

    def test_daily_covers_every_utc_day_and_sums_to_total(self):
        days = [d["day"] for d in self.m["daily"]]
        self.assertEqual(days[0], "2026-11-14")
        self.assertEqual(days[-1], "2026-11-21")
        self.assertEqual(len(days), 8)
        d19 = next(d for d in self.m["daily"] if d["day"] == "2026-11-19")
        self.assertAlmostEqual(d19["by_model"]["opus"], 20.0, places=2)
        self.assertAlmostEqual(d19["advisor"], 4.0, places=2)
        d20 = next(d for d in self.m["daily"] if d["day"] == "2026-11-20")
        self.assertIn("haiku", d20["by_model"])
        self.assertAlmostEqual(sum(d["total"] for d in self.m["daily"]), self.m["cost"]["total"], places=1)
        empty = next(d for d in self.m["daily"] if d["day"] == "2026-11-15")
        self.assertEqual((empty["total"], empty["by_model"]), (0.0, {}))

    def test_top_sessions_ranked_with_project_names(self):
        top = self.m["top_sessions"]
        self.assertEqual([s["session_id"] for s in top], ["s1", "s2"])
        s1 = top[0]
        self.assertEqual(s1["project"], "work-alpha")     # home prefix stripped
        self.assertEqual(top[1]["project"], "~")
        self.assertEqual(s1["turns"], 2)
        self.assertEqual(s1["model"], "opus")
        self.assertAlmostEqual(s1["cost"], s1["main_cost"] + s1["subagent_cost"], places=2)
        self.assertGreater(s1["subagent_cost"], 0)
        self.assertEqual(set(s1), {"session_id", "project", "turns", "cost", "main_cost",
                                   "subagent_cost", "advisor_cost", "model"})

    def test_top_sessions_limited_to_ten(self):
        turns = [{"session_id": f"s{i}", "project": "-p", "cost": float(i), "advisor_cost": 0.0,
                  "model": "claude-sonnet-5-5"} for i in range(15)]
        top = um.top_sessions(turns, [], limit=10, home=self.home)
        self.assertEqual(len(top), 10)
        self.assertEqual(top[0]["session_id"], "s14")

    def test_no_text_leaks_into_new_fields(self):
        blob = json.dumps({k: self.m[k] for k in ("daily", "top_sessions")})
        self.assertNotIn(SECRET, blob)

    def test_project_label(self):
        self.assertEqual(um.project_label("-home-tester-a-b", Path("/home/tester")), "a-b")
        self.assertEqual(um.project_label("-home-tester", Path("/home/tester")), "~")
        self.assertEqual(um.project_label("-srv-x", Path("/home/tester")), "-srv-x")


class LearnHook(unittest.TestCase):
    def test_learn_models_summarises_meter(self):
        import learn
        fake = {"window_days": 30, "turns": 5, "sessions": 1,
                "cost": {"main": 1.0, "subagents": 0.5, "advisor": 0.1, "by_model": {"opus": 0.9}},
                "automated_cost": 0.0, "classes": {}, "agents": {},
                "advice": {"light": {"advice": "sonnet", "reason": "r", "models": {}}}}
        orig = um.build
        um.build = lambda **kw: fake
        try:
            out = learn.learn_models()
        finally:
            um.build = orig
        self.assertEqual(out["advice"]["light"]["advice"], "sonnet")
        self.assertEqual(out["cost"]["main"], 1.0)

    def test_learn_models_never_breaks_learning(self):
        import learn
        orig = um.build
        def boom(**kw):
            raise OSError("disk")
        um.build = boom
        try:
            out = learn.learn_models()
        finally:
            um.build = orig
        self.assertIn("error", out)

    def test_learn_models_can_be_switched_off(self):
        import learn
        os.environ["SKILL_ROUTER_NO_METER"] = "1"
        try:
            self.assertEqual(learn.learn_models(), {"skipped": "SKILL_ROUTER_NO_METER"})
        finally:
            del os.environ["SKILL_ROUTER_NO_METER"]


if __name__ == "__main__":
    unittest.main()


def _replay_task(tid, cls, verdict, cost_a=0.20, cost_b=0.50, run="r1"):
    return [{"run_id": run, "task_id": tid, "cls": cls, "setup": s, "verdict": verdict,
             "cost_usd": c, "status": "ok", "advisor_calls": 1 if s == "A" else 0,
             "judge_cost_usd": 0.01} for s, c in (("A", cost_a), ("B", cost_b))]


class Replay(unittest.TestCase):
    """Replay verdicts (same task, both setups) outrank observational ok rates."""

    def _obs(self, cls, model, n, ok, cost):
        return [{"cls": cls, "model": model, "ok": i < ok, "cost": cost} for i in range(n)]

    def _tasks(self, cls, verdicts, **kw):
        rows = []
        for i, v in enumerate(verdicts):
            rows += _replay_task(f"{cls}-{i}", cls, v, **kw)
        return rows

    def test_load_replay_keeps_latest_row_per_task_and_setup(self):
        tmp = Path(tempfile.mkdtemp(prefix="um-rp-"))
        p = tmp / "replay.jsonl"
        _write(p, _replay_task("t1", "heavy", "uncertain") + _replay_task("t1", "heavy", "A", run="r2"))
        rows = um.load_replay(p)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["verdict"] for r in rows}, {"A"})
        self.assertEqual(um.load_replay(tmp / "missing.jsonl"), [])

    def test_summary_counts_and_rates(self):
        rows = self._tasks("heavy", ["A", "tie", "B", "uncertain", "none"])
        s = um.replay_summary(rows)["heavy"]
        self.assertEqual((s["tasks"], s["judged"]), (5, 3))
        self.assertEqual((s["a_better"], s["ties"], s["b_better"], s["uncertain"], s["void"]),
                         (1, 1, 1, 1, 1))
        self.assertAlmostEqual(s["not_worse_rate"], 2 / 3, places=3)
        self.assertAlmostEqual(s["cost_a"], 0.20)
        self.assertAlmostEqual(s["cost_b"], 0.50)
        self.assertIsNone(s["advice"])
        self.assertIn("3 of 10", s["reason"])

    def test_below_threshold_leaves_observed_advice_unchanged(self):
        obs = (self._obs("light", "claude-opus-5-5", 40, 39, 0.50)
               + self._obs("light", "claude-sonnet-5-5", 40, 38, 0.20))
        plain = um.advise(obs)["light"]
        rp = um.replay_summary(self._tasks("light", ["B", "B"]))
        adv = um.advise(obs, replay=rp)["light"]
        self.assertEqual(adv["advice"], plain["advice"])
        self.assertEqual(adv["reason"], plain["reason"])
        self.assertEqual(adv["source"], "observed")
        self.assertEqual(adv["replay"]["judged"], 2)

    def test_replay_at_threshold_overrides_observed(self):
        obs = (self._obs("heavy", "claude-opus-5-5", 40, 39, 0.50)
               + self._obs("heavy", "claude-sonnet-5-5", 40, 38, 0.20))
        self.assertEqual(um.advise(obs)["heavy"]["advice"], "sonnet")
        rp = um.replay_summary(self._tasks("heavy", ["B"] * 4 + ["tie"] * 6))  # 60% not worse
        adv = um.advise(obs, replay=rp)["heavy"]
        self.assertEqual((adv["advice"], adv["source"]), ("opus", "replay"))

    def test_replay_not_worse_picks_cheaper_measured_setup(self):
        rp = um.replay_summary(self._tasks("light", ["tie"] * 9 + ["A"]))
        self.assertEqual(rp["light"]["advice"], "sonnet")
        dear = um.replay_summary(self._tasks("light", ["tie"] * 10, cost_a=0.9, cost_b=0.5))
        self.assertEqual(dear["light"]["advice"], "opus")  # advisor made A dearer: no saving

    def test_replay_only_class_gets_an_entry_and_source_everywhere(self):
        obs = self._obs("light", "claude-sonnet-5-5", 5, 5, 0.2)
        rp = um.replay_summary(self._tasks("path:BUILD", ["tie"] * 10))
        adv = um.advise(obs, replay=rp)
        self.assertEqual(adv["path:BUILD"]["advice"], "sonnet")
        self.assertEqual(adv["path:BUILD"]["models"], {})
        self.assertIsNone(adv["light"]["source"])
        self.assertNotIn("replay", adv["light"])

    def test_build_reads_replay_next_to_router_log(self):
        tmp = Path(tempfile.mkdtemp(prefix="um-rpb-"))
        _write(tmp / "projects" / "-x" / "s1.jsonl", [
            _user("p1", "2026-11-20T10:00:00Z"),
            _asst("m1", "2026-11-20T10:00:01Z", model="claude-opus-5-5")])
        _write(tmp / "skill_router_replay.jsonl", self._tasks("heavy", ["A", "tie"]))
        m = um.build(days=7, projects=tmp / "projects", router_log=tmp / "skill_router_log.jsonl",
                     jev_log=tmp / "none.jsonl", now="2026-11-21T00:00:00Z")
        self.assertEqual(m["replay"]["tasks"], 2)
        self.assertEqual(m["replay"]["min_n"], 10)
        self.assertAlmostEqual(m["replay"]["cost"]["A"], 0.40)
        self.assertEqual(m["replay"]["setups"]["A"], "sonnet + opus advisor")
        self.assertEqual(m["advice"]["heavy"]["replay"]["judged"], 2)
        self.assertNotIn(SECRET, json.dumps(m))

    def test_build_without_replay_file_has_empty_replay(self):
        tmp = Path(tempfile.mkdtemp(prefix="um-rpn-"))
        m = um.build(days=7, projects=tmp / "projects", router_log=tmp / "log.jsonl",
                     jev_log=tmp / "none.jsonl", now="2026-11-21T00:00:00Z")
        self.assertEqual(m["replay"]["tasks"], 0)
        self.assertEqual(m["replay"]["classes"], {})
