"""Usage restrictions survive untrusted candidate imports and subsequent public reads."""
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from yichen_research import cli
from yichen_research.core.interface import NormalizedItem
from yichen_research.providers.social_free import SocialFreeProvider
from yichen_research.providers.social_free.discovery import discover_platform_links
from yichen_research.providers.social_free.handoff import load_candidates
from yichen_research.providers.social_free.http_utils import HttpResponse

X = "https://x.com/demo/status/123"
TH = "https://www.threads.com/@demo/post/DXExample_1"
REDDIT = "https://www.reddit.com/r/demo/comments/abc/story/"


def imported(platform, rows, mode="content"):
    schema = dict(platform=platform, query="Sample", mode=mode, results=[])
    with patch("sys.stdin", StringIO(json.dumps(dict(schema, results=rows)))):
        return load_candidates("-", schema)


class CandidateUse(unittest.TestCase):
    def test_cli_saved_restricted_import_cannot_be_aggregated_for_commercial_use(self):
        for marker in ({"usage_restricted": True}, {"extra": {"reference_source": "old-index"}},
                       {"reference_home": "https://legacy.invalid/"}, {}):
            with self.subTest(marker=marker):
                wire = Mock(side_effect=AssertionError("no reads"))
                provider = SocialFreeProvider(wire)
                registry = Mock()
                registry.get.return_value = provider
                payload = dict(platform="x", query="Sample", mode="content",
                               results=[dict(url=X, title="Sample result", **marker)])
                with patch("sys.stdin", StringIO(json.dumps(payload))), redirect_stdout(StringIO()) as out, \
                        patch("yichen_research.cli.default_registry", return_value=registry):
                    rc = cli.main(["--tier", "free", "search", "--query", "x:Sample",
                                   "--read-limit", "0", "--candidates", "-"])
                self.assertEqual(rc, 0)
                wire.assert_not_called()
                saved = out.getvalue()
                self.assertEqual(len(json.loads(saved)["items"]), 1)
                self.assertNotIn("old-index", saved)
                self.assertNotIn("legacy.invalid", saved)
                with patch.object(Path, "read_text", return_value=saved), redirect_stdout(StringIO()) as report, \
                        redirect_stderr(StringIO()):
                    status = cli.main(["aggregate", "saved.json", "--commercial"])
                self.assertEqual(status, 2 if marker else 0)
                if marker:
                    self.assertNotIn("Sample result", report.getvalue())

    def test_direct_duplicates_union_restrictions_before_limit(self):
        for first, second in (("Sample", "Other"), ("Other", "Sample"), ("Sample", "Sample")):
            provider = SocialFreeProvider(Mock(side_effect=AssertionError))
            provider.candidates = [dict(url=X, title=first, non_commercial_only=True),
                                   dict(url=X.replace("x.com", "twitter.com"), title=second,
                                        usage_restricted=False, extra={"reference_source": "old"})]
            result = provider.search(["x:Sample"], read_limit=0, limit=1)
            self.assertEqual([i.title for i in result.items], ["Sample"])
            self.assertTrue(result.items[0].extra.get("usage_restricted"))
            self.assertTrue(result.items[0].extra.get("non_commercial_only"))

    def test_marked_url_only_stays_pending_until_first_party_read(self):
        urls = [TH, TH[:-1]+"2"]
        rows = [dict(url=url, extra={"reference_home": "old"}) for url in urls]
        def read(method, url, *_):
            post = dict(code=url.split("/")[-1], user=dict(username="demo"),
                        caption=dict(text="Sample evidence" if url == urls[1] else "Other"))
            html = '<script type="application/json" data-sjs>' + json.dumps(post) + '</script>'
            return HttpResponse(200, url, {}, html.encode())
        for candidates in (rows, imported("threads", rows)):
            wire = Mock(side_effect=read)
            provider = SocialFreeProvider(wire)
            provider.candidates = candidates
            self.assertFalse(provider.search(["threads:Sample"], read_limit=0).items)
            wire.assert_not_called()
            result = provider.search(["threads:Sample"], read_limit=2, limit=1)
            self.assertEqual([i.text for i in result.items], ["Sample evidence"])
            self.assertEqual([c.args[1] for c in wire.call_args_list], urls)
            self.assertTrue(result.items[0].extra.get("usage_restricted"))

    def test_preview_update_cannot_clear_imported_flags(self):
        url = "https://www.douyin.com/video/1234567890123456789"
        provider = SocialFreeProvider(Mock(side_effect=AssertionError))
        provider.candidates = imported("douyin", [dict(url=url, title="Sample link",
                                                       extra={"usage_restricted": True})])
        detail = NormalizedItem("social", "social_free", "douyin", "post", url, item_id="1234567890123456789",
                                title="Sample title", extra={"content_scope": "title", "usage_restricted": False})
        with patch.object(provider, "_fetch_one", return_value=([detail], {}, {})):
            result = provider.search(["douyin:Sample"], read_limit=1)
        self.assertEqual(result.items[0].title, "Sample title")
        self.assertTrue(result.items[0].extra["usage_restricted"])

    def test_duplicate_restrictions_remain_local_to_the_matched_resource(self):
        rows = [dict(url=X, title="Sample"), dict(url=X + "?ref=source", title="Other", usage_restricted=True),
                dict(url=X + "4", title="Sample control")]
        items, _, _ = discover_platform_links("x", "Sample", candidates=imported("x", rows))
        self.assertEqual([i.canonical_url for i in items], [X, X + "4"])
        self.assertTrue(items[0].extra["usage_restricted"])
        self.assertNotIn("usage_restricted", items[1].extra)

    def test_verified_profile_replacement_keeps_flags(self):
        url = "https://www.linkedin.com/in/sample/"
        node = {"@type": "Person", "name": "Sample", "@id": url + "#person"}
        html = '<script type="application/ld+json">' + json.dumps(node) + '</script>'
        provider = SocialFreeProvider(Mock(return_value=HttpResponse(200, url, {}, html.encode())))
        provider.candidates = imported("linkedin", [dict(url=url, title="Sample", usage_restricted=True)], "user")
        result = provider.search(["linkedin:Sample"], search_type="user", read_limit=1)
        self.assertEqual(result.items[0].extra["content_scope"], "verified_profile")
        self.assertTrue(result.items[0].extra.get("usage_restricted"))

    def test_legacy_free_reddit_is_restricted_even_without_row_platform(self):
        row = dict(url=REDDIT, title="Sample", non_commercial_only=False)
        for candidates in ([row], imported("reddit", [row])):
            items, _, _ = discover_platform_links("reddit", "Sample", candidates=candidates)
            self.assertTrue(items[0].extra.get("non_commercial_only"))
