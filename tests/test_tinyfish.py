"""Consent, per-platform URL scope, source attribution and TinyFish HTTP contract."""
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch
from urllib.parse import urlsplit, parse_qs

from yichen_research.cli import main
from yichen_research.providers.social_free import SocialFreeProvider, tinyfish
from yichen_research.providers.social_free.catalog import ALL_SOCIAL_PLATFORMS
from yichen_research.providers.social_free.http_utils import HttpResponse

POST = "https://www.reddit.com/r/space/comments/ab1234/moon/"
TEXT = "Lunar orbit measurements confirm existing observations made by telescopes on Earth over several years."
TOKEN = "fixture-tiny-key"


def reply(data, code=200):
    return HttpResponse(code, "", {}, json.dumps(data).encode())


def hit(url):
    return {"url": url, "title": "Moon orbit", "snippet": "Moon orbit candidate"}


class TinyFishTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"TINYFISH_API_KEY": TOKEN}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_authorization_and_missing_key(self):
        transport = Mock(side_effect=AssertionError)
        provider = SocialFreeProvider(transport)
        for options in (dict(no_index=True), dict(no_primary_index=True), dict(platform_only=True),
                        dict(commercial=True), dict(cache_hours=12), dict(within=["post:" + POST])):
            with self.assertRaises(ValueError):
                provider.search(["reddit:Moon"], free_source="tinyfish", accept_tinyfish_charges=True, **options)
        with self.assertRaises(ValueError):
            provider.fetch("post", [POST], free_source="tinyfish", accept_tinyfish_charges=True)
        with patch.dict(os.environ, {}, clear=True):
            out = provider.search(["reddit:Moon"], free_source="tinyfish", accept_tinyfish_charges=True)
            self.assertEqual(out.errors[0]["code"], "missing_credentials")
        transport.assert_not_called()

    def test_cli_permission_conflicts(self):
        for opts in (["--commercial"], ["--platform-only"], ["--no-index"], ["--no-primary-index"],
                     ["--allow-source", "anysearch"], ["--search-type", "user"]):
            with self.subTest(opts=opts), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--tier", "free", "search", "--query", "reddit:Moon",
                                       "--free-source", "tinyfish", "--accept-tinyfish-charges", *opts]), 2)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--tier", "free", "search", "--query", "reddit:Moon",
                                   "--allow-source", "tinyfish-fetch"]), 2)
            self.assertEqual(main(["--tier", "sba", "search", "--query", "reddit:Moon",
                                   "--free-source", "tinyfish", "--accept-tinyfish-charges"]), 2)

    def test_bound_to_supported_platform_posts(self):
        self.assertEqual(set(tinyfish._DOMAINS), set(ALL_SOCIAL_PLATFORMS))
        for platform in ALL_SOCIAL_PLATFORMS:
            transport = Mock(return_value=reply({"results": []}))
            SocialFreeProvider(transport).search([platform + ":Moon"], free_source="tinyfish", accept_tinyfish_charges=True)
            transport.assert_called_once()
            method, url, headers, body, timeout, redirects = transport.call_args.args
            params = parse_qs(urlsplit(url).query)
            self.assertEqual((method, url.split("?")[0], headers["X-API-Key"], body, redirects),
                             ("GET", tinyfish._SEARCH, TOKEN, None, False))
            self.assertEqual(params["include_domains"], [tinyfish._DOMAINS[platform]])
            self.assertIn("site:", params["query"][0])
            self.assertNotIn(TOKEN, url)

    def test_no_arbitrary_query_or_external_url(self):
        wire = Mock(side_effect=AssertionError)
        for text in ("site:invalid.test", "https://invalid.test", "password=test", "site%3Aoutside.test"):
            self.assertFalse(SocialFreeProvider(wire).search(["reddit:" + text], free_source="tinyfish", accept_tinyfish_charges=True).items)
        wire.assert_not_called()
        for bad in ("https://other.reddit.com/comments/abc", "https://www.reddit.com/login",
                    "https://www.reddit.com@invalid.test/comments/abc", POST + "?token=private",
                    POST + "%252e%252e", POST.replace(".com/", ".com.invalid/"),
                    "https://x.com/user/status/1234", "http://localhost/comments/abc"):
            self.assertFalse(tinyfish._candidate(bad, "reddit"), bad)

    def test_search_alone_or_read_limit_zero_cannot_fetch(self):
        for opts in ({}, dict(allow_sources=["tinyfish-fetch"], read_limit=0)):
            transport = Mock(return_value=reply({"results": [hit(POST)]}))
            out = SocialFreeProvider(transport).search(["reddit:Moon"], free_source="tinyfish", accept_tinyfish_charges=True, **opts)
            transport.assert_called_once()
            self.assertEqual(out.items[0].extra["content_scope"], "snippet")
            self.assertEqual(out.status, "partial")
            self.assertEqual(out.billing["charged_credits"], 0)
            self.assertNotIn(TOKEN, str(out.to_public_dict()))

    def read(self, pages, errors=None):
        wire = Mock(side_effect=[reply({"results": [hit("https://wrong.test/posts/42"),
                    hit(POST), hit(POST + "?utm_source=test"), hit(POST.replace("ab1234", "cd5678"))]}),
                                reply({"results": pages, "errors": errors or []})])
        out = SocialFreeProvider(wire).search(["reddit:Moon"], free_source="tinyfish", accept_tinyfish_charges=True,
                allow_sources=["tinyfish-fetch"], read_limit=1, explain=True)
        self.assertEqual(wire.call_count, 2)
        method, url, headers, payload, _, redirect = wire.call_args.args
        self.assertEqual((method, url, headers["X-API-Key"], redirect), ("POST", tinyfish._FETCH, TOKEN, False))
        self.assertEqual(json.loads(payload)["urls"], [POST])
        self.assertNotIn(TOKEN, payload.decode())
        self.assertEqual(len(out.items), 2)
        return out

    def test_bounded_extraction_restrictions_preserved(self):
        result = self.read([dict(url=POST, final_url=POST, text=TEXT)])
        item = result.items[0]
        self.assertEqual(item.extra["content_scope"], "extracted_text")
        self.assertTrue(item.extra["usage_restricted"] and item.extra["non_commercial_only"])
        self.assertEqual(item.extra["public_source"], "tinyfish-fetch")
        self.assertEqual(item.text, TEXT)
        self.assertIsNone(item.transcript)
        self.assertEqual(result.items[1].extra["public_source"], "tinyfish")
        self.assertEqual(result.status, "partial")

    def test_identity_and_navigation_only_responses(self):
        url = "https://www.linkedin.com/posts/openai_news-activity-1234567890123456789"
        for redirect in (url.replace("www.", "uk."), url + "/"):
            self.assertTrue(tinyfish._same_page(url, redirect))
        for redirect in (url + "1", url + "?token=no", url.replace("www.", "unrelated."),
                         url.replace(".com/", ".com.invalid/"), "https://www.linkedin.com/login"):
            self.assertFalse(tinyfish._same_page(url, redirect))
        self.assertIsNone(tinyfish._excerpt(dict(text="Terms Privacy More About Press Copyright "
                                 "Creators Advertise Developers How YouTube works"), url, "A"))
        self.assertEqual(tinyfish._excerpt(dict(text=TEXT + "\nMore relevant posts\n" + TEXT), url, "A"), TEXT)

    def test_failed_fetch_keeps_snippet(self):
        valid = dict(url=POST, text=TEXT)
        for pages, errors in (([valid, valid], []), ([valid], [{"url": POST, "error": "blocked"}]),
                              ([dict(valid, final_url=POST.replace("ab1234", "cd5678"))], []),
                              ([dict(valid, final_url="https://invalid.test/")], []),
                              ([dict(valid, text="Please sign in to continue " + TEXT)], []),
                              ([dict(valid, text="Terms\nPrivacy\nAbout\nCopyright\nCreators\nAdvertise\n"
                                                "Developers\nPolicy & Safety\nHow YouTube works")], [])):
            with self.subTest(pages=pages):
                result = self.read(pages, errors)
                self.assertEqual(result.items[0].extra["content_scope"], "snippet")
                self.assertIn("body_unavailable", result.coverage["warnings"])

    def test_errors_redirects_throttling_and_secret_reflection(self):
        for code in (301, 302, 307, 401, 402, 429, 500, 200):
            wire = Mock(return_value=reply({"results": [dict(hit(POST), title=TOKEN)], "error": TOKEN}, code))
            provider = SocialFreeProvider(wire)
            out = provider.search(["reddit:Moon"], free_source="tinyfish", accept_tinyfish_charges=True)
            self.assertFalse(out.items)
            self.assertNotIn(TOKEN, str(out.to_public_dict()))
            if code in (429, 402):
                provider.search(["reddit:Moon"], free_source="tinyfish", accept_tinyfish_charges=True)
            wire.assert_called_once()


class TinyFishQualityTest(unittest.TestCase):
    """Replays of reduced public failures. No live calls, personal tokens or tracking parameters."""
    @classmethod
    def setUpClass(cls):
        from pathlib import Path
        cls.samples = json.loads((Path(__file__).parent / "golden/tinyfish.json").read_text(encoding="utf8"))

    def run_query(self, platform, term, url, title, snippet, page):
        wire = Mock(side_effect=[reply({"results": [dict(url=url, title=title, snippet=snippet)]}),
                                 reply({"results": [dict(url=url, text=page)], "errors": []})])
        with patch.dict(os.environ, {"TINYFISH_API_KEY": TOKEN}, clear=True):
            result = SocialFreeProvider(wire).search([platform + ":" + term], free_source="tinyfish", accept_tinyfish_charges=True,
                         allow_sources=["tinyfish-fetch"], read_limit=1, explain=True)
        self.assertEqual(result.billing["charged_credits"], 0)
        return result, wire

    def test_status_is_never_post_content(self):
        status = self.samples["kuaishou"]
        for response in (status, "```json\n" + status + "\n```", '[' + status + ']', "  > " + status,
                         '{"message":"DeepSeek ' + TEXT + '"}', "Law Enforcement Guidelines\n" + status):
            with self.subTest(response=response):
                r, wire = self.run_query("kuaishou", "DeepSeek", "https://www.kuaishou.com/short-video/3xyziwesje8e9jg",
                                         "DeepSeek", "DeepSeek 模型测试", response)
                self.assertEqual(wire.call_count, 2)
                self.assertEqual(r.items[0].text, "DeepSeek 模型测试")
                self.assertEqual(r.items[0].extra["public_source"], "tinyfish")
                self.assertIn("body_unavailable", r.coverage["warnings"])

    def test_unrelated_search_is_not_sent_for_reading(self):
        url = "https://channels.weixin.qq.com/finder-preview/pages/sph?id=sample1"
        for title in ("视频号", "https://example.test/旅行"):
            r, wire = self.run_query("wechat_channels", "旅行", url, title, "No information is available for this page.",
                                     self.samples["unrelated"])
            self.assertEqual(wire.call_count, 1)
            self.assertFalse(r.items)
            self.assertEqual(r.errors[0]["code"], "empty_result")

    def test_unrelated_page_cannot_replace_a_matching_title_or_snippet(self):
        for title, snippet in (("央视新闻", "今日播报"), ("视频号", "央视新闻今日播报")):
            r, wire = self.run_query("wechat_channels", "央视新闻",
                    "https://channels.weixin.qq.com/finder-preview/pages/sph?id=sample1",
                    title, snippet, self.samples["unrelated"])
            self.assertEqual(wire.call_count, 2)
            self.assertEqual(r.items[0].text, snippet)
            self.assertEqual(r.items[0].extra["content_scope"], "snippet")
            self.assertEqual(r.items[0].extra["query_match"], "literal")

    def test_allow_only_identical_post_on_known_www_variants(self):
        for url in self.samples["redirects"] + ["https://facebook.com/watch?v=123456789012345"]:
            alias = url.replace("https://", "https://www.")
            self.assertTrue(tinyfish._same_page(url, alias))
            self.assertTrue(tinyfish._same_page(alias, url))
            if "?" not in url:
                self.assertTrue(tinyfish._same_page(url, alias + "/"))
            for bad in (alias + "1", alias + "#else", alias + "?t=1", alias + "//",
                        alias.replace("www.", "user@www."), alias.replace("https:", "http:"),
                        alias.replace("www.", "m."), alias.replace(".com/", ".com:443/"),
                        alias.replace(".com/", ".com.invalid/"), alias.replace(".com/", ".com/login/"),
                        "https://[", "https://www.facebook.com/login", "https://www.instagram.com/reel/other"):
                self.assertFalse(tinyfish._same_page(url, bad), bad)
        self.assertFalse(tinyfish._same_page("https://evil.test/post", "https://www.evil.test/post"))

    def test_matching_page_replaces_snippet_and_removes_navigation(self):
        body = "咖啡的冲泡方法取决于烘焙、研磨度和水温，浅烘时可以提高温度，调整萃取时间，重复对比风味变化，记录每次冲煮时实际使用的参数。"
        r, _ = self.run_query("xiaohongshu", "咖啡", "https://www.rednote.com/discovery/item/6aeb07d600000000030058d8",
                              "咖啡", "咖啡笔记", "Law Enforcement Guidelines\n" + body)
        self.assertEqual(r.items[0].text, body)
        self.assertEqual(r.items[0].extra["content_scope"], "extracted_text")

    def test_repeated_caption_stops_before_comment_section(self):
        a = "DeepSeek publishes an example of low precision model inference and long context testing."
        b = "The reproducible summary reports the settings, hardware, and model size."
        response = "\n".join([a, b, a, b, "A completely unrelated reader comment about the environment should stay out."])
        self.assertEqual(tinyfish._excerpt(dict(text=response), POST, "DeepSeek"), a + "\n" + b)

    def test_single_generic_word_is_not_corroboration(self):
        r, _ = self.run_query("reddit", "Moon", POST, "Moon science report New York",
                              "New York report published", "This report covers how to roll out a cooking competition for high school students.")
        self.assertEqual(r.items[0].extra["content_scope"], "snippet")

    def test_explicit_posts_alias_uses_same_scoped_query(self):
        with patch.dict(os.environ, {"TINYFISH_API_KEY": TOKEN}, clear=True):
            for platform in ALL_SOCIAL_PLATFORMS:
                wire = Mock(return_value=reply({"results": []}))
                provider = SocialFreeProvider(wire)
                for mode in ("content", "posts"):
                    provider.search([platform + ":Moon"], free_source="tinyfish", accept_tinyfish_charges=True, search_type=mode)
                self.assertEqual(wire.call_count, 2, platform)
                self.assertEqual(wire.call_args_list[0].args[1], wire.call_args_list[1].args[1])

    def test_error_page_with_one_matching_word_is_not_a_capture(self):
        url = self.samples["redirects"][-1]
        body = "Please contact your administrator with the error code: 0.00000000.1111111111.d0adbeef"
        self.assertIsNone(tinyfish._excerpt(dict(text=body), url, "NASA"))

    def test_instagram_interface_text_not_caption(self):
        body = "Never miss a post from nasa\nSorry, we're having trouble playing this video.\n" + TEXT
        body += "\nMore posts from nasa\nThis is not the requested post and belongs to a recommendation."
        self.assertEqual(tinyfish._excerpt(dict(text=body), self.samples["redirects"][2], "NASA"), TEXT)

    def test_tiktok_recommendations_do_not_extend_caption(self):
        caption = "Special delivery: the Moon. Building a Moon Base takes a steady supply of science instruments."
        page = caption + "\nSee U.S. election results from The Associated Press\n" + TEXT
        r, _ = self.run_query("tiktok", "Moon", self.samples["redirects"][-1],
                              "Special delivery: the Moon", caption, page)
        self.assertEqual(r.items[0].text, caption)
        self.assertEqual(r.items[0].extra["content_scope"], "extracted_text")
