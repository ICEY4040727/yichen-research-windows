"""Offline request traces for removed providers and the surviving free routes."""
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock
from urllib.parse import urlsplit

from yichen_research.providers.social_free import SocialFreeProvider, meta_posts, platforms_global as public
from yichen_research.providers.social_free.discovery import MirrorHealthPool, PublicSourceError
from yichen_research.providers.social_free.hot import fetch_hot
from yichen_research.providers.social_free.http_utils import HttpResponse


def reply(data="", status=200, url=""):
    content = data if isinstance(data, str) else json.dumps(data)
    return HttpResponse(status, url, {}, content.encode())


def hosts(wire):
    return [urlsplit(call.args[1]).hostname for call in wire.call_args_list]


class RetiredTools(unittest.TestCase):
    def test_removed_options_fail_during_parsing(self):
        import io
        from contextlib import redirect_stderr
        from yichen_research.cli import build_parser
        from yichen_research.providers.social_free.source_policy import catalog
        parser = build_parser()
        self.assertEqual(catalog()["optional_cli"], ["yt-dlp"])
        for option in (["--browser-read"], ["--allow-monid"], ["--free-source", "ego"],
                       ["--free-source", "monid"]):
            with self.subTest(option=option), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                parser.parse_args(["--tier", "free", "search", "--query", "youtube:example", *option])
            self.assertEqual(error.exception.code, 2)

    def test_removed_sources_cannot_trigger_fallback(self):
        transport, runner = Mock(side_effect=AssertionError), Mock(side_effect=AssertionError)
        provider = SocialFreeProvider(transport, runner)
        for source in ("ego", "monid"):
            for result in (provider.search(["youtube:example"], free_source=source),
                           provider.fetch("hot", ["bilibili"], free_source=source)):
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.errors[0]["code"], "unsupported_filter")
                self.assertEqual(result.billing["charged_credits"], 0)
        for options in (dict(allow_monid=True), dict(browser_read=True)):
            with self.subTest(options=options):
                with self.assertRaises(ValueError):
                    provider.search(["youtube:example"], **options)
                with self.assertRaises(ValueError):
                    provider.fetch("hot", ["bilibili"], **options)
        transport.assert_not_called()
        runner.assert_not_called()

    def test_saved_reddit_receipts_keep_restrictions(self):
        from yichen_research.core.provenance import restrictions
        for source in ("monid", "monid-sft", "social_free"):
            self.assertTrue(restrictions(dict(platform="reddit", public_source=source))["non_commercial_only"])

    def test_access_challenges_still_distinct_from_discussion(self):
        from yichen_research.core.interface import access_prompt
        for text in ("今天给大家讲一讲机场的安全检查流程", "今天讲解密码学中身份验证的几种常用方式"):
            self.assertFalse(access_prompt(text))
        for gate in ("请完成安全验证", "請通過身 份 驗 證", "请验证身份后继续观看", "请先进行安全检查"):
            self.assertTrue(access_prompt("普通评论。" * 240 + gate))


class PostRoutes(unittest.TestCase):
    def test_watch_page_uses_only_native_counts(self):
        for likes, expected in [(None, None), (0, 0), ("1.2K", 1200)]:
            with self.subTest(likes=likes):
                details = dict(videoId="abcdefghijk", title="Demo", viewCount="123", commentCount="0", lengthSeconds="90")
                if likes is not None:
                    details["likeCount"] = likes
                player = json.dumps({"videoDetails": details})
                watch = reply("<script>var ytInitialPlayerResponse = " + player + ";</script>")
                wire = Mock(side_effect=[watch, reply({"likes": 900, "dislikes": 99})])
                rows, _, _ = public.youtube_post("abcdefghijk", transport=wire, cmd_runner=Mock(side_effect=AssertionError))
                self.assertEqual(hosts(wire), ["www.youtube.com"])
                item = rows[0]
                self.assertEqual((item.metrics["views"], item.metrics["likes"]), (123, expected))
                self.assertEqual(item.metrics["comments"], 0)
                self.assertEqual("metrics.likes" in item.missing_fields, likes is None)
                self.assertEqual(bool(item.approx_metrics.get("likes")), likes == "1.2K")
                self.assertEqual(item.extra["length_seconds"], "90")
                self.assertNotIn("estimated_dislikes", item.extra)

    def test_youtube_captions_and_heatmap_stay_on_native_path(self):
        player = json.dumps({"videoDetails": {"videoId": "abcdefghijk", "title": "Demo"}})
        markers = json.dumps({"heatMarkerRenderer": {"timeRangeStartMillis": 10000,
                              "markerDurationMillis": 1000, "heatMarkerIntensityScoreNormalized": 0.95}})
        watch = reply('<script>"INNERTUBE_API_KEY":"fixture";var ytInitialPlayerResponse = ' + player
                      + ';var ytInitialData = ' + markers + ';</script>')
        track = {"languageCode": "en", "baseUrl": "https://www.youtube.com/api/timedtext?v=abcdefghijk"}
        tracks = reply({"captions": {"playerCaptionsTracklistRenderer": {"captionTracks": [track]}}})
        captions = reply({"events": [{"segs": [{"utf8": "Hello"}]}]})
        wire = Mock(side_effect=[watch, tracks, captions])
        items, _, _ = public.youtube_post("abcdefghijk", transport=wire, include_transcript=True,
                                          cmd_runner=Mock(side_effect=AssertionError))
        self.assertEqual(hosts(wire), ["www.youtube.com"] * 3)
        self.assertEqual(items[0].transcript, "Hello")
        self.assertEqual(items[0].extra["most_replayed_peaks"][0]["start_sec"], 10)

    def test_watch_unavailable_still_uses_local_metadata(self):
        runner = Mock(return_value=(0, json.dumps(dict(id="abcdefghijk", title="Demo", like_count=0)), ""))
        wire = Mock(return_value=reply(status=503))
        items, _, meta = public.youtube_post("abcdefghijk", transport=wire, cmd_runner=runner)
        self.assertEqual((meta["backend"], items[0].metrics["likes"]), ("youtube_ytdlp", 0))
        self.assertEqual(hosts(wire), ["www.youtube.com"])

    def test_x_stops_after_unavailable_embed(self):
        for fx in (reply({}), reply(status=503)):
            wire = Mock(side_effect=[fx, reply(status=403), reply({
                "tweetURL": "https://x.com/alice/status/123", "user_screen_name": "alice", "text": "extra copy"})])
            with self.assertRaises(PublicSourceError):
                public.x_post("https://x.com/alice/status/123", transport=wire)
            self.assertEqual(hosts(wire), ["api.fxtwitter.com", "publish.x.com"])

    def test_x_temporary_outage_preserves_secondary_fx_but_respects_access_gates(self):
        url = "https://x.com/alice/status/123"
        secondary = reply(dict(code=200, tweet=dict(id="123", url=url, text="Verified post",
                                                    author=dict(screen_name="alice"))))
        for status, embed, recover in [(503, 503, True), (403, 503, False), (503, 403, False)]:
            with self.subTest(status=status, embed=embed):
                wire = Mock(side_effect=[reply(status=status), reply(status=embed), secondary])
                result = SocialFreeProvider(wire).fetch("post", [url])
                self.assertEqual([item.text for item in result.items], ["Verified post"] if recover else [])
                self.assertEqual(hosts(wire), ["api.fxtwitter.com", "publish.x.com"]
                                 + (["api.fxtwitter.com"] if recover else []))

    def test_x_embed_remains_an_excerpt(self):
        url = "https://x.com/alice/status/123"
        wire = Mock(side_effect=[reply(status=503), reply({"url": url, "html": "<p>Excerpt</p>"})])
        rows, _, meta = public.x_post(url, transport=wire)
        self.assertEqual(hosts(wire), ["api.fxtwitter.com", "publish.x.com"])
        self.assertEqual((rows[0].text, rows[0].extra["content_scope"]), ("Excerpt", "snippet"))
        self.assertIn("metadata_only", meta["warnings"])

    def test_rss_rate_limit_never_spills_into_another_instance(self):
        pool = MirrorHealthPool(clock=lambda: 1)
        wire = Mock(return_value=reply(status=429))
        for _ in range(2):
            with self.assertRaises(PublicSourceError) as err:
                public.x_search_nitter_rss("topic", transport=wire, mirror_pool=pool)
            self.assertEqual(err.exception.code, "public_search_limited")
        self.assertEqual(hosts(wire), ["nitter.mie.foundation"])

    def test_rss_outage_preserves_media_and_index_fallbacks(self):
        wire = Mock(side_effect=[reply(status=429), reply(status=503), reply({"code": 0, "data": {"results": []}})])
        result = SocialFreeProvider(wire).search(["x:demo"], limit=1, explain=True, allow_sources=("nitter", "anysearch"))
        self.assertEqual(hosts(wire), ["nitter.mie.foundation", "api.fxtwitter.com", "api.anysearch.com"])
        self.assertEqual(result.errors[0]["code"], "public_search_limited")

    def test_rss_ignores_links_from_removed_instance(self):
        rss = "<rss><channel>" + "".join(
            f"<item><link>{link}</link><description>Topic</description></item>" for link in
            ("https://nitter.mizuki.st/b/status/222", "/a/status/123#m")) + "</channel></rss>"
        wire = Mock(return_value=reply(rss))
        items, _, _ = public.x_search_nitter_rss("topic", transport=wire, mirror_pool=MirrorHealthPool())
        self.assertEqual([item.canonical_url for item in items], ["https://x.com/a/status/123"])
        self.assertEqual(hosts(wire), ["nitter.mie.foundation"])

    def test_threads_supplied_link_still_checks_body_without_story_search(self):
        url = "https://www.threads.com/@author/post/DXExample_1"
        post = dict(code="DXExample_1", user=dict(username="author"), caption=dict(text="Sample article"))
        wire = Mock(return_value=reply('<script type="application/json" data-sjs>' + json.dumps(post)
                                       + '</script>', url=url))
        items, _, _ = meta_posts.supplied_post("threads", url, "Sample", wire)
        self.assertEqual([item.text for item in items], ["Sample article"])
        self.assertEqual(hosts(wire), ["www.threads.com"])
        self.assertFalse(hasattr(meta_posts, "threads_references"))

    def test_threads_index_outage_does_not_forward_query_to_another_index(self):
        wire = Mock(return_value=reply(status=429))
        result = SocialFreeProvider(wire).search(["threads:Sample"], read_limit=2, explain=True, allow_sources=("anysearch",))
        self.assertEqual(hosts(wire), ["api.anysearch.com"])
        self.assertFalse(result.items)


class ChartRoutes(unittest.TestCase):
    def test_specialized_boards_stop_when_primary_fails(self):
        for platform, board, host in (("wechat", "all", "qnmlgb.tech"), ("weibo", "social", "s.weibo.com"),
                                      ("weibo", "news", "s.weibo.com"), ("weibo", "socialevent", "s.weibo.com")):
            with self.subTest(platform=platform, board=board):
                wire = Mock(return_value=reply(status=403))
                result = fetch_hot(platform, board=board, transport=wire)
                self.assertEqual(result.status, "failed")
                self.assertEqual(hosts(wire), [host])

    def test_douyin_from_native_to_newsnow_then_uapi(self):
        stamp = datetime.now(timezone.utc).isoformat()
        row = dict(title="Topic", url="https://www.douyin.com/search/Topic", index=1)
        for found in (True, False):
            wire = Mock(side_effect=[reply(status=503), reply(status=503), reply({"items": [row] if found else []}),
                                     reply({"type": "douyin", "update_time": stamp, "list": [row]})])
            steps = []
            result = fetch_hot("douyin", transport=wire, attempts=steps)
            self.assertEqual(hosts(wire), ["www.douyin.com", "www.iesdouyin.com", "newsnow.busiyi.world"]
                             + ([] if found else ["uapis.cn"]))
            self.assertEqual([step["route"] for step in steps], ["hot", "chart_light", "chart_newsnow"]
                             + ([] if found else ["uapi"]))
            self.assertEqual([item.title for item in result.items], ["Topic"])
            self.assertEqual(result.status, "completed" if found else "partial")

    def test_douyin_exhaustion_and_explicit_retired_source(self):
        wire = Mock(return_value=reply(status=503))
        self.assertEqual(fetch_hot("douyin", transport=wire).status, "failed")
        self.assertEqual(hosts(wire), ["www.douyin.com", "www.iesdouyin.com", "newsnow.busiyi.world", "uapis.cn"])
        wire.reset_mock()
        result = fetch_hot("douyin", free_source="xxapi", transport=wire)
        self.assertEqual(result.errors[0]["code"], "unsupported_filter")
        wire.assert_not_called()

    def test_x_global_links_are_separate_from_trends24(self):
        wire = Mock(side_effect=[reply(status=503), reply('<a class="trend-link">Topic</a>')])
        result = fetch_hot("x", transport=wire)
        self.assertEqual(hosts(wire), ["api.fxtwitter.com", "trends24.in"])
        self.assertEqual([item.title for item in result.items], ["Topic"])
        wire = Mock(return_value=reply('<a href="/trend/Topic/">Topic</a>'))
        result = fetch_hot("x", board="global-links", transport=wire)
        self.assertEqual(hosts(wire), ["getdaytrends.com"])
        self.assertEqual(result.items[0].extra["content_scope"], "trend_link")
        self.assertEqual(result.status, "partial")
