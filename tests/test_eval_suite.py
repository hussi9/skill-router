"""The eval harness (scripts/eval) and the v2.4 eval-driven routing fixes."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "eval"))

import index_match as im  # noqa: E402
import run_eval  # noqa: E402


class TestParse(unittest.TestCase):
    def test_card_shortlist_and_external(self) -> None:
        out = "\n".join([
            "[skill-router] This is a BUILD task — 2-step chain.",
            "▶ stripe-integration  (inherit, in-session)",
            "▶ superpowers:writing-plans  (inherit, in-session)",
            "[skill-router] Maybe relevant (unranked; load only if it clearly fits): a · b · c",
            "[skill-router] Consider installing `helm-charts` (skills.sh): Helm … — https://skills.sh/x",
        ])
        got = run_eval.parse(out)
        self.assertEqual(got["card"], ["stripe-integration", "superpowers:writing-plans"])
        self.assertEqual(got["shortlist"], ["a", "b", "c"])
        self.assertEqual(got["external"], ["helm-charts"])
        self.assertEqual(got["shown"][:3], ["stripe-integration", "superpowers:writing-plans", "a"])

    def test_plugin_prefix_ignored_when_matching(self) -> None:
        self.assertTrue(run_eval._hit(["superpowers:writing-plans"], ["writing-plans"], 1))
        self.assertFalse(run_eval._hit(["x", "y", "z", "writing-plans"], ["writing-plans"], 3))


class TestCases(unittest.TestCase):
    def test_public_cases_are_well_formed(self) -> None:
        rows = [json.loads(l) for l in (ROOT / "scripts/eval/cases.public.jsonl").read_text().splitlines() if l]
        self.assertGreaterEqual(len(rows), 100)
        self.assertEqual(len({r["id"] for r in rows}), len(rows))
        for r in rows:
            self.assertIn(r["type"], ("installed", "none", "external"))
            self.assertTrue(r.get("by"))
            if r["type"] == "installed":
                self.assertTrue(r["expect"], r)
            if r["type"] == "external":
                self.assertTrue(r.get("expect_external"), r)


if __name__ == "__main__":
    unittest.main()
