"""Public nine-product matrix. Offline fixtures use deliberately variable tariff values."""
import unittest

from yichen_research.core.matrix import matrix_summary, matrix_view, render_matrix
from yichen_research.core.products import PAID_PRODUCTS, requested_products
from yichen_research.providers.social_free.catalog import (
    PLATFORM_FUNCTION_MATRIX, paid_availability, paid_supported, to_sba_platform,
)


def status(*platforms):
    return {"status": "operational", "platforms": [
        dict(platform=to_sba_platform(p), status="operational", actions=["post", "profile", "search", "comments"],
             paused_actions=[]) for p in platforms
    ]}


def terms(platform, prefix, price, unit, cap, basis, **extra):
    return {"platform": to_sba_platform(platform), "available": True, "paused_actions": [],
            prefix + "_credits_per_page": price, prefix + "_unit_items": unit,
            prefix + "_max_items": cap, prefix + "_billing_basis": basis, **extra}


class MatrixNine(unittest.TestCase):
    def test_explicit_pricing_cannot_authorize_other_products(self):
        health = status("x", "youtube")
        x = terms("x", "trending", 42, 20, 20, "nonempty_list",
                  search_credits_per_page=None, post_credits=30, transcript_addon_credits=None)
        live = paid_availability(health, {"platforms": [x]})
        self.assertTrue(paid_supported("x", ["trending"], matrix=live))
        self.assertTrue(paid_supported("x", ["post"], matrix=live))
        self.assertFalse(paid_supported("x", ["transcript"], matrix=live))
        self.assertFalse(paid_supported("x", ["search_posts"], matrix=live))
        self.assertFalse(paid_supported("youtube", ["search_posts"], matrix=live))
        hidden = paid_availability(health, {"platforms": [x]}, include_rates=False)
        self.assertEqual(live["x"]["paid_products"], hidden["x"]["paid_products"])
        self.assertNotIn("rate", hidden["x"]["products"]["trending"])

    def test_public_inputs_and_caption_total(self):
        rows = [dict(platform="wechat_mp", comments_billing_unit="article", comments_credits_per_article=306,
                     comments_max_items=47, post_credits=221, transcript_addon_credits=9, stt_media_credits=0)]
        live = paid_availability(status("wechat"), {"platforms": rows, "stt_per_minute_credits": 37})
        text = render_matrix(matrix_view(live, "wechat"), live=True)
        self.assertIn("306 积分 / 篇文章", text)
        self.assertIn("47 条", text)
        self.assertIn("现成稿合计 230 积分", text)
        channels = render_matrix(matrix_view(PLATFORM_FUNCTION_MATRIX, "wechat_channels", "collection"))
        self.assertIn("@finder:", channels)
        self.assertIn("ID", channels)

    def test_static_platform_gates_never_imply_liveness_or_prices(self):
        matrix = PLATFORM_FUNCTION_MATRIX
        self.assertEqual(matrix_summary(matrix)["paid"], {"unknown": 124, "unavailable": 20})
        expected = {
            "search_accounts": set(matrix) - {"linkedin", "wechat_channels"},
            "collection": {"youtube", "tiktok", "douyin", "wechat_channels"},
            "trending": set("tiktok threads x reddit xiaohongshu douyin bilibili weibo zhihu kuaishou".split()),
        }
        for product, platforms in expected.items():
            self.assertEqual(PAID_PRODUCTS[product], "search")
            self.assertEqual({p for p in matrix if paid_supported(p, [product])}, platforms)
            for p, row in matrix.items():
                cell = row["products"][product]
                self.assertEqual(cell["paid"], "unknown" if p in platforms else "unavailable")
                self.assertEqual(cell["paid_pagination"], "single_request" if p in platforms else "unavailable")
                self.assertEqual(cell["paid"], row["paid_products"][product])
                self.assertNotIn("rate", cell)

    def test_product_identity(self):
        for mode, product in (("accounts", "search_accounts"), ("user", "search_accounts"),
                              ("posts", "search_posts"), ("content", "search_posts"),
                              ("collection", "collection"), ("trending", "trending")):
            self.assertEqual(requested_products("search", {"search_type": mode}), (product,))
        self.assertEqual(requested_products("search", {}), ("search_posts",))
        self.assertEqual(requested_products("search", {"search_type": "topic"}), ())

    def test_specialized_search_needs_both_sources(self):
        health = status("youtube", "linkedin", "wechat")
        price = terms("youtube", "account_search", 91, 20, 40, "delivered_accounts")
        no_rates = paid_availability(health)
        self.assertEqual(no_rates["youtube"]["paid_products"]["search_accounts"], "unknown")
        self.assertFalse(paid_supported("youtube", ["collection"], matrix=no_rates))
        for change, state in [
            ({"account_search_credits_per_page": None}, "unavailable"),
            ({"account_search_credits_per_page": True}, "unknown"),
            ({"account_search_unit_items": 0}, "unknown"),
            ({"account_search_max_items": None}, "unknown"),
            ({"account_search_billing_basis": "other"}, "unknown"),
            ({"paused_actions": ["search"]}, "paused"), ({"available": False}, "paused"),
            ({}, "available"),
        ]:
            with self.subTest(change=change):
                rows = [dict(price, **change), dict(price, platform="linkedin"), dict(price, platform="wechat_mp")]
                live = paid_availability(health, {"platforms": rows})
                self.assertEqual(live["youtube"]["paid_products"]["search_accounts"], state)
                self.assertEqual(paid_supported("youtube", ["search_accounts"], matrix=live), state == "available")
                self.assertFalse(paid_supported("linkedin", ["search_accounts"], matrix=live))
                self.assertTrue(paid_supported("wechat", ["search_accounts"], matrix=live))
                self.assertFalse(paid_supported("youtube", ["collection"], matrix=live))
        for override in ({"paused_actions": ["search"]}, {"status": "paused"}, {"actions": ["post"]}):
            health = status("youtube")
            health["platforms"][0].update(override)
            live = paid_availability(health, {"platforms": [price]})
            self.assertFalse(paid_supported("youtube", ["search_accounts"], matrix=live))

    def test_malformed_availability_must_not_be_advertised(self):
        price = terms("youtube", "collection", 60, 20, 20, "nonempty_list")
        for source in ("status", "pricing"):
            for invalid in (None, "false", 0):
                with self.subTest(source=source, invalid=invalid):
                    health, prices = status("youtube"), {"platforms": [dict(price)]}
                    response = health if source == "status" else prices
                    response["platforms"][0]["available"] = invalid
                    live = paid_availability(health, prices)
                    self.assertEqual(live["youtube"]["paid_products"]["collection"], "unknown")
                    self.assertFalse(paid_supported("youtube", ["collection"], matrix=live))

    def test_per_keyword_successful_blocks_and_ordinary_unique_deliveries(self):
        for price in (110, 117):
            rows = [terms(p, "account_search", price, 20, 40, "searched_units", search_credits_per_page=7,
                          search_unit_items=10, search_max_items=20) for p in ("facebook", "xiaohongshu")]
            rows.append(terms("instagram", "account_search", 93, 20, 50, "delivered_accounts"))
            live = paid_availability(status("facebook", "xiaohongshu", "instagram"), {"platforms": rows})
            for p in ("facebook", "xiaohongshu"):
                cells = live[p]["products"]
                rate = cells["search_accounts"]["rate"]
                self.assertEqual((rate["credits"], rate["items_per_block"], rate["max_items"],
                                  rate["max_blocks"], rate["billing_basis"]), (price, 20, 40, 2, "searched_units"))
                self.assertEqual(cells["search_posts"]["rate"]["credits"], 7)
                text = render_matrix(matrix_view(live, p, "search_accounts"), live=True)
                for value in (f"{price} 积分", "20", "40", "2 档", "重复", "失败", "0 积分"):
                    self.assertIn(value, text)
            self.assertEqual(live["instagram"]["products"]["search_accounts"]["rate"]["max_blocks"], 3)
            self.assertIn("去重", render_matrix(matrix_view(live, "instagram", "search_accounts"), live=True))

    def test_one_nonempty_list_and_no_price_leak(self):
        rows = [terms("wechat_channels", "collection", 321, 20, 20, "nonempty_list", collection_list_type="Creator series"),
                terms("threads", "trending", 23, 15, 15, "nonempty_list", trending_list_type="Topics")]
        live = paid_availability(status("wechat_channels", "threads"), {"platforms": rows})
        for p, key, amount, cap in [("wechat_channels", "collection", 321, 20), ("threads", "trending", 23, 15)]:
            cell = live[p]["products"][key]
            self.assertEqual(cell["paid"], "available")
            self.assertEqual((cell["rate"]["credits"], cell["rate"]["max_items"],
                              cell["rate"]["max_blocks"]), (amount, cap, 1))
            text = render_matrix(matrix_view(live, p, key), live=True)
            for value in ("首批", "非空", "0 积分", f"{amount} 积分"):
                self.assertIn(value, text)
            self.assertNotIn("rate", PLATFORM_FUNCTION_MATRIX[p]["products"][key])
