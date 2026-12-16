"""Required records survive failures of independent enrichment requests."""
import contextlib
import io
import json
import os
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from yichen_research.core.normalize import clean_text
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse, default_cmd_runner
from yichen_research.providers.social_free.platforms_cn import _season_preview
from yichen_research.providers.social_local_ext.adapter import SocialLocalExtProvider
from yichen_research.providers.social_official.adapter import SocialOfficialProvider
from yichen_research.providers.social_sba.adapter import SocialBatchProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider

if __package__:
    from .paid_fixture import preflight, receipt_dir
else:
    from paid_fixture import preflight, receipt_dir


def json_ok(data):
    return HttpResponse(200, "", {}, json.dumps(data).encode())


class OptionalFieldsTests(unittest.TestCase):
    def test_free_video_survives_all_optional_timeouts(self):
        def wire(method, url, *args):
            if "view/detail" in url:
                return json_ok({"code": 0, "data": {"View": {"title": "Video", "aid": 1,
                                                              "bvid": "BV1GJ411x7h7", "cid": 2}}})
            raise TimeoutError("optional data")

        router = TieredSocialProvider(free_provider=SocialFreeProvider(transport=wire), api_key="example")
        with patch.object(router.sba, "fetch") as paid:
            out = router.fetch("post", ["bilibili:BV1GJ411x7h7"], include_media=True, include_transcript=True)
        self.assertEqual((out.items[0].title, out.status), ("Video", "partial"))
        self.assertCountEqual(out.to_public_dict()["warnings"], ["media_unavailable", "transcript_unavailable"])
        paid.assert_not_called()

    def test_season_preview_page_two_and_duplicates(self):
        def wire(method, url, *args):
            n = int(parse_qs(urlparse(url).query)["page_num"][0])
            ids = ["a", "b"] if n == 1 else ["b", "c"]
            data = {"page": {"total": 17}, "seasons_list": [
                {"meta": {"season_id": n}, "archives": [{"bvid": v} for v in ids]}]}
            return json_ok({"data": {"items_lists": data}})

        self.assertEqual([r.item_id for r in _season_preview("1", "", 3, wire)], ["a", "b", "c"])
        self.assertEqual([r.item_id for r in _season_preview("1", "2", 3, wire)], ["b", "c"])

    def test_daily_without_counts(self):
        wire = Mock(side_effect=[json_ok({"title": "Daily", "body": "<p>Hello</p>"}), TimeoutError()])
        out = SocialFreeProvider(transport=wire).fetch("post", ["https://daily.zhihu.com/story/12345"])
        self.assertEqual(out.items[0].text, "Hello")
        self.assertIsNone(out.items[0].metrics["likes"])

    def test_official_profile_with_broken_playlist(self):
        channel = {"id": "UC" + "A" * 22, "snippet": {"title": "Demo"}, "statistics": {"videoCount": "2"}}
        wire = Mock(side_effect=[json_ok({"items": [channel]}), TimeoutError()])
        official = SocialOfficialProvider(youtube_api_key="fixture", transport=wire)
        router = TieredSocialProvider(free_provider=SocialFreeProvider(transport=Mock(side_effect=TimeoutError())),
                                      api_key="fixture", official_provider=official)
        with patch.object(router.sba, "fetch") as paid:
            result = router.fetch("profile", ["youtube:@demo"])
        self.assertEqual([it.item_type for it in result.items], ["profile"])
        self.assertEqual(result.status, "partial")
        self.assertIn("recent_posts_unavailable", result.to_public_dict()["warnings"])
        paid.assert_not_called()

    def test_no_charge_on_empty_result_then_official_error(self):
        free = SocialFreeProvider()
        free._search_one = free._fetch_one = Mock(return_value=([], {}, {}))
        official = SocialOfficialProvider(youtube_api_key="fixture", transport=Mock(side_effect=TimeoutError()))
        router = TieredSocialProvider(free_provider=free, api_key="fixture", official_provider=official)
        with patch.object(router, "_safe_sba_call") as paid:
            self.assertEqual(router.search(["youtube:word"]).status, "failed")
            self.assertEqual(router.fetch("profile", ["youtube:@demo"]).status, "failed")
            paid.assert_not_called()

    def test_paid_caption_warning(self):
        data = {"batch": {"status": "completed", "id": "b", "total": 1, "charged_credits": 10},
                "items": [{"id": "j1", "status": "completed", "platform": "youtube",
                           "result": {"title": "My video"}}]}
        responses = (*preflight("post", ["youtube"], 10, transcript=True), (200, data))
        wire = Mock(side_effect=[(code, {}, json.dumps(payload).encode()) for code, payload in responses])
        paid = SocialBatchProvider(api_key="fixture", transport=wire, receipt_dir=receipt_dir(self))
        result = paid.fetch("post", ["https://youtu.be/dQw4w9WgXcQ"], include_transcript=True, max_credits=3010)
        self.assertEqual(wire.call_count, 3)
        order = json.loads(wire.call_args.args[3])
        self.assertEqual(order["max_credits"], 3010)
        self.assertEqual(order["order_safety"], 1)
        self.assertEqual(result.status, "partial")
        self.assertIn("transcript_unavailable", result.coverage["warnings"])
        self.assertEqual(result.billing["charged_credits"], 10)

    def test_wrong_region_and_location_are_not_ignored(self):
        tr = Mock(side_effect=AssertionError("no request expected"))
        router = TieredSocialProvider(free_provider=SocialFreeProvider(transport=tr), api_key="fixture",
                                      official_provider=SocialOfficialProvider(youtube_api_key="fixture", transport=tr))
        for tier in ("free", "official", "auto"):
            for options in ({"region": "US"}, {"location": "Taipei"}):
                result = router.search(["youtube:word"], tier=tier, **options)
                self.assertEqual(result.errors[0]["code"], "unsupported_filter")
        tr.assert_not_called()

    def test_mixed_local_archive_error_is_only_reported_once(self):
        local = SocialLocalExtProvider(auto_enabled=True, archive_path=".", wewe_rss_base_url="http://localhost",
                                       local_fetcher=Mock(side_effect=AssertionError()))
        router = TieredSocialProvider(local_provider=local, api_key="fixture")
        with patch.object(router.free, "fetch") as fetch, patch(
            "yichen_research.providers.social_local_ext.adapter.read_archive", return_value=[]
        ):
            out = router.fetch("collection", ["invalid input", "wechat:archive/missing"])
            self.assertEqual(len(out.errors), 2)
            local.local_fetcher.assert_not_called()
            fetch.assert_not_called()

    def test_disabled_archive_never_falls_back_to_online(self):
        router = TieredSocialProvider(local_provider=SocialLocalExtProvider(disabled=True), api_key="example")
        with patch.object(router.free, "fetch") as free, patch.object(router.sba, "fetch") as paid:
            result = router.fetch("collection", ["wechat:archive"])
        self.assertEqual(result.errors[0]["code"], "local_required")
        free.assert_not_called()
        paid.assert_not_called()

    def test_legacy_wechat_public_id_without_tracking(self):
        from yichen_research.providers.social_local_ext.archive import _public_link
        base = "https://mp.weixin.qq.com/mp/appmsg/show?__biz=public&appmsgid=23&itemidx=1"
        self.assertEqual(_public_link(base + "&sign=hidden&scene=1"), base)
        self.assertIsNone(_public_link(base.replace("itemidx=1", "itemidx=X")))

    def test_subprocess_does_not_need_provider_keys(self):
        with patch.dict(os.environ, {"SOCIALBATCH_API_KEY": "fixture", "YOUTUBE_API_KEY": "fixture"},
                        clear=True), patch("subprocess.run") as run:
            default_cmd_runner(["media", "info"])
            self.assertNotIn("SOCIALBATCH_API_KEY", run.call_args.kwargs["env"])
            self.assertNotIn("YOUTUBE_API_KEY", run.call_args.kwargs["env"])

    def test_provider_restrictions_apply_before_diagnostics(self):
        from yichen_research.cli import main

        for command in (["doctor", "--live", "--provider", "social_sba", "--tier", "free"],
                        ["matrix", "--live", "--provider", "social_free"],
                        ["balance", "--tier", "free", "--provider", "SOCIAL_SBA"]):
            with contextlib.redirect_stdout(io.StringIO()), patch("yichen_research.cli.default_registry") as reg:
                self.assertEqual(main(command), 2)
                reg.assert_not_called()

    def test_only_declared_public_article_audio_sources(self):
        html = ('<div id="js_content"><p>Voice</p><mpvoice voice_encode_fileid="not-a-url"></mpvoice>'
                '<audio><source src="https://mp.weixin.qq.com/demo.mp3?a=1&amp;b=2"></audio>'
                '<audio src="https://example.org/demo.mp3"></audio></div>')
        wire = Mock(return_value=HttpResponse(200, "", {}, html.encode()))
        out = SocialFreeProvider(transport=wire).fetch("post", ["https://mp.weixin.qq.com/s/test"], include_media=True)
        extra = out.to_public_dict()["items"][0]["extra"]
        self.assertEqual(extra["embedded_audio_count"], 3)
        self.assertEqual(extra["audio_urls"], ["https://mp.weixin.qq.com/demo.mp3?a=1&b=2"])
        self.assertEqual(wire.call_count, 1)

    def test_summary_preserves_source_limits_and_batch_state(self):
        from pathlib import Path
        import tempfile
        from yichen_research.cli import main

        data = {"status": "partial", "batch_id": "known", "billing": {"settlement": "pending", "other": 3},
                "next_offset": 200, "warnings": ["indexed_links_only"], "errors": [{"message": "private"}],
                "items": [{"platform": "reddit", "item_type": "post", "title": "Example",
                           "extra": {"non_commercial_only": True, "content_scope": "indexed_links"}}]}
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(buf):
            p = Path(root) / "saved.json"
            p.write_text(json.dumps(data))
            self.assertEqual(main(["aggregate", str(p)]), 0)
        result = json.loads(buf.getvalue())
        self.assertEqual(result["source"]["billing"], {"settlement": "pending"})
        self.assertEqual(result["source"]["next_offset"], 200)
        self.assertEqual(result["source"]["error_count"], 1)
        self.assertNotIn("private", buf.getvalue())
        self.assertEqual(result["top_items"][0]["content_scope"], "indexed_links")
        self.assertTrue(result["top_items"][0]["non_commercial_only"])

    def test_preserve_cr_and_crlf_boundaries(self):
        self.assertEqual(clean_text("One\rTwo\r\nThree"), "One\nTwo\nThree")
