"""The same normalized rows must not silently satisfy a different product."""
import json
import unittest
from unittest.mock import patch

from yichen_research.core.delivery import delivery_report
from yichen_research.core.interface import NormalizedItem
from yichen_research.core.products import PRODUCTS
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_sba.adapter import SocialBatchProvider


def row(kind, platform="bilibili", **values):
    return NormalizedItem("social", "social_free", platform, kind, "https://example.org/item", **values)


class ProductDeliveryTests(unittest.TestCase):
    def test_empty_and_unknown_never_echo_input(self):
        result = delivery_report([*PRODUCTS, "private value"], [], warnings=["private warning"])
        self.assertEqual(result, {key: {"state": "missing", "evidence_items": 0} for key in PRODUCTS})

    def test_author_on_matching_post_is_not_an_account_search_result(self):
        hit = row("search_hit", title="topic", author_name="Alice", author_handle="@alice")
        result = delivery_report(["search_accounts", "search_posts"], [hit], action="search")
        self.assertEqual(result["search_accounts"]["state"], "missing")
        self.assertEqual(result["search_posts"], {"state": "observed", "evidence_items": 1})
        self.assertNotIn("Alice", str(result))
        self.assertEqual(delivery_report(["search_accounts"], [row("profile", title="A")])
                         ["search_accounts"]["state"], "observed")
        for scope in ("historical_link", "indexed_links", "embedded_card"):
            hit.extra["content_scope"] = scope
            self.assertEqual(delivery_report(["search_posts"], [hit])["search_posts"]["evidence_items"], 0)
        hit.extra = {"query_match": "unverified"}
        self.assertEqual(delivery_report(["search_posts"], [hit])["search_posts"]["state"], "limited")

    def test_account_fields_and_posts_are_independent(self):
        account = row("profile", title="Alice")
        self.assertEqual(delivery_report(["profile"], [account])["profile"]["state"], "limited")
        account.metrics = {"posts": 0, "followers": None}
        self.assertEqual(delivery_report(["profile", "account_posts"], [account]), {
            "profile": {"state": "observed", "evidence_items": 1},
            "account_posts": {"state": "missing", "evidence_items": 0}})
        rows = [account, row("post", title="A"), row("post", title="B")]
        report = delivery_report(["profile", "account_posts"], iter(rows), warnings=["recent_posts_unavailable"])
        self.assertEqual(report["profile"]["state"], "observed")
        self.assertEqual(report["account_posts"], {"state": "limited", "evidence_items": 2})

    def test_badges_are_private_and_point_to_real_lists(self):
        def wire(*_):
            data = {"code": 0, "data": {"meta": {"season_id": "1234"}, "page": {"total": 1},
                                        "archives": [{"bvid": "BV1", "title": "Clip"}]}}
            return HttpResponse(status=200, url="", headers={}, body=json.dumps(data).encode())
        env = SocialFreeProvider(transport=wire).fetch(
            "collection", ["https://space.bilibili.com/946974/lists/1234?type=season"])
        self.assertEqual(delivery_report(["collection"], env.items)["collection"]["state"], "observed")
        self.assertNotIn("_collection_member", str(env.to_public_dict()))
        for scope in ("recent_posts_sample", "season_preview", "discovery_feed", "author_media", ""):
            post = row("post", title="Clip", extra={"content_scope": scope})
            self.assertEqual(delivery_report(["collection"], [post])["collection"]["evidence_items"], 0)

    def test_column_not_daily_feed(self):
        def wire(method, url, *_):
            data = ({"data": [{"id": 31, "title": "Column entry"}]} if "/columns/" in url
                    else {"stories": [{"id": 12, "title": "News entry"}]})
            return HttpResponse(status=200, url="", headers={}, body=json.dumps(data).encode())
        provider = SocialFreeProvider(transport=wire)
        for target, state in (("zhihu:example", "observed"), ("zhihu:daily", "limited")):
            env = provider.fetch("collection", [target])
            self.assertEqual(delivery_report(["collection"], env.items)["collection"]["state"], state)

    def test_playlist_vs_filtered_channel_feed(self):
        provider = SocialFreeProvider(transport=lambda *_: self.fail("unexpected network"))
        for target, playlist, expected in (("PL123", "PL123", "observed"),
                                           ("https://www.youtube.com/playlist?list=PL123", "PL123", "observed"),
                                           ("PL123", "PL456", "limited"), ("@author", "UULF123", "limited")):
            item = row("post", "youtube", title="Title")
            raw = {"rss_url": "https://www.youtube.com/feeds/videos.xml?playlist_id=" + playlist}
            with patch.object(provider, "_fetch_one", return_value=([item], raw, {"backend": "youtube_atom_rss"})):
                env = provider.fetch("collection", ["youtube:" + target])
            self.assertEqual(delivery_report(["collection"], env.items)["collection"]["state"], expected)

    def test_detail_and_transcript_must_not_be_inferred_from_each_other(self):
        lookup = ["post", "transcript"]
        for example in (row("post", title="Only title"), row("post", text="summary", extra={"content_scope": "video_description"})):
            self.assertEqual(delivery_report(lookup, [example]), {
                "post": {"state": "limited", "evidence_items": 0}, "transcript": {"state": "missing", "evidence_items": 0}})
        complete = row("post", text="body", transcript="native caption")
        self.assertEqual(delivery_report(lookup, [complete])["post"]["state"], "observed")
        self.assertEqual(delivery_report(lookup, [complete], action="preview")["post"]["state"], "limited")
        report = delivery_report(lookup, [complete, row("post", text="body")])
        self.assertEqual(report["transcript"], {"state": "limited", "evidence_items": 1})
        speech = row("post", "douyin", transcript="unverified", extra={"transcript_source": "local_whisper"})
        self.assertEqual(delivery_report(lookup, [speech])["transcript"]["state"], "limited")

    def test_comments_require_bodies_even_if_paid_metrics_arrived(self):
        adapter = SocialBatchProvider(transport=lambda *_: self.fail("unexpected network"))
        article = {"url": "https://mp.weixin.qq.com/s/example", "metrics": {"comments": 100}, "delivered": ["metrics"]}
        rows = adapter._normalize_result("post", "wechat", None, {"articles": [article]})
        self.assertEqual(delivery_report(["comments"], rows)["comments"]["state"], "missing")
        self.assertEqual(delivery_report(["post"], rows)["post"]["state"], "observed")
        for failure in (["content"], [{"product": "content"}], 1):
            rows[0].extra["article_products"]["failed"] = failure
            self.assertEqual(delivery_report(["post"], rows)["post"]["state"], "limited")
        rows.extend([row("comment", text="[deleted]"), row("comment", text="A comment")])
        self.assertEqual(delivery_report(["comments"], rows)["comments"], {"state": "limited", "evidence_items": 1})

    def test_trending_excludes_curated_lists(self):
        topic = row("hot_topic", title="Topic", extra={"hot_rank": 1})
        self.assertEqual(delivery_report(["trending"], [topic])["trending"]["state"], "observed")
        topic.extra.update(content_scope="curated_collection")
        self.assertEqual(delivery_report(["trending"], [topic])["trending"]["evidence_items"], 0)
