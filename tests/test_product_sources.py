"""The nine product columns describe actual outputs, not method names."""
import unittest

from yichen_research.core.products import PRODUCTS
from yichen_research.providers.social_free.catalog import ALL_SOCIAL_PLATFORMS, PLATFORM_FUNCTION_MATRIX
from yichen_research.providers.social_free.hot import HOT_SUPPORTED_PLATFORMS
from yichen_research.providers.social_free.product_sources import source_info
from yichen_research.providers.social_official.adapter import SocialOfficialProvider


def supported(product, tier="free"):
    return {p for p in ALL_SOCIAL_PLATFORMS if source_info(p, product)[tier] != "unsupported"}


class ProductSourceTests(unittest.TestCase):
    def test_every_public_cell_has_explicit_independent_tiers(self):
        self.assertEqual(len(ALL_SOCIAL_PLATFORMS) * len(PRODUCTS), 144)
        for platform in ALL_SOCIAL_PLATFORMS:
            cells = PLATFORM_FUNCTION_MATRIX[platform]["products"]
            for key in PRODUCTS:
                with self.subTest(platform=platform, product=key):
                    row = source_info(platform, key)
                    self.assertIn(row["free"], {"native", "limited", "unsupported"})
                    for tier in ("official", "local"):
                        self.assertIn(row[tier], {"supported", "limited", "unsupported"})
                    if "limited" in row.values():
                        self.assertTrue(row["note"])
                    self.assertEqual({k: cells[key][k] for k in row}, row)
        source_info("x", "post")["free"] = "unsupported"
        self.assertEqual(source_info("x", "post")["free"], "native")
        for row in (source_info("unknown", "comments"), source_info("youtube", "unknown")):
            self.assertEqual({row[k] for k in ("free", "official", "local")}, {"unsupported"})

    def test_search_modes_and_charts(self):
        self.assertEqual(supported("trending"), set(HOT_SUPPORTED_PLATFORMS))
        self.assertEqual(supported("search_accounts"), {"bilibili", "weibo", "reddit", "tiktok", "linkedin"})
        linkedin = source_info("linkedin", "search_posts")
        self.assertEqual(linkedin["free"], "limited")
        self.assertIn("--search-type posts", linkedin["note"])
        official = SocialOfficialProvider(threads_token="fixture", youtube_api_key="fixture",
                                          reddit_client_id="fixture", reddit_client_secret="fixture",
                                          meta_graph_token="fixture", zhihu_open_token="fixture")
        self.assertEqual(supported("search_posts", "official"), {
            p for p in ALL_SOCIAL_PLATFORMS if official.can_handle(p, "search", search_type="content")
        })
        for p in ("instagram", "facebook"):
            self.assertTrue(official.can_handle(p, "search", search_type="ads"))
            self.assertEqual(source_info(p, "search_posts")["official"], "unsupported")

    def test_profiles_and_feeds_do_not_imply_account_posts_or_named_collections(self):
        self.assertEqual(supported("collection"), {"bilibili", "wechat", "zhihu", "youtube", "x"})
        for p in ("tiktok", "threads", "weibo", "reddit", "kuaishou", "xiaohongshu"):
            self.assertIn("collection", PLATFORM_FUNCTION_MATRIX[p]["free"])
            self.assertEqual(source_info(p, "collection")["free"], "unsupported")
        self.assertNotIn("douyin", supported("profile"))
        self.assertNotIn("douyin", supported("account_posts"))
        for p in ("kuaishou", "instagram", "facebook"):
            self.assertIn(p, supported("profile"))
            self.assertNotIn(p, supported("account_posts"))
        self.assertEqual(supported("account_posts", "official"), {"youtube", "reddit", "instagram"})
        self.assertEqual(supported("account_posts", "local"), {"x", "wechat"})

    def test_transcript_requires_a_text_source(self):
        self.assertEqual(supported("post"), set(ALL_SOCIAL_PLATFORMS))
        self.assertEqual(supported("transcript"), {
            "bilibili", "weibo", "xiaohongshu", "youtube", "tiktok", "linkedin", "facebook", "threads"
        })
        self.assertEqual(supported("transcript", "official"), {"douyin"})
        self.assertEqual(supported("transcript", "local"), {"wechat_channels"})
        self.assertEqual(source_info("douyin", "transcript")["free"], "unsupported")
