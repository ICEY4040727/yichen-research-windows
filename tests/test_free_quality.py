"""Regression cases from public samples, with no live or personal data."""
import json
from types import SimpleNamespace
import unittest

from yichen_research.core.doctor import _probe
from yichen_research.core.interface import NormalizedItem
from yichen_research.providers.social_free import discovery, platforms_global as gl
from yichen_research.providers.social_free.http_utils import HttpResponse


def reply(data, status=200, url="https://example.org/"):
    text = data if isinstance(data, str) else json.dumps(data)
    return HttpResponse(status, url, {}, text.encode())


class PublicQuality(unittest.TestCase):
    def test_unmatched_items_do_not_upgrade_a_probe_or_a_snippet(self):
        unverified = NormalizedItem("social", "social_free", "weibo", "profile", None,
                                    title="Wrong", extra={"query_match": "unverified"})
        snippet = NormalizedItem("social", "social_free", "weibo", "search_hit", None, title="Wanted",
                                 extra={"query_match": "literal", "content_scope": "snippet"})
        for items, expected in [([unverified], (False, 0, False)),
                                ([unverified, snippet], (True, 1, True))]:
            env = SimpleNamespace(items=items, status="partial", coverage={}, errors=[])
            provider = SimpleNamespace(search=lambda *a, **kw: env)
            row = _probe(provider, "weibo", "search", "Wanted")
            self.assertEqual((row["ok"], row["items"], row["index_only"]), expected)

    def test_reddit_placeholders_duplicates_and_foreign_comments_do_not_consume_limit(self):
        def row(i, text, pid="t3_abc", **more):
            return dict(id=i, body=text, link_id=pid, **more)
        wire = lambda *_: reply({"data": [
            row("1", " [removed] ", replies=[row("2", "real child")]),
            row("2", "real child"), row("3", "[deleted]"), row("4", "wrong", "t3_abcd"),
            row("5", "[Removed by Reddit]"), row("6", "real root")]})
        items, _, _ = gl.reddit_comments("abc", limit=2, transport=wire)
        self.assertEqual([i.text for i in items], ["real child", "real root"])
        self.assertEqual(items[0].extra["depth"], 1)

    def test_facebook_comments_need_positive_target_and_nearest_parent(self):
        url = "https://www.facebook.com/demo/posts/12345/"
        def cm(i, **extra):
            return dict(id=str(i), __typename="Comment", body={"text": str(i)}, author={}, **extra)
        obj = [cm(1), {"__typename": "Story", "post_id": "99999", "comments": [cm(2)]},
               {"__typename": "Story", "post_id": "12345", "comments": [
                   cm(3), cm(3), cm(4, post_id="99999"),
                   {"__typename": "Story", "comments": [cm(5)]},
                   {"post_id": "99999", "comments": [cm(6)]}]},
               {"feedback": {"url": url + "?comment_id=7"}, "comments": [cm(7)]},
               {"post_id": "98765", "permalink_url": url, "comments": [cm(8)]},
               {"url": "https://facebook.com.evil/demo/posts/12345", "comments": [cm(9)]}]
        text = '<script type="application/json">' + json.dumps(obj) + '</script>'
        items = gl.facebook_ssr(url, action="comments", transport=lambda *_: reply(text))[0]
        self.assertEqual([i.text for i in items], ["3", "7"])

    def test_short_weibo_handle_and_excluded_site_pages(self):
        for name in ("rmrb", "newsx", "openai"):
            self.assertTrue(discovery.is_deep_platform_content_url("https://weibo.com/"+name, "weibo", "user"))
        for name in ("home", "help", "live", "login", "ajax", "page", "user", "edit", "feed"):
            self.assertFalse(discovery.is_deep_platform_content_url("https://weibo.com/"+name, "weibo", "user"))

    def test_threads_bind_replies_to_target_not_related_threads_or_quoted_posts(self):
        def post(code, parent=None):
            return {"code": code, "pk": code, "user": {"username": "demo"}, "caption": {"text": code},
                    "text_post_app_info": {"reply_to_post_id": parent}}
        data = {"media": post("12345"),
                "relatedPosts": [{"thread_items": [{"post": post("other")}, {"post": post("notmine", "other")}]}],
                "direct": [post("ok", "12345"), post("wrong", "900"), post("solo")]}
        html = '<script type="application/json" data-sjs>' + json.dumps(data) + '</script>'
        items, _, _ = gl.threads_free("https://www.threads.com/@demo/post/12345", action="comments",
                                      transport=lambda *_: reply(html))
        self.assertEqual([i.item_id for i in items], ["ok"])
        self.assertEqual(items[0].extra["parent_id"], "12345")

    def test_instagram_unbound_siblings_must_not_count_as_comments(self):
        def media(code):
            return {"code": code, "comment_count": 10, "comments_connection": {"edges": [
                {"node": {"user": {}, "text": code, "pk": code, "comment_like_count": 1}}]}}
        data = {"root": media("target"), "recommended": media("other")}
        html = '<script type="application/json" data-sjs>' + json.dumps(data) + '</script>'
        items, _, _ = gl.instagram_ssr("https://www.instagram.com/p/target/", action="comments",
                                       transport=lambda *_: reply(html))
        self.assertEqual([i.text for i in items], ["target"])

    def test_public_bili_creator_id_survives_cli_serialization(self):
        item = NormalizedItem("social", "social_free", "bilibili", "post", None, author_id="23456")
        self.assertEqual(item.to_public_dict().get("author_id"), "23456")

    def test_facebook_story_can_bind_a_single_numeric_and_opaque_permalink_pair(self):
        post, opaque = "12345", "pfbid" + "A" * 67
        def url(key):
            return "https://www.facebook.com/demo/posts/" + key + "/"
        def cm(i, alias):
            return {"__typename": "Comment", "id": str(i), "author": {},
                    "body": {"text": str(i)}, "feedback": {"url": url(alias)}}
        wrong = "pfbid" + "Z" * 67
        story = {"__typename": "Story", "post_id": post, "permalink_url": url(opaque),
                 "feedback": {"url": url(opaque), "comments": [cm(1, opaque), cm(2, wrong)]},
                 "suggestion": {"__typename": "Story", "post_id": "99", "comments": [cm(3, wrong)]}}
        data = [story, {"url": url(opaque), "comments": [cm(4, opaque)]},
                {"__typename": "Story", "post_id": post, "permalink_url": url("9999"), "comments": [cm(5, "9999")]}]
        html = '<script type="application/json">' + json.dumps(data) + '</script>'
        items = gl.facebook_ssr(url(post), action="comments", transport=lambda *_: reply(html))[0]
        self.assertEqual([i.text for i in items], ["1"])
