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
                provider.search(["reddit:Moon"], free_source="tinyfish", **options)
        with self.assertRaises(ValueError):
            provider.fetch("post", [POST], free_source="tinyfish")
        with patch.dict(os.environ, {}, clear=True):
            out = provider.search(["reddit:Moon"], free_source="tinyfish")
            self.assertEqual(out.errors[0]["code"], "missing_credentials")
        transport.assert_not_called()

    def test_cli_permission_conflicts(self):
        for opts in (["--commercial"], ["--platform-only"], ["--no-index"], ["--no-primary-index"],
                     ["--allow-source", "anysearch"], ["--search-type", "user"]):
            with self.subTest(opts=opts), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--tier", "free", "search", "--query", "reddit:Moon",
                                       "--free-source", "tinyfish", *opts]), 2)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--tier", "free", "search", "--query", "reddit:Moon",
                                   "--allow-source", "tinyfish-fetch"]), 2)
            self.assertEqual(main(["--tier", "sba", "search", "--query", "reddit:Moon",
                                   "--free-source", "tinyfish"]), 2)

    def test_bound_to_supported_platform_posts(self):
        self.assertEqual(set(tinyfish._DOMAINS), set(ALL_SOCIAL_PLATFORMS))
        for platform in ALL_SOCIAL_PLATFORMS:
            transport = Mock(return_value=reply({"results": []}))
            SocialFreeProvider(transport).search([platform + ":Moon"], free_source="tinyfish")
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
            self.assertFalse(SocialFreeProvider(wire).search(["reddit:" + text], free_source="tinyfish").items)
        wire.assert_not_called()
        for bad in ("https://other.reddit.com/comments/abc", "https://www.reddit.com/login",
                    "https://www.reddit.com@invalid.test/comments/abc", POST + "?token=private",
                    POST + "%252e%252e", POST.replace(".com/", ".com.invalid/"),
                    "https://x.com/user/status/1234", "http://localhost/comments/abc"):
            self.assertFalse(tinyfish._candidate(bad, "reddit"), bad)

    def test_search_alone_or_read_limit_zero_cannot_fetch(self):
        for opts in ({}, dict(allow_sources=["tinyfish-fetch"], read_limit=0)):
            transport = Mock(return_value=reply({"results": [hit(POST)]}))
            out = SocialFreeProvider(transport).search(["reddit:Moon"], free_source="tinyfish", **opts)
            transport.assert_called_once()
            self.assertEqual(out.items[0].extra["content_scope"], "snippet")
            self.assertEqual(out.status, "partial")
            self.assertEqual(out.billing["charged_credits"], 0)
            self.assertNotIn(TOKEN, str(out.to_public_dict()))

    def read(self, pages, errors=None):
        wire = Mock(side_effect=[reply({"results": [hit("https://wrong.test/posts/42"),
                    hit(POST), hit(POST + "?utm_source=test"), hit(POST.replace("ab1234", "cd5678"))]}),
                                reply({"results": pages, "errors": errors or []})])
        out = SocialFreeProvider(wire).search(["reddit:Moon"], free_source="tinyfish",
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
            out = provider.search(["reddit:Moon"], free_source="tinyfish")
            self.assertFalse(out.items)
            self.assertNotIn(TOKEN, str(out.to_public_dict()))
            if code in (429, 402):
                provider.search(["reddit:Moon"], free_source="tinyfish")
            wire.assert_called_once()
