"""Check both the requested object and the public search service state."""
import json
import unittest
from unittest.mock import Mock, patch

from yichen_research.core.normalize import render_envelope_markdown
from yichen_research.core.state import aggregate_for_agent
from yichen_research.providers.social_free import discovery as d
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.catalog import ALL_SOCIAL_PLATFORMS
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_official.adapter import SocialOfficialProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider


def reply(body, status=200):
    raw = body if isinstance(body, str) else json.dumps(body)
    return HttpResponse(status, "", {}, raw.encode())


INDEX_URL = "https://api.anysearch.com/v1/search"


def results(*rows):
    return reply({"code": 0, "data": {"results": [
        {"url": row, "title": "Entry", "snippet": "Sample"} if isinstance(row, str) else row
        for row in rows]}})


def index_only(batch):
    """Leave native and chart lookups unavailable so only the direct index can supply results."""
    return lambda method, url, *_: batch if url == INDEX_URL else reply({}, 503)


class XiaohongshuShareTests(unittest.TestCase):
    note_id = "65f012345678901234567890"
    bare = "https://www.xiaohongshu.com/explore/" + note_id
    shared = bare + "?xsec_token=TEST_SHARE"

    @staticmethod
    def page(note):
        state = {"noteData": {"data": {"noteData": note}}}
        return reply(f"<script>window.__INITIAL_STATE__={json.dumps(state)}</script>")

    def test_missing_share_parameter_gives_a_remedy_before_network(self):
        wire = Mock(side_effect=AssertionError("missing share must not be fetched"))
        free = SocialFreeProvider(transport=wire)
        for action in ("post", "preview"):
            result = free.fetch(action, [self.bare])
            self.assertEqual(result.errors[0]["code"], "fresh_share_required")
            self.assertIn("setup xiaohongshu", result.errors[0]["message"])
        wire.assert_not_called()

    def test_blocked_expired_and_limited_shares_are_distinct_and_not_retried_as_paid(self):
        for status, code in ((403, "public_access_required"), (404, "share_unavailable"),
                             (429, "public_read_limited"), (200, "share_unavailable")):
            with self.subTest(status=status):
                wire = Mock(return_value=reply("<html></html>", status))
                free = SocialFreeProvider(transport=wire)
                result = free.fetch("post", [self.shared])
                self.assertEqual(result.errors[0]["code"], code)
                self.assertNotIn("TEST_SHARE", json.dumps(result.to_public_dict()))
                router = TieredSocialProvider(api_key="fixture", free_provider=free)
                with patch.object(router, "_safe_sba_call") as paid:
                    self.assertEqual(router.fetch("post", [self.shared]).status, "failed")
                    paid.assert_not_called()

    def test_wrong_or_empty_note_cannot_replace_a_requested_note(self):
        for note in ({"noteId": "65f099998888777766665555", "title": "Other note"},
                     {"noteId": self.note_id, "interactInfo": {"likedCount": "42"}},
                     {"title": "No verifiable ID"}):
            result = SocialFreeProvider(transport=Mock(return_value=self.page(note))).fetch("post", [self.shared])
            self.assertFalse(result.items)
            self.assertEqual(result.errors[0]["code"], "public_parse_failed")

    def test_keyed_note_and_media_only_note_are_still_usable(self):
        note = {"noteId": self.note_id, "imageList": [{"urlDefault": "https://example.org/image"}]}
        detail = {"note": {"noteDetailMap": {self.note_id: {"note": {"title": "Matching note"}}}}}
        for page in (self.page(note), reply(f"<script>window.__INITIAL_STATE__={json.dumps(detail)}</script>")):
            item = SocialFreeProvider(transport=Mock(return_value=page)).fetch("post", [self.shared]).items[0]
            self.assertEqual(item.item_id, self.note_id)
            self.assertEqual(item.canonical_url, self.bare)

    def test_short_link_must_resolve_to_a_note_on_the_same_platform(self):
        wire = Mock(return_value=HttpResponse(302, "", {"location": self.shared.replace(
            "www.xiaohongshu.com", "other.example")}, b""))
        result = SocialFreeProvider(transport=wire).fetch("post", ["https://xhslink.com/a/example"])
        self.assertEqual(result.errors[0]["code"], "invalid_target")
        self.assertEqual(wire.call_count, 1)


class ContentIdentityTests(unittest.TestCase):
    def test_routes_require_a_deep_link_on_all_platforms(self):
        pairs={
            "bilibili":("www.bilibili.com/video/BV1GJ411x7h7/", "space.bilibili.com/1212"),
            "weibo":("weibo.com/2/detail/5375267133718851","app.weibo.com/detail/2qiQRa"),
            "wechat":("mp.weixin.qq.com/s/Abc_12","mp.weixin.qq.com/s?source=test"),
            "zhihu":("www.zhihu.com/question/123/answer/456","www.zhihu.com/signin?next=/question/123"),
            "douyin":("www.douyin.com/video/7654034913351518655","www.douyin.com/user/demo"),
            "xiaohongshu":("www.rednote.com/zh/discovery/item/6789abcd","www.rednote.com/zh"),
            "wechat_channels":("channels.weixin.qq.com/finder-preview/pages/sph?id=Example","channels.weixin.qq.com/effect/home"),
            "kuaishou":("www.kuaishou.com/short-video/3abc001","www.kuaishou.com/brilliant"),
            "youtube":("www.youtube.com/watch?v=dQw4w9WgXcQ","www.youtube.com/watch?list=List"),
            "reddit":("www.reddit.com/r/news/comments/ab12/title/","www.reddit.com/r/news/"),
            "x":("x.com/demo/status/12345?s=20","x.com/home?status=12345"),
            "tiktok":("www.tiktok.com/@demo/video/12345","www.tiktok.com/@demo"),
            "linkedin":("www.linkedin.com/posts/demo_11","www.linkedin.com/in/demo/"),
            "instagram":("www.instagram.com/reel/CODE_12/","www.instagram.com/accounts/login/?next=/p/test"),
            "facebook":("www.facebook.com/name/videos/slug/1234/","www.facebook.com/name/videos/"),
            "threads":("www.threads.com/@demo/post/P1/story/","www.threads.com/@demo"),
        }
        self.assertEqual(set(pairs),set(ALL_SOCIAL_PLATFORMS))
        for p,(yes,no) in pairs.items():
            with self.subTest(platform=p):
                self.assertTrue(d.is_deep_platform_content_url("https://"+yes,p))
                self.assertFalse(d.is_deep_platform_content_url("https://"+no,p))
                self.assertFalse(d.is_deep_platform_content_url("https://user@"+yes,p))
                self.assertFalse(d.is_deep_platform_content_url("https://"+yes.split("/")[0]+"/login.html?id=test",p))

    def test_wechat_distinct_share_ids_and_query_variants(self):
        a="https://channels.weixin.qq.com/finder-preview/pages/sph?id=A"
        b="https://weixin.qq.com/sph/B"
        batch=results(a,a+"&utm_source=test","https://weixin.qq.com/sph/A","https://channels.weixin.qq.com/mobile/mobile.html",b)
        items,_,_=d.discover_platform_links("wechat_channels","demo",transport=lambda *_:batch,limit=2,
                                            mirror_pool=d.MirrorHealthPool())
        self.assertEqual([i.canonical_url for i in items],[a,b])

    def test_permalinks_distinguish_articles_and_video_ids(self):
        for p,a,b in [("wechat","https://mp.weixin.qq.com/s?__biz=demo&mid=12&idx=1&sn=a",
                       "https://mp.weixin.qq.com/s?__biz=demo&mid=12&idx=2&sn=b"),
                      ("youtube","https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                       "https://www.youtube.com/watch?v=3JZ_D3ELwOQ"),
                      ("facebook","https://www.facebook.com/watch/?v=111","https://www.facebook.com/watch/?v=222")]:
            with self.subTest(platform=p):
                items,_,_=d.discover_platform_links(p,"q",transport=lambda *_:results(a,a+"&utm_source=other",b),
                                                    limit=2,mirror_pool=d.MirrorHealthPool())
                self.assertEqual([i.canonical_url for i in items],[a,b])

    def test_user_and_company_intent(self):
        for p,kind,yes,no in [
            ("linkedin","company","www.linkedin.com/company/example/","www.linkedin.com/company/example/jobs/"),
            ("linkedin","user","www.linkedin.com/in/user/","www.linkedin.com/in/user/recent-activity/"),
            ("linkedin","jobs","www.linkedin.com/jobs/view/example-12345678","www.linkedin.com/jobs/view/"),
            ("weibo","user","weibo.com/u/1234567","weibo.com/u/1234567/status/12345")]:
            with self.subTest(kind=kind):
                raw=results("https://"+no,"https://"+yes)
                items,_,_=d.discover_platform_links(p,"test",search_type=kind,transport=lambda *_:raw,limit=1,
                                                    mirror_pool=d.MirrorHealthPool())
                self.assertEqual([i.canonical_url for i in items],["https://"+yes])


class DiscoveryStateTests(unittest.TestCase):
    def test_x_rate_limited_rss_is_skipped_during_cooldown(self):
        clock = [0.0]
        mie = "https://nitter.mie.foundation/search/rss?f=tweets&q=Public"
        post = "https://x.com/alice/status/777"
        media = "https://api.fxtwitter.com/2/profile/Public/media"
        def serve(method, url, *_):
            if url == mie:
                if clock[0] < 30:
                    return reply({}, 429)
                return reply("<rss><channel><item><link>/alice/status/777</link>"
                             "<description>Public post</description></item></channel></rss>")
            if url == media:
                return reply({}, 503)
            self.assertEqual(url, INDEX_URL)
            return results({"url": post, "title": "Public post"})
        wire = Mock(side_effect=serve)
        free = SocialFreeProvider(transport=wire)
        free.allow_sources = ("nitter", "anysearch")
        free.discovery_pool = d.MirrorHealthPool(cooldown_sec=30, clock=lambda: clock[0])
        for _ in range(2):
            result = free.search(["x:Public"], limit=1, read_limit=1)
            self.assertEqual(result.items[0].canonical_url, post)
            self.assertIn("public_search_limited", result.coverage["warnings"])
        self.assertEqual([c.args[1] for c in wire.call_args_list], [mie, media, INDEX_URL, media, INDEX_URL])
        clock[0] = 31
        recovered = free.search(["x:Public"], limit=1)
        self.assertEqual([i.canonical_url for i in recovered.items], [post])
        self.assertEqual(recovered.items[0].extra["content_scope"], "rss_excerpt")
        self.assertEqual([c.args[1] for c in wire.call_args_list], [mie, media, INDEX_URL, media, INDEX_URL, mie])

    def test_x_search_does_not_invent_or_duplicate_status_links(self):
        links = ("https://external.example/a/status/777", "/login", "/a/status/123#m",
                 "https://x.com/a/status/123", "https://nitter.mie.foundation/b/status/456")
        xml = "<rss><channel>" + "".join(
            f"<item><link>{link}</link><description>Post</description></item>" for link in links
        ) + "</channel></rss>"
        wire = Mock(return_value=reply(xml))
        free = SocialFreeProvider(transport=wire)
        self.assertFalse(free.search(["x:Post"], read_limit=0, no_index=True).items)
        wire.assert_not_called()
        result = free.search(["x:Post"], limit=2, allow_sources=("nitter",))
        self.assertEqual([c.args[1] for c in wire.call_args_list],
                         ["https://nitter.mie.foundation/search/rss?f=tweets&q=Post"])
        self.assertEqual([i.item_id for i in result.items], ["123", "456"])

    def test_x_search_limits_are_preserved_when_no_index_entry_matches(self):
        def serve(method, url, *_):
            if url == "https://nitter.mie.foundation/search/rss?f=tweets&q=demo":
                return reply({}, 429)
            if url == "https://api.fxtwitter.com/2/profile/demo/media":
                return reply({}, 503)
            self.assertEqual(url, INDEX_URL)
            return results()
        wire = Mock(side_effect=serve)
        free = SocialFreeProvider(transport=wire)
        result = free.search(["x:demo"], limit=1, explain=True, allow_sources=("nitter", "anysearch"))
        self.assertEqual(result.errors[0]["code"], "public_search_limited")
        self.assertEqual([(step["route"], step["outcome"]) for step in result.coverage["attempts"]], [
            ("rss", "public_search_limited"), ("fx-media", "public_search_unavailable"),
            ("anonymous_index", "empty_result")])
        self.assertEqual(wire.call_count, 3)

    def test_linkedin_search_limit_pauses_native_and_detail_reads_but_not_the_index(self):
        now = [0.0]
        for mode, route in (("content", "jobs/view/demo-12345678"), ("company", "company/demo/")):
            with self.subTest(mode=mode):
                def serve(method, url, *_):
                    if "www.linkedin.com" in url:
                        return reply({}, 429)
                    return results("https://www.linkedin.com/" + route)
                wire = Mock(side_effect=serve)
                free = SocialFreeProvider(transport=wire)
                free.allow_sources = ("anysearch",)
                free.discovery_pool = d.MirrorHealthPool(cooldown_sec=60, clock=lambda: now[0])
                for _ in range(2):
                    result = free.search(["linkedin:Entry"], search_type=mode, limit=1, read_limit=2)
                    self.assertEqual(result.status, "partial")
                    self.assertIn("public_read_limited", result.coverage["warnings"])
                    self.assertEqual(result.items[0].extra["content_scope"], "snippet")
                self.assertEqual(sum("www.linkedin.com" in c.args[1] for c in wire.call_args_list), 1)
                now[0] += 61
                free.search(["linkedin:Entry"], search_type=mode, limit=1)
                self.assertEqual(sum("www.linkedin.com" in c.args[1] for c in wire.call_args_list), 2)

    def test_rate_limited_linkedin_location_search_cannot_be_widened(self):
        wire = Mock(return_value=reply({}, 429))
        result = SocialFreeProvider(transport=wire).search(["linkedin:Entry"], location="Taipei")
        self.assertEqual(result.errors[0]["code"], "public_read_limited")
        self.assertEqual(wire.call_count, 1)

    def test_index_relevance_is_checked_before_limiting_and_snippet_keeps_evidence(self):
        rows = results(
            {"title": "Other", "url": "https://www.kuaishou.com/short-video/aaa", "snippet": "Views"},
            {"title": "Camera", "url": "https://www.kuaishou.com/short-video/bbb",
             "snippet": "intro " * 120 + "自然摄影教学"})
        p = SocialFreeProvider(transport=index_only(rows))
        out=p.search(["kuaishou:摄影"],limit=1, allow_sources=("anysearch",))
        self.assertEqual(len(out.items),1)
        item=out.items[0]
        self.assertTrue(item.canonical_url.endswith("/bbb"))
        self.assertLessEqual(len(item.text),500)
        self.assertIn("摄影",item.text)
        self.assertEqual(item.to_public_dict()["extra"]["query_match"],"literal")

    def test_unrelated_lead_is_not_confirmed_and_never_charged(self):
        # A short word inside an unrelated English word is a false literal hit.
        weak = results({"title": "chairs", "url": "https://www.kuaishou.com/short-video/abc", "snippet": "Demo"})
        free = SocialFreeProvider(transport=index_only(weak))
        router=TieredSocialProvider(free_provider=free,api_key="fixture")
        with patch.object(router,"_safe_sba_call",side_effect=AssertionError("no paid request")):
            out=router.search(["kuaishou:AI"],limit=1, allow_sources=("anysearch",))
        self.assertEqual(out.status,"partial")
        self.assertIn("query_match_unconfirmed",out.coverage["warnings"])
        self.assertEqual(out.items[0].extra["query_match"],"unverified")
        self.assertIn("unverified",render_envelope_markdown(out))
        self.assertEqual(aggregate_for_agent(out.items)["top_items"][0]["query_match"],"unverified")

    def test_body_replaces_index_evidence_before_keyword_verdict(self):
        def wire(_method,url,*_):
            if "mp.weixin.qq.com" in url:
                return reply('<div id="js_content"><p>Useful data on the subject</p></div><script></script>')
            if url == INDEX_URL:
                return results("https://mp.weixin.qq.com/s/Example")
            return reply({}, 503)
        result=SocialFreeProvider(transport=wire).search(["wechat:useful"],read_limit=1,limit=1, allow_sources=("anysearch",))
        self.assertEqual(result.status,"completed")
        self.assertEqual(result.items[0].extra["query_match"],"literal")
        self.assertEqual(result.items[0].extra["content_scope"],"body")
        self.assertNotIn("query_match_unconfirmed",result.coverage["warnings"])

    def test_matching_duplicate_replaces_unverified_lead_before_limiting(self):
        post = "https://www.facebook.com/demo/posts/123"
        wire = Mock(return_value=results(
            post, {"title": "Learn Photography today", "url": post + "?utm_source=feed"}))
        out = SocialFreeProvider(transport=wire).search(
            ["facebook:photography"], limit=1, read_limit=0, explain=True, allow_sources=("anysearch",))
        self.assertEqual(out.status, "completed")
        self.assertEqual(out.coverage["attempts"][0]["count"], 1)
        self.assertEqual([item.canonical_url for item in out.items], [post])
        self.assertEqual(out.items[0].extra["query_match"], "literal")
        self.assertEqual(out.items[0].title, "Learn Photography today")
        self.assertEqual([c.args[1] for c in wire.call_args_list], [INDEX_URL])

    def check_error(self, response, code):
        wire = Mock(return_value=response)
        router = TieredSocialProvider(api_key="fixture", free_provider=SocialFreeProvider(transport=wire),
                                     official_provider=SocialOfficialProvider())
        with patch.object(router, "_safe_sba_call", side_effect=AssertionError("unexpected paid request")) as paid:
            result = router.search(["facebook:example"], allow_sources=("anysearch",))
        paid.assert_not_called()
        self.assertEqual([c.args[1] for c in wire.call_args_list], [INDEX_URL])
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.errors[0]["code"], code)
        self.assertNotIn("private payload", str(result.to_public_dict()))

    def test_limit_and_service_error_are_not_empty_results(self):
        for response in (reply({}, 429), reply({"code": 429}),
                         reply({"code": 1, "message": "rate limit, private payload"}),
                         reply({"code": 1, "message": "quota exhausted"})):
            self.check_error(response, "public_search_limited")
        self.check_error(reply({"code": 1, "message": "private payload"}), "public_search_unavailable")
        self.check_error(reply({"message": "private payload"}, 503), "public_search_unavailable")
        self.check_error(reply({"message": "private payload"}, 402), "public_quota_exhausted")

    def test_bad_response_shapes_distinct_from_no_match(self):
        for response in (reply("<html>"), reply({}), reply({"code": 0}), reply({"code": 0, "data": []}),
                         reply({"code": 0, "data": {"results": {}}}), results({"title": "No URL"})):
            self.check_error(response, "public_parse_failed")
        self.check_error(results(), "empty_result")

    def test_legacy_rpc_body_is_not_used_as_search_evidence(self):
        link = "https://www.facebook.com/demo/posts/123"
        for text in (f"Title: example\nURL: {link}\nHighlights:\nprivate payload",
                     json.dumps({"results": {"web": [{"title": "example", "url": link}]}})):
            body = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": text}]}}
            for raw in (body, "data: " + json.dumps(body) + "\n"):
                self.check_error(reply(raw), "public_parse_failed")

    def test_index_redirect_is_never_followed_or_retried(self):
        for location in ("/alternate", "https://other.example/search"):
            self.check_error(HttpResponse(307, INDEX_URL, {"location": location}, b""),
                             "public_search_unavailable")

    def test_usable_index_keeps_native_limit_visible(self):
        post = "https://www.linkedin.com/jobs/view/demo-12345678"
        wire = Mock(side_effect=[reply({}, 429), results(post)])
        provider = SocialFreeProvider(transport=wire)
        result = provider.search(["linkedin:Entry"], limit=1, read_limit=0, explain=True, allow_sources=("anysearch",))
        self.assertEqual([item.canonical_url for item in result.items], [post])
        self.assertTrue(provider.discovery_pool.limited("linkedin_public"))
        self.assertIn("public_read_limited", result.coverage["warnings"])
        self.assertEqual(result.items[0].extra["content_scope"], "snippet")
        self.assertEqual(wire.call_args_list[-1].args[1], INDEX_URL)
        self.assertEqual(wire.call_count, 2)

    def test_official_retry_after_public_limit_still_cannot_charge(self):
        official=SocialOfficialProvider(threads_token="fixture",transport=Mock(side_effect=TimeoutError()))
        router=TieredSocialProvider(api_key="fixture",official_provider=official,
                                    free_provider=SocialFreeProvider(transport=lambda *_:reply({}, 429)))
        with patch.object(router,"_safe_sba_call",side_effect=AssertionError("unexpected paid search")) as paid:
            result=router.search(["threads:test"], allow_sources=("anysearch",))
        self.assertEqual(result.status,"failed")
        paid.assert_not_called()

    def test_scoped_location_is_never_dropped_on_failure(self):
        router=TieredSocialProvider(api_key="fixture",free_provider=SocialFreeProvider(transport=Mock(side_effect=TimeoutError())))
        with patch.object(router,"_safe_sba_call",side_effect=AssertionError("unscoped paid search")) as paid:
            self.assertEqual(router.search(["linkedin:ai"],location="Taipei").status,"failed")
        paid.assert_not_called()

    def test_channels_invalid_payload_not_rerouted(self):
        router=TieredSocialProvider(api_key="fixture",free_provider=SocialFreeProvider(
            transport=lambda *_:reply({"errCode":0,"data":{}})))
        with patch.object(router,"_safe_sba_call",side_effect=AssertionError("no surprise charge")) as paid:
            result=router.fetch("post",["https://weixin.qq.com/sph/ABC"])
        self.assertEqual(result.status,"failed")
        paid.assert_not_called()

    def test_rate_limited_engine_is_not_retried_during_cooldown(self):
        now=[12.0]
        pool=d.MirrorHealthPool(cooldown_sec=60,clock=lambda:now[0])
        post = "https://www.facebook.com/example/posts/345"
        wire = Mock(side_effect=[reply({}, 429), results(post)])
        for step, outcome in ((0, "public_search_limited"), (15, "cooldown")):
            now[0] = 12.0 + step
            attempts = []
            with self.assertRaises(d.PublicSourceError) as exc:
                d.discover_platform_links("facebook", "query", limit=3, transport=wire,
                                          mirror_pool=pool, attempts=attempts)
            self.assertEqual(exc.exception.code, "public_search_limited")
            self.assertEqual([a["outcome"] for a in attempts], [outcome])
            self.assertEqual(wire.call_count, 1)
        now[0] = 12.0 + 61
        items, _, meta = d.discover_platform_links("facebook", "query", limit=3, transport=wire, mirror_pool=pool)
        self.assertEqual([i.canonical_url for i in items], [post])
        self.assertNotIn("public_search_limited", meta["warnings"])
        self.assertEqual([c.args[1] for c in wire.call_args_list], [INDEX_URL, INDEX_URL])

    def test_rate_state_does_not_leak_between_offline_fixtures(self):
        free=SocialFreeProvider(transport=lambda *_:reply({}, 429))
        first = free.search(["facebook:one"], allow_sources=("anysearch",))
        self.assertEqual(first.errors[0]["code"], "public_search_limited")
        other=SocialFreeProvider(transport=lambda *_:results("https://www.facebook.com/test/posts/123"))
        self.assertEqual(len(other.search(["facebook:two"],limit=1, allow_sources=("anysearch",)).items),1)

    def test_subreddit_search_never_includes_other_communities(self):
        rows=results("https://www.reddit.com/r/music/comments/abc/title/",
                 "https://www.reddit.com/r/AI/comments/xyz/title/")
        free = SocialFreeProvider(transport=index_only(rows))
        result=free.search(["reddit:r/AI AI"],limit=1, allow_sources=("anysearch",))
        self.assertEqual([it.canonical_url for it in result.items],["https://www.reddit.com/r/AI/comments/xyz/title/"])

    def test_channels_search_enrichment_keeps_share_scope(self):
        def wire(method,url,*_):
            if url == INDEX_URL:
                return results("https://weixin.qq.com/sph/validA","https://weixin.qq.com/sph/validB")
            self.assertIn("get_feed_info",url)
            return reply({"errCode":0,"data":{"feedInfo":{"description":"real description","likeCountFmt":"0"},
                                               "authorInfo":{"nickname":"demo"}}},201)
        free=SocialFreeProvider(transport=wire)
        result=free.search(["wechat_channels:demo"],limit=2,read_limit=1, allow_sources=("anysearch",))
        self.assertEqual([x.extra["content_scope"] for x in result.items],["share_metadata","snippet"])
        self.assertEqual(result.items[0].text,"real description")
        self.assertEqual(result.items[0].metrics["likes"],0)

    def test_rate_limited_optional_read_stops_batch_and_keeps_index(self):
        from yichen_research.core.interface import NormalizedItem
        wire=Mock(return_value=reply({},429))
        free=SocialFreeProvider(transport=wire)
        items=[NormalizedItem("social","social_free","linkedin","search_hit",
                              "https://www.linkedin.com/jobs/view/"+str(7777700+i),title="Job") for i in range(3)]
        free._search_one=Mock(return_value=(items,{},{}))
        result=free.search(["linkedin:jobs"],limit=3,read_limit=3)
        self.assertEqual(len(result.items),3)
        self.assertEqual(wire.call_count,1)
        self.assertEqual(result.status,"partial")
        self.assertIn("public_read_limited",result.coverage["warnings"])
        self.assertTrue(all(i.extra.get("content_scope")=="snippet" for i in result.items))

    def test_malformed_source_no_overwrite_when_body_unavailable(self):
        link="https://www.xiaohongshu.com/explore/0123456789abcdef12345678"
        free = SocialFreeProvider(transport=index_only(results(link)))
        result=free.search(["xiaohongshu:demo"],limit=1, allow_sources=("anysearch",))
        self.assertEqual(result.items[0].extra["content_scope"],"snippet")
        self.assertIn("fresh_share_required",result.coverage["warnings"])
        self.assertEqual(result.status,"partial")
