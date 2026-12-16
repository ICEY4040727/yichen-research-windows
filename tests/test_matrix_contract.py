"""The same product IDs drive discovery, routing, quotes, and delivery."""
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import Mock, patch

from yichen_research.cli import main
from yichen_research.core.interface import NormalizedItem, QuoteResult, ResearchEnvelope
from yichen_research.core.matrix import matrix_summary
from yichen_research.core.products import PRODUCTS, requested_products
from yichen_research.core.registry import default_registry
from yichen_research.gap_review import Review
from yichen_research.providers.social_free.catalog import (PLATFORM_FUNCTION_MATRIX, paid_availability,
                                                           paid_supported)
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_sba.client import SocialBatchClient, SocialBatchError
from yichen_research.task_plan import annotate_steps


# Frozen offer boundaries, independent of the implementation's route table.
SPECIAL_SEARCH = {
    "search_accounts": set("tiktok instagram youtube threads facebook x reddit xiaohongshu douyin "
                           "bilibili wechat weibo zhihu kuaishou".split()),
    "collection": {"youtube", "tiktok", "douyin", "wechat_channels"},
    "trending": set("tiktok threads x reddit xiaohongshu douyin bilibili weibo zhihu kuaishou".split()),
}


def run(*args, rc=0):
    with redirect_stdout(StringIO()) as out:
        code = main(list(args))
    text = out.getvalue()
    if code != rc:
        raise AssertionError((args, code, text[:300]))
    return text if "markdown" in args else json.loads(text)


def record(p, kind="post", **values):
    return NormalizedItem("social", "social_free", p, kind, "https://example.org/1", item_id="1", **values)


class ProductMatrix(unittest.TestCase):
    def test_contract_and_all_144_cells_across_views(self):
        names = "search_accounts search_posts profile account_posts collection post comments transcript trending".split()
        with patch("yichen_research.cli.default_registry", side_effect=AssertionError("provider initialized")):
            matrix = run("matrix")
            setup = run("setup")["platforms"]
            self.assertEqual(list(matrix["products"]), names)
            self.assertEqual(len(setup), 16)
            for p, row in matrix["platforms"].items():
                self.assertEqual(list(row["products"]), names)
                self.assertEqual(row["products"], setup[p]["products"])
                for k, cell in row["products"].items():
                    self.assertEqual(cell["paid"], row["paid_products"][k])
                    self.assertNotIn("rate", cell)
                    offered = k not in SPECIAL_SEARCH or p in SPECIAL_SEARCH[k]
                    self.assertEqual(cell["paid"], "unknown" if offered else "unavailable", (p, k))
            table = run("matrix", "--format", "markdown")
            self.assertIn("| 搜账号 | 搜作品 | 账号资料 | 账号作品 | 合集 | 作品详情 | 评论 | 文字稿 | 热榜 |", table)
            self.assertEqual(len([line for line in table.splitlines() if line.startswith("|")]), 18)
        summary = run("--tier", "free", "doctor")["matrix"]
        self.assertEqual(summary, matrix_summary(PLATFORM_FUNCTION_MATRIX))
        self.assertEqual((summary["cells"], summary["paid"]), (144, {"unknown": 124, "unavailable": 20}))
        providers = run("--tier", "free", "providers", "--offline")["active_providers"]
        self.assertEqual(providers[0]["products"], names)

    def test_narrow_views_and_no_hidden_io(self):
        with patch.object(SocialBatchClient, "_request") as request:
            run("matrix", "--rates", rc=2)
            run("matrix", "--live", "--platform", "unknown_source", rc=2)
            run("--tier", "free", "matrix", "--live", "--rates", rc=2)
            cells = run("matrix", "--platform", "抖音", "--product", "account_posts")["platforms"]
            self.assertEqual(list(cells), ["douyin"])
            self.assertEqual(list(cells["douyin"]["products"]), ["account_posts"])
            self.assertEqual(cells["douyin"]["products"]["account_posts"]["free"], "unsupported")
            request.assert_not_called()

    def test_all_pauses_unknown_and_unavailable_in_both_paid_views(self):
        for action in ["profile", "post", "search", "comments"]:
            rows = [{"platform": p, "actions": ["post", "profile", "comments", "search"],
                     "paused_actions": [action]} for p in PLATFORM_FUNCTION_MATRIX]
            live = paid_availability({"platforms": rows})
            for p, row in live.items():
                for k, spec in PRODUCTS.items():
                    if k in SPECIAL_SEARCH and p not in SPECIAL_SEARCH[k]:
                        state = "unavailable"
                    elif spec.paid_action == action:
                        state = "paused"
                    else:
                        # Older servers advertise /search without quoting the new subtypes.
                        state = "unknown" if k in SPECIAL_SEARCH else "available"
                    self.assertEqual(row["paid_products"][k], state, (p, k, action))
                    self.assertEqual(paid_supported(p, [k], matrix=live), state == "available")
        self.assertFalse(paid_supported("missing", ["post"]))
        self.assertFalse(paid_supported("youtube", []))
        self.assertTrue(paid_supported("youtube", ["post", "collection"]))
        self.assertFalse(paid_supported("youtube", ["post", "trending"]))
        self.assertFalse(paid_supported("bilibili", ["post", "collection"]))
        self.assertTrue(paid_supported("youtube", ["post", "transcript"]))
        partial = paid_availability({"platforms": [{"platform": "x", "actions": []}]})
        self.assertFalse(paid_supported("youtube", ["post"], matrix=partial))
        self.assertFalse(paid_supported("x", ["comments"], matrix=partial))

    def test_public_rate_terms_parent_action_and_exceptions(self):
        rates = [
            dict(platform="wechat_mp", post_credits=275, metrics_credits=260, comments_billing_unit="article",
                 comments_credits_per_article=315, history_only_credits_per_page=260, history_only_unit_items=30),
            dict(platform="linkedin", profile_unit_items=20, profile_max_items=20, profile_member_max_items=10,
                 profile_with_posts_credits_per_page=225),
            dict(platform="zhihu", comments_credits_per_page=50, comments_max_items=20, comments_question_max_items=10),
            dict(platform="x", post_credits=40, transcript_addon_credits=45, stt_media_credits=0),
        ]
        status = {"platforms": [dict(platform=r["platform"], actions=["post","profile","comments","search"]) for r in rates]}
        with patch.object(SocialBatchClient, "status", return_value=status), patch.object(
                SocialBatchClient, "pricing", return_value=dict(platforms=rates, stt_per_minute_credits=50)) as pricing:
            run("matrix", "--live")
            pricing.assert_not_called()
            rows = run("matrix", "--live", "--rates")["platforms"]
            wx = rows["wechat"]["products"]
            self.assertEqual(wx["post"]["rate"], dict(credits=275, metrics_credits=260, unit="post"))
            self.assertEqual(wx["comments"]["rate"], dict(credits=315, unit="article"))
            self.assertEqual(wx["account_posts"]["paid_pagination"], "if_cursor")
            self.assertEqual(wx["account_posts"]["rate"]["directory_credits"], 260)
            self.assertNotIn("rate", wx["collection"])
            self.assertNotIn("rate", PLATFORM_FUNCTION_MATRIX["wechat"]["products"]["post"])
            self.assertEqual(rows["x"]["products"]["transcript"]["rate"],
                             dict(post_credits=40, subtitle_addon_credits=45, stt_media_credits=0, stt_per_minute_credits=50))
            text = run("matrix", "--live", "--rates", "--format", "markdown")
            self.assertIn("个人账号最多 10 条", text)
            self.assertIn("问题页最多 10 条", text)

    def test_live_rates_follow_each_server_generation_without_reusing_post_terms(self):
        # The same /search status is returned by posts-only, account, and nine-product servers.
        health = {"platforms": [dict(platform="douyin", actions=["search"])]}
        price = dict(platform="douyin", search_credits_per_page=17, search_unit_items=10, search_max_items=30)
        modes = ("search_posts", "search_accounts", "collection", "trending")
        with patch.object(SocialBatchClient, "status", return_value=health), patch.object(
                SocialBatchClient, "pricing", return_value={"platforms": [price]}) as pricing:
            def check(expected):
                cells = run("matrix", "--platform", "douyin", "--live", "--rates")["platforms"]["douyin"]["products"]
                for mode, amount in zip(modes, expected):
                    self.assertEqual(cells[mode]["paid"], "unknown" if amount is None else "available", mode)
                    if amount is None:
                        self.assertNotIn("rate", cells[mode])
                    else:
                        self.assertEqual(cells[mode]["rate"]["credits"], amount)

            check((17, None, None, None))
            price.update(account_search_credits_per_page=23, account_search_unit_items=20,
                         account_search_max_items=40, account_search_billing_basis="delivered_accounts")
            check((17, 23, None, None))
            price.update(collection_credits_per_page=31, collection_unit_items=20, collection_max_items=20,
                         collection_billing_basis="nonempty_list", trending_credits_per_page=47,
                         trending_unit_items=15, trending_max_items=15, trending_billing_basis="nonempty_list")
            check((17, 23, 31, 47))
            self.assertEqual(pricing.call_count, 3)

    def test_scope_mapping_uses_options_not_words_in_input(self):
        self.assertEqual(requested_products("profiles", {"include_posts": True}), ("profile","account_posts"))
        self.assertEqual(requested_products("profile", {"history_only": True}), ("account_posts",))
        self.assertEqual(requested_products("preview", {}), ("post",))
        self.assertEqual(requested_products("posts", {"include_transcript": True}), ("post","transcript"))
        self.assertEqual(requested_products("post", {"products": ["comments"]}), ("comments",))
        self.assertEqual(requested_products("search", {"search_type": "user"}), ("search_accounts",))
        self.assertEqual(requested_products("search", {"search_type": "ads"}), ())
        self.assertEqual(requested_products("search", {"search_type": "topic"}), ())
        plan = dict(steps=[{"kind": k} for k in ("posts", "directory", "comments", "metrics", "unknown")])
        self.assertEqual(annotate_steps(plan)["step_products"], ["account_posts", "comments", "post"])
        self.assertNotIn("step_products", plan)
        self.assertEqual(annotate_steps({"status": "needs_choice"}), {"status": "needs_choice"})

    def test_profile_and_account_posts_choose_different_routes(self):
        router = default_registry(api_key="").get("social_tiered")
        router.official.can_handle = Mock(return_value=True)
        router.official.fetch = Mock(return_value=ResearchEnvelope("social_official","social","profile","completed",
            items=[record("instagram","profile",title="official")]))
        router.free.fetch = Mock(return_value=ResearchEnvelope("social_free","social","profile","completed",
            items=[record("instagram","profile",title="public")]))
        router.sba.fetch = Mock(side_effect=AssertionError("paid"))
        for include, expected in ((False,"public"),(True,"official")):
            result = router.fetch("profile", ["instagram:example"], include_posts=include)
            self.assertEqual(result.items[0].title, expected)
        router.sba.fetch.assert_not_called()

    def test_unavailable_products_never_enter_a_paid_path(self):
        router = default_registry(api_key="fixture").get("social_tiered")
        router.official.can_handle = Mock(return_value=False)
        router.sba.client._request = Mock(side_effect=AssertionError("unexpected network request"))
        router.sba.auto_receipt = Mock(return_value=(None, None))
        router.sba.checked_quote = Mock(side_effect=AssertionError("no paid quote"))
        router.sba.search = router.sba.fetch = Mock(side_effect=AssertionError("no paid request"))
        router.free.fetch = Mock(return_value=ResearchEnvelope("social_free","social","collection","failed"))
        router.free.search = Mock(return_value=ResearchEnvelope("social_free","social","search","failed",
            errors=[dict(platform="wechat_channels",query="demo",code="search_unavailable")]))
        router.fetch("collection", ["bilibili:season/1"], max_credits=20)
        router.search(["wechat_channels:demo"], search_type="accounts")
        router.fetch("hot", ["youtube"])
        # CLI aliases are normalized before transport. Raw user/topic must never buy posts.
        for mode in ("user", "topic"):
            with self.assertRaises(SocialBatchError) as error:
                router.sba.quote("search", ["bilibili:demo"], search_type=mode)
            self.assertEqual(error.exception.code, "unsupported_filter")
        router.sba.auto_receipt.assert_not_called()
        # A budget allows checking for a prior receipt, never buying an unsupported product.
        router.search(["wechat_channels:demo"], search_type="accounts", max_credits=20)
        router.fetch("hot", ["youtube"], max_credits=20)
        router.sba.client._request.assert_not_called()
        router.sba.checked_quote.assert_not_called()
        router.sba.search.assert_not_called()

    def test_article_bundle_checks_real_entry_before_payment(self):
        sba = default_registry(api_key="fixture").get("social_sba")
        sba.client.status = Mock(return_value={"platforms":[dict(platform="wechat_mp", actions=["post","comments"],
                                                                  paused_actions=["post"])]})
        sba.quote = Mock(return_value=QuoteResult("social_sba", "post", 1, 1, 0, estimated_credits=315,
             items=[dict(valid=True, billing_unit="article", product_credits={"comments":315}, platform="wechat_mp")]))
        with self.assertRaises(SocialBatchError) as err:
            sba.checked_quote("post", ["https://mp.weixin.qq.com/s/sample"], {"products":["comments"]})
        self.assertEqual(err.exception.code, "action_unavailable")

    def test_warning_scope_and_pending_do_not_pollute_other_platforms(self):
        reg = default_registry(api_key="")
        env = ResearchEnvelope("social_tiered","social","post","partial", items=[
            record("youtube", text="video", transcript="actual caption"),
            record("douyin", title="title", extra=dict(content_scope="title"))],
            coverage=dict(warnings=["transcript_unavailable"], platform_warnings={"douyin":["transcript_unavailable"]},
                          pending_platforms=["x"]), billing=dict(settlement_pending=True))
        with patch("yichen_research.cli.default_registry", return_value=reg), patch.object(
                reg.get("social_tiered"), "fetch", return_value=env):
            result = run("posts", "youtube:id", "douyin:id", "x:id", "--include-transcript")["product_delivery"]
        self.assertEqual(result["youtube"]["transcript"]["state"], "observed")
        self.assertEqual(result["douyin"]["transcript"]["state"], "missing")
        self.assertEqual(result["x"]["transcript"]["state"], "pending")

    def test_product_gaps_do_not_expand_a_charge(self):
        from yichen_research.cli import build_parser
        args = build_parser().parse_args(["posts", "youtube:demo", "--include-transcript"])
        review = Review(args)
        item = record("youtube", title="Only a title", transcript="actual captions")
        review.observe("youtube", "demo", [item], [], [], [])
        env = ResearchEnvelope("social_free", "social", "post", "completed", items=[item])
        review.finish(env)
        follow = env.coverage["follow_up"]
        self.assertEqual(follow["product_gaps"][0]["limited"], ["post"])
        self.assertFalse(follow["candidates"])
        self.assertNotIn("plan", follow)

    def test_curated_articles_not_certified_as_a_ranked_chart(self):
        reg = default_registry(api_key="")
        reg.get("social_free").transport = lambda *_: HttpResponse(200,"",{},
            b'<a href="https://mp.weixin.qq.com/s/example">Public article</a>')
        with patch("yichen_research.cli.default_registry", return_value=reg):
            out = run("--tier", "free", "hot", "wechat", "--limit", "1")
        self.assertEqual(out["product_delivery"]["wechat"]["trending"]["state"], "limited")

    def test_official_parent_only_preserves_partial_profile_without_paid_retry(self):
        router = default_registry(api_key="fixture").get("social_tiered")
        router.official.can_handle = Mock(return_value=True)
        router.free.fetch = Mock(return_value=ResearchEnvelope("social_free", "social", "profile", "failed",
            errors=[dict(platform="threads", target="threads:sample", code="fetch_failed")]))
        router.official.fetch = Mock(return_value=ResearchEnvelope("social_official","social","profile","failed",
            errors=[dict(platform="threads", target="threads:sample", code="official_error")]))
        router.sba.fetch = Mock(side_effect=AssertionError("unexpected purchase"))
        router.fetch("profile", ["threads:sample"], include_posts=True, max_credits=1000)
        router.official.fetch.assert_called_once()
        router.sba.fetch.assert_not_called()

    def test_endpoint_status_cannot_override_a_disabled_addon(self):
        cell = PLATFORM_FUNCTION_MATRIX["youtube"]["products"]["transcript"]
        with patch.dict(cell, paid="unavailable"):
            live = paid_availability({"platforms":[{"platform":"youtube","actions":["post"]}]})
            self.assertTrue(paid_supported("youtube", ["post"], matrix=live))
            self.assertFalse(paid_supported("youtube", ["post", "transcript"], matrix=live))
            self.assertEqual(live["youtube"]["paid_products"]["transcript"], "unavailable")
