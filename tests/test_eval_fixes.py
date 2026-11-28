"""v2.4 eval-driven routing fixes: object verbs, bare go-aheads, listing-plan arithmetic."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import index_match as im  # noqa: E402


class TestObjectVerbs(unittest.TestCase):
    def test_requests_with_everyday_verbs_are_work(self) -> None:
        for p in ("use the anthropic claude API with tool use in python",
                  "plan the migration from REST to GraphQL before we write code",
                  "summarize this youtube video", "transcribe this podcast audio file to text",
                  "pick a UI component library for a new react admin app",
                  "the slow query log shows a seq scan on invoices, add the right index"):
            self.assertNotEqual(im.detect_path(p), "NONE", p)

    def test_the_same_words_as_nouns_stay_quiet(self) -> None:
        for p in ("Plan looks fine to me.", "Map of the city is on the fridge.",
                  "Use case is different here, I was just curious"):
            self.assertEqual(im.detect_path(p), "NONE", p)


class TestAckSkip(unittest.TestCase):
    def test_bare_go_ahead_is_skip(self) -> None:
        import router
        for p in ("sounds good, go ahead", "ok, proceed", "yes please", "lgtm"):
            self.assertTrue(router.any_match(p, router.SKIP_RE), p)
        self.assertFalse(router.any_match("go ahead and deploy the site", router.SKIP_RE))




class TestListingPlanCountsNames(unittest.TestCase):
    def test_after_includes_collapsed_names_and_fits_budget(self) -> None:
        import os
        import tempfile
        import listing_plan
        tmp = Path(tempfile.mkdtemp())
        entries = [{"name": f"skill-{i:03d}", "description": "x" * 300, "invokable": True,
                    "source": "user", "type": "skill"} for i in range(200)]
        (tmp / "skill_router_catalog.json").write_text(json.dumps({"entries": entries}))
        old = listing_plan._claude
        os.environ["SKILL_ROUTER_USAGE_FILE"] = str(tmp / "none.json")
        listing_plan._claude = lambda: tmp
        try:
            plan = listing_plan.plan(context_tokens=1_000_000, fraction=0.01, keep=0)
        finally:
            listing_plan._claude = old
            os.environ.pop("SKILL_ROUTER_USAGE_FILE", None)
        names = sum(len(n) + 4 for n in plan["name_only"])
        described = sum(300 + len(n) + 4 for n in plan["kept_described"])
        self.assertEqual(plan["listing_chars_after"], described + names)
        self.assertLessEqual(plan["listing_chars_after"], plan["budget_chars"])


if __name__ == "__main__":
    unittest.main()
