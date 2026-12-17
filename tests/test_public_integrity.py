"""Regression cases based on anonymized public feed shapes, no live HTTP."""
import json
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

from yichen_research.core.interface import NormalizedItem
from yichen_research.core.state import aggregate_for_agent
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.hot import fetch_hot
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_tiered.router import TieredSocialProvider


def response(data, status=200):
    data = data if isinstance(data, str) else json.dumps(data)
    return HttpResponse(status, "", {}, data.encode())


def fixture(data, status=200):
    return SocialFreeProvider(transport=lambda *_: response(data, status))


def ld(*nodes):
    return '<script type="application/ld+json">' + json.dumps({"@graph": nodes}) + '</script>'


def ssr(data):
    return '<script>window.__INITIAL_STATE__=' + json.dumps(data) + '</script>'


class ChartTests(unittest.TestCase):
    def test_xhs_topic_matches_public_trends_before_web_index(self):
        seen=[]
        def wire(method,url,*_):
            seen.append(url)
            return response(ssr({"trends":{"keywords":[{"query":"Noise","searchUv":1},
                        {"query":"AI videos","searchUv":8},{"query":"new AI","searchUv":0}]}}))
        env=SocialFreeProvider(transport=wire).search(["rednote:ai"],search_type="topic",limit=1)
        self.assertEqual([(x.title,x.metrics["search_users"]) for x in env.items],[("AI videos",8)])
        self.assertEqual(env.items[0].extra["content_scope"],"trend_match")
        self.assertEqual(seen,["https://www.rednote.com/en/trends"])
        self.assertIn("topic=AI%20videos",env.items[0].canonical_url)

    def test_weibo_newsnow_filters_foreign_hosts_and_ends_the_chain(self):
        target = "https://s.weibo.com/weibo?q=test&Refer=top"
        rows = [{"title": "Noise", "url": "https://other.invalid/"},
                {"title": "Headline", "url": target}]
        wire = Mock(side_effect=[TimeoutError("source offline"), response({"items": rows})])
        out = fetch_hot("weibo", transport=wire, limit=1)
        self.assertEqual([(x.title, x.canonical_url) for x in out.items], [("Headline", target)])
        self.assertIn("chart_fallback_newsnow", out.coverage["warnings"])
        self.assertIsNone(out.items[0].metrics.get("views"))
        self.assertEqual([c.args[1] for c in wire.call_args_list],
                         ["https://weibo.com/ajax/statuses/hot_band", "https://newsnow.busiyi.world/api/s?id=weibo"])

    def test_curated_articles_deduplicate_links_and_never_request_a_mirror(self):
        target = "https://mp.weixin.qq.com/s/WxTest"
        page = ('<a href="https://other.invalid/">bad</a>'
                f'<a href="{target}">Headline</a><a href="{target}"><i>icon</i></a>')
        for fixture, expected in [(response(page), [("Headline", target)]), (response("", 503), [])]:
            with self.subTest(status=fixture.status):
                wire = Mock(return_value=fixture)
                out = fetch_hot("wechat", transport=wire)
                self.assertEqual([(x.title, x.canonical_url) for x in out.items], expected)
                self.assertEqual([c.args[1] for c in wire.call_args_list], ["https://qnmlgb.tech/"])
                if expected:
                    self.assertEqual(out.items[0].extra["content_scope"], "curated_collection")
                    self.assertIsNone(out.items[0].metrics.get("views"))
                else:
                    self.assertEqual(out.status, "failed")

    def test_primary_empty_or_bad_json_can_use_only_matching_chart(self):
        for platform,board,link in (
            ("weibo","all","https://s.weibo.com/weibo?q=test"),
            ("douyin","all","https://www.douyin.com/hot/123"),
            ("bilibili","hotword","https://search.bilibili.com/all?keyword=hello"),
            ("zhihu","all","https://www.zhihu.com/question/1"),
        ):
            with self.subTest(platform=platform):
                def get(_method,url,*_):
                    if "newsnow" in url:
                        return response({"items":[{"title":"good","url":link}]})
                    return response({} if platform=="weibo" else "<html>blocked</html>")
                out=fetch_hot(platform,board=board,transport=get)
                self.assertEqual([x.title for x in out.items],["good"])
                self.assertIn("chart_fallback_newsnow",out.coverage["warnings"])

    def test_social_board_never_substitutes_mirror_or_general_chart(self):
        for board in ("social", "socialevent", "news"):
            for fixture, expected in [(response('<a href="/weibo?q=a">A</a>'), ["A"]),
                                      (response("<title>登录</title>"), []), (response("", 403), [])]:
                with self.subTest(board=board, status=fixture.status):
                    wire = Mock(return_value=fixture)
                    result = fetch_hot("weibo", board=board, transport=wire)
                    self.assertEqual([i.title for i in result.items], expected)
                    self.assertEqual([c.args[1] for c in wire.call_args_list],
                                     ["https://s.weibo.com/top/summary?cate=socialevent"])

    def test_topic_units_not_views(self):
        cases = [
            ("douyin", {"data":{"word_list":[{"word":"D","hot_value":123}]}}, {"heat":123}),
            ("weibo", {"data":{"band_list":[{"word":"W","raw_hot":0,"num":100}]}}, {"heat":0}),
            ("zhihu", {"data":[{"detail_text":"1.2 万热度","target":{
                "id":1,"type":"question","title":"Z","answer_count":12,"follower_count":42}}]},
                {"heat":12000,"answers":12,"question_followers":42}),
            ("kuaishou", {"data":{"visionHotRank":{"items":[{"name":"K","hotValue":"8万"}]}}},
                {"heat":80000}),
            ("xiaohongshu", ssr({"trends":{"keywords":[{
                "query":"X","searchUv":0,"hotScore":432,"noteCount":0}]}}),
                {"search_users":0,"heat":432,"posts":0}),
            ("bilibili", {"data":{"trending":{"list":[{"keyword":"B","hot_id":345}]}}}, {}),
        ]
        for platform, data, expected in cases:
            with self.subTest(platform=platform):
                env = fixture(data).fetch("hot",[platform],board="hotword" if platform=="bilibili" else "all")
                item = env.items[0]
                self.assertEqual(item.item_type,"hot_topic")
                self.assertEqual({k:v for k,v in item.metrics.items() if v is not None},expected)
                if platform in {"zhihu","kuaishou"}:
                    self.assertTrue(item.approx_metrics["heat"])
                self.assertIsNone(aggregate_for_agent([item])["median_views"])

    def test_legacy_heat_cannot_bias_view_summary_or_rank(self):
        old = NormalizedItem("social","social_free","zhihu","hot_topic",None,item_id="q",
                             metrics={"views":90000,"comments":100,"bookmarks":12},
                             approx_metrics={"views":True})
        real = NormalizedItem("social","social_free","bilibili","post",None,item_id="video",metrics={"views":40})
        result = aggregate_for_agent([old,real])
        self.assertEqual(result["median_views"],40)
        self.assertEqual(result["top_items"][0]["views_vs_median"],1.0)
        self.assertNotIn("views_vs_median",result["top_items"][1])
        self.assertNotIn("metrics",result["top_items"][1])
        self.assertNotIn("approx_metrics",result["top_items"][1])
        self.assertEqual(old.metrics["views"],90000)

    def test_matching_fallback_is_visible(self):
        def wire(method,url,*_):
            if "newsnow" in url:
                return response({"items":[{"title":"topic","url":"https://www.zhihu.com/question/1",
                                           "extra":{"info":"12 万热度"}}]})
            return response("",403)
        env = fetch_hot("zhihu",transport=wire)
        self.assertEqual(env.items[0].metrics["heat"],120000)
        self.assertIn("newsnow",str(env.coverage["warnings"]))
        self.assertIsNone(env.items[0].metrics.get("views"))

    def test_board_failure_never_changes_requested_scope(self):
        def wire(method,url,*_):
            if "newsnow" in url:
                return response({"items":[{"title":"wrong board","url":"https://www.douyin.com/hot/1"}]})
            if "hot_band" in url:
                return response({"data":{"band_list":[{"word":"not social"}]}})
            return response("",403)
        for platform,board in [("weibo","social"),("douyin","ent"),("bilibili","ranking"),
                               ("bilibili","popular"),("douyin","typo")]:
            with self.subTest(platform=platform,board=board):
                env = fetch_hot(platform,board=board,transport=wire)
                self.assertEqual(env.status,"failed")
                self.assertFalse(env.items)


class PublicShapeTests(unittest.TestCase):
    def test_short_bilibili_uid_and_identity(self):
        client=fixture({"code":0,"data":{"card":{"mid":"2","name":"Uploader","fans":4},"follower":0}})
        for val in ("bilibili:2","https://space.bilibili.com/2/?spm_id_from=1234"):
            with self.subTest(target=val):
                items=client.fetch("profile",[val],include_posts=False).items
                self.assertEqual([(i.author_id,i.metrics["followers"]) for i in items],[("2",0)])
        for val in ("bilibili:no123","bilibili:12345","https://www.bilibili.com/video/BV1g12345678"):
            self.assertFalse(client.fetch("profile",[val],include_posts=False).items)

    share = "https://channels.weixin.qq.com/finder-preview/pages/sph?id=Sample_9"

    def test_channels_201_and_metadata(self):
        data={"errCode":0,"data":{"errMsg":{"type":0},"feedInfo":{
            "description":"example","createtime":1729012345,"likeCountFmt":"1.2万",
            "forwardCountFmt":"3","commentCountFmt":"0","favCountFmt":"4"},
            "authorInfo":{"nickname":"sample"}}}
        for action in ("post","preview"):
            env=fixture(data,201).fetch(action,[self.share])
            self.assertEqual(env.status,"preview" if action=="preview" else "completed")
            item=env.items[0]
            self.assertEqual((item.text,item.author_name,item.extra["content_scope"]),
                             ("example","sample","share_metadata"))
            self.assertEqual(item.canonical_url,"https://weixin.qq.com/sph/Sample_9")
            self.assertTrue(item.published_at)
            self.assertTrue(item.approx_metrics["likes"])
            self.assertEqual([item.metrics[k] for k in ("likes","shares","comments","bookmarks")],
                             [12000,3,0,4])
            self.assertFalse(item.extra.get("video_url"))

    def test_channels_empty_and_business_errors(self):
        for data,status in [({"errCode":0,"data":{}},200),
                            ({"errCode":0,"data":{"feedInfo":{},"authorInfo":{"nickname":"user"}}},201),
                            ({"errCode":1,"errMsg":"private detail"},200),
                            ({"errCode":0,"data":{"errMsg":{"type":8},"feedInfo":{"description":"no"}}},201),
                            ({"data":{"feedInfo":{"description":"no"}}},201)]:
            with self.subTest(status=status,data=data):
                env=fixture(data,status).fetch("post",[self.share])
                self.assertEqual(env.status,"failed")
                self.assertNotIn("private detail",str(env.errors))

    def test_channels_only_accept_real_share_paths(self):
        for path in ("/login.html?id=test","/foo?id=test","/finder-preview/pages/sph?id=1&id=2"):
            wire=Mock(return_value=response({"errCode":0,"data":{"description":"wrong"}}))
            env=SocialFreeProvider(transport=wire).fetch("post",["https://channels.weixin.qq.com"+path])
            self.assertEqual(env.status,"failed")
            wire.assert_not_called()

    def test_tiktok_user_schema_and_zero(self):
        data={"code":0,"data":{"user_list":[{},{"user":{"uniqueId":"/login","nickname":"invalid"}},
              {"user":{"id":"42","uniqueId":"demo","nickname":"Demo","signature":"bio"},
               "stats":{"followerCount":0,"followingCount":2,"videoCount":5}},
              {"unique_id":"DEMO","uid":"42"},
              {"user_info":{"uid":"7","unique_id":"old.user","follower_count":17}}]}}
        env=fixture(data).search(["tiktok:demo"],search_type="user",limit=2)
        self.assertEqual([x.author_handle for x in env.items],["demo","old.user"])
        user=env.items[0]
        self.assertEqual((user.author_id,user.item_id,user.text),("42","42","bio"))
        self.assertEqual([user.metrics[k] for k in ("followers","following","posts")],[0,2,5])
        self.assertEqual(env.items[1].metrics["followers"],17)

    def test_no_empty_users_or_tags(self):
        for kind,key,rows in [("user","user_list",[{},{"user":{"nickname":"name only"}}]),
                              ("topic","challenge_list",[{}])]:
            env=fixture({"code":0,"data":{key:rows}}).search(["tiktok:demo"],search_type=kind)
            self.assertFalse(env.items)
            self.assertEqual(env.status,"failed")
            self.assertNotEqual(env.errors[0]["code"],"empty_result")

    def test_tiktok_no_false_ok_on_remote_error(self):
        for status,code in ((200,-1),(429,0)):
            env=fixture({"code":code,"data":{"user_list":[{"unique_id":"fake"}]}},status).search(
                ["tiktok:test"], search_type="user")
            self.assertFalse(env.items)
            self.assertEqual(env.status,"failed")


class TargetTests(unittest.TestCase):
    def test_unsupported_targets_refused_before_io_including_auto(self):
        wire=Mock(return_value=response('<h2 class="top-card-layout__title">Job</h2>'))
        router=TieredSocialProvider(free_provider=SocialFreeProvider(transport=wire),api_key="fixture")
        router.sba.fetch=Mock(side_effect=AssertionError("wrong paid target"))
        for act,url in [("comments","https://www.linkedin.com/jobs/view/title-4000123456"),
                        ("profile","https://www.linkedin.com/jobs/view/4000123456"),
                        ("collection","kuaishou:someone")]:
            with self.subTest(act=act):
                env=router.fetch(act,[url])
                self.assertFalse(env.items)
                self.assertIn("unsupported_filter",str(env.errors))
        wire.assert_not_called()
        router.sba.fetch.assert_not_called()

    def test_linkedin_profile_and_comments_limit(self):
        company="https://www.linkedin.com/company/example/"
        author={"@type":"Organization","name":"Example","url":company}
        posts=[{"@type":"SocialMediaPosting","articleBody":"Body "+str(i),
                "url":"https://www.linkedin.com/posts/example_"+str(i),
                "comment":[{"text":"one"},{"text":"two"}]} for i in range(3)]
        free=fixture(ld(*posts,author))
        env=free.fetch("profile",[company],limit=1)
        self.assertEqual([i.item_type for i in env.items],["profile","post"])
        env=free.fetch("comments",[posts[0]["url"]],limit=1)
        self.assertEqual([i.text for i in env.items],["one"])
        env=free.fetch("post",[posts[1]["url"]],limit=1)
        self.assertEqual([i.text for i in env.items],["Body 1"])

    def test_xhs_missing_ids_not_citable(self):
        page=ssr({"user":{"userPageData":{"basicInfo":{"nickname":"Demo"}},"notes":[[
            {"noteCard":{"displayTitle":"no link"}},{"noteId":"abcdef12","noteCard":{"displayTitle":"ok"}}]]}})
        env=fixture(page).fetch("profile",["xiaohongshu:5a001122"],limit=1)
        self.assertEqual(env.status,"partial")
        self.assertIn("unlinked_posts_skipped",env.coverage["warnings"])
        self.assertEqual(env.items[1].canonical_url,"https://www.xiaohongshu.com/explore/abcdef12")

    def test_threads_collection_posts_only(self):
        def wire(method,url,*_):
            if "/lookup?" in url:
                return response({"id":"42","acct":"sample@threads.net","display_name":"Sample"})
            return response([{"url":"https://www.threads.net/@sample/post/a1","content":"<p>one</p>"},
                             {"url":"https://www.threads.net/@sample/post/a2","content":"two"}])
        env=SocialFreeProvider(transport=wire).fetch("collection",["threads:@sample"],limit=1)
        self.assertEqual([(i.item_type,i.text) for i in env.items],[("post","one")])

    def test_reddit_timeout_uses_only_exact_prefix_match(self):
        for names in (["sampleX","Sample"],["sampleX"]):
            def wire(method,url,*_):
                q=parse_qs(urlparse(url).query)
                if "author" in q:
                    return response({"error":"Timeout. Maybe slow down a bit."},422)
                self.assertEqual(q["author_prefix"],["sample"])
                return response({"data":[{"author":n,"_meta":{"num_posts":0}} for n in names]})
            env=SocialFreeProvider(transport=wire).fetch("profile",["reddit:u/sample"],limit=1,include_posts=False)
            self.assertEqual([i.author_handle for i in env.items],names[1:])
            if env.items:
                self.assertTrue(env.items[0].extra["non_commercial_only"])
                self.assertEqual(env.items[0].extra["content_scope"],"archive_summary")

    def test_reddit_rate_limit_never_retried(self):
        wire=Mock(return_value=response({"error":"retry later"},429))
        env=SocialFreeProvider(transport=wire).fetch("profile",["reddit:u/sample"],include_posts=False)
        self.assertEqual(env.status,"failed")
        self.assertEqual(wire.call_count,1)
