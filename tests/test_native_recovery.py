"""Exercise the real free-tier policy with offline HTTP and command doubles."""
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from yichen_research.providers.social_free import platforms_global
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse


VIDEO = "https://youtu.be/dQw4w9WgXcQ"
WATCH = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
POST = "https://www.reddit.com/r/example/comments/1abcdef/title/"


class NativeRecovery(unittest.TestCase):
    def setUp(self):
        self.preview = HttpResponse(200, "", {}, b'{"title":"Platform preview"}')
        self.missing = HttpResponse(403, "", {}, b"")
        self.wire = Mock(side_effect=lambda method, url, *_: (
            self.preview if urlsplit(url).path == "/oembed" else self.missing))
        self.runner = Mock(return_value=(1, "", ""))
        self.provider = SocialFreeProvider(self.wire, self.runner)

    def urls(self):
        return [urlsplit(call.args[1]) for call in self.wire.call_args_list]

    def check_preview(self, result, canonical, helper):
        self.assertEqual(result.status, "partial", result.errors)
        self.assertFalse(result.errors)
        self.assertEqual([row.title for row in result.items], ["Platform preview"])
        row = result.items[0]
        self.assertEqual(row.canonical_url, canonical)
        self.assertEqual(parse_qs(self.urls()[-1].query)["url"], [canonical])
        self.assertEqual(row.extra["content_scope"], "snippet")
        self.assertEqual(row.extra["public_source"], "direct")
        self.assertNotIn("source_chain", row.extra)
        self.assertIn("metadata_only", result.coverage["warnings"])
        self.assertIn("source_disabled:" + helper, result.coverage["warnings"])
        self.runner.assert_not_called()

    def test_youtube_skips_command_before_native_preview(self):
        for mode in ("platform_only", "commercial"):
            with self.subTest(mode=mode), patch.object(platforms_global, "run_ytdlp_json",
                                                       wraps=platforms_global.run_ytdlp_json) as helper:
                self.wire.reset_mock()
                result = self.provider.fetch("post", [VIDEO], **{mode: True})
                self.assertEqual([(p.hostname, p.path) for p in self.urls()],
                                 [("www.youtube.com", "/watch"), ("www.youtube.com", "/oembed")])
                helper.assert_not_called()
                self.check_preview(result, WATCH, "ytdlp")

    def test_reddit_native_preview_is_still_noncommercial(self):
        self.provider.platform_only = True
        for target, canonical in ((POST, POST), ("reddit:1abcdef", "https://www.reddit.com/comments/1abcdef/")):
            with self.subTest(target=target):
                self.wire.reset_mock()
                result = self.provider.fetch("post", [target])
                self.assertEqual([(p.hostname, p.path) for p in self.urls()], [("www.reddit.com", "/oembed")])
                self.check_preview(result, canonical, "arctic")
                self.assertIs(result.items[0].extra["non_commercial_only"], True)

    def test_native_failure_preserves_restriction_evidence(self):
        for target, name in ((VIDEO, "ytdlp"), (POST, "arctic")):
            for preview in (self.missing, HttpResponse(200, "", {}, b"{}")):
                with self.subTest(target=target, status=preview.status):
                    self.preview = preview
                    self.wire.reset_mock()
                    result = self.provider.fetch("post", [target], platform_only=True, explain=True)
                    self.assertIn("/oembed", [p.path for p in self.urls()])
                    self.assertFalse(result.items)
                    self.assertEqual(result.errors[0]["code"], "source_restricted")
                    self.assertIn("source_disabled:" + name, result.coverage["warnings"])
        self.runner.assert_not_called()

    def test_commercial_reddit_never_tries_even_native_preview(self):
        result = self.provider.fetch("post", [POST, "reddit:1abcdef"], commercial=True)
        self.assertEqual([e["code"] for e in result.errors], ["source_restricted"] * 2)
        self.assertFalse(result.items)
        self.wire.assert_not_called()
        self.runner.assert_not_called()

    def test_watch_limits_still_stop_before_oembed(self):
        self.missing = HttpResponse(429, "", {}, b"")
        result = self.provider.fetch("post", [VIDEO], platform_only=True)
        self.assertEqual(result.errors[0]["code"], "public_read_limited")
        self.assertEqual([p.path for p in self.urls()], ["/watch"])
        self.runner.assert_not_called()

    def test_ordinary_mode_keeps_preferred_sources_and_identity_check(self):
        self.runner.return_value = (0, '{"id":"dQw4w9WgXcQ","title":"Local"}', "")
        self.wire.side_effect = [self.missing, HttpResponse(200, "", {}, b'{"data":[{"id":"wrong"}]}')]
        result = self.provider.fetch("post", [VIDEO, POST])
        self.assertEqual([r.title for r in result.items], ["Local"])
        self.assertEqual(result.errors[0]["code"], "public_identity_mismatch")
        self.assertEqual([p.hostname for p in self.urls()], ["www.youtube.com", "arctic-shift.photon-reddit.com"])
        self.assertEqual(self.runner.call_count, 1)
