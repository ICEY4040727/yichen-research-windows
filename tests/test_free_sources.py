"""End-to-end routing contracts using small anonymous response fixtures."""
from datetime import datetime, timedelta, timezone
import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from yichen_research.cli import main
from yichen_research.core.access import setup_guide
from yichen_research.providers.social_free import (
    bili_lists, chart_sources, china_sources, discussion, platforms_cn,
    references, video_sources, visible, x_sources,
)
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.discovery import PublicSourceError
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_free.routes import SOURCES, routes


def response(payload, status=200, headers=None, url="https://example.org/"):
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    return HttpResponse(status, url, headers or {}, raw.encode())


def now(**delta):
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat()


def wire(*payloads):
    return Mock(side_effect=[x if isinstance(x, (Exception, HttpResponse)) else response(x) for x in payloads])


class ReadGuards(unittest.TestCase):
    def rejects(self, code, call, *args, **kwargs):
        with self.assertRaises(PublicSourceError) as failure:
            call(*args, **kwargs)
        self.assertEqual(failure.exception.code, code)

    def test_bv_resolution_falls_back_for_comments_but_never_on_mismatch_or_throttle(self):
        bv = "BV1GJ411x7h7"
        basic = {"code": 0, "data": {"aid": 99, "bvid": bv, "title": "demo"}}
        success = {"code": 0, "data": {"replies": [
            {"rpid": 13, "oid": 99, "content": {"message": "this is the right one"}}]}}
        calls = wire(response("", 502), basic, success)
        xs, _, _ = platforms_cn.bilibili_comments(bv, transport=calls)
        self.assertEqual([x.item_id for x in xs], ["13"])
        self.assertIn("/view?bvid=", calls.call_args_list[1].args[1])
        self.assertIn("oid=99&", calls.call_args_list[2].args[1])
        for obj, code in [({"code": -352}, "public_read_limited"),
                          ({"code": 0, "data": {"View": {"bvid": "wrong", "title": "conflict"}}},
                           "public_identity_mismatch")]:
            calls = wire(obj)
            self.rejects(code, platforms_cn.bilibili_comments, bv, transport=calls)
            self.assertEqual(calls.call_count, 1)

    def test_browser_subprocess_timeout_is_safe(self):
        self.rejects("browser_unavailable", visible.read, "zhihu", "https://zhuanlan.zhihu.com/p/123456",
                     Mock(side_effect=subprocess.TimeoutExpired(["sensitive command"], 90)))

    def test_wikidata_recovery_after_exhaustion_respects_scope(self):
        for disabled in (False, True):
            transport = wire({"search": [{"label": "Ada Lovelace", "id": "Q1"}]},
                             {"entities": {"Q1": {"claims": {"P6634": [{"mainsnak": {
                                 "property": "P6634", "datavalue": {"value": "ada-test"}}}]}}}})
            provider = SocialFreeProvider(transport)
            with patch("yichen_research.providers.social_free.adapter.discover_platform_links",
                       side_effect=PublicSourceError("public_search_unavailable", "index down")):
                env = provider.search(["linkedin:Ada Lovelace"], search_type="user", read_limit=0, no_index=disabled)
            self.assertEqual(len(env.items), 0 if disabled else 1)
            self.assertEqual(transport.call_count, 0 if disabled else 2)
            if env.items:
                self.assertEqual(env.items[0].extra["query_match"], "unverified")
                self.assertEqual(env.items[0].extra["public_source"], "wikidata")

    def test_force_source_and_browser_reject_other_tiers_and_modes_before_network(self):
        for argv in (
            ["posts", "x:20", "--free-source", "fx"],
            ["--tier", "sba", "posts", "x:20", "--free-source", "fx"],
            ["--tier", "official", "posts", "x:20", "--browser-read"],
            ["--tier", "free", "--provider", "social_sba", "posts", "x:20", "--free-source", "fx"],
            ["--tier", "free", "search", "--query", "x:demo", "--plan", "--free-source", "fx"],
            ["--tier", "free", "posts", "x:20", "--free-source", "fx", "--browser-read"],
        ):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(argv), 2)
                self.assertFalse(json.loads(out.getvalue())["ok"])

    def test_wrong_targets_and_billing_downgrade_rejected(self):
        transport, runner = Mock(side_effect=AssertionError), Mock(side_effect=AssertionError)
        provider = SocialFreeProvider(transport, runner)
        for command, target, source in [
            ("post", "https://mp.weixin.qq.com/s/abcdefghijklmnopqrst?key=secret", "apizero"),
            ("post", "https://mp.weixin.qq.com/s/" + "A" * 22, "apizero-archive"),
            ("post", "https://www.instagram.com/p/ABC/?utm_source=site", "oembed"),
            ("post", "https://www.facebook.com/ads/library/?id=12345678", "oembed"),
            ("post", "https://www.douyin.com/video/12345", "douyin-player"),
            ("post", "https://www.tiktok.com/@name/video/123456789?sec=1", "ytdlp"),
            ("profile", "douyin:username", "apizero"), ("profile", "bilibili:123", "fx"),
            ("post", "https://www.rednote.com/zh/discovery/item/012345678901234567890123?xsec_token=x", "ego"),
            ("comments", "https://www.youtube.com/watch?v=abcdefghijk&v=12345678901", "ytdlp"),
            ("hot", "bilibili", "ego"),
        ]:
            with self.subTest(target=target):
                env = provider.fetch(command, [target], free_source=source)
                self.assertFalse(env.items)
                self.assertEqual(env.status, "failed")
        env = provider.search(["linkedin:Jane Doe"], free_source="wikidata", no_index=True, search_type="user")
        self.assertEqual(env.errors[0]["code"], "public_index_disabled")
        self.assertFalse(provider.search(["facebook:video"], search_type="ads").items)
        transport.assert_not_called()
        runner.assert_not_called()

    def test_douyin_player_recovers_public_share_links_after_empty_detail(self):
        vid = "1234567890123456789"
        payload = {"err_no": 0, "data": {"video_title": "Public video", "iframe_code":
                   '<iframe src="https://open.douyin.com/player/video?vid=' + vid + '"></iframe>'}}
        for url in ("https://www.iesdouyin.com/share/video/" + vid + "/",
                    "https://m.douyin.com/video/" + vid,
                    "https://www.douyin.com/share/video/" + vid,
                    "https://www.douyin.com/video/" + vid + "?from_tab_name=main",
                    "https://www.douyin.com/note/" + vid):
            with self.subTest(url=url):
                transport = wire(response("<html></html>"), payload)
                env = SocialFreeProvider(transport, Mock(return_value=(1, "", ""))).fetch("post", [url])
                self.assertEqual(env.status, "partial")
                self.assertEqual(len(env.items), 1)
                got = env.items[0]
                self.assertEqual((got.item_id, got.text, got.extra["content_scope"]), (vid, None, "title"))
                kind = "note" if "/note/" in url else "video"
                self.assertEqual(got.canonical_url, f"https://www.douyin.com/{kind}/{vid}")
                self.assertIn("fallback_douyin-player", env.coverage["warnings"])
                self.assertEqual(transport.call_args.args[1].split("?")[1], "video_id=" + vid)

    def test_douyin_player_does_not_expand_untrusted_or_ambiguous_shares(self):
        transport = Mock(side_effect=AssertionError)
        vid = "1234567890123456789"
        url = "https://www.iesdouyin.com/share/video/" + vid
        for target in (url + "?token=ignore", url + "?modal_id=123", url + "/other", url + "#other",
                       url.replace("www.", "bad."), url.replace(".com/", ".com.example.org/"),
                       url.replace("www.", "guest@www."), url.replace(".com/", ".com:444/"),
                       url.replace("https:", "http:"), url.replace(vid, "12")):
            with self.subTest(target=target):
                self.rejects("invalid_target", video_sources.douyin_title, target, transport)
        transport.assert_not_called()

    def test_douyin_player_validates_frame_id_origin_and_duplicates(self):
        vid = "1234567890123456789"
        url = "https://open.douyin.com/player/video?vid=" + vid
        def grab(link):
            return video_sources.douyin_title(vid, wire({"err_no": 0, "data": {
                "video_title": "Public video", "iframe_code": '<iframe src="' + link + '"></iframe>'}}))
        item = grab(url)[0][0]
        self.assertEqual((item.title, item.text, item.extra["content_scope"]), ("Public video", None, "title"))
        for link in (url + "1", url + "&vid=" + vid, url.replace(".com", ".com.example.org")):
            self.rejects("public_identity_mismatch", grab, link)

    def test_douyin_author_validates_full_sec_uid_and_zero(self):
        uid = "MS4" + "a" * 32
        ok = {"code": 0, "data": {"sec_uid": uid, "nickname": "A", "follower_count": 0}}
        env = SocialFreeProvider(wire(ok)).fetch("profile", ["douyin:" + uid], include_posts=False)
        self.assertEqual(env.status, "partial")
        self.assertEqual((env.items[0].item_id, env.items[0].metrics["followers"]), (uid, 0))
        self.rejects("public_identity_mismatch", china_sources.douyin_author, uid + "1", wire(ok))

    def test_wechat_text_requires_explicit_source_and_rejects_item_switch(self):
        target = "https://mp.weixin.qq.com/s/" + "A" * 22
        article = {"url": target, "title": "Title", "content": "Example paragraph. " * 10}
        native = Mock(return_value=response("", 403))
        self.assertFalse(routes("wechat", "post", target, {}, native, Mock(), ""))
        self.assertFalse(SocialFreeProvider(native).fetch("post", [target]).items)
        self.assertEqual([c.args[1] for c in native.call_args_list], [target])
        self.assertNotIn("apizero-archive", SOURCES)
        self.rejects("unsupported_filter", routes, "wechat", "post", target, {}, native, Mock(), "apizero-archive")
        t = wire({"code": 0, "data": article})
        result = SocialFreeProvider(t).fetch("post", [target], free_source="apizero")
        self.assertEqual([x.text for x in result.items], [article["content"].strip()])
        self.assertEqual(result.items[0].extra["public_source"], "apizero")
        self.assertIn("third_party_text", result.coverage["warnings"])
        t.assert_called_once()
        method, endpoint, _, body, _, follow = t.call_args.args
        parsed = urlsplit(endpoint)
        self.assertEqual((method, body, follow), ("GET", None, False))
        self.assertEqual((parsed.netloc, parsed.path), ("v1.apizero.cn", "/api/content-extract"))
        self.assertEqual(parse_qs(parsed.query), {"url": [target]})
        for updates, code in (({"final_url": target + "X"}, "public_identity_mismatch"),
                              ({"content": "环境异常" + "A" * 200}, "empty_result")):
            self.rejects(code, china_sources.public_article, target, wire({"code": 0, "data": dict(article, **updates)}))

    def test_youtube_comments_shared_budget_parent_validation_and_runner(self):
        vid = "abcdefghijk"
        rows = [{"id": "c1", "parent": "root", "text": "parent", "like_count": 0},
                {"id": "bad", "parent": "foreign", "text": "other"},
                {"id": "c2", "parent": "c1", "text": "child"},
                {"id": "c2", "parent": "c1", "text": "duplicate"},
                {"id": "c3", "parent": "root", "text": "second"}]
        runner = Mock(return_value=(0, json.dumps({"id": vid, "comments": rows}), ""))
        for child, want in ((False, ["c1", "c3"]), (True, ["c1", "c2"])):
            xs, _, _ = video_sources.youtube_comments(vid, 2, child, "latest", runner)
            self.assertEqual([i.item_id for i in xs], want)
            argv = runner.call_args.args[0]
            for key in ("--simulate", "--skip-download", "--ignore-config", "--no-cookies", "--write-comments"):
                self.assertIn(key, argv)
            self.assertIn("comment_sort=new", " ".join(argv))
            self.assertNotIn("--cookies-from-browser", argv)
        self.assertEqual(xs[1].extra["parent_id"], "c1")
        self.rejects("public_identity_mismatch", video_sources.youtube_comments, "xxxdefghijk", 2, True,
                     "popular", runner)

    def test_video_tools_identify_the_exact_media(self):
        runner = Mock(return_value=(0, json.dumps({"id": "123456789", "title": "Public video"}), ""))
        for site, url in (("tiktok", "https://www.tiktok.com/@a/video/123456789"),
                          ("facebook", "https://www.facebook.com/demo/videos/123456789")):
            self.assertEqual(video_sources.video_metadata(site, url, runner)[0][0].extra["content_scope"], "title")
            self.rejects("public_identity_mismatch", video_sources.video_metadata, site, url + "0", runner)

    def test_browser_is_opt_in_and_requires_visible_content_and_closed_space(self):
        url = "https://zhuanlan.zhihu.com/p/123456"
        sample = {"path": "/p/123456", "origin": "https://zhuanlan.zhihu.com", "id": "123456",
                  "blocked": False, "body": "A clearly visible text body."}
        def run(closed=True, **updates):
            return visible.read("zhihu", url, lambda *_: (0, json.dumps(
                {"ok": True, "space_closed": closed, "data": dict(sample, **updates)}), ""))
        self.assertEqual(run()[0][0].text, sample["body"])
        self.rejects("browser_unavailable", run, closed=False)
        self.rejects("browser_gate", run, blocked=True)
        self.rejects("public_identity_mismatch", run, path="/p/567890")
        self.rejects("empty_result", run, body="short")
        self.assertFalse(routes("zhihu", "post", url, {}, Mock(), Mock(), ""))
        self.assertFalse(visible.supported("zhihu", url + "?auth=value"))
        self.assertFalse(visible.supported("xiaohongshu", url))

    def test_dedicated_charts_validate_type_timestamp_domain_and_deduplicate(self):
        good = {"title": "A", "url": "https://www.zhihu.com/question/123", "index": 2}
        data = {"type": "zhihu", "update_time": now(), "list": [
            good, good, dict(good, title="B"), dict(good, title="C", url="https://www.zhihu.com.example.org/question/3")]}
        chart = chart_sources.chart
        hits, _, meta = chart("uapi", "zhihu", "all", 10, wire(data))
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0].extra["hot_rank"], hits[0].extra["public_source"]), (2, "uapi"))
        self.assertTrue(meta["partial"])
        for stamp in (now(hours=1), now(hours=-9), "2024-01-01", None, 0):
            self.rejects("public_stale", chart, "uapi", "zhihu", "all", 5, wire(dict(data, update_time=stamp)))
        self.rejects("public_identity_mismatch", chart, "uapi", "douyin", "all", 1, wire(data))
        self.rejects("unsupported_filter", chart, "uapi", "zhihu", "search", 1, wire())
        self.rejects("public_read_limited", chart, "uapi", "zhihu", "all", 1, wire({"code": 429}))
        retired = Mock(side_effect=AssertionError("retired chart must never send a request"))
        self.assertNotIn("xxapi", SOURCES)
        self.rejects("unsupported_filter", chart, "xxapi", "douyin", "all", 1, retired)
        retired.assert_not_called()

    def test_apizero_detects_inner_failure_and_partial_board(self):
        data = {"platforms": {"zhihu": {"items": [
            {"rank": 1, "url": "https://www.zhihu.com/question/42", "title": "Question"}]}},
                "generated_at": now()}
        t = wire({"code": "200", "data": data})
        provider = SocialFreeProvider(t)
        env = provider.fetch("hot", ["zhihu"], free_source="apizero", explain=True)
        self.assertEqual((env.status, env.coverage["attempts"][0]["route"]), ("partial", "apizero"))
        self.assertEqual(t.call_args.args[0], "POST")
        self.assertFalse(t.call_args.args[5])
        self.assertEqual(json.loads(t.call_args.args[3])["platform"], "zhihu")
        for bad, code in (({"code": "404", "data": data}, "public_parse_failed"),
                          ({"code": 200, "data": dict(data, failed_platforms=["zhihu"])}, "empty_result")):
            self.rejects(code, chart_sources.chart, "apizero", "zhihu", "all", 1, wire(bad))

    def test_bili_metadata_author_resolution_and_paid_video_exclusion(self):
        bv = "BV1GJ411x7h7"
        record = {"bvid": bv, "title": "Title"}
        t = wire({"videos": [dict(record, bvid="BV1GJ411x7h1", is_ugc_pay=True), record]},
                 {"code": 0, "data": dict(record, owner={"mid": 123})})
        items, _, _ = china_sources.bilibili_author("123", t, include_posts=True, collection=True, limit=2)
        self.assertEqual([i.item_id for i in items], [bv])
        self.assertEqual(t.call_count, 2)
        self.assertEqual(items[0].author_id, "123")
        t = wire({"videos": [record]}, {"code": 0, "data": dict(record, owner={"mid": 124})})
        self.rejects("empty_result", china_sources.bilibili_author, "123", t,
                     include_posts=True, collection=True, limit=2)
        self.rejects("public_identity_mismatch", china_sources.bilibili_author, "123", wire({"mid": 9, "name": "A"}),
                     include_posts=False, limit=2)

    def test_bili_catalog_scopes_and_mismatches(self):
        bv = "BV1GJ411x7h7"
        for tag, row, scope in (("tags", {"tag_id": 45, "tag_name": "AI"}, "video_tags"),
                                ("related", {"bvid": "BV1GJ411x7h1", "title": "Next"}, "related_videos")):
            env = SocialFreeProvider(wire({"code": 0, "data": [dict(row, state=1), row, row]})).fetch(
                "collection", ["bilibili:" + tag + "/" + bv])
            self.assertEqual(len(env.items), 1)
            self.assertEqual((env.items[0].extra["content_scope"], env.items[0].extra["parent_id"]), (scope, bv))
        self.rejects("public_identity_mismatch", bili_lists.room, "room/123", wire(
            {"code": 0, "data": {"uid": 2, "room_id": 321, "title": "wrong"}}))
        self.rejects("public_identity_mismatch", bili_lists.series, "season/123", 5, wire(
            {"code": 0, "result": {"season_id": 234, "episodes": [{"id": 1, "title": "wrong"}]}}))
        self.rejects("invalid_target", bili_lists.series, "season-rank/900", 5, wire())

    def test_bili_nested_replies_are_scoped_to_video_and_root_with_parent_budget(self):
        def reply(key, oid=9, root=0):
            return {"rpid": key, "oid": oid, "root": root, "rcount": 4, "content": {"message": "ok"}}
        calls = wire({"code": 0, "data": {"replies": [reply(1), reply(2)]}},
                     {"code": 0, "data": {"replies": [
                         reply(4, 7, 1), reply(5, 9, 2), reply(6, 9, 1), reply(7, 9, 1)]}})
        xs, _, _ = platforms_cn.bilibili_comments("av9", transport=calls, include_replies=True, limit=2)
        self.assertEqual([i.item_id for i in xs], ["1", "6"])
        self.assertEqual(xs[1].extra["root_id"], "1")

    def test_zhihu_daily_exact_day_checks_response_and_handles_leap_day(self):
        t = wire({"date": "20240229", "stories": [{"id": 321, "title": "A"}]})
        self.assertEqual(len(china_sources.zhihu_list("daily/20240229", 2, t)[0]), 1)
        self.assertTrue(t.call_args.args[1].endswith("/before/20240301"))
        self.rejects("invalid_target", china_sources.zhihu_list, "daily/20230229", 1, wire())
        self.rejects("public_identity_mismatch", china_sources.zhihu_list, "daily/20240229", 1,
                     wire({"date": "20240227"}))

    def test_reddit_user_and_community_crosscheck_require_name_and_id(self):
        t = wire({"data": [{"author": "demo", "author_fullname": "t2_x"}]},
                 {"data": [{"id": "x", "author": "different"}]})
        self.rejects("public_identity_mismatch", discussion.reddit_author, "demo", t, via_posts=True)
        self.assertIn("api.pullpush.io", t.call_args_list[0].args[1])
        self.assertTrue(t.call_args.args[1].endswith("/users/ids?ids=t2_x"))
        t = wire(response("timeout", 422), {"data": [{"subreddit": "Demo", "subreddit_id": "t5_abc"}]},
                 {"data": [{"id": "abc", "display_name": "demo", "title": "Demo", "subreddit_type": "public"}]})
        env = SocialFreeProvider(t).fetch("collection", ["reddit:r/demo/about"], explain=True)
        self.assertEqual([i.extra["public_source"] for i in env.items], ["pullpush-id"])
        self.assertEqual(env.coverage["attempts"][0]["outcome"], "public_timeout")
        self.assertTrue(env.items[0].extra["non_commercial_only"])
        self.assertTrue(t.call_args.args[1].endswith("/subreddits/ids?ids=t5_abc"))

    def test_reddit_throttle_short_circuits_cross_service_reads(self):
        t = wire(response("too many", 429, {"Retry-After": "120"}))
        p = SocialFreeProvider(t)
        p.fetch("profile", ["reddit:demo"], free_source="arctic-id")
        env = p.fetch("profile", ["reddit:demo"], free_source="pullpush-id", explain=True)
        self.assertEqual(env.coverage["attempts"][0]["outcome"], "cooldown")
        self.assertGreater(env.coverage["attempts"][0]["retry_after_seconds"], 0)
        self.assertEqual(t.call_count, 1)

    def test_pullpush_discussion_is_a_sample_and_requires_exact_parent(self):
        row = {"id": "cm", "link_id": "t3_abc", "body": "public"}
        xs, _, _ = discussion.reddit_verified("abc", 4, wire({"data": [
            dict(row, link_id="t3_abcd"), dict(row, body="[removed]"), row, row]}), pullpush=True)
        self.assertEqual([i.item_id for i in xs], ["cm"])
        self.assertTrue(xs[0].extra["non_commercial_only"])

    def test_meta_embed_cards_remain_links_and_require_exact_media(self):
        for platform, attr, url in [
            ("threads", "data-text-post-permalink", "https://www.threads.com/@demo/post/AB"),
            ("instagram", "data-instgrm-permalink", "https://www.instagram.com/p/AB/"),
            ("facebook", "data-href", "https://www.facebook.com/demo/posts/123/"),
        ]:
            def t(link):
                return wire({"html": '<blockquote ' + attr + '="' + link + '">ignored</blockquote>'})
            xs, _, _ = references.embed_card(platform, url, t(url))
            self.assertEqual((xs[0].item_type, xs[0].extra["content_scope"], xs[0].text),
                             ("search_hit", "embed_link", None))
            self.rejects("public_identity_mismatch", references.embed_card, platform, url,
                         t(url.replace("AB", "DE").replace("123", "234")))

    def test_fediverse_excludes_indirect_sensitive_and_non_threads_items(self):
        def row(name, key, ident, **custom):
            return dict(id=ident, visibility="public", account={"id": "42", "acct": name + "@threads.net"},
                        url=f"https://www.threads.com/@{name}/post/{key}", content="<p>Message</p>", **custom)
        root = row("demo", "root", 100)
        reply = row("reader", "reply", 101, in_reply_to_id=100)
        t = wire(root["account"], [root], root, {"descendants": [
            dict(reply, in_reply_to_id=99), dict(reply, sensitive=True), dict(reply, reblog=root),
            dict(reply, url="https://example.com/@reader/post/other"), reply, reply]})
        items = discussion.federated(root["url"], "comments", 4, t)[0]
        self.assertEqual([i.item_id for i in items], ["reply"])
        self.assertEqual((items[0].author_handle, items[0].extra["parent_id"]), ("reader", "root"))
        self.rejects("public_identity_mismatch", discussion.federated, root["url"], "post", 2,
                     wire({"acct": "demo@other.example", "id": "42"}))

    def test_recent_posts_need_timestamp_profile_and_item_owner(self):
        payload = {"platform": "threads", "kind": "profile", "canonicalUrl": "https://www.threads.com/@demo",
                   "profile": {"username": "demo", "isPrivate": False}, "fetchedAt": now(),
                   "recentPosts": [{"shortcode": "A", "url": "https://www.threads.com/@x/post/A", "text": "other"},
                                   {"shortcode": "B", "url": "https://www.threads.com/@demo/post/B", "text": "ok"}]}
        def serve(method, url, *_):
            return response(payload) if urlsplit(url).hostname == "api.carryfeed.com" else response("", 503)
        transport = Mock(side_effect=serve)
        provider = SocialFreeProvider(transport)
        self.assertFalse(provider.fetch("collection", ["threads:@demo"]).items)
        self.assertNotIn("api.carryfeed.com", [urlsplit(c.args[1]).hostname for c in transport.call_args_list])
        transport.reset_mock()
        rows = provider.fetch("collection", ["threads:@demo"], limit=10, allow_sources=("carryfeed",)).items
        self.assertEqual([urlsplit(c.args[1]).hostname for c in transport.call_args_list].count("api.carryfeed.com"), 1)
        self.assertEqual([i.item_id for i in rows], ["B"])
        for change, code in (({"fetchedAt": now(days=-2)}, "public_stale"),
                             ({"profile": {"username": "demo", "isPrivate": True}}, "public_identity_mismatch")):
            self.rejects(code, discussion.carryfeed, "@demo", "collection", 5, True, wire(dict(payload, **change)))

    def test_topic_and_linkedin_embed_are_limited(self):
        t = wire({"code": 0, "data": {"cha_name": "test", "id": 10}})
        self.rejects("public_identity_mismatch", references.tiktok_topic, "testing", t)
        url = "https://www.linkedin.com/feed/update/urn:li:activity:1234567890/"
        def page(link):
            return wire('<meta property="og:url" content="' + link + '"><meta property="og:description" content="sample">')
        self.assertEqual(references.linkedin_embed(url, page(url))[0][0].extra["content_scope"], "snippet")
        self.rejects("public_identity_mismatch", references.linkedin_embed, url,
                     page(url.replace("1234567890", "12345678901")))

    def test_x_translation_is_labeled_and_never_overwrites_the_source(self):
        url = "https://x.com/demo/status/42"
        row = dict(id="42", url=url, author={"screen_name": "demo"}, text="Original",
                   translation={"text": "译文", "target_lang": "zh"})
        item = x_sources.read(url, "post", wire({"code": 200, "tweet": row}), chinese=True)[0][0]
        self.assertEqual((item.text, item.to_public_dict()["extra"]["machine_translation_zh"]), ("Original", "译文"))
        self.rejects("public_identity_mismatch", x_sources.read, url, "post",
                     wire({"code": 200, "tweet": dict(row, author={"screen_name": "notdemo"})}))
        self.rejects("empty_result", x_sources.media, "media/demo", 2,
                     wire({"code": 200, "results": [row]}))

    def test_explicit_route_failure_does_not_switch_services(self):
        t = wire(response("unavailable", 502))
        p = SocialFreeProvider(t)
        result = p.fetch("post", ["bilibili:BV1GJ411x7h7"], free_source="uapi", explain=True)
        self.assertEqual(result.status, "failed")
        self.assertEqual([x["route"] for x in result.coverage["attempts"]], ["uapi"])
        self.assertEqual(t.call_count, 1)
        self.assertIn("https://uapis.cn/", t.call_args.args[1])

    def test_index_title_cannot_upgrade_unrelated_page_content(self):
        from yichen_research.core.interface import NormalizedItem
        p = SocialFreeProvider(wire())
        url = "https://www.threads.com/@demo/post/ABC1234"
        p.candidates = [{"url": url, "title": "Keyword in index only"}]
        body = NormalizedItem("social", "social_free", "threads", "post", url,
                              text="Unrelated plain body", item_id="ABC1234")
        with patch.object(p, "_fetch_one", return_value=([body], {}, {})):
            env = p.search(["threads:Keyword"], limit=1, read_limit=1)
        self.assertEqual(env.items[0].extra.get("query_match"), "unverified")
        self.assertNotIn("title", env.items[0].extra.get("match_fields", []))

    def test_profile_identity_can_use_matching_jsonld_id_but_cannot_reuse_request(self):
        url = "https://www.linkedin.com/in/example-person/"
        for key, ok in (("", False), (url + "#person", True), (url + "other", False),
                        ("https://other.example/in/example-person/", False)):
            node = {"@type": "Person", "name": "Example Person", "@id": key}
            page = '<script type="application/ld+json">' + json.dumps(node) + '</script>'
            p = SocialFreeProvider(wire(response(page, url=url)))
            p.candidates = [{"url": url, "title": "Example Person"}]
            env = p.search(["linkedin:Example Person"], search_type="user", read_limit=1)
            self.assertEqual(env.items[0].extra.get("content_scope") == "verified_profile", ok, key)

    def test_external_source_with_transcript_does_not_start_an_unrelated_tool(self):
        url = "https://www.facebook.com/demo/posts/123456/"
        t = wire({"html": '<div data-href="' + url + '"></div>'})
        p = SocialFreeProvider(t, Mock(side_effect=AssertionError))
        with patch("yichen_research.providers.social_free.adapter.native_caption", return_value=None) as helper:
            env = p.fetch("post", [url], free_source="oembed", include_transcript=True)
            helper.assert_not_called()
        self.assertEqual(env.status, "partial")
        self.assertIn("transcript_unavailable", env.coverage["warnings"])

    def test_setup_covers_every_cli_selector_and_every_platform(self):
        guide = setup_guide()
        self.assertEqual(len(guide["platforms"]), 16)
        notes = " ".join(row["supplement"] for row in guide["platforms"].values())
        self.assertTrue(all(row["supplement"] for row in guide["platforms"].values()))
        for source in SOURCES:
            self.assertIn(source, notes.lower())

    def test_tiktok_topic_exact_lookup_can_recover_parse_failure_not_throttle(self):
        tag = {"code": 0, "data": {"id": "123", "cha_name": "test"}}
        for first, recover in (({"data": {}}, True), (response("slow down", 429), False)):
            t = wire(first, tag)
            result = SocialFreeProvider(t).search(["tiktok:test"], search_type="topic", explain=True)
            self.assertEqual(t.call_count, 2 if recover else 1)
            self.assertEqual(len(result.items), int(recover))
            if recover:
                self.assertEqual(result.items[0].extra["public_source"], "tikwm-topic")
                self.assertEqual(result.status, "partial")

    def test_favorites_reject_private_mismatched_and_invalid_items(self):
        folder = {"state": 0, "attr": 54, "id": 234, "mid": 77}
        entry = {"bvid": "BV1GJ411x7h7", "type": 2, "attr": 0, "title": "Demo", "upper": {"mid": 12}}
        def fetch(**overrides):
            t = wire({"code": 0, "data": {"info": dict(folder, **overrides), "medias": [
                dict(entry, attr=1), dict(entry, bv_id="other"), entry, entry]}})
            return bili_lists.favorites("favorites/234", 10, t)[0]
        xs = fetch()
        self.assertEqual([(i.author_id, i.extra["parent_id"]) for i in xs], [("12", "234")])
        self.rejects("public_access_required", fetch, attr=55)
        self.rejects("public_access_required", fetch, attr=None)
        self.rejects("public_identity_mismatch", fetch, id=235)

    def test_zhihu_profile_visible_recovery_is_optional_bound_and_limited(self):
        obj = {"id": "demo", "title": "Demo", "body": "Bio",
               "page_kind": "profile", "title_matches": True, "blocked": False,
               "origin": "https://www.zhihu.com", "path": "/people/demo"}
        def provider(**updates):
            runner = Mock(return_value=(0, json.dumps(
                {"ok": True, "space_closed": True, "data": dict(obj, **updates)}), ""))
            transport = wire(response("", 403))
            return SocialFreeProvider(transport, runner), transport, runner
        p, _, runner = provider()
        env = p.fetch("profile", ["zhihu:demo"])
        self.assertEqual(env.errors[0]["code"], "public_access_required")
        runner.assert_not_called()
        p, _, runner = provider()
        result = p.fetch("profile", ["zhihu:demo"], browser_read=True, include_posts=False, explain=True)
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.items[0].extra["content_scope"], "visible_profile")
        self.assertEqual(result.items[0].author_handle, "demo")
        self.assertIsNone(result.items[0].metrics.get("followers"))
        self.assertEqual(result.coverage["attempts"][-1]["route"], "ego")
        for updates in ({"title_matches": False}, {"id": "other"}, {"blocked": True}, {"path": "/people/else"},
                        {"page_kind": "question"}):
            p, _, _ = provider(**updates)
            self.assertFalse(p.fetch("profile", ["zhihu:demo"], free_source="ego").items)
        for target in ("zhihu:demo?key=aa", "zhihu:../other", "zhihu:member.name"):
            p, transport, runner = provider()
            self.assertFalse(p.fetch("profile", [target], free_source="ego").items)
            runner.assert_not_called()
            transport.assert_not_called()

    def test_zhihu_does_not_attribute_another_author_or_missing_totals(self):
        member = {"name": "Demo", "url_token": "other", "answer_count": 5}
        self.rejects("public_identity_mismatch", platforms_cn.zhihu_profile, "demo",
                     include_posts=False, transport=wire(member))
        member.update(url_token="demo")
        items = platforms_cn.zhihu_profile("demo", transport=wire(member, {"data": [
            {"id": "1111", "author": {"url_token": "other"}, "content_html": "not demo"},
            {"id": "2222", "author": {"url_token": "demo"}, "content_html": "verified"}]}))[0]
        self.assertEqual([i.item_id for i in items[1:]], ["2222"])
        self.assertIsNone(items[0].metrics["posts"])
