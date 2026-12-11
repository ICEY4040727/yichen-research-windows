"""Comprehensive 100% offline unit tests for Tier-1 social_free, Tier-2 social_official,
TieredSocialProvider cost-saving ladder, and upgraded CLI commands."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from typing import Any, Callable, Dict, List, Optional, Tuple

from yichen_research.cli import build_parser, main as cli_main
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.catalog import (
    ALL_SOCIAL_PLATFORMS,
    CN_PLATFORMS,
    GLOBAL_PLATFORMS,
    PLATFORM_TIER_COVERAGE,
    detect_platform_from_url,
    normalize_platform,
    parse_target_with_platform,
)
from yichen_research.providers.social_free.discovery import (
    MirrorHealthPool,
    PlatformPacer,
    discover_platform_links,
    is_deep_platform_content_url,
)
from yichen_research.providers.social_free.hot import HOT_SUPPORTED_PLATFORMS, fetch_hot
from yichen_research.providers.social_free.http_utils import HttpResponse, validate_public_url
from yichen_research.providers.social_free.platforms_cn import weibo_bid_to_mid
from yichen_research.providers.social_local_ext.adapter import SocialLocalExtProvider
from yichen_research.providers.social_official.adapter import SocialOfficialProvider
from yichen_research.providers.social_sba.adapter import SocialBatchProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider


RouteHandler = Callable[[str, str, Dict[str, str], Optional[bytes], bool], HttpResponse]


class _RouteTransport:
    """Deterministic pattern-based HTTP transport for Tier-1 / Tier-2 offline tests."""

    def __init__(self, handler: RouteHandler) -> None:
        self.handler = handler
        self.calls: List[Dict[str, Any]] = []

    def __call__(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes],
        timeout: float,
        follow_redirects: bool = True,
    ) -> HttpResponse:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body.decode("utf-8", errors="replace") if body else None,
                "timeout": timeout,
                "follow_redirects": follow_redirects,
            }
        )
        return self.handler(method, url, headers, body, follow_redirects)


def _json_resp(payload: Any, status: int = 200, url: str = "https://example.com") -> HttpResponse:
    return HttpResponse(
        status=status,
        url=url,
        headers={"content-type": "application/json"},
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def _text_resp(
    text: str,
    status: int = 200,
    url: str = "https://example.com",
    headers: Optional[Dict[str, str]] = None,
) -> HttpResponse:
    return HttpResponse(
        status=status,
        url=url,
        headers=headers or {"content-type": "text/html; charset=utf-8"},
        body=text.encode("utf-8"),
    )


class _MockSbaTransport:
    """Offline transport matching SocialBatchClient's (status, headers, bytes) signature."""

    def __init__(self, responses: List[Tuple[int, Dict[str, Any]]]) -> None:
        self.responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    def __call__(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes],
        timeout: float,
    ) -> Tuple[int, Dict[str, str], bytes]:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": json.loads(body.decode("utf-8")) if body else None,
            }
        )
        if not self.responses:
            raise AssertionError(f"Unexpected SBA HTTP call: {method} {url}")
        status, payload = self.responses.pop(0)
        return status, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8")


class TestCatalogAndSecurity(unittest.TestCase):
    def test_16_platforms_and_unified_xiaohongshu_rednote(self) -> None:
        self.assertEqual(len(CN_PLATFORMS), 8)
        self.assertEqual(len(GLOBAL_PLATFORMS), 8)
        self.assertEqual(len(ALL_SOCIAL_PLATFORMS), 16)
        self.assertEqual(set(PLATFORM_TIER_COVERAGE.keys()), set(ALL_SOCIAL_PLATFORMS))
        self.assertNotIn("rednote", PLATFORM_TIER_COVERAGE)

        # RedNote aliases and domains unify cleanly under canonical `xiaohongshu`
        self.assertEqual(normalize_platform("rednote"), "xiaohongshu")
        self.assertEqual(normalize_platform("rednote.com"), "xiaohongshu")
        self.assertEqual(normalize_platform("小红书国际版"), "xiaohongshu")
        self.assertEqual(normalize_platform("xiaohongshu"), "xiaohongshu")
        self.assertEqual(normalize_platform("xhs"), "xiaohongshu")
        self.assertEqual(normalize_platform("小红书"), "xiaohongshu")

    def test_detect_platform_from_all_16_domains(self) -> None:
        samples = [
            ("https://www.bilibili.com/video/BV1xx411c7mD/", "bilibili"),
            ("https://b23.tv/abc123", "bilibili"),
            ("https://weibo.com/123456/P1abc2def", "weibo"),
            ("https://mp.weixin.qq.com/s?__biz=MzA=&mid=1&chksm=abc", "wechat"),
            ("https://www.zhihu.com/people/yichen", "zhihu"),
            ("https://v.douyin.com/iRNBho6/", "douyin"),
            ("https://www.xiaohongshu.com/explore/65f012345678901234567890", "xiaohongshu"),
            ("https://xhslink.com/a/xyz", "xiaohongshu"),
            ("https://www.rednote.com/en/user/profile/5a0011223344556677889900", "xiaohongshu"),
            ("https://weixin.qq.com/sph/AbCdEf123", "wechat_channels"),
            ("https://channels.weixin.qq.com/finder-preview/pages/sph?id=AbCdEf123", "wechat_channels"),
            ("https://v.m.chenzhongtech.com/fw/photo/3xabc", "kuaishou"),
            ("https://www.kuaishou.com/short-video/3xabc", "kuaishou"),
            ("https://youtu.be/dQw4w9WgXcQ", "youtube"),
            ("https://www.reddit.com/r/MachineLearning/comments/abc123/test/", "reddit"),
            ("https://x.com/karpathy/status/2002118205729562949", "x"),
            ("https://www.tiktok.com/@tiktok/video/7106594312292453675", "tiktok"),
            ("https://www.linkedin.com/company/openai/", "linkedin"),
            ("https://www.instagram.com/p/ABC123/", "instagram"),
            ("https://www.facebook.com/openai/posts/12345", "facebook"),
            ("https://www.threads.com/@zuck/post/C9abc", "threads"),
        ]
        for url, expected in samples:
            with self.subTest(url=url):
                self.assertEqual(detect_platform_from_url(url), expected)

    def test_parse_target_with_platform(self) -> None:
        self.assertEqual(parse_target_with_platform("rednote:5a1122"), ("xiaohongshu", "5a1122"))
        self.assertEqual(parse_target_with_platform("xhs:65f01122"), ("xiaohongshu", "65f01122"))
        self.assertEqual(parse_target_with_platform("https://www.rednote.com/en/trends"), ("xiaohongshu", "https://www.rednote.com/en/trends"))
        self.assertEqual(parse_target_with_platform("ai agent", default_platform="bili"), ("bilibili", "ai agent"))

    def test_ssrf_guard_blocks_non_public_urls(self) -> None:
        self.assertEqual(validate_public_url("https://api.fxtwitter.com/2/trends"), "https://api.fxtwitter.com/2/trends")
        blocked = [
            "file:///etc/passwd",
            "ftp://example.com/a",
            "http://localhost:8080/secret",
            "http://127.0.0.1/admin",
            "http://192.168.1.10/router",
            "http://169.254.169.254/latest/meta-data/",
            "http://printer.local/status",
            "http://2130706433/",
        ]
        for bad in blocked:
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    validate_public_url(bad)


class TestTier1HotLists(unittest.TestCase):
    def test_all_9_hot_platforms_and_unsupported_error(self) -> None:
        x_try = {"count": 0}

        def handler(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], follow: bool) -> HttpResponse:
            if "douyin.com/aweme/v1/web/hot/search/list" in url:
                self.assertEqual(headers.get("Referer"), "https://www.douyin.com/hot")
                self.assertIn("version_code=170400", url)
                self.assertIn("board_sub_type=2", url)
                return _json_resp(
                    {"data": {"word_list": [{"word": "AI视频神器", "hot_value": 9876543, "sentence_id": "s1", "position": 1}]}}
                )
            if "api.bilibili.com/x/web-interface/popular" in url:
                return _json_resp(
                    {"code": 0, "data": {"list": [{"bvid": "BV1xx411c7mD", "title": "B站热门", "owner": {"name": "UP主", "mid": 1}, "stat": {"view": 50000, "like": 2000}}]}}
                )
            if "api.bilibili.com/x/web-interface/wbi/search/square" in url:
                return _json_resp(
                    {"code": 0, "data": {"trending": {"list": [{"keyword": "开源大模型", "show_name": "开源大模型", "position": 1}]}}}
                )
            if "weibo.com/ajax/statuses/hot_band" in url:
                return _json_resp(
                    {"data": {"band_list": [{"word": "AI Agent热搜", "raw_hot": 1234567, "realpos": 1, "category": "科技"}]}}
                )
            if "api.zhihu.com/topstory/hot-list" in url:
                return _json_resp(
                    {"data": [{"detail_text": "1234 万热度", "target": {"id": 9988, "type": "question", "title": "如何评价新模型", "url": "https://api.zhihu.com/questions/9988", "answer_count": 321}}]}
                )
            if "api.zhihu.com/search/top_search" in url:
                return _json_resp({"top_search": {"words": [{"display_query": "知乎热搜词"}]}})
            if "kuaishou.com/graphql" in url:
                return _json_resp(
                    {"data": {"visionHotRank": {"items": [{"rank": 1, "name": "快手热榜第一", "hotValue": "1024万", "photoIds": ["3xphoto1"]}]}}}
                )
            if "rednote.com/en/trends" in url:
                # Regression test: live RedNote SSR embeds JS `new Set([])` and `trends.keywords`
                return _text_resp(
                    '<script>window.__INITIAL_STATE__={"global":{"ids":new Set([]),"undef":undefined},'
                    '"trends":{"keywords":[{"queryId":"q1","query":"Spring Makeup","searchUv":88000,"noteCount":1200,"rank":1}]}}</script>'
                )
            if "tikwm.com/api/feed/list" in url:
                return _json_resp(
                    {"code": 0, "data": [{"video_id": "71001", "title": "Viral TikTok", "play_count": 100000, "digg_count": 5000, "author": {"unique_id": "creator1", "nickname": "Creator"}}]}
                )
            if "api.fxtwitter.com/2/trends" in url:
                x_try["count"] += 1
                if x_try["count"] == 1:
                    return _json_resp({"trends": [{"name": "#AIAgents", "tweet_volume": 42000, "rank": 1}]})
                return _text_resp("fail", status=503)
            if "trends24.in" in url:
                return _text_resp('<a href="https://twitter.com/search?q=%23FallbackTrend">#FallbackTrend</a>')
            if "qnmlgb.tech" in url:
                return _text_resp('<a href="https://mp.weixin.qq.com/s?__biz=MzA=&amp;mid=1&amp;chksm=xyz">微信精选热文</a>')
            raise AssertionError(f"Unhandled URL: {url}")

        tr = _RouteTransport(handler)
        self.assertEqual(len(HOT_SUPPORTED_PLATFORMS), 9)

        dy = fetch_hot("douyin", board="ent", limit=5, transport=tr)
        self.assertEqual(dy.status, "completed")
        self.assertEqual(dy.items[0].title, "AI视频神器")
        self.assertEqual(dy.billing["charged_credits"], 0)

        b_pop = fetch_hot("bilibili", board="popular", limit=5, transport=tr)
        self.assertEqual(b_pop.items[0].item_id, "BV1xx411c7mD")
        b_hw = fetch_hot("bilibili", board="hotword", limit=5, transport=tr)
        self.assertEqual(b_hw.items[0].title, "开源大模型")

        wb = fetch_hot("weibo", limit=5, transport=tr)
        self.assertEqual(wb.items[0].title, "AI Agent热搜")

        zh = fetch_hot("zhihu", limit=5, transport=tr)
        self.assertEqual(zh.items[0].canonical_url, "https://www.zhihu.com/question/9988")
        zh_s = fetch_hot("zhihu", board="search", limit=5, transport=tr)
        self.assertEqual(zh_s.items[0].title, "知乎热搜词")

        ks = fetch_hot("kuaishou", limit=5, transport=tr)
        self.assertEqual(ks.items[0].canonical_url, "https://www.kuaishou.com/short-video/3xphoto1")
        self.assertEqual(ks.items[0].extra["photo_ids"], ["3xphoto1"])

        xhs_hot = fetch_hot("xiaohongshu", limit=5, transport=tr)
        self.assertEqual(xhs_hot.items[0].platform, "xiaohongshu")
        self.assertEqual(xhs_hot.items[0].extra["search_uv"], 88000)
        self.assertEqual(xhs_hot.items[0].extra["note_count"], 1200)
        # Alias `rednote` also routes seamlessly to canonical `xiaohongshu`
        rn_alias = fetch_hot("rednote", limit=5, transport=tr)
        self.assertEqual(rn_alias.items[0].platform, "xiaohongshu")

        tt = fetch_hot("tiktok", region="JP", limit=5, transport=tr)
        self.assertEqual(tt.items[0].author_handle, "creator1")

        x1 = fetch_hot("x", limit=5, transport=tr)
        self.assertEqual(x1.items[0].title, "#AIAgents")
        self.assertEqual(x1.coverage["backend"], "fxtwitter_v2_trends")

        x2 = fetch_hot("x", limit=5, transport=tr)
        self.assertEqual(x2.items[0].title, "#FallbackTrend")
        self.assertEqual(x2.coverage["backend"], "trends24_html")

        wx = fetch_hot("wechat", limit=5, transport=tr)
        self.assertTrue(wx.items[0].extra["has_chksm"])

        bad = fetch_hot("instagram", limit=5, transport=tr)
        self.assertEqual(bad.status, "failed")
        self.assertEqual(bad.errors[0]["code"], "hot_unsupported_in_tier1")

    def test_zhihu_hot_403_falls_back_to_newsnow(self) -> None:
        def handler(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], follow: bool) -> HttpResponse:
            if "api.zhihu.com/topstory/hot-list" in url:
                return _json_resp({"error": {"need_login": True}}, status=403)
            if "newsnow.busiyi.world/api/s?id=zhihu" in url:
                return _json_resp(
                    {"status": "success", "items": [{"id": "q1", "title": "知乎热榜备路成功", "url": "https://www.zhihu.com/question/1", "extra": {"info": "721 万热度", "hover": "摘要"}}]}
                )
            raise AssertionError(f"Unhandled URL: {url}")

        res = fetch_hot("zhihu", limit=5, transport=_RouteTransport(handler))
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.coverage["backend"], "zhihu_newsnow_fallback")
        self.assertEqual(res.items[0].title, "知乎热榜备路成功")


class TestTier1Domestic8Platforms(unittest.TestCase):
    def test_bilibili_weibo_wechat_zhihu_douyin_xhs_channels_kuaishou(self) -> None:
        self.assertEqual(weibo_bid_to_mid("P1abc2def"), weibo_bid_to_mid("P1abc2def"))
        self.assertTrue(weibo_bid_to_mid("P1abc2def").isdigit())

        def handler(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], follow: bool) -> HttpResponse:
            # Bilibili
            if "finger/spi" in url:
                return _json_resp({"code": 0, "data": {"b_3": "MOCK_BUVID3", "b_4": "MOCK_BUVID4"}})
            if "web-interface/nav" in url:
                return _json_resp({"code": 0, "data": {"wbi_img": {"img_url": "https://i0.hdslb.com/abc12345678901234567890123456789.png", "sub_url": "https://i0.hdslb.com/def12345678901234567890123456789.png"}}})
            if "web-interface/search/type" in url:
                # Simulate v_voucher stub on non-WBI to verify fallback to WBI path too
                self.assertIn("buvid3=MOCK_BUVID3", headers.get("Cookie", ""))
                self.assertIn("buvid4=MOCK_BUVID4", headers.get("Cookie", ""))
                return _json_resp({"code": 0, "data": {"v_voucher": "voucher_mock"}})
            if "wbi/search/type" in url:
                self.assertIn("w_rid=", url)
                self.assertIn("buvid3=MOCK_BUVID3", headers.get("Cookie", ""))
                return _json_resp({"code": 0, "data": {"result": [{"bvid": "BV1test12345", "title": "<em class='k'>Agent</em>教程", "author": "逸尘", "play": 12000}]}})
            if "view/detail" in url:
                return _json_resp({"code": 0, "data": {"View": {"bvid": "BV1test12345", "aid": 123456, "title": "深度评测", "desc": "正文", "owner": {"name": "逸尘", "mid": 777}, "stat": {"view": 9999, "like": 888}}, "Tags": [{"tag_name": "AI"}]}})
            if "v2/reply/main" in url:
                return _json_resp({"code": 0, "data": {"replies": [{"rpid": 1001, "like": 55, "rcount": 2, "member": {"uname": "观众A", "mid": 2}, "content": {"message": "干货满满"}}]}})
            if "web-interface/card" in url:
                return _json_resp({"code": 0, "data": {"follower": 50000, "archive_count": 120, "card": {"name": "逸尘", "sign": "AI工具评测"}}})
            if "seasons_series_list" in url:
                return _json_resp({"code": 0, "data": {"items_lists": {"seasons_list": [{"archives": [{"bvid": "BV1season0001", "title": "合集第1集", "stat": {"view": 3000}}]}]}}})

            # Weibo
            if "genvisitor2" in url:
                return _text_resp('visitor_gray_callback({"data":{"tid":"MOCK_TID"}})')
            if "visitor?a=incarnate" in url:
                return _text_resp('cross_domain({"data":{"sub":"MOCK_SUB","subp":"MOCK_SUBP"}})')
            if "m.weibo.cn/api/container/getIndex" in url:
                return _json_resp({"ok": 1, "data": {"cards": [{"mblog": {"id": "50001", "text": "微博<b>搜索</b>结果", "attitudes_count": 12, "user": {"screen_name": "科技博主", "id": 10}}}]}})
            if "weibo.com/ajax/statuses/show" in url:
                return _json_resp({"ok": 1, "idstr": "50001", "mblogid": "P1abc2def", "isLongText": True, "text_raw": "短文...", "attitudes_count": 33, "user": {"screen_name": "科技博主", "id": 10}})
            if "weibo.com/ajax/statuses/longtext" in url:
                return _json_resp({"ok": 1, "data": {"longTextContent": "这是完整展开后的长微博正文！"}})
            if "weibo.com/ajax/statuses/buildComments" in url:
                return _json_resp({"ok": 1, "data": [{"idstr": "c1", "text_raw": "赞同这个观点", "like_counts": 9, "user": {"screen_name": "网友1", "id": 11}}]})
            if "weibo.com/ajax/profile/info" in url:
                return _json_resp({"ok": 1, "data": {"user": {"screen_name": "官方号", "description": "简介", "followers_count": 88000, "friends_count": 10, "statuses_count": 500}}})

            # WeChat OA
            if "mp.weixin.qq.com/s?__biz=MzA=&mid=1&chksm=good" in url:
                return _text_resp('<html><script>var msg_title="微信深度长文";var nickname="AI前沿";var ct="1700000000";var album_id="999";</script><div id="js_content"><p>核心观点第一段</p></div><script></script></html>')
            if "mp.weixin.qq.com/s?__biz=MzA=&mid=2" in url:
                return _text_resp("<html><body>当前环境异常，完成验证后即可继续访问</body></html>")
            if "mp.weixin.qq.com/mp/appmsgalbum" in url:
                return _json_resp({"getalbum_resp": {"article_list": [{"msgid": "m1", "title": "合集文章1", "url": "https://mp.weixin.qq.com/s?__biz=MzA=&amp;mid=1&amp;chksm=good", "create_time": "1700000000"}]}})

            # Zhihu
            if "zhihu.com/api/v4/members/yichen/pins" in url:
                return _json_resp({"data": [{"id": "pin1", "content_html": "<p>一条想法</p>", "like_count": 20}]})
            if "zhihu.com/api/v4/members/yichen" in url:
                return _json_resp({"id": "z1", "name": "逸尘", "headline": "AI探索", "follower_count": 6600, "answer_count": 40, "articles_count": 10})
            if "zhuanlan.zhihu.com/api/columns/ai-notes/items" in url:
                return _json_resp({"data": [{"id": 101, "title": "专栏长文", "content": "<p>完整HTML正文</p>", "url": "https://zhuanlan.zhihu.com/p/101", "voteup_count": 150, "author": {"name": "逸尘"}}]})

            # Douyin 302
            if "v.douyin.com/short1" in url:
                return _text_resp("", status=302, headers={"location": "https://www.douyin.com/video/7400000000001"})

            # Xiaohongshu
            if "xhslink.com/a/valid" in url:
                return _text_resp("", status=302, headers={"location": "https://www.xiaohongshu.com/explore/65f012345678901234567890?xsec_token=AB123"})
            if "xiaohongshu.com/discovery/item/65f012345678901234567890" in url:
                state = {"noteData": {"data": {"noteData": {"noteId": "65f012345678901234567890", "title": "国内小红书笔记", "desc": "正文内容", "interactInfo": {"likedCount": "1.5万", "commentCount": "200"}, "user": {"nickname": "博主", "userId": "u1"}}}}}
                return _text_resp(f"<script>window.__INITIAL_STATE__={json.dumps(state)}</script>", url=url)

            # WeChat Channels
            if "finder-preview/api/feed/get_feed_info" in url:
                return _json_resp({"errCode": 0, "data": {"dynamicExportId": "exp1", "objectDesc": {"description": "视频号文案"}, "contact": {"nickname": "视频号作者"}, "likeCount": 321, "favCount": 45, "forwardCount": 67, "commentCount": 12}})

            # Kuaishou
            if "v.kuaishou.com/ks1" in url:
                return _text_resp("", status=302, headers={"location": "https://www.kuaishou.com/short-video/3xks001"})
            if "ugH5App/photo/simple/info" in url:
                return _json_resp({"photo": {"caption": "快手爆款视频", "viewCount": 55000, "likeCount": 4400, "userName": "快手达人", "mainMvUrls": [{"url": "https://cdn.example/v.mp4"}]}, "counts": {"fanCount": 90000}})
            if "kuaishou.com/graphql" in url:
                return _json_resp({"data": {"brilliantData": {"feeds": [{"photo": {"id": "3xbr1", "caption": "精选视频", "viewCount": 10000}, "author": {"id": "a1", "name": "精选作者"}}]}}})

            raise AssertionError(f"Unhandled CN URL: {method} {url}")

        def cmd_runner(argv: List[str], timeout: float) -> Tuple[int, str, str]:
            if argv[0] == "yt-dlp" and "7400000000001" in argv[-1]:
                return 0, json.dumps({"id": "7400000000001", "title": "抖音视频标题", "uploader": "抖音创作者", "view_count": 80000}), ""
            return 1, "", "not found"

        prov = SocialFreeProvider(transport=_RouteTransport(handler), cmd_runner=cmd_runner)

        # 1. Bilibili
        b_s = prov.search(["bilibili:Agent"])
        self.assertEqual(b_s.items[0].title, "Agent教程")
        b_p = prov.fetch("post", ["https://www.bilibili.com/video/BV1test12345/"])
        self.assertEqual(b_p.items[0].metrics["views"], 9999)
        b_c = prov.fetch("comments", ["https://www.bilibili.com/video/BV1test12345/"])
        self.assertEqual(b_c.items[0].text, "干货满满")
        b_pr = prov.fetch("profile", ["bilibili:777"])
        self.assertEqual(len(b_pr.items), 2)

        # 2. Weibo
        w_s = prov.search(["weibo:AI"])
        self.assertEqual(w_s.items[0].text, "微博搜索结果")
        w_p = prov.fetch("post", ["https://weibo.com/10/P1abc2def"])
        self.assertIn("完整展开后的长微博正文", w_p.items[0].text or "")
        w_c = prov.fetch("comments", ["https://m.weibo.cn/detail/50001"])
        self.assertEqual(w_c.items[0].text, "赞同这个观点")
        w_pr = prov.fetch("profile", ["weibo:1234567"])
        self.assertEqual(w_pr.items[0].metrics["followers"], 88000)

        # 3. WeChat OA
        wx_ok = prov.fetch("post", ["https://mp.weixin.qq.com/s?__biz=MzA=&mid=1&chksm=good"])
        self.assertEqual(wx_ok.items[0].title, "微信深度长文")
        self.assertEqual(wx_ok.items[0].extra["album_id"], "999")
        wx_wall = prov.fetch("post", ["https://mp.weixin.qq.com/s?__biz=MzA=&mid=2"])
        self.assertEqual(wx_wall.status, "failed")
        self.assertIn("chksm", wx_wall.errors[0]["message"])
        wx_col = prov.fetch("collection", ["https://mp.weixin.qq.com/mp/appmsgalbum?__biz=MzA=&album_id=999"])
        self.assertTrue(wx_col.items[0].extra["has_chksm"])

        # 4. Zhihu
        zh_pr = prov.fetch("profile", ["https://www.zhihu.com/people/yichen"])
        self.assertEqual(len(zh_pr.items), 2)
        zh_col = prov.fetch("collection", ["https://www.zhihu.com/column/ai-notes"])
        self.assertEqual(zh_col.items[0].text, "完整HTML正文")
        zh_q = prov.fetch("post", ["https://www.zhihu.com/question/12345"])
        self.assertEqual(zh_q.status, "failed")

        # 5. Douyin
        dy_p = prov.fetch("post", ["https://v.douyin.com/short1"])
        self.assertEqual(dy_p.items[0].title, "抖音视频标题")

        # 6. Xiaohongshu
        xhs_ok = prov.fetch("post", ["https://xhslink.com/a/valid"])
        self.assertEqual(xhs_ok.items[0].platform, "xiaohongshu")
        self.assertEqual(xhs_ok.items[0].metrics["likes"], 15000)
        xhs_no_tok = prov.fetch("post", ["https://www.xiaohongshu.com/explore/65f012345678901234567890"])
        self.assertEqual(xhs_no_tok.status, "failed")
        self.assertIn("xsec_token", xhs_no_tok.errors[0]["message"])

        # 7. WeChat Channels
        sph = prov.fetch("post", ["https://weixin.qq.com/sph/AbCdEf123"])
        self.assertEqual(sph.items[0].platform, "wechat_channels")
        self.assertEqual(sph.items[0].metrics["likes"], 321)

        # 8. Kuaishou
        ks_p = prov.fetch("post", ["https://v.kuaishou.com/ks1"])
        self.assertEqual(ks_p.items[0].extra["mp4_url"], "https://cdn.example/v.mp4")
        ks_c = prov.fetch("collection", ["kuaishou:brilliant"])
        self.assertEqual(ks_c.items[0].item_id, "3xbr1")


class TestTier1Global8Platforms(unittest.TestCase):
    def test_youtube_reddit_x_tiktok_unified_xhs_linkedin_ig_fb_threads(self) -> None:
        def handler(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], follow: bool) -> HttpResponse:
            # YouTube
            if "youtube.com/watch?v=dQw4w9WgXcQ" in url:
                player = {"videoDetails": {"videoId": "dQw4w9WgXcQ", "title": "Never Gonna", "shortDescription": "Desc", "author": "Rick", "channelId": "UC1234567890123456789012", "viewCount": "1500000"}, "microformat": {"playerMicroformatRenderer": {"publishDate": "2009-10-25"}}}
                return _text_resp(f'<script>"INNERTUBE_API_KEY":"MOCK_IT_KEY";var ytInitialPlayerResponse = {json.dumps(player)};</script>')
            if "youtubei/v1/player?key=MOCK_IT_KEY" in url:
                return _json_resp({"captions": {"playerCaptionsTracklistRenderer": {"captionTracks": [{"languageCode": "en", "baseUrl": "https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ"}]}}})
            if "youtube.com/api/timedtext" in url:
                return _json_resp({"events": [{"segs": [{"utf8": "We are no strangers to love"}]}]})
            if "returnyoutubedislikeapi.com" in url:
                return _json_resp({"likes": 18000000, "dislikes": 400000})
            if "youtube.com/feeds/videos.xml?playlist_id=UULF" in url:
                return _text_resp(
                    '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/">'
                    '<entry><yt:videoId>vid00000001</yt:videoId><title>Long Form Video</title><author><name>Chan</name></author><published>2026-12-01T00:00:00Z</published><media:group><media:description>Hi</media:description><media:community><media:statistics views="4200"/></media:community></media:group></entry></feed>'
                )

            # Reddit (Arctic Shift)
            if "arctic-shift.photon-reddit.com/api/posts/search" in url:
                return _json_resp({"data": [{"id": "rd1", "title": "New Paper", "selftext": "Abstract", "author": "ml_dev", "subreddit": "MachineLearning", "permalink": "/r/MachineLearning/comments/rd1/new_paper/", "score": 300, "num_comments": 45}]})
            if "arctic-shift.photon-reddit.com/api/posts/ids" in url:
                return _json_resp({"data": [{"id": "rd1", "title": "New Paper", "selftext": "Abstract", "author": "ml_dev", "subreddit": "MachineLearning", "permalink": "/r/MachineLearning/comments/rd1/new_paper/", "score": 300}]})
            if "arctic-shift.photon-reddit.com/api/comments/tree" in url:
                return _json_resp({"data": [{"data": {"id": "cm1", "author": "reviewer", "body": "Great benchmark!", "score": 99, "replies": {"data": {"children": [{"data": {"id": "cm2", "author": "op", "body": "Thanks!", "score": 12}}]}}}}]})

            # X
            if "api.fxtwitter.com/2/status/2002118205729562949" in url:
                return _json_resp({"tweet": {"id": "2002118205729562949", "text": "short", "views": 999999, "likes": 12000, "author": {"name": "Andrej", "screen_name": "karpathy"}, "article": {"title": "LLM OS", "content": {"blocks": [{"text": "Paragraph 1"}, {"text": "Paragraph 2"}]}}}})
            if "api.fxtwitter.com/2/thread/111111" in url:
                return _json_resp({"thread": [{"id": "111111", "text": "1/ Thread start", "author": {"screen_name": "alice"}}, {"id": "111112", "text": "2/ Thread end", "author": {"screen_name": "alice"}}]})
            if "api.fxtwitter.com/2/conversation/2002118205729562949" in url:
                return _json_resp({"replies": [{"id": "r1", "text": "Insightful!", "likes": 10, "author": {"screen_name": "bob"}}]})
            if "api.fxtwitter.com/2/profile/karpathy/statuses" in url:
                return _json_resp({"tweets": [{"id": "t9", "text": "Recent post", "author": {"screen_name": "karpathy"}}]})
            if "api.fxtwitter.com/2/profile/karpathy" in url:
                return _json_resp({"user": {"id": "u1", "name": "Andrej", "screen_name": "karpathy", "followers": 1000000, "description": "AI"}})
            if "syndication.twitter.com/srv/timeline-list/list-id/12345678" in url:
                nd = {"props": {"pageProps": {"timeline": {"entries": [{"content": {"tweet": {"id_str": "lt1", "full_text": "List tweet", "favorite_count": 5, "user": {"screen_name": "list_author"}}}}]}}}}
                return _text_resp(f'<script id="__NEXT_DATA__">{json.dumps(nd)}</script>')
            if "nitter.mie.foundation/search/rss" in url:
                return _text_resp('<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><item><link>https://nitter.mie.foundation/bob/status/88888#m</link><dc:creator>@bob</dc:creator><description>Nitter hit</description></item></channel></rss>')

            # TikTok
            if "tiktok.com/@creator/video/7106594312292453675" in url:
                univ = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"itemInfo": {"itemStruct": {"id": "7106594312292453675", "desc": "TikTok demo", "author": {"uniqueId": "creator", "nickname": "Creator"}, "statsV2": {"playCount": "50000", "diggCount": "1200"}, "video": {"duration": 15, "subtitleInfos": [{"Url": "https://cdn.tiktok/sub.vtt"}]}}}}}}
                return _text_resp(f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{json.dumps(univ)}</script>')
            if "cdn.tiktok/sub.vtt" in url:
                return _text_resp("WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nHello TikTok world\n")
            if "tiktok.com/api/comment/list/" in url:
                return _json_resp({"comments": [{"cid": "tc1", "text": "Unsigned comment!", "digg_count": 7, "user": {"unique_id": "fan1"}}]})
            if "tiktok.com/api-live/user/room/" in url:
                return _json_resp({"data": {"user": {"id": "tk_u1", "uniqueId": "creator", "nickname": "Creator"}, "stats": {"followerCount": 250000}, "liveRoom": {"status": 2}}})
            if "tikwm.com/api/challenge/search" in url:
                return _json_resp({"data": {"challenge_list": [{"challenge_info": {"cid": "ch1", "cha_name": "aivideo", "view_count": 9000000}}]}})

            # RedNote International
            if "rednote.com/en/user/profile/5a001122" in url:
                st = {"user": {"userPageData": {"basicInfo": {"nickname": "GlobalCreator", "desc": "EN bio"}, "interactions": [{"type": "fans", "count": "12K"}]}, "notes": [[{"id": "65f099998888777766665555", "xsecToken": "RN_TOK", "noteCard": {"displayTitle": "Tokyo Vlog", "interactInfo": {"likedCount": "340"}}}]]}}
                return _text_resp(f"<script>window.__INITIAL_STATE__={json.dumps(st)}</script>")
            if "rednote.com/en" in url:
                st = {"feed": {"feeds": [{"id": "65f099998888777766665555", "xsecToken": "RN_TOK2", "noteCard": {"displayTitle": "Channel Note", "user": {"nickname": "ENUser"}, "interactInfo": {"likedCount": "99"}}}]}}
                return _text_resp(f"<script>window.__INITIAL_STATE__={json.dumps(st)}</script>")
            if "xiaohongshu.com/discovery/item/65f099998888777766665555" in url:
                st = {"noteData": {"data": {"noteData": {"noteId": "65f099998888777766665555", "title": "Cross-site RedNote Detail", "desc": "Full note", "interactInfo": {"likedCount": "340"}, "user": {"nickname": "GlobalCreator"}}}}}
                return _text_resp(f"<script>window.__INITIAL_STATE__={json.dumps(st)}</script>", url=url)

            # LinkedIn
            if "linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search" in url:
                return _text_resp('<li><a href="https://www.linkedin.com/jobs/view/ai-engineer-4000123456"></a><h3 class="base-search-card__title">AI Engineer</h3><h4 class="base-search-card__subtitle">OpenAI</h4><span class="job-search-card__location">San Francisco</span></li>')
            if "linkedin.com/jobs-guest/jobs/api/jobPosting/4000123456" in url:
                return _text_resp('<h2 class="top-card-layout__title">AI Engineer</h2><a class="topcard__org-name-link">OpenAI</a><div class="show-more-less-html__markup">Build reliable agents</div>')
            if "linkedin.com/posts/alice_ai" in url:
                ld = {"@type": "SocialMediaPosting", "headline": "Agentic workflows", "articleBody": "Body text", "author": {"name": "Alice"}, "comment": [{"text": "Great point!", "author": {"name": "Bob"}, "interactionStatistic": {"userInteractionCount": 14}}]}
                return _text_resp(f'<script type="application/ld+json">{json.dumps(ld)}</script>')

            # Instagram
            if "instagram.com/p/ABC123/" in url:
                sjs = {"media": {"shortcode": "ABC123", "like_count": 777, "comment_count": 12, "caption": {"text": "IG caption"}, "user": {"username": "ig_user"}}, "comments": [{"pk": "igc1", "text": "Nice shot!", "created_at": 1700000000, "comment_like_count": 3, "user": {"username": "ig_fan"}}]}
                return _text_resp(f'<script type="application/json" data-sjs>{json.dumps(sjs)}</script>')
            if "instagram.com/ig_user/" in url:
                sjs = {"user": {"username": "ig_user", "full_name": "IG Creator", "follower_count": 54321, "following_count": 100, "media_count": 80}}
                return _text_resp(f'<script type="application/json" data-sjs>{json.dumps(sjs)}</script>')

            # Facebook
            if "facebook.com/openai/posts/12345" in url:
                self.assertEqual(headers.get("Sec-Fetch-Mode"), "navigate")
                sjs = {"node": {"message": {"text": "FB announcement"}, "reaction_count": {"count": 456}, "comment": {"id": "fbc1", "body": {"text": "Awesome!"}, "author": {"name": "FB Fan"}, "feedback": {"reactors": {"count": 5}}}}}
                return _text_resp(f'<meta property="og:title" content="OpenAI"/><script type="application/json" data-sjs>{json.dumps(sjs)}</script>')

            # Threads
            if "mastodon.social/api/v1/accounts/lookup" in url:
                return _json_resp({"id": "m1", "display_name": "Zuck", "followers_count": 500000, "note": "<p>Building</p>"})
            if "mastodon.social/api/v1/accounts/m1/statuses" in url:
                return _json_resp([{"id": "ms1", "url": "https://www.threads.net/@zuck/post/1", "content": "<p>Fediverse post</p>", "favourites_count": 100}])
            if "threads.com/@zuck/post/C9abc" in url:
                sjs = {"thread_items": [{"post": {"code": "C9abc", "like_count": 888, "caption": {"text": "Root thread"}, "user": {"username": "zuck"}, "text_post_app_info": {"direct_reply_count": 50}}}, {"post": {"code": "C9rep", "like_count": 11, "caption": {"text": "Top reply"}, "user": {"username": "dev"}, "text_post_app_info": {"direct_reply_count": 1}}}]}
                return _text_resp(f'<script type="application/json" data-sjs>{json.dumps(sjs)}</script>')

            raise AssertionError(f"Unhandled Global URL: {method} {url}")

        def cmd_runner(argv: List[str], timeout: float) -> Tuple[int, str, str]:
            if argv[0] == "yt-dlp" and argv[-1].startswith("ytsearch"):
                return 0, json.dumps({"entries": [{"id": "yt123456789", "title": "YT Search Hit", "channel": "TechChan", "view_count": 12000}]}), ""
            return 1, "", "err"

        prov = SocialFreeProvider(transport=_RouteTransport(handler), cmd_runner=cmd_runner)

        # 1. YouTube
        yt_p = prov.fetch("post", ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"], include_transcript=True)
        self.assertEqual(yt_p.items[0].transcript, "We are no strangers to love")
        self.assertEqual(yt_p.items[0].extra["estimated_dislikes"], 400000)
        yt_rss = prov.fetch("collection", ["youtube:UC1234567890123456789012"], feed_kind="long")
        self.assertEqual(yt_rss.items[0].title, "Long Form Video")
        yt_s = prov.search(["youtube:agent"])
        self.assertEqual(yt_s.items[0].item_id, "yt123456789")

        # 2. Reddit
        rd_c = prov.fetch("collection", ["reddit:r/MachineLearning"])
        self.assertTrue(rd_c.items[0].extra["non_commercial_only"])
        rd_cm = prov.fetch("comments", ["https://www.reddit.com/r/MachineLearning/comments/rd1/new_paper/"])
        self.assertEqual(len(rd_cm.items), 2)
        self.assertEqual(rd_cm.items[1].extra["depth"], 1)
        rd_unscoped = prov.search(["reddit:bare keyword without sub"])
        self.assertEqual(rd_unscoped.status, "failed")

        # 3. X
        x_art = prov.fetch("post", ["https://x.com/karpathy/status/2002118205729562949"])
        self.assertEqual(x_art.items[0].title, "LLM OS")
        self.assertIn("Paragraph 2", x_art.items[0].text or "")
        x_thr = prov.fetch("post", ["https://x.com/alice/status/111111"], expand_thread=True)
        self.assertEqual(len(x_thr.items), 2)
        x_cm = prov.fetch("comments", ["https://x.com/karpathy/status/2002118205729562949"])
        self.assertEqual(x_cm.items[0].text, "Insightful!")
        x_pr = prov.fetch("profile", ["x:@karpathy"])
        self.assertEqual(len(x_pr.items), 2)
        x_ls = prov.fetch("collection", ["x:12345678"])
        self.assertEqual(x_ls.items[0].text, "List tweet")
        x_sr = prov.search(["x:AI agent"])
        self.assertEqual(x_sr.items[0].canonical_url, "https://x.com/bob/status/88888")

        # 4. TikTok
        tt_p = prov.fetch("post", ["https://www.tiktok.com/@creator/video/7106594312292453675"], include_transcript=True)
        self.assertEqual(tt_p.items[0].transcript, "Hello TikTok world")
        tt_cm = prov.fetch("comments", ["https://www.tiktok.com/@creator/video/7106594312292453675"])
        self.assertEqual(tt_cm.items[0].text, "Unsigned comment!")
        tt_pr = prov.fetch("profile", ["tiktok:@creator"])
        self.assertTrue(tt_pr.items[0].extra["is_live"])
        tt_t = prov.search(["tiktok:aivideo"], search_type="topic")
        self.assertEqual(tt_t.items[0].item_type, "topic")

        # 5. Unified Xiaohongshu / RedNote (profile, channel, rednote.com detail all emit platform="xiaohongshu")
        rn_pr = prov.fetch("profile", ["rednote:5a001122"])
        self.assertEqual(rn_pr.items[0].platform, "xiaohongshu")
        self.assertEqual(rn_pr.items[1].extra["xsec_token"], "RN_TOK")
        rn_ch = prov.fetch("collection", ["xiaohongshu:homefeed_recommend"])
        self.assertEqual(rn_ch.items[0].platform, "xiaohongshu")
        rn_det = prov.fetch("post", ["https://www.rednote.com/discovery/item/65f099998888777766665555?xsec_token=RN_TOK"])
        self.assertEqual(rn_det.items[0].platform, "xiaohongshu")
        self.assertEqual(rn_det.items[0].title, "Cross-site RedNote Detail")

        # 6. LinkedIn
        li_s = prov.search(["linkedin:AI Engineer"])
        self.assertEqual(li_s.items[0].item_id, "4000123456")
        li_jd = prov.fetch("post", ["https://www.linkedin.com/jobs/view/ai-engineer-4000123456"])
        self.assertEqual(li_jd.items[0].text, "Build reliable agents")
        li_cm = prov.fetch("comments", ["https://www.linkedin.com/posts/alice_ai"])
        self.assertEqual(li_cm.items[0].text, "Great point!")

        # 7. Instagram
        ig_p = prov.fetch("post", ["https://www.instagram.com/p/ABC123/"])
        self.assertEqual(ig_p.items[0].metrics["likes"], 777)
        ig_cm = prov.fetch("comments", ["https://www.instagram.com/p/ABC123/"])
        self.assertEqual(ig_cm.items[0].text, "Nice shot!")
        ig_pr = prov.fetch("profile", ["instagram:ig_user"])
        self.assertEqual(ig_pr.items[0].metrics["followers"], 54321)

        # 8. Facebook
        fb_p = prov.fetch("post", ["https://www.facebook.com/openai/posts/12345"])
        self.assertEqual(fb_p.items[0].text, "FB announcement")
        fb_cm = prov.fetch("comments", ["https://www.facebook.com/openai/posts/12345"])
        self.assertEqual(fb_cm.items[0].text, "Awesome!")

        # 9. Threads
        th_pr = prov.fetch("profile", ["threads:@zuck"])
        self.assertTrue(th_pr.items[0].extra["fediverse_bridged"])
        self.assertEqual(len(th_pr.items), 2)
        th_p = prov.fetch("post", ["https://www.threads.com/@zuck/post/C9abc"])
        self.assertEqual(th_p.items[0].text, "Root thread")
        th_cm = prov.fetch("comments", ["https://www.threads.com/@zuck/post/C9abc"])
        self.assertEqual(th_cm.items[0].text, "Top reply")


class TestTier2OfficialAndTieredLadder(unittest.TestCase):
    def test_tier2_official_all_5_channels(self) -> None:
        empty = SocialOfficialProvider(
            threads_token="",
            youtube_api_key="",
            meta_graph_token="",
            meta_ig_user_id="",
            zhihu_cli_bin="",
            douyin_cli_bin="",
        )
        # Ensure Instagram profile requires both token and IG user ID
        meta_no_uid = SocialOfficialProvider(
            threads_token="",
            youtube_api_key="",
            meta_graph_token="meta_tok",
            meta_ig_user_id="",
            zhihu_cli_bin="",
            douyin_cli_bin="",
        )
        self.assertTrue(meta_no_uid.can_handle("instagram", "search"))
        self.assertFalse(meta_no_uid.can_handle("instagram", "profile"))

        def handler(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], follow: bool) -> HttpResponse:
            if "graph.threads.com/v1.0/keyword_search" in url:
                return _json_resp({"data": [{"id": "th1", "text": "Threads official hit", "username": "zuck", "permalink": "https://www.threads.com/@zuck/post/1"}]})
            if "graph.threads.com/v1.0/trending_topics" in url:
                return _json_resp({"data": [{"id": "tt1", "name": "Threads Hot Topic"}]})
            if "googleapis.com/youtube/v3/videos" in url:
                return _json_resp({"items": [{"id": "yt_hot1", "snippet": {"title": "YouTube Trending #1", "channelTitle": "Chan"}, "statistics": {"viewCount": "500000"}}]})
            if "googleapis.com/youtube/v3/commentThreads" in url:
                return _json_resp({"items": [{"id": "ytc1", "snippet": {"topLevelComment": {"snippet": {"textOriginal": "Official YT comment", "authorDisplayName": "Viewer", "likeCount": 15}}}}]})
            if "graph.facebook.com/v25.0/1784140000" in url:
                return _json_resp({"business_discovery": {"id": "ig1", "username": "nike", "name": "Nike", "followers_count": 300000000, "media": {"data": [{"id": "m1", "caption": "Just do it", "like_count": 50000}]}}})
            if "graph.facebook.com/v25.0/ads_archive" in url:
                return _json_resp({"data": [{"id": "ad1", "page_name": "BrandX", "ad_creative_bodies": ["Try our AI tool"], "eu_total_reach": 12000}]})
            raise AssertionError(f"Unhandled Official URL: {url}")

        def cmd_runner(argv: List[str], timeout: float) -> Tuple[int, str, str]:
            if argv[0] == "/mock/zhihu-cli":
                return 0, json.dumps({"items": [{"id": "zh1", "title": "知乎官方搜索结果", "url": "https://www.zhihu.com/question/1", "voteup_count": 88}]}), ""
            if argv[0] == "/mock/douyin-open-cli":
                return 0, json.dumps({"data": {"item_id": "dy1", "title": "抖音官方视频", "high_quality_text": "官方高质量转写稿"}}), ""
            return 1, "", "not found"

        off = SocialOfficialProvider(
            threads_token="th_tok",
            youtube_api_key="yt_key",
            meta_graph_token="meta_tok",
            meta_ig_user_id="1784140000",
            zhihu_cli_bin="/mock/zhihu-cli",
            douyin_cli_bin="/mock/douyin-open-cli",
            transport=_RouteTransport(handler),
            cmd_runner=cmd_runner,
        )
        self.assertTrue(off.capabilities().configured)
        self.assertEqual(off.search(["threads:ai"]).items[0].text, "Threads official hit")
        self.assertEqual(off.fetch("hot", ["threads"]).items[0].title, "Threads Hot Topic")
        self.assertEqual(off.fetch("hot", ["youtube"]).items[0].title, "YouTube Trending #1")
        self.assertEqual(off.fetch("comments", ["https://youtu.be/dQw4w9WgXcQ"]).items[0].text, "Official YT comment")
        self.assertEqual(len(off.fetch("profile", ["instagram:nike"]).items), 2)
        self.assertEqual(off.search(["facebook:ai tool"]).items[0].item_type, "ad_creative")
        self.assertEqual(off.search(["zhihu:大模型"]).items[0].title, "知乎官方搜索结果")
        self.assertEqual(off.fetch("post", ["https://www.douyin.com/video/7400"]).items[0].transcript, "官方高质量转写稿")

    def test_tiered_router_free_first_saves_credits_even_with_sba_key(self) -> None:
        free_tr = _RouteTransport(
            lambda m, u, h, b, f: _json_resp(
                {"tweet": {"id": "2002118205729562949", "text": "Free FxTwitter", "likes": 100, "author": {"screen_name": "karpathy"}}}
            )
        )
        sba_tr = _MockSbaTransport([])  # Must NEVER be called!
        router = TieredSocialProvider(
            free_provider=SocialFreeProvider(transport=free_tr),
            official_provider=SocialOfficialProvider(threads_token="", youtube_api_key="", meta_graph_token="", zhihu_cli_bin="", douyin_cli_bin=""),
            sba_provider=SocialBatchProvider(api_key="live_sba_key", transport=sba_tr),
        )
        env = router.fetch("post", ["https://x.com/karpathy/status/2002118205729562949"])
        self.assertEqual(env.status, "completed")
        self.assertEqual(env.billing["charged_credits"], 0)
        self.assertEqual(env.coverage["saved_via_free_tier_targets"], 1)
        self.assertEqual(len(sba_tr.calls), 0)

    def test_tiered_router_seamless_escalation_and_batch_threshold_and_zero_competitors(self) -> None:
        # 1. Free fails on XHS (missing xsec_token), SBA is configured -> escalates cleanly to SBA
        sba_ok = {
            "batch": {"id": "bat_esc", "status": "completed", "total": 1, "completed": 1, "failed": 0, "charged_credits": 10, "charged_usd": 0.005},
            "items": [{"id": "j1", "status": "completed", "platform": "xiaohongshu", "target": "https://www.xiaohongshu.com/explore/65f012345678901234567890", "result": {"id": "65f0", "title": "Escalated XHS"}}],
        }
        sba_tr = _MockSbaTransport([(200, sba_ok)])
        router = TieredSocialProvider(
            free_provider=SocialFreeProvider(transport=_RouteTransport(lambda m, u, h, b, f: _text_resp("", status=500))),
            official_provider=SocialOfficialProvider(threads_token="", youtube_api_key="", meta_graph_token="", zhihu_cli_bin="", douyin_cli_bin=""),
            sba_provider=SocialBatchProvider(api_key="live_sba_key", transport=sba_tr),
        )
        esc = router.fetch("post", ["https://www.xiaohongshu.com/explore/65f012345678901234567890"])
        self.assertEqual(esc.status, "completed")
        self.assertEqual(esc.items[0].title, "Escalated XHS")
        self.assertEqual(esc.billing["charged_credits"], 10)
        self.assertEqual(len(sba_tr.calls), 1)

        # 2. Batch > 5 (6 URLs) with SBA key routes directly to SBA batch
        sba_batch_tr = _MockSbaTransport([(200, {**sba_ok, "batch": {**sba_ok["batch"], "id": "bat_6"}})])
        router_batch = TieredSocialProvider(
            free_provider=SocialFreeProvider(transport=_RouteTransport(lambda m, u, h, b, f: (_ for _ in ()).throw(AssertionError("Free should not run for 6-item batch with SBA")))),
            official_provider=SocialOfficialProvider(threads_token="", youtube_api_key="", meta_graph_token="", zhihu_cli_bin="", douyin_cli_bin=""),
            sba_provider=SocialBatchProvider(api_key="live_sba_key", transport=sba_batch_tr),
        )
        urls_6 = [f"https://x.com/u/status/{i}" for i in range(1, 7)]
        b_env = router_batch.fetch("post", urls_6)
        self.assertEqual(b_env.batch_id, "bat_6")
        self.assertEqual(len(sba_batch_tr.calls), 1)

        # 3. Tier-2 official beats SBA for Threads search (0 credits!)
        off_tr = _RouteTransport(
            lambda m, u, h, b, f: _json_resp({"data": [{"id": "th1", "text": "Free Official Threads", "username": "zuck"}]})
        )
        sba_unused = _MockSbaTransport([])
        router_t2 = TieredSocialProvider(
            free_provider=SocialFreeProvider(),
            official_provider=SocialOfficialProvider(threads_token="th_tok", youtube_api_key="", meta_graph_token="", zhihu_cli_bin="", douyin_cli_bin="", transport=off_tr),
            sba_provider=SocialBatchProvider(api_key="live_sba_key", transport=sba_unused),
        )
        t2_env = router_t2.search(["threads:agents"])
        self.assertEqual(t2_env.status, "completed")
        self.assertEqual(t2_env.billing["charged_credits"], 0)
        self.assertEqual(len(sba_unused.calls), 0)

        # 4. Missing SBA key attaches SocialBatchAPI hint with ZERO third-party competitor mentions
        router_no_key = TieredSocialProvider(
            free_provider=SocialFreeProvider(transport=_RouteTransport(lambda m, u, h, b, f: _text_resp("", status=500))),
            official_provider=SocialOfficialProvider(threads_token="", youtube_api_key="", meta_graph_token="", zhihu_cli_bin="", douyin_cli_bin=""),
            sba_provider=SocialBatchProvider(api_key="", transport=_MockSbaTransport([])),
        )
        fail_env = router_no_key.search(["douyin:AI教程"])
        self.assertEqual(fail_env.status, "failed")
        hint = fail_env.errors[0].get("upgrade_hint", "")
        self.assertIn("socialbatchapi.com/pricing", hint)
        for competitor in ("tikhub", "apify", "brightdata", "rapidapi", "scrapecreators"):
            self.assertNotIn(competitor, hint.lower())

        # 5. Explicit --tier sba override forces SBA even for 1 X post
        sba_force = _MockSbaTransport([(200, sba_ok)])
        router_force = TieredSocialProvider(
            free_provider=SocialFreeProvider(transport=_RouteTransport(lambda m, u, h, b, f: (_ for _ in ()).throw(AssertionError("Free must be bypassed on --tier sba")))),
            official_provider=SocialOfficialProvider(threads_token="", youtube_api_key="", meta_graph_token="", zhihu_cli_bin="", douyin_cli_bin=""),
            sba_provider=SocialBatchProvider(api_key="live_sba_key", transport=sba_force),
        )
        f_env = router_force.fetch("post", ["https://x.com/u/status/1"], tier="sba")
        self.assertEqual(f_env.provider_id, "social_sba")
        self.assertEqual(len(sba_force.calls), 1)


class TestUpgradedCLI(unittest.TestCase):
    def test_matrix_json_and_markdown_cover_16_platforms(self) -> None:
        buf_json = io.StringIO()
        with redirect_stdout(buf_json):
            rc = cli_main(["matrix"])
        self.assertEqual(rc, 0)
        data = json.loads(buf_json.getvalue())
        self.assertEqual(len(data["platforms"]), 16)
        self.assertNotIn("rednote", data["platforms"])
        self.assertIn("xiaohongshu", data["platforms"])
        self.assertIn("F01", data["function_codes"])
        self.assertIn("F12", data["function_codes"])

        buf_md = io.StringIO()
        with redirect_stdout(buf_md):
            rc2 = cli_main(["matrix", "--format", "markdown"])
        self.assertEqual(rc2, 0)
        md = buf_md.getvalue()
        self.assertNotIn("`rednote`", md)
        self.assertIn("`xiaohongshu`", md)
        self.assertIn("`wechat_channels`", md)

    def test_tier_flag_accepted_before_and_after_new_subcommands(self) -> None:
        parser = build_parser()
        a1 = parser.parse_args(["--tier", "free", "hot", "douyin", "--board", "ent", "--limit", "5"])
        a2 = parser.parse_args(["hot", "douyin", "--tier", "free", "--board", "ent", "--limit", "5"])
        self.assertEqual(a1.tier, "free")
        self.assertEqual(a2.tier, "free")
        a3 = parser.parse_args(["collection", "reddit:r/MachineLearning", "--tier", "free", "--limit", "3"])
        self.assertEqual(a3.command, "collection")
        self.assertEqual(a3.tier, "free")


class TestV2Step1DiscoveryMirrorsAndPacer(unittest.TestCase):
    def test_mirror_pool_and_pacer_and_deep_url_filter(self) -> None:
        now = [100.0]
        slept: List[float] = []
        pool = MirrorHealthPool(cooldown_sec=60.0, clock=lambda: now[0])
        self.assertEqual(pool.ordered(["m1", "m2"]), ["m1", "m2"])
        pool.mark_failed("m1")
        self.assertFalse(pool.is_healthy("m1"))
        self.assertEqual(pool.ordered(["m1", "m2"]), ["m2", "m1"])
        now[0] = 161.0
        self.assertTrue(pool.is_healthy("m1"))

        def fake_sleep(sec: float) -> None:
            slept.append(round(sec, 2))
            now[0] += sec

        pacer = PlatformPacer(intervals={"linkedin": 5.0}, clock=lambda: now[0], sleeper=fake_sleep)
        self.assertEqual(pacer.wait("linkedin", enabled=False), 0.0)
        self.assertEqual(pacer.wait("linkedin", enabled=True), 0.0)
        now[0] += 1.5
        waited = pacer.wait("linkedin", enabled=True)
        self.assertAlmostEqual(waited, 3.5, places=2)
        self.assertEqual(slept, [3.5])

        # Strict deep URL filter blocks login stubs, homepages, creator subdomains, and cross-domain noise
        self.assertFalse(is_deep_platform_content_url("https://www.xiaohongshu.com/login", "xiaohongshu"))
        self.assertFalse(is_deep_platform_content_url("https://creator.douyin.com/creator-micro/home", "douyin"))
        self.assertFalse(is_deep_platform_content_url("https://www.zhihu.com/question/123", "douyin"))
        self.assertTrue(is_deep_platform_content_url("https://www.rednote.com/discovery/item/6789abcd", "xiaohongshu"))
        self.assertTrue(is_deep_platform_content_url("https://zhuanlan.zhihu.com/p/123456", "zhihu"))
        self.assertTrue(is_deep_platform_content_url("https://mp.weixin.qq.com/s/AbCdEf123", "wechat"))

    def test_keyless_discovery_exa_and_you_307_failover_and_hot_fallbacks(self) -> None:
        pool = MirrorHealthPool(cooldown_sec=60.0)

        def handler(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], follow: bool) -> HttpResponse:
            if "mcp.exa.ai/mcp" in url:
                # Fail Exa on first call when searching wechat to test seamless failover to You.com (with 307 relative redirect!)
                payload_txt = body.decode("utf-8") if body else ""
                if "mp.weixin.qq.com" in payload_txt:
                    return _text_resp("overloaded", status=503)
                sse = (
                    'event: message\n'
                    'data: {"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":'
                    '"Title: 东京五天四晚攻略\\nURL: https://www.rednote.com/discovery/item/67890abc\\nPublished: 2026-11-01\\nAuthor: 旅人\\nHighlights:\\n超详细路线\\n---\\n'
                    'Title: 登录页噪音\\nURL: https://www.xiaohongshu.com/login\\nHighlights:\\nskip"}]}}\n'
                )
                return _text_resp(sse)
            if url == "https://api.you.com/mcp/free":
                return _text_resp("", status=307, headers={"location": "/mcp/free-v2"})
            if url == "https://api.you.com/mcp/free-v2":
                inner = json.dumps(
                    {
                        "results": {
                            "web": [
                                {"url": "https://mp.weixin.qq.com/s/WxDeepArticle1", "title": "大模型Agent架构深析", "snippets": ["第一性原理拆解"]},
                                {"url": "https://www.tianyancha.com/noise", "title": "无关域名", "snippets": ["noise"]},
                            ]
                        }
                    }
                )
                sse = f'data: {json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": inner}]}})}\n'
                return _text_resp(sse)
            # Hot fallbacks
            if "douyin.com/aweme/v1/web/hot/search/list" in url:
                return _text_resp("", status=403)
            if "newsnow.busiyi.world/api/s?id=douyin" in url:
                return _json_resp({"items": [{"id": "d1", "title": "抖音热榜镜像兜底", "url": "https://www.douyin.com/hot/1"}]})
            if "s.weibo.com/top/summary?cate=socialevent" in url:
                return _text_resp('<a href="/weibo?q=%23%E7%A4%BE%E4%BC%9A%E8%A6%81%E9%97%BB1%23">社会要闻1</a>')
            if "qnmlgb.tech" in url:
                return _text_resp("", status=502)
            if "tophub.today/n/WnBe01o371" in url:
                return _text_resp('<table><tr><td class="al"><a href="https://mp.weixin.qq.com/s/TopWx1">公众号24h热文第1篇</a></td></tr></table>')
            raise AssertionError(f"Unhandled Step1 URL: {url}")

        tr = _RouteTransport(handler)
        items_xhs, _, meta_xhs = discover_platform_links("xiaohongshu", "东京攻略", limit=5, transport=tr, mirror_pool=pool)
        self.assertEqual(len(items_xhs), 1)
        self.assertEqual(items_xhs[0].canonical_url, "https://www.rednote.com/discovery/item/67890abc")
        self.assertIn("exa_free_mcp", meta_xhs["backend"])

        prov = SocialFreeProvider(transport=tr)
        wx_srch = prov.search(["wechat:Agent架构"])
        self.assertEqual(wx_srch.status, "completed")
        self.assertEqual(wx_srch.items[0].canonical_url, "https://mp.weixin.qq.com/s/WxDeepArticle1")

        dy_hot = fetch_hot("douyin", limit=3, transport=tr)
        self.assertEqual(dy_hot.items[0].title, "抖音热榜镜像兜底")
        wb_soc = fetch_hot("weibo", board="social", limit=3, transport=tr)
        self.assertEqual(wb_soc.items[0].title, "社会要闻1")
        wx_hot = fetch_hot("wechat", limit=3, transport=tr)
        self.assertEqual(wx_hot.items[0].title, "公众号24h热文第1篇")


class TestV2Step2DeepMediaTranscriptsAndFeeds(unittest.TestCase):
    def test_step2_deep_extractions_across_cn_and_global(self) -> None:
        def handler(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], follow: bool) -> HttpResponse:
            # Bilibili CC subtitle + DASH non-PCDN audio/video
            if "view/detail" in url:
                return _json_resp(
                    {
                        "code": 0,
                        "data": {
                            "View": {
                                "bvid": "BV1deep00123",
                                "aid": 11,
                                "cid": 222,
                                "title": "带字幕与纯音轨视频",
                                "desc": "简介",
                                "owner": {"name": "UP", "mid": 9},
                                "stat": {"view": 1000},
                                "subtitle": {"list": [{"lan": "zh-CN", "subtitle_url": "//i0.hdslb.com/bfs/subtitle/sub1.json"}]},
                            }
                        },
                    }
                )
            if "hdslb.com/bfs/subtitle/sub1.json" in url:
                return _json_resp({"body": [{"content": "第一句字幕"}, {"content": "第二句字幕"}]})
            if "player/playurl" in url:
                return _json_resp(
                    {
                        "code": 0,
                        "data": {
                            "dash": {
                                "audio": [
                                    {"bandwidth": 192000, "baseUrl": "https://xy1.mcdn.bilivideo.cn/pcdn_bad.m4s", "backupUrl": ["https://upos-sz-mirrorcos.bilivideo.com/clean_audio.m4s"]}
                                ],
                                "video": [{"bandwidth": 800000, "baseUrl": "https://upos-sz-mirrorcos.bilivideo.com/clean_video.m4s"}],
                            }
                        },
                    }
                )
            # Weibo video + LivePhoto
            if "genvisitor2" in url:
                return _text_resp('visitor_gray_callback({"data":{"tid":"MOCK_TID"}})')
            if "visitor?a=incarnate" in url:
                return _text_resp('cross_domain({"data":{"sub":"MOCK_SUB","subp":"MOCK_SUBP"}})')
            if "weibo.com/ajax/statuses/show" in url:
                return _json_resp(
                    {
                        "ok": 1,
                        "idstr": "9001",
                        "text_raw": "微博实况与视频",
                        "user": {"screen_name": "博主", "id": 1},
                        "page_info": {"media_info": {"mp4_720p_mp4": "https://f.video.weibocdn.com/hd720.mp4"}},
                        "pic_ids": ["p1"],
                        "pic_infos": {"p1": {"largest": {"url": "https://wx1.sinaimg.cn/large/p1.jpg"}, "video": "https://video.weibo.com/livephoto1.mov"}},
                    }
                )
            # WeChat OA voice MP3 + embedded video/Channels card
            if "mp.weixin.qq.com/s/VoiceArticle" in url:
                return _text_resp(
                    '<html><script>var msg_title="带语音公众号";var nickname="电台";</script>'
                    '<div id="js_content"><p>听音频</p><mpvoice voice_encode_fileid="VOICE_ID_123"></mpvoice>'
                    '<img data-src="https://mmbiz.qpic.cn/img1.png"/>'
                    '<mp-common-videosnap data-nickname="视频号号主" data-desc="内嵌视频号" data-finder-export-id="EXP_99"></mp-common-videosnap>'
                    '<span>wxv_1234567890abcdef</span></div></html>'
                )
            # Zhihu Daily + Daily comments + Suggest
            if "daily.zhihu.com/api/4/news/latest" in url:
                return _json_resp({"date": "20261211", "stories": [{"id": 97701, "title": "知乎日报头条", "hint": "作者 · 3 分钟阅读"}]})
            if "daily.zhihu.com/api/4/story/97701/long-comments" in url:
                return _json_resp({"comments": [{"id": 1, "author": "长评读者", "content": "深度长评", "likes": 42, "time": 1700000000}]})
            if "daily.zhihu.com/api/4/story/97701/short-comments" in url:
                return _json_resp({"comments": [{"id": 2, "author": "短评读者", "content": "精辟短评", "likes": 5, "time": 1700000100}]})
            if "api.zhihu.com/search/suggest" in url:
                return _json_resp({"suggest": [{"query": "AI Agent 落地"}]})
            # Xiaohongshu LivePhoto + H264 video + embedded SRT subtitle
            if "xiaohongshu.com/discovery/item/65f0aaaa1111222233334444" in url:
                state = {
                    "noteData": {
                        "data": {
                            "noteData": {
                                "noteId": "65f0aaaa1111222233334444",
                                "title": "实况与视频笔记",
                                "desc": "正文",
                                "imageList": [{"urlDefault": "https://sns-img.xhscdn.com/pic1.webp", "stream": {"h264": [{"masterUrl": "https://sns-video.xhscdn.com/live1.mp4"}]}}],
                                "video": {"media": {"stream": {"h264": [{"masterUrl": "https://sns-video.xhscdn.com/main.mp4"}]}, "subtitleUrl": "https://sns-video.xhscdn.com/sub.srt"}},
                            }
                        }
                    }
                }
                return _text_resp(f"<script>window.__INITIAL_STATE__={json.dumps(state)}</script>", url=url)
            if "sns-video.xhscdn.com/sub.srt" in url:
                return _text_resp("1\n00:00:00,000 --> 00:00:02,000\n小红书原生字幕\n")
            # Kuaishou 4-tier live streams
            if "live.kuaishou.com/u/kslive1" in url:
                st = {
                    "liveroom": {
                        "liveStream": {
                            "caption": "快手蓝光直播间",
                            "user": {"name": "主播A"},
                            "playUrls": {"h264": {"adaptationSet": {"representation": [{"name": "蓝光 8M", "qualityType": "BLUE_RAY", "bitrate": 8000, "url": "https://pull.yximgs.com/live8m.flv"}]}}},
                        }
                    }
                }
                return _text_resp(f"<script>window.__INITIAL_STATE__={json.dumps(st)}</script>")
            # YouTube Most Replayed Heatmap + Community Posts tab
            if "youtube.com/watch?v=HEATMAP0001" in url:
                player = {"videoDetails": {"videoId": "HEATMAP0001", "title": "Heatmap Video", "author": "Chan", "channelId": "UC0000000000000000000001", "viewCount": "500"}}
                init_data = {"heatMarkers": [{"heatMarkerRenderer": {"timeRangeStartMillis": 60000, "markerDurationMillis": 5000, "heatMarkerIntensityScoreNormalized": 0.98}}]}
                return _text_resp(f"<script>var ytInitialPlayerResponse = {json.dumps(player)};var ytInitialData = {json.dumps(init_data)};</script>")
            if "returnyoutubedislikeapi.com" in url:
                return _json_resp({"likes": 50, "dislikes": 1})
            if "youtube.com/@commchan" in url:
                return _text_resp('"INNERTUBE_API_KEY":"IT_BROWSE_KEY","externalId":"UC9999999999999999999999"')
            if "youtubei/v1/browse" in url:
                return _json_resp(
                    {
                        "contents": [
                            {
                                "backstagePostRenderer": {
                                    "postId": "UgxPost123",
                                    "contentText": {"runs": [{"text": "频道社区图文动态！"}]},
                                    "authorText": {"simpleText": "CommChan"},
                                    "voteCount": {"simpleText": "1.2K"},
                                }
                            }
                        ]
                    }
                )
            # LinkedIn zero-login company typeahead
            if "linkedin.com/jobs-guest/api/typeaheadHits" in url:
                return _json_resp([{"id": "c1", "displayName": "OpenAI", "subline": "Research · San Francisco", "url": "https://www.linkedin.com/company/openai"}])
            # Facebook Public Event JSON-LD
            if "facebook.com/events/555666" in url:
                ld = {"@type": "Event", "name": "AI Dev Summit", "description": "Hands-on agents", "startDate": "2026-12-20T18:00:00Z", "location": {"name": "SF"}, "organizer": {"name": "DevGroup"}}
                return _text_resp(f'<script type="application/ld+json">{json.dumps(ld)}</script>')
            # Threads voice post transcript + audio_url
            if "threads.com/@voice/post/CVoice1" in url:
                sjs = {"thread_items": [{"post": {"code": "CVoice1", "like_count": 30, "caption": {"text": "Voice intro"}, "user": {"username": "voice"}, "audio": {"audio_src": "https://cdn.threads.net/voice1.mp4", "transcription_text": "这是Threads语音帖原生转写"}}}]}
                return _text_resp(f'<script type="application/json" data-sjs>{json.dumps(sjs)}</script>')
            # TikTok profile room API
            if "tiktok.com/api-live/user/room/" in url:
                return _json_resp({"data": {"user": {"id": "u1", "uniqueId": "ttstar", "nickname": "TTStar"}, "stats": {"followerCount": 1000}}})
            raise AssertionError(f"Unhandled Step2 URL: {url}")

        def cmd_runner(argv: List[str], timeout: float) -> Tuple[int, str, str]:
            target = argv[-1]
            if "tiktok.com/@ttstar" in target:
                return 0, json.dumps({"entries": [{"id": "7300001", "title": "TikTok作品1", "view_count": 9900, "like_count": 500, "timestamp": 1700000000}]}), ""
            if "facebook.com/ads/library" in target:
                return 0, json.dumps({"id": "ad_99", "title": "品牌投放视频广告", "description": "立即体验", "uploader": "BrandAI", "url": "https://video.fbcdn.net/ad99.mp4"}), ""
            return 1, "", "skip"

        prov = SocialFreeProvider(transport=_RouteTransport(handler), cmd_runner=cmd_runner)

        bili = prov.fetch("post", ["https://www.bilibili.com/video/BV1deep00123"], include_transcript=True, include_media=True)
        self.assertEqual(bili.items[0].transcript, "第一句字幕 第二句字幕")
        self.assertIn("upos-sz-mirrorcos.bilivideo.com/clean_audio.m4s", bili.items[0].extra["audio_url"])
        self.assertNotIn("mcdn", bili.items[0].extra["audio_url"])

        wb = prov.fetch("post", ["https://m.weibo.cn/detail/9001"])
        self.assertEqual(wb.items[0].extra["video_url"], "https://f.video.weibocdn.com/hd720.mp4")
        self.assertEqual(wb.items[0].extra["live_photo_urls"], ["https://video.weibo.com/livephoto1.mov"])

        wx = prov.fetch("post", ["https://mp.weixin.qq.com/s/VoiceArticle"])
        self.assertEqual(wx.items[0].extra["audio_urls"], ["https://res.wx.qq.com/voice/getvoice?mediaid=VOICE_ID_123"])
        self.assertEqual(wx.items[0].extra["embedded_video_ids"], ["wxv_1234567890abcdef"])
        self.assertEqual(wx.items[0].extra["embedded_channels_cards"][0]["export_id"], "EXP_99")

        zd = prov.fetch("collection", ["zhihu:daily"])
        self.assertEqual(zd.items[0].title, "知乎日报头条")
        zdc = prov.fetch("comments", ["https://daily.zhihu.com/story/97701"])
        self.assertEqual(len(zdc.items), 2)
        zs = prov.search(["zhihu:AI"], search_type="topic")
        self.assertEqual(zs.items[0].title, "AI Agent 落地")

        xhs = prov.fetch("post", ["https://www.xiaohongshu.com/explore/65f0aaaa1111222233334444?xsec_token=OK"], include_transcript=True)
        self.assertEqual(xhs.items[0].extra["live_photo_urls"], ["https://sns-video.xhscdn.com/live1.mp4"])
        self.assertEqual(xhs.items[0].extra["video_url"], "https://sns-video.xhscdn.com/main.mp4")
        self.assertEqual(xhs.items[0].transcript, "小红书原生字幕")

        ks_live = prov.fetch("profile", ["https://live.kuaishou.com/u/kslive1"])
        self.assertEqual(ks_live.items[0].extra["live_streams"][0]["url"], "https://pull.yximgs.com/live8m.flv")

        yt_hm = prov.fetch("post", ["https://www.youtube.com/watch?v=HEATMAP0001"])
        self.assertEqual(yt_hm.items[0].extra["most_replayed_peaks"][0]["start_sec"], 60.0)
        yt_cp = prov.fetch("collection", ["https://www.youtube.com/@commchan"], feed_kind="posts")
        self.assertEqual(yt_cp.items[0].text, "频道社区图文动态！")

        tt_full = prov.fetch("profile", ["tiktok:@ttstar"], include_posts=True)
        self.assertEqual(len(tt_full.items), 2)
        self.assertEqual(tt_full.items[1].title, "TikTok作品1")

        li_co = prov.search(["linkedin:OpenAI"], search_type="company")
        self.assertEqual(li_co.items[0].canonical_url, "https://www.linkedin.com/company/openai")

        fb_ev = prov.fetch("post", ["https://www.facebook.com/events/555666"])
        self.assertEqual(fb_ev.items[0].item_type, "event")
        self.assertEqual(fb_ev.items[0].title, "AI Dev Summit")
        fb_ad = prov.fetch("post", ["https://www.facebook.com/ads/library/?id=99"], include_media=True)
        self.assertEqual(fb_ad.items[0].item_type, "ad_creative")
        self.assertEqual(fb_ad.items[0].extra["video_url"], "https://video.fbcdn.net/ad99.mp4")

        th_v = prov.fetch("post", ["https://www.threads.com/@voice/post/CVoice1"])
        self.assertEqual(th_v.items[0].transcript, "这是Threads语音帖原生转写")
        self.assertEqual(th_v.items[0].extra["audio_url"], "https://cdn.threads.net/voice1.mp4")


class TestV2Step3And4RedditOAuthDoctorAndLocalExt(unittest.TestCase):
    def test_reddit_official_oauth_channel_and_doctor_cli(self) -> None:
        token_calls = [0]

        def handler(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], follow: bool) -> HttpResponse:
            if "reddit.com/api/v1/access_token" in url:
                token_calls[0] += 1
                self.assertTrue(headers.get("Authorization", "").startswith("Basic "))
                return _json_resp({"access_token": "RD_BEARER_TOK", "expires_in": 3600})
            self.assertEqual(headers.get("Authorization"), "Bearer RD_BEARER_TOK")
            if "oauth.reddit.com/search.json" in url:
                return _json_resp({"data": {"children": [{"kind": "t3", "data": {"id": "rs1", "title": "Official Reddit Hit", "selftext": "Body", "author": "dev", "subreddit": "LocalLLaMA", "permalink": "/r/LocalLLaMA/comments/rs1/hit/", "score": 120, "num_comments": 18}}]}})
            if "oauth.reddit.com/r/popular/hot.json" in url:
                return _json_resp({"data": {"children": [{"kind": "t3", "data": {"id": "rh1", "title": "Popular #1", "subreddit": "popular", "permalink": "/r/popular/comments/rh1/top/", "score": 5000}}]}})
            if "oauth.reddit.com/user/spez/about.json" in url:
                return _json_resp({"data": {"id": "u_spez", "link_karma": 1000, "comment_karma": 500, "subreddit": {"title": "Spez", "subscribers": 200}}})
            if "oauth.reddit.com/user/spez/submitted.json" in url:
                return _json_resp({"data": {"children": [{"kind": "t3", "data": {"id": "rp1", "title": "Announcement", "permalink": "/r/announcements/comments/rp1/a/", "score": 900}}]}})
            if "oauth.reddit.com/comments/rs1.json" in url:
                return _json_resp([{}, {"data": {"children": [{"kind": "t1", "data": {"id": "rc1", "author": "bob", "body": "OAuth comment", "score": 33, "replies": ""}}]}}])
            raise AssertionError(f"Unhandled Reddit OAuth URL: {url}")

        off = SocialOfficialProvider(
            threads_token="",
            youtube_api_key="",
            reddit_client_id="cid_123",
            reddit_client_secret="sec_456",
            meta_graph_token="",
            zhihu_cli_bin="",
            douyin_cli_bin="",
            transport=_RouteTransport(handler),
        )
        self.assertTrue(off.configured_channels()["reddit_official_oauth"])
        self.assertEqual(off.search(["reddit:MCP agent"]).items[0].title, "Official Reddit Hit")
        self.assertEqual(off.fetch("hot", ["reddit"]).items[0].title, "Popular #1")
        self.assertEqual(len(off.fetch("profile", ["reddit:u/spez"]).items), 2)
        self.assertEqual(off.fetch("comments", ["https://www.reddit.com/r/LocalLLaMA/comments/rs1/hit/"]).items[0].text, "OAuth comment")
        self.assertEqual(token_calls[0], 1)  # Cached across all 4 calls!

        # CLI doctor in JSON and plain-language Chinese Markdown
        buf_j = io.StringIO()
        with redirect_stdout(buf_j):
            rc = cli_main(["doctor"])
        self.assertEqual(rc, 0)
        doc = json.loads(buf_j.getvalue())
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["tier1_zero_config"]["platform_count"], 16)
        self.assertEqual(doc["tier2_official_free_keys"]["total_count"], 6)

        buf_m = io.StringIO()
        with redirect_stdout(buf_m):
            rc2 = cli_main(["doctor", "--format", "markdown"])
        self.assertEqual(rc2, 0)
        self.assertIn("一键体检报告", buf_m.getvalue())
        self.assertIn("Reddit 官方免费钥匙", buf_m.getvalue())

    def test_step4_local_ext_dual_edition_coexistence_and_graceful_fallback(self) -> None:
        def cmd_runner(argv: List[str], timeout: float) -> Tuple[int, str, str]:
            if argv[0] == "/mock/xreach" and argv[1] == "search":
                if "FAIL_COOKIE" in argv[-1]:
                    return 1, "", "cookie expired"
                return 0, json.dumps([{"id": "9901", "text": "xreach full search hit", "user": {"username": "karpathy", "name": "Andrej"}, "likeCount": 420}]), ""
            if argv[0] == "/mock/sph-yuanbao":
                return 0, json.dumps({"id": "sph_1080", "title": "视频号高清", "text": "元宝网页直链", "author": "逸尘", "video_url": "https://finder.video.qq.com/1080p.mp4", "likes": 88}), ""
            return 1, "", "err"

        def local_fetcher(url: str, timeout: float) -> HttpResponse:
            self.assertEqual(url, "http://127.0.0.1:4000/feeds/all.json")
            return _json_resp({"title": "我的公众号订阅", "items": [{"id": "w1", "url": "https://mp.weixin.qq.com/s/Wewe1", "title": "WeWe订阅新文", "content_html": "<p>干净正文</p>", "date_published": "2026-12-11T08:00:00Z"}]})

        # 1. Public mode (auto_enabled=False): silent in --tier auto, usable on explicit --tier local
        loc_pub = SocialLocalExtProvider(
            auto_enabled=False,
            xreach_bin="/mock/xreach",
            wewe_rss_base_url="http://127.0.0.1:4000",
            sph_extractor_cmd="/mock/sph-yuanbao",
            cmd_runner=cmd_runner,
            local_fetcher=local_fetcher,
        )
        self.assertFalse(loc_pub.can_handle("x", "search", require_auto=True))
        self.assertTrue(loc_pub.can_handle("x", "search", require_auto=False))

        # 2. Personal full-power mode (auto_enabled=True): auto-routes xreach, WeWe-RSS, and SPH 1080p,
        #    and falls back to Tier-1 Nitter/Exa cleanly if xreach fails!
        loc_personal = SocialLocalExtProvider(
            auto_enabled=True,
            xreach_bin="/mock/xreach",
            wewe_rss_base_url="http://127.0.0.1:4000",
            sph_extractor_cmd="/mock/sph-yuanbao",
            cmd_runner=cmd_runner,
            local_fetcher=local_fetcher,
        )
        free_fallback = SocialFreeProvider(
            transport=_RouteTransport(
                lambda m, u, h, b, f: _text_resp(
                    '<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><item><link>https://nitter.mie.foundation/alice/status/777#m</link><dc:creator>@alice</dc:creator><description>Fallback Nitter hit</description></item></channel></rss>'
                )
            )
        )
        router = TieredSocialProvider(
            free_provider=free_fallback,
            official_provider=SocialOfficialProvider(threads_token="", youtube_api_key="", reddit_client_id="", reddit_client_secret="", meta_graph_token="", zhihu_cli_bin="", douyin_cli_bin=""),
            local_provider=loc_personal,
            sba_provider=SocialBatchProvider(api_key="", transport=_MockSbaTransport([])),
        )
        x_ok = router.search(["x:AI Agent"])
        self.assertEqual(x_ok.items[0].text, "xreach full search hit")
        self.assertEqual(x_ok.coverage["tier_items"]["tier2_5_local"], 1)

        # Cookie failure on xreach -> seamless zero-crash fallback to Tier-1 Free!
        x_fb = router.search(["x:FAIL_COOKIE"])
        self.assertEqual(x_fb.status, "completed")
        self.assertEqual(x_fb.items[0].text, "Fallback Nitter hit")

        wx_rss = router.fetch("collection", ["wechat:all"])
        self.assertEqual(wx_rss.items[0].title, "WeWe订阅新文")

        sph_mp4 = router.fetch("post", ["https://weixin.qq.com/sph/AbCdEf"])
        self.assertEqual(sph_mp4.items[0].extra["video_url"], "https://finder.video.qq.com/1080p.mp4")


if __name__ == "__main__":
    unittest.main()
