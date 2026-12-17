"""Adversarial cases for keyless failover. All wires are isolated."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from yichen_research.providers.social_free import discovery as d, platforms_cn as cn
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse


def reply(data, status=200, headers=None, url="https://example.org/"):
    body = data if isinstance(data, str) else json.dumps(data)
    return HttpResponse(status, url, headers or {}, body.encode())


INDEX_URL = "https://api.anysearch.com/v1/search"


class Recovery(unittest.TestCase):
    def test_weibo_detail_ids_distinct_and_match_retrieved_post_and_comments(self):
        ids = ["5375261008987564", "5375261781527968", "5375267133718851", "5375268748264017"]
        self.assertEqual([cn._weibo_parse_id("https://weibo.com/2/detail/" + mid) for mid in ids], ids)
        for prefix in ["https://m.weibo.cn/detail/", "https://weibo.com/detail/", "https://weibo.com/2/detail/"]:
            wire = Mock(side_effect=[reply({"idstr": ids[0], "text_raw": "first"}), reply({"data": []})])
            with patch.object(cn, "_weibo_visitor_cookie", return_value=""):
                url = prefix + ids[0] + "?from=feed"
                self.assertEqual(cn.weibo_post(url, transport=wire)[0][0].item_id, ids[0])
                cn.weibo_comments(url, transport=wire)
            for call in wire.call_args_list:
                self.assertIn("id=" + ids[0], call.args[1])
            self.assertEqual(d._content_identity(url, "weibo"), ("weibo", ids[0]))

    def test_weibo_wrong_or_empty_post_must_not_be_evidence(self):
        for payload in ({"idstr": "5375268748264017", "text_raw": "other post"}, {"ok": 0}, {}):
            with patch.object(cn, "_weibo_visitor_cookie", return_value=""):
                env = SocialFreeProvider(transport=lambda *_: reply(payload)).fetch(
                    "post", ["https://weibo.com/2/detail/5375261008987564"])
            self.assertEqual(env.status, "failed")
            self.assertIn(env.errors[0]["code"], ("public_parse_failed", "public_identity_mismatch"))

    def test_weibo_login_gate_and_index_failures_stay_visible(self):
        for status, failure in ((429, "public_search_limited"), (503, "public_search_unavailable")):
            with self.subTest(status=status):
                def wire(method, url, *_):
                    if "getIndex" in url:
                        return reply("<title>登录 - 微博</title>", url="https://passport.weibo.com/signin/")
                    if url == INDEX_URL:
                        return reply({"message": "private payload"}, status)
                    return reply({}, 503)
                transport = Mock(side_effect=wire)
                p = SocialFreeProvider(transport=transport)
                p.allow_sources = ("anysearch",)
                with patch.object(cn, "_weibo_visitor_cookie", return_value=""):
                    env = p.search(["weibo:OpenAI"], explain=True).to_public_dict()
                self.assertEqual(env["status"], "failed")
                self.assertNotIn("private payload", str(env))
                self.assertEqual(env["errors"][0]["code"], "public_login_required")
                self.assertEqual([(a["route"], a["outcome"]) for a in env["attempts"]], [
                    ("native", "public_login_required"), ("hot", "public_search_unavailable"),
                    ("anonymous_index", failure)])
                self.assertEqual(sum(c.args[1] == INDEX_URL for c in transport.call_args_list), 1)

    def test_retry_after_across_process_boundaries(self):
        now = [101.0]
        with tempfile.TemporaryDirectory() as root:
            def pool():
                return d.MirrorHealthPool(clock=lambda: now[0], state_dir=Path(root))
            wire = Mock(return_value=reply({}, 429, {"Retry-After": "38923"}))
            def check():
                with self.assertRaises(d.PublicSourceError) as exc:
                    d.discover_platform_links("facebook", "test", transport=wire, mirror_pool=pool())
                self.assertEqual(exc.exception.code, "public_search_limited")
            check()
            self.assertEqual(pool().remaining("anysearch_anonymous"), 38923)
            now[0] += 1200
            check()
            self.assertEqual(wire.call_count, 1)
            now[0] += 38923 - 1200
            check()
            self.assertEqual([c.args[1] for c in wire.call_args_list], [INDEX_URL, INDEX_URL])

    def test_reddit_community_archive_timeout_and_xml_is_scoped(self):
        def wire(method, url, headers, data, timeout, redirect):
            if "arctic" in url:
                return reply({"error": "Timeout. Maybe slow down a bit."}, 422)
            self.assertIn("redlib.hbubli.cc/r/AI.rss", url)
            self.assertFalse(redirect)
            self.assertNotIn("Cookie", headers)
            paths = ["https://redlib.hbubli.cc/r/AI/comments/abc/a/",
                     "https://www.reddit.com/r/ai/comments/abc/dupe/", "/r/Music/comments/xyz/z/",
                     "https://bad.example/r/AI/comments/999/z/", "/r/AI/comments/zzz/../user/"]
            return reply("<rss><channel>" + "".join(
                "<item><title>AI</title><link>" + s + "</link></item>" for s in paths) + "</channel></rss>")
        env = SocialFreeProvider(transport=wire).fetch("collection", ["reddit:r/AI"], no_index=True, explain=True)
        self.assertEqual(env.status, "partial")
        self.assertEqual([i.item_id for i in env.items], ["abc"])
        self.assertEqual(env.items[0].canonical_url, "https://www.reddit.com/r/AI/comments/abc/")
        self.assertTrue(env.items[0].extra["non_commercial_only"])
        self.assertEqual(env.coverage["attempts"][0]["outcome"], "public_timeout")

    def test_reddit_rss_search_checks_term_and_rejects_xml_declarations(self):
        body = ('<rss><channel><item><title>Chairs</title><link>/r/ML/comments/abc/</link></item>'
                '<item><title>AI</title><link>/r/ML/comments/def/</link></item></channel></rss>')
        for raw, ids in [(body, ["def"]), ("<!DOCTYPE rss>" + body, []), ("<title>Login</title>", [])]:
            wire = Mock(return_value=reply(raw))
            env = SocialFreeProvider(transport=wire).search(["reddit:AI"], no_index=True, read_limit=0)
            self.assertEqual([i.item_id for i in env.items], ids)
            self.assertEqual(wire.call_count, 1)
            self.assertIn("/search.rss?q=AI", wire.call_args.args[1])

    def test_tiktok_topic_fallback_never_substitutes_neighbouring_tags(self):
        def wire(method, url, *_):
            if "challenge/search?" in url:
                return reply({"code": 0, "data": {"challenge_list": [
                    {"cha_name": "OpenAInews", "cid": "22"}, {"cha_name": "openai", "cid": "11"}]}})
            self.assertIn("/challenge/posts?challenge_id=11", url)
            return reply({"code": 0, "data": {"videos": [
                {"video_id": str(1111111111111111111 + i), "title": title, "author": {"unique_id": "demo"}}
                for i, title in enumerate(["#openaiAI", "#openai2", "#OpenAI", "No hashtag openai"])]
                + [{"video_id": "1111111111111111113", "title": "#openai", "author": {"unique_id": "other"}}]}})
        p = SocialFreeProvider(transport=wire)
        env = p.search(["tiktok:OpenAI"], no_index=True)
        self.assertEqual(env.status, "partial")
        self.assertEqual([x.item_id for x in env.items], ["1111111111111111113"])
        self.assertEqual(env.items[0].extra["content_scope"], "topic_posts")
        self.assertEqual(env.items[0].extra["query_match"], "literal")
        self.assertEqual(p.search(["tiktok:OpenAI"], search_type="topic").items[0].item_type, "topic")
        self.assertFalse(p.search(["tiktok:open ai"], no_index=True).items)

    def test_scoped_hints_are_not_posts(self):
        from yichen_research.core.interface import NormalizedItem, ResearchEnvelope
        chart = ResearchEnvelope("social_free", "social", "hot", "completed", items=[
            NormalizedItem("social", "social_free", "douyin", "hot_topic", "https://www.douyin.com/hot/1",
                           title="摄影技巧")])
        with patch("yichen_research.providers.social_free.recovery.fetch_hot", return_value=chart):
            p = SocialFreeProvider(transport=Mock(side_effect=AssertionError), cmd_runner=Mock(side_effect=AssertionError))
            result = p.search(["douyin:摄影"], no_index=True).to_public_dict()
            self.assertEqual(result["count"], 0)
            self.assertEqual(result["leads"][0]["extra"]["content_scope"], "trend_match")
            self.assertNotIn("leads", p.search(["douyin:美食"], no_index=True).to_public_dict())

    def test_within_is_bounded_and_keeps_only_matching_posts(self):
        from yichen_research.core.interface import NormalizedItem
        p = SocialFreeProvider(transport=Mock(side_effect=AssertionError), cmd_runner=Mock(side_effect=AssertionError))
        items = [
            NormalizedItem("social", "social_free", "youtube", kind, "https://www.youtube.com/watch?v=" + uid,
                           title=title, item_id=uid)
            for kind, title, uid in [("profile", "AI Lab", "11111111111"), ("post", "Chairs", "22222222222"),
                                     ("post", "AI progress", "33333333333"), ("post", "AI progress", "33333333333")]]
        with patch.object(p, "_fetch_one", return_value=(items, {}, {})) as read:
            result = p.search(["youtube:AI"], within=["profile:youtube:@lab"], limit=1, explain=True)
            self.assertEqual(result.status, "partial")
            self.assertEqual([i.item_id for i in result.items], ["33333333333"])
            self.assertEqual(result.items[0].extra["search_scope"], "profile")
            self.assertTrue(read.call_args.kwargs["options"]["no_index"])
            self.assertEqual(read.call_count, 1)

    def test_within_validates_all_sources_before_lookup(self):
        p = SocialFreeProvider(transport=Mock(side_effect=AssertionError), cmd_runner=Mock(side_effect=AssertionError))
        with patch.object(p, "_fetch_one", side_effect=AssertionError) as read:
            for entries in (["post:weibo:111", "post:reddit:abc"], ["post:https://bad.example/foo"],
                            ["comments:weibo:123"], ["post:weibo:1"] * 4):
                result = p.search(["weibo:hello"], within=entries)
                self.assertEqual(result.status, "failed")
            read.assert_not_called()

    def test_only_public_index_is_anonymous_selective_and_skips_unneeded_calls(self):
        def wire(method, url, headers, body, _, redirects):
            self.assertEqual(method, "POST")
            self.assertFalse(redirects)
            self.assertEqual(set(headers), {"Content-Type", "Accept"})
            self.assertEqual(url, INDEX_URL)
            self.assertEqual(set(json.loads(body)), {"query", "max_results"})
            self.assertEqual(json.loads(body)["query"], "site:facebook.com OpenAI")
            return reply({"code": 0, "data": {"results": [
                {"url": "https://developers.facebook.com/docs", "title": "OpenAI"},
                {"url": "https://www.facebook.com/lab/posts/1234567", "title": "OpenAI"},
                {"url": "https://www.facebook.com/lab/posts/1234567?via=feed", "title": "OpenAI"}]}})
        with patch.dict("os.environ", {"ANYSEARCH_API_KEY": "never-used", "SOCIALBATCH_API_KEY": "never-used"}):
            transport = Mock(side_effect=wire)
            p = SocialFreeProvider(transport=transport)
            self.assertFalse(p.search(["facebook:OpenAI"], read_limit=0).items)
            transport.assert_not_called()
            p.allow_sources = ("anysearch",)
            for options in ({"no_index": True}, {"no_primary_index": True}):
                self.assertFalse(p.search(["facebook:OpenAI"], read_limit=0, **options).items)
                transport.assert_not_called()
            env = p.search(["facebook:OpenAI"], explain=True, read_limit=0)
            self.assertEqual([i.canonical_url for i in env.items], ["https://www.facebook.com/lab/posts/1234567"])
            self.assertEqual([a["route"] for a in env.coverage["attempts"]], ["anonymous_index"])
            self.assertEqual(env.items[0].extra["query_match"], "literal")
            transport.assert_called_once()
            self.assertNotIn("never-used", str(transport.call_args_list))

    def test_cli_no_primary_index_disables_all_indexes_like_no_index(self):
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from yichen_research.cli import main
        for flag in ("--no-primary-index", "--no-index"):
            transport = Mock(side_effect=AssertionError("no index requests"))
            provider = SocialFreeProvider(transport)
            registry = Mock()
            registry.get.return_value = provider
            argv = ["--tier", "free", "search", "--query", "facebook:OpenAI", flag, "--explain"]
            with self.subTest(flag=flag), patch("yichen_research.cli.default_registry", return_value=registry), \
                    redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()):
                main(argv)
                self.assertTrue(provider.no_index)
                self.assertEqual(json.loads(out.getvalue())["errors"][0]["code"], "public_index_disabled")
                transport.assert_not_called()
            with self.subTest(conflict=flag), patch("yichen_research.cli.default_registry") as build, \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(argv + ["--allow-source", "anysearch"]), 2)
                build.assert_not_called()

    def test_daily_limit_defers_until_reset_without_switching_accounts(self):
        transport = Mock(return_value=reply({"message": "private payload"}, 402))
        p = SocialFreeProvider(transport=transport)
        p.allow_sources = ("anysearch",)
        p.discovery_pool = d.MirrorHealthPool(clock=lambda: 100.0)
        with patch.object(d.time, "time", return_value=86400 + 3600):
            for n in range(2):
                env = p.search(["facebook:OpenAI"], explain=True, read_limit=0).to_public_dict()
                code = "public_search_limited" if n else "public_quota_exhausted"
                self.assertEqual(env["errors"][0]["code"], code)
                self.assertEqual(len(env["attempts"]), 1)
                last = env["attempts"][0]
                self.assertEqual(last["route"], "anonymous_index")
                self.assertEqual(last["outcome"], "cooldown" if n else "public_quota_exhausted")
                self.assertEqual(last["retry_after_seconds"], 23 * 3600)
                self.assertNotIn("private payload", str(env))
        self.assertEqual([c.args[1] for c in transport.call_args_list], [INDEX_URL])

    def test_reddit_double_timeout_falls_back_only_to_exact_user(self):
        for name in ("sample", "sampleOther"):
            def wire(method, url, *_):
                if "arctic" in url or url == "https://api.pullpush.io/reddit/search/submission/?author=sample&size=5":
                    return reply({"error": "Timeout. Maybe slow down a bit."}, 422)
                self.assertIn("/user/sample.rss", url)
                return reply(f"<rss><channel><title>u/{name}</title>"
                             f"<link>https://redlib.hbubli.cc/user/{name}</link>"
                             f"<item><author>{name}</author><title>A comment</title>"
                             "<link>/r/Test/comments/abc/title/def/</link></item></channel></rss>")
            p = SocialFreeProvider(transport=wire)
            for env in [p.search(["reddit:sample"], search_type="user", no_index=True),
                        p.fetch("profile", ["reddit:u/sample"], no_index=True, include_posts=False)]:
                self.assertEqual([i.author_handle for i in env.items], ["sample"] if name == "sample" else [])
                if env.items:
                    self.assertEqual(env.status, "partial")
                    self.assertIn("exact_user_only", env.coverage["warnings"])
                    self.assertTrue(env.items[0].extra["non_commercial_only"])
                    self.assertEqual(env.items[0].extra["content_scope"], "feed_identity")
                    self.assertIsNone(env.items[0].text)
                    self.assertFalse(env.items[0].metrics)

    def test_shared_limits_apply_to_direct_read_endpoints_without_blocking_other_hosts(self):
        now = [100.0]
        pool = d.MirrorHealthPool(clock=lambda: now[0])
        limited = reply({}, 429, {"Retry-After": "17"})
        with patch.object(d, "GLOBAL_MIRROR_POOL", pool), patch.object(
                d, "default_http_transport", side_effect=[limited, reply({}), reply({})]) as wire:
            target = "https://www.linkedin.com/jobs-guest/api/typeaheadHits"
            d.public_transport("GET", target, {}, None, 15.0, False)
            with self.assertRaises(d.PublicSourceError):
                d.public_transport("GET", "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/12345678",
                                   {}, None, 15.0, False)
            d.public_transport("GET", "https://www.linkedin.com/company/sample", {}, None, 15.0, False)
            self.assertEqual(wire.call_count, 2)
            now[0] += 17
            d.public_transport("GET", target, {}, None, 15.0, False)
            self.assertEqual(wire.call_count, 3)

    def test_retry_after_date_invalid_zero_and_json_rate_limits(self):
        from yichen_research.providers.social_free.free_state import retry_after
        self.assertEqual(retry_after({"Retry-After": "Thu, 01 Jan 1970 00:02:10 GMT"}, now=100), 30)
        self.assertEqual(retry_after({"retry-after": "0"}), 0)
        self.assertIsNone(retry_after({"retry-after": "invalid"}))
        signal = reply({"code": 1, "message": "Rate limited"}, headers={"retry-after": "72"})
        pool = d.MirrorHealthPool(clock=lambda: 5.0)
        with self.assertRaises(d.PublicSourceError):
            d.discover_platform_links("facebook", "hello", transport=lambda *_: signal, mirror_pool=pool)
        self.assertEqual(pool.remaining("anysearch_anonymous"), 72)

    def test_timeout_wrapped_in_public_http_adapter(self):
        try:
            try:
                raise TimeoutError("private")
            except TimeoutError as root:
                raise RuntimeError("network error") from root
        except RuntimeError as exc:
            self.assertEqual(d.classify(exc).code, "public_timeout")

    def test_weibo_wall_dedup_skip_paid_foreign_and_empty(self):
        from urllib.parse import urlsplit, parse_qs
        author = "2803301701"
        ids = ["5375261008987564", "5375261781527968", "5375267133718851", "5375268748264017"]
        read = []
        def wire(method, url, *_):
            if "getImageWall" in url:
                return reply({"ok":1,"data":{"list":[{"mid":mid,"is_paid":mid == ids[1]} for mid in ids+[ids[0]]]}})
            mid = parse_qs(urlsplit(url).query)["id"][0]
            read.append(mid)
            return reply({"idstr":mid,"user":{"id":author if mid != ids[2] else "987654"},
                          "text_raw":"verified" if mid != ids[3] else ""})
        with patch.object(cn, "_weibo_visitor_cookie", return_value="") as visitor:
            env = SocialFreeProvider(transport=wire).fetch("collection",["weibo:"+author],limit=5,no_index=True)
        self.assertEqual([i.item_id for i in env.items],[ids[0]])
        self.assertEqual(read,[ids[0],ids[2],ids[3]])
        self.assertEqual(visitor.call_count,1)
        self.assertEqual(env.items[0].extra["content_scope"],"photo_posts")
        self.assertIn("photo_posts_only",env.coverage["warnings"])
        self.assertEqual(env.status,"partial")

    def test_weibo_custom_handle_requires_returned_domain_match(self):
        for domain in ("example", "other"):
            def wire(method,url,*_):
                self.assertIn("/info?custom=example",url)
                return reply({"ok":1,"data":{"user":{"id":"1234567","domain":domain,"screen_name":"Test"}}})
            with patch.object(cn, "_weibo_visitor_cookie", return_value=""):
                provider = SocialFreeProvider(transport=wire)
                env = provider.fetch("profile",["https://weibo.com/example"],include_posts=False)
                self.assertEqual([i.item_id for i in env.items],["1234567"] if domain=="example" else [])
                user = provider.search(["weibo:@example"],search_type="user",no_index=True)
                self.assertEqual([i.author_handle for i in user.items],["example"] if domain=="example" else [])

    def test_douyin_light_chart_freshness_and_board_constraints(self):
        from datetime import datetime, timedelta, timezone
        from yichen_research.providers.social_free.hot import fetch_hot
        for age, ok in [(1, True), (48, False)]:
            def wire(method, url, *_):
                stamp = datetime.now(timezone(timedelta(hours=8))) - timedelta(hours=age)
                if "iesdouyin" in url:
                    return reply({"status_code": 0, "active_time": stamp.strftime("%Y-%m-%d %H:%M:%S"),
                                  "word_list":[{"word":"Public term","hot_value":123,"label":1}]})
                return reply({},503)
            env = fetch_hot("douyin",transport=wire)
            self.assertEqual(bool(env.items),ok)
            if ok:
                self.assertEqual(env.items[0].metrics["heat"],123)
                self.assertIsNone(env.items[0].metrics.get("views"))
                self.assertIn("chart_fallback_light",env.coverage["warnings"])
            self.assertFalse(fetch_hot("douyin",board="city",transport=wire).items)

    def test_kuaishou_discovery_only_counts_caption_hits(self):
        def wire(method, url, headers, body, *_):
            q=json.loads(body)
            if q.get("operationName")=="brilliantTypeDataQuery":
                self.assertEqual(q["variables"]["hotChannelId"],"00")
                return reply({"data":{"brilliantTypeData":{"result":1,"feeds":[
                    {"photo":{"id":"abc","caption":"AI work"}},{"photo":{"id":"def","caption":"chairs"}},
                    {"photo":{"id":"abc","caption":"AI work"}}]}}})
            return reply({"data":{"brilliantData":{"feeds":[]}}})
        p=SocialFreeProvider(transport=wire)
        out=p.search(["kuaishou:AI"],no_index=True)
        self.assertEqual([i.item_id for i in out.items],["abc"])
        self.assertEqual(out.items[0].extra["content_scope"],"discovery_feed")
        self.assertEqual(out.status,"partial")
        direct=p.fetch("collection",["kuaishou:discover"])
        self.assertEqual([i.item_id for i in direct.items],["abc","def"])

    def test_only_matched_embedded_cards_are_leads(self):
        article="https://mp.weixin.qq.com/s/Article"
        html=('<div id="js_content">Article<mp-common-videosnap data-nickname="News" data-desc="Public AI" '
              'data-id="sensitive-id" data-nonceid="private"></mp-common-videosnap>'
              '<mp-common-videosnap data-desc="chairs"></mp-common-videosnap></div>')
        p=SocialFreeProvider(transport=lambda *_:reply(html))
        env=p.search(["wechat_channels:AI"],within=["article:"+article]).to_public_dict()
        self.assertEqual(env["count"],0)
        self.assertEqual([i["extra"]["content_scope"] for i in env["leads"]],["embedded_card"])
        self.assertEqual(env["leads"][0]["canonical_url"],article)
        self.assertNotIn("sensitive-id",str(env))
        self.assertNotIn("private",str(env))

    def test_article_urls_from_public_chart_use_https_and_cards_keep_context(self):
        from yichen_research.core.normalize import render_envelope_markdown
        article = "http://mp.weixin.qq.com/s?__biz=MzA=&mid=12&idx=1&sn=abcd&chksm=check"
        urls = []
        def wire(method, url, *_):
            urls.append(url)
            if "qnmlgb.tech" in url:
                return reply('<a href="' + article + '">News</a>')
            return reply('<div id="js_content">Article<mp-common-videosnap data-nickname="News" '
                         'data-desc="Public AI"></mp-common-videosnap></div>')
        p = SocialFreeProvider(transport=wire)
        result = p.search(["wechat_channels:AI"], within=["article:" + article])
        self.assertEqual(urls, [article.replace("http:", "https:")])
        self.assertFalse(result.items)
        self.assertEqual(len(result.coverage["leads"]), 1)
        self.assertIn("Public AI", render_envelope_markdown(result))
        self.assertNotIn("chksm", str(result.to_public_dict()))
        chart = p.fetch("hot", ["wechat"])
        self.assertTrue(chart.items[0].canonical_url.startswith("https://mp.weixin.qq.com/"))

    def test_discovery_feed_discloses_fallback(self):
        def wire(method, url, headers, body, *_):
            if json.loads(body)["operationName"] == "brilliantData":
                raise TimeoutError()
            return reply({"data": {"brilliantTypeData": {"result": 1, "feeds": [
                {"photo": {"id": "example", "caption": "example"}}]}}})
        p = SocialFreeProvider(transport=wire)
        out = p.fetch("collection", ["kuaishou:brilliant"], explain=True)
        self.assertEqual(out.status, "partial")
        self.assertEqual(out.items[0].extra["content_scope"], "discovery_feed")
        self.assertEqual([(a["route"], a["outcome"]) for a in out.coverage["attempts"]],
                         [("featured_feed", "public_timeout"), ("discovery_feed", "ok")])
        self.assertIn("public_timeout", out.coverage["warnings"])
        direct = p.fetch("collection", ["kuaishou:discover"])
        self.assertEqual(direct.items[0].extra["content_scope"], "discovery_feed")
        self.assertEqual(direct.status, "completed")

    def test_weibo_rejects_another_author_even_when_post_id_matches(self):
        with patch.object(cn, "_weibo_visitor_cookie", return_value=""):
            wire = Mock(return_value=reply({"idstr": "12345678", "user": {"id": 9999}, "text_raw": "post"}))
            result = SocialFreeProvider(transport=wire).fetch("post", ["https://weibo.com/1111/12345678"])
            self.assertEqual(result.errors[0]["code"], "public_identity_mismatch")
            self.assertFalse(result.items)

    def test_weibo_external_profile_is_rechecked_before_using_its_identity(self):
        def wire(method, url, *_):
            self.assertIn("info?custom=example", url)
            return reply({"ok": 1, "data": {"user": {"id": "1234567", "domain": "example",
                                                      "screen_name": "新闻台", "followers_count": 20}}})
        with patch.object(cn, "_weibo_visitor_cookie", return_value=""):
            p = SocialFreeProvider(transport=wire)
            p.candidates = [{"url": "https://weibo.com/example", "title": "新闻台"}]
            before = p.search(["weibo:新闻台"], search_type="user", read_limit=0)
            self.assertEqual(before.items[0].extra["content_scope"], "snippet")
            result = p.search(["weibo:新闻台"], search_type="user", read_limit=1, explain=True)
            self.assertEqual(result.status, "partial")
            self.assertEqual(result.items[0].item_type, "profile")
            self.assertEqual(result.items[0].title, "新闻台")
            self.assertEqual(result.items[0].extra["content_scope"], "verified_profile")
            self.assertEqual(result.items[0].metrics.get("followers"), 20)
            self.assertIn("supplied_links_only", result.coverage["warnings"])

    def test_index_and_supplied_links_bound_body_reads_and_reject_mismatched_tiktok(self):
        links = ["https://www.tiktok.com/@u/video/123456789123", "https://www.tiktok.com/@u/video/999999999999"]
        tag_search = "https://www.tikwm.com/api/challenge/search?keywords=computing&count=10"
        candidates = [{"url": url, "title": "computing", "description": text}
                      for url, text in zip(links, ("public computing", "other"))]
        indexed = reply({"code": 0, "data": {"results": [
            {"url": row["url"], "title": row["title"], "snippet": row["description"]} for row in candidates]}})
        for supplied in (False, True):
            for bad in (True, False):
                with self.subTest(supplied=supplied, mismatched_id=bad):
                    vid = "123456789124" if bad else "123456789123"
                    data = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"itemInfo": {"itemStruct": {
                        "id": vid, "desc": "expanded computing", "author": {"uniqueId": "u"}}}}}}
                    body = reply('<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">' + json.dumps(data) + '</script>')
                    wire = Mock(side_effect=[body] if supplied else [reply({}, 503), indexed, body])
                    p = SocialFreeProvider(transport=wire)
                    if supplied:
                        p.candidates = candidates
                    p.allow_sources = ("anysearch",)
                    env = p.search(["tiktok:computing"], limit=2, read_limit=1, explain=True)
                    expected = [links[0]] if supplied else [tag_search, INDEX_URL, links[0]]
                    self.assertEqual([c.args[1] for c in wire.call_args_list], expected)
                    self.assertEqual([item.canonical_url for item in env.items], links)
                    self.assertEqual("supplied_links_only" in env.coverage["warnings"], supplied)
                    self.assertEqual(env.items[1].extra["content_scope"], "snippet")
                    if bad:
                        self.assertEqual(env.items[0].extra["content_scope"], "snippet")
                        self.assertEqual(env.items[0].text, "public computing")
                        self.assertIn("public_identity_mismatch", env.coverage["warnings"])
                        self.assertNotIn("expanded", str(env.to_public_dict()))
                    else:
                        self.assertEqual(env.items[0].extra["content_scope"], "body")
                        self.assertEqual(env.items[0].text, "expanded computing")

    def test_free_search_rejects_private_parameters_before_any_request(self):
        transport = Mock(side_effect=AssertionError)
        p = SocialFreeProvider(transport=transport)
        p.allow_sources = ("anysearch",)
        for q in ("access_token=TESTKEY", "api_key:TESTKEY", "https://example.org/?xsec_token=TESTKEY",
                  "https://example.org/?token%3DTESTKEY", "Bearer TESTKEY"):
            env = p.search(["instagram:" + q], explain=True).to_public_dict()
            self.assertEqual(env["errors"][0]["code"], "invalid_query")
            self.assertNotIn("TESTKEY", str(env))
        transport.assert_not_called()

    def test_explain_chart_routes_reports_the_failed_source_and_the_replacement(self):
        from datetime import datetime, timedelta, timezone
        stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        def wire(method, url, *_):
            if "iesdouyin" in url:
                return reply({"status_code": 0, "active_time": stamp, "word_list": [{"word": "term", "hot_value": 120}]})
            raise TimeoutError("private payload")
        p = SocialFreeProvider(transport=wire)
        env = p.fetch("hot", ["douyin"], explain=True).to_public_dict()
        self.assertEqual([(i["route"], i["outcome"]) for i in env["attempts"]],
                         [("hot", "public_timeout"), ("chart_light", "ok")])
        self.assertNotIn("private payload", str(env))
        self.assertNotIn("attempts", p.fetch("hot", ["douyin"]).to_public_dict())

    def test_exact_feed_precedes_public_index_and_avoids_unneeded_requests(self):
        urls = []
        def wire(method, url, *_):
            urls.append(url)
            if "challenge/search?" in url:
                return reply({"code": 0, "data": {"challenge_list": [{"cha_name": "AI", "cid": "11"}]}})
            if "challenge/posts?" in url:
                return reply({"code": 0, "data": {"videos": [
                    {"video_id": "222222222222", "title": "#AI", "author": {"unique_id": "demo"}}]}})
            return reply({}, 503)
        p = SocialFreeProvider(transport=wire)
        result = p.search(["tiktok:AI"], limit=1, read_limit=0)
        self.assertEqual([i.item_id for i in result.items], ["222222222222"])
        self.assertEqual(len(urls), 2)
        self.assertIn("challenge/search?", urls[0])
        self.assertIn("challenge/posts?", urls[1])
        self.assertEqual(result.status, "partial")


class CandidateReadBack(unittest.TestCase):
    """A supplied preview can become a verified description, never a transcript."""

    @staticmethod
    def import_one(platform, url, wire, budget=1, runner=None):
        p = SocialFreeProvider(transport=wire, cmd_runner=runner or Mock(side_effect=AssertionError("command")))
        p.candidates = [{"url": url, "title": "Demo from the index", "description": "index hint"}]
        return p.search([platform + ":Demo"], limit=1, read_limit=budget, explain=True, no_index=True)

    def test_bili_bv_and_av_have_to_match_the_returned_video(self):
        for code, identifier in [("BV1GJ411x7h7", "bvid=BV1GJ411x7h7"), ("av321", "aid=321")]:
            for good in [True, False]:
                view = {"title": "Demo video", "desc": "Demo description", "stat": {"view": 8},
                        "aid": 321 if good else 123, "bvid": "BV1GJ411x7h7" if good else "BV1xx411c7mD"}
                wire = Mock(return_value=reply({"code": 0, "data": {"View": view}}))
                env = self.import_one("bilibili", "https://www.bilibili.com/video/" + code, wire)
                self.assertEqual(wire.call_count, 1)
                self.assertIn(identifier, wire.call_args.args[1])
                self.check_video(env, good)

    def test_youtube_watch_and_short_links_verify_returned_video_id(self):
        for path in ("www.youtube.com/watch?v=abcdefghijk", "youtu.be/abcdefghijk", "www.youtube.com/shorts/abcdefghijk"):
            for actual in ["abcdefghijk", "zzzzzzzzzzz", None]:
                def read(method, url, *_):
                    self.assertEqual(url, "https://www.youtube.com/watch?v=abcdefghijk")
                    player = {"videoDetails": {"title": "Demo", "shortDescription": "Demo description", "videoId": actual}}
                    return reply("<script>var ytInitialPlayerResponse = " + json.dumps(player) + ";</script>")
                wire = Mock(side_effect=read)
                self.check_video(self.import_one("youtube", "https://" + path, wire), actual == "abcdefghijk")
                self.assertEqual([c.args[1] for c in wire.call_args_list], ["https://www.youtube.com/watch?v=abcdefghijk"])

    def test_youtube_local_metadata_id_checked_and_no_text_preserves_preview(self):
        for actual, text in [("abcdefghijk", "Demo description"), ("zzzzzzzzzzz", "Demo description"), ("abcdefghijk", "")]:
            cmd = Mock(return_value=(0, json.dumps({"id":actual, "title":"Demo", "description":text}), ""))
            result = self.import_one("youtube", "https://youtu.be/abcdefghijk", lambda *_: reply(""), runner=cmd)
            self.check_video(result, actual == "abcdefghijk" and bool(text))
            self.assertEqual(cmd.call_count, 1)

    def check_video(self, result, good):
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.items), 1)
        row = result.items[0]
        self.assertEqual(row.extra["content_scope"], "video_description" if good else "snippet")
        self.assertEqual(row.text, "Demo description" if good else "index hint")
        self.assertIsNone(row.transcript)
        if not good:
            self.assertIn("body_unavailable", result.coverage["warnings"])
            self.assertFalse(row.item_id)
            self.assertFalse(any(v is not None for v in row.metrics.values()))

    def test_zero_budget_still_means_no_video_requests(self):
        bad = Mock(side_effect=AssertionError("no reads"))
        for p, link in [("youtube", "https://youtu.be/abcdefghijk"), ("bilibili","https://www.bilibili.com/video/av321")]:
            env = self.import_one(p,link,bad,0)
            self.assertEqual(env.items[0].extra["content_scope"], "snippet")
        bad.assert_not_called()

    def test_x_import_retains_repost_source_but_attributes_the_body_to_original(self):
        payload={"status":{"id":"111","text":"Demo from author","author":{"screen_name":"origin"},
                           "reposted_by":{"screen_name":"demo"},"reposts":3}}
        target = "https://x.com/demo/status/222"
        env=self.import_one("x", target, lambda *_: reply(payload))
        self.assertEqual(len(env.items),1)
        row = env.items[0]
        self.assertEqual(row.canonical_url,"https://x.com/origin/status/111")
        self.assertEqual(row.item_id,"111")
        self.assertEqual(row.extra["source_post_url"],target)
        self.assertEqual(row.extra["content_scope"],"repost_original")
        self.assertIn("original_post_only", env.coverage["warnings"])
        self.assertEqual(row.metrics["shares"],3)
        self.assertNotEqual(row.title,"Demo from the index")

    def test_watch_page_rate_limit_stops_download_helpers_and_further_video_probes(self):
        wire = Mock(return_value=reply("", 429, {"Retry-After":"75"}))
        helper = Mock(side_effect=AssertionError("do not retry a throttled video via yt-dlp"))
        p = SocialFreeProvider(transport=wire, cmd_runner=helper)
        p.candidates = [{"url":"https://youtu.be/"+vid, "title":"Demo"} for vid in ("abcdefghijk","zzzzzzzzzzz")]
        result = p.search(["youtube:Demo"], limit=2, read_limit=2, explain=True)
        self.assertEqual(len(result.items),2)
        self.assertEqual(wire.call_count,1)
        helper.assert_not_called()
        self.assertIn("public_read_limited",result.coverage["warnings"])
        self.assertTrue(any(step.get("retry_after_seconds")==75 for step in result.coverage["attempts"]))

    def test_guest_job_limit_does_not_prevent_reading_an_unrelated_public_post(self):
        p = SocialFreeProvider(transport=Mock(side_effect=AssertionError))
        p.discovery_pool.mark_limited("linkedin_public", 20)
        url = "https://www.linkedin.com/posts/demo_science-123456789"
        p.candidates = [{"url":url,"title":"Demo"}]
        from yichen_research.core.interface import NormalizedItem
        post = NormalizedItem("social","social_free","linkedin","post",url,text="Demo from post")
        with patch.object(p, "_fetch_one", return_value=([post],{},{})) as lookup:
            env=p.search(["linkedin:Demo"],search_type="posts",read_limit=1)
        lookup.assert_called_once()
        self.assertEqual(env.items[0].text, "Demo from post")
        self.assertTrue(p.discovery_pool.limited("linkedin_public"))

    def test_mismatched_video_is_rejected_on_direct_reads_too(self):
        for url, body in [
            ("https://www.bilibili.com/video/BV1GJ411x7h7", {"code":0, "data":{"View":{"bvid":"BV1xx411c7mD","title":"wrong"}}}),
            ("https://www.bilibili.com/video/av321", {"code":0, "data":{"View":{"aid":765,"title":"wrong"}}}),
            ("https://www.youtube.com/watch?v=abcdefghijk",
             '<script>var ytInitialPlayerResponse = {"videoDetails":{"title":"wrong","videoId":"zzzzzzzzzzz"}};</script>')]:
            wire = Mock(return_value=reply(body))
            env = SocialFreeProvider(transport=wire).fetch("post",[url])
            self.assertFalse(env.items)
            self.assertEqual(wire.call_count,1)
            self.assertEqual(env.errors[0]["code"],"public_identity_mismatch")
