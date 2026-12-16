"""Product diagnostics must never change a purchase identity or expand its scope."""
import json
import unittest
from unittest.mock import patch

from yichen_research.cli import build_parser
from yichen_research.core.interface import NormalizedItem, ResearchEnvelope
from yichen_research.gap_review import Review
from yichen_research.providers.social_free.catalog import PLATFORM_FUNCTION_MATRIX


def review(*argv):
    return Review(build_parser().parse_args(argv))


def finish(check, items=(), errors=()):
    env = ResearchEnvelope("social_free", "social", check.action, "partial", items=list(items), errors=list(errors))
    check.finish(env)
    return env.coverage["follow_up"]


class ProductGapTests(unittest.TestCase):
    def test_pre_matrix_selectors_survive_without_requoting(self):
        # Captured from the pre-migration bundled CLI. No product labels in the digest.
        for cmd, old in (
            (["profiles", "youtube:@fixture", "--with-posts"], "g1.1.0d53cdbe0390b5d8cb8dc701c85ec901"),
            (["posts", "youtube:M7lc1UVf-VE", "--include-transcript"], "g1.1.8b5e78e5368cdc0ea8af44d5a2ad9039"),
            (["comments", "youtube:M7lc1UVf-VE"], "g1.1.f8d477c330b612a24606d0498e40065b"),
            (["search", "--query", "youtube:fixture"], "g1.1.f3ae9e4cfa25c2f9b12f3356d5e0e9dc"),
        ):
            with self.subTest(cmd=cmd):
                check = review(*cmd)
                self.assertEqual(check.selector([1]), old)
                self.assertEqual(check.selected(old)[0], [1])

    def test_disabled_addons_block_new_selection_but_not_explicit_recovery(self):
        cells = PLATFORM_FUNCTION_MATRIX["youtube"]["products"]
        for addon, base, flag in (
            ("account_posts", ["profiles", "youtube:@fixture"], "--with-posts"),
            ("transcript", ["posts", "youtube:M7lc1UVf-VE"], "--include-transcript"),
        ):
            check = review(*base, flag)
            lean = review(*base, *(["--no-posts"] if addon == "account_posts" else []))
            plan = check.selector([1])
            for state in ("paused", "unavailable"):
                with self.subTest(addon=addon, state=state), patch.dict(cells[addon], paid=state):
                    self.assertIsNone(lean.blocked(lean.keys[0]))
                    self.assertEqual(check.blocked(check.keys[0]), "unsupported")
                    with self.assertRaises(ValueError):
                        check.selected(plan)
                    self.assertEqual(check.selected(plan, lookup=True)[0], [1])

    def test_only_account_posts_missing_and_no_zero_count_upsell(self):
        check = review("profiles", "youtube:@fixture", "youtube:@empty", "--with-posts")
        rows = [NormalizedItem("social", "social_free", "youtube", "profile",
                               "https://www.youtube.com/" + key[1], title="Sample", metrics={"posts": n})
                for key, n in zip(check.keys, [4, 0])]
        check.observe(*check.keys[0], [rows[0]], [], ["recent_posts_unavailable"], [])
        check.observe(*check.keys[1], [rows[1]], [], [], [])
        out = finish(check, rows)
        self.assertEqual(out["product_gaps"], [dict(input=1, platform="youtube", missing=["account_posts"], limited=[])])
        self.assertEqual(check.selected(out["plan"])[0], [1])
        self.assertNotIn("@fixture", json.dumps(out))

    def test_detail_without_transcript_then_official_resolution(self):
        check = review("posts", "youtube:M7lc1UVf-VE", "--include-transcript")
        item = NormalizedItem("social", "social_free", "youtube", "post",
                              "https://youtu.be/M7lc1UVf-VE", item_id="M7lc1UVf-VE", text="A recorded discussion.")
        check.observe(*check.keys[0], [item], [], ["transcript_unavailable"], [])
        out = finish(check, [item])
        self.assertEqual(out["product_gaps"], [dict(input=1, platform="youtube", missing=["transcript"], limited=[])])
        item.transcript = "The official channel supplied a transcript."
        resolved = finish(check, [item])
        self.assertNotIn("product_gaps", resolved)
        self.assertNotIn("plan", resolved)

    def test_search_scope_is_not_silently_downgraded_to_search_posts(self):
        for mode in ("user", "accounts"):
            with self.subTest(platform="weibo", mode=mode):
                check = review("search", "--query", "weibo:sample", "--search-type", mode)
                error = dict(platform="weibo", code="public_timeout", query="sample")
                check.observe(*check.keys[0], [], [error], [], [])
                out = finish(check, errors=[error])
                self.assertEqual(out["product_gaps"], [
                    dict(input=1, platform="weibo", missing=["search_accounts"], limited=[])])
                self.assertEqual(out["search_type"], "accounts")
                self.assertEqual(check.selected(out["plan"]), ([1], ["weibo:sample"]))
                self.assertFalse(out["manual"] or out["quoted"] or out["submitted"])
                with self.assertRaises(ValueError):
                    review("search", "--query", "weibo:sample").selected(out["plan"])
        for platform, mode, expected, reason in (
            ("wechat_channels", "user", ["search_accounts"], "unsupported"),
            ("linkedin", "content", [], "different_scope"), ("facebook", "ads", [], "different_scope"),
        ):
            with self.subTest(platform=platform, mode=mode):
                check = review("search", "--query", platform + ":sample", "--search-type", mode)
                error = dict(platform=platform, code="public_timeout", query="sample")
                check.observe(*check.keys[0], [], [error], [], [])
                out = finish(check, errors=[error])
                self.assertEqual([p for r in out.get("product_gaps", []) for p in r["missing"]], expected)
                self.assertEqual(out["manual"][0]["blocked_by"], reason)
                self.assertFalse(out["candidates"])
                self.assertNotIn("plan", out)
