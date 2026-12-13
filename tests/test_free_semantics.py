"""Make completed actions match the requested content and tier."""
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from yichen_research.core.interface import NormalizedItem
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.catalog import PLATFORM_FUNCTION_MATRIX
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_free.hot import HOT_SUPPORTED_PLATFORMS
from yichen_research.providers.social_official.adapter import SocialOfficialProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider

VIDEO = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
CHANNEL = "UC" + "z" * 22


def response(payload):
    body = payload if isinstance(payload, str) else json.dumps(payload)
    return HttpResponse(status=200, url="", headers={}, body=body.encode())


def offline(*args):
    raise RuntimeError("unavailable")


class FreeSemanticsTests(unittest.TestCase):
    def test_matrix_matches_public_dispatch(self):
        for platform, data in PLATFORM_FUNCTION_MATRIX.items():
            self.assertEqual(set(data["free"]), set(data["native"]) | set(data["limited"]))
            self.assertEqual("hot" in data["free"], platform in HOT_SUPPORTED_PLATFORMS)
            free = SocialFreeProvider(transport=offline, cmd_runner=offline)
            for act in data["free"]:
                with self.subTest(platform=platform, act=act):
                    if act.startswith("search"):
                        res = free.search([platform+":test"], search_type="user" if act=="search_user" else "content")
                    else:
                        res = free.fetch(act, [platform if act=="hot" else platform+":1234567"])
                    self.assertNotIn("does not support action=", str(res.errors))
        # The optional keyless extractor is now a second, explicitly limited route.
        self.assertIn("comments", PLATFORM_FUNCTION_MATRIX["youtube"]["limited"])
        self.assertIn("comments", PLATFORM_FUNCTION_MATRIX["youtube"]["official"])
        self.assertIn("profile", PLATFORM_FUNCTION_MATRIX["douyin"]["limited"])
        for platform, action in (("youtube","hot"), ("reddit","hot")):
            self.assertIn(action, PLATFORM_FUNCTION_MATRIX[platform]["official"])
            self.assertNotIn(action, PLATFORM_FUNCTION_MATRIX[platform]["free"])

    def test_youtube_only_profile_no_rss(self):
        def wire(method,url,*_):
            self.assertNotIn("/feeds/", url)
            page = {"metadata":{"channelMetadataRenderer":{
                "title":"Example channel", "externalId":CHANNEL, "description":"Example bio", "vanityChannelUrl":url}}}
            return response("<script>var ytInitialData = "+json.dumps(page)+";</script>")
        e = SocialFreeProvider(transport=wire).fetch("profile", ["youtube:@example"], include_posts=False)
        self.assertEqual([it.item_type for it in e.items], ["profile"])
        self.assertEqual(e.items[0].title, "Example channel")

    def test_reddit_profile_is_not_one_post(self):
        def wire(method,url,*_):
            self.assertIn("users/search?",url)
            self.assertEqual(parse_qs(urlparse(url).query)["author"],["user"])
            return response({"data":[{"author":"user","id":"abc","_meta":{"num_posts":40}}]})
        e = SocialFreeProvider(transport=wire).fetch("profile", ["reddit:u/user"], include_posts=False)
        self.assertEqual([it.item_type for it in e.items], ["profile"])
        self.assertEqual(e.items[0].metrics["posts"],40)
        self.assertTrue(e.items[0].extra["non_commercial_only"])

    def test_empty_profile_reroutes_to_official_without_charge(self):
        def wire(method,url,*_):
            self.assertIn("/channels?",url)
            return response({"items":[{"id":CHANNEL,"snippet":{"title":"Official channel"}}]})
        router = TieredSocialProvider(
            free_provider=SocialFreeProvider(transport=lambda *_: response("<html></html>")),
            official_provider=SocialOfficialProvider(youtube_api_key="example",transport=wire))
        e=router.fetch("profile", ["youtube:@example"], include_posts=False)
        self.assertEqual(e.coverage["tier_items"], {"official":1})
        self.assertEqual(e.items[0].item_type,"profile")

    def test_youtube_optional_timeout_retains_video(self):
        def wire(method,url,*_):
            if "youtube.com/watch" in url:
                return response('<script>var ytInitialPlayerResponse = {"videoDetails":{"title":"Found"}};</script>')
            raise TimeoutError("optional statistic")
        router=TieredSocialProvider(free_provider=SocialFreeProvider(transport=wire),api_key="fixture")
        router.sba.fetch=Mock(side_effect=AssertionError("unexpected paid call"))
        e=router.fetch("post",[VIDEO])
        self.assertEqual(e.status,"completed")
        self.assertEqual(e.items[0].title,"Found")
        router.sba.fetch.assert_not_called()

    def test_explicit_missing_transcript_keeps_body_and_marks_partial(self):
        def wire(method,url,*_):
            if "youtube.com/watch" in url:
                return response('<script>var ytInitialPlayerResponse = {"videoDetails":{"title":"Found"}};</script>')
            return response({})
        router = TieredSocialProvider(free_provider=SocialFreeProvider(transport=wire),api_key="fixture")
        router.sba.fetch = Mock(side_effect=AssertionError("no automatic paid speech recognition"))
        e=router.fetch("post",[VIDEO],include_transcript=True)
        self.assertEqual((e.items[0].title,e.status),("Found","partial"))
        self.assertIn("transcript_unavailable",str(e.to_public_dict()))
        router.sba.fetch.assert_not_called()

    def test_ads_never_use_ordinary_search(self):
        def ads(*args):
            return response({"data":[{"id":"1","page_name":"Example","ad_creative_bodies":["Test ad"]}]})
        off=SocialOfficialProvider(meta_graph_token="example",transport=ads)
        free=SocialFreeProvider(transport=offline)
        router=TieredSocialProvider(official_provider=off,free_provider=free)
        with patch("yichen_research.providers.social_free.adapter.discover_platform_links") as search:
            for p in ("instagram","facebook"):
                e=router.search([p+":clothing"],search_type="ads")
                self.assertEqual([i.item_type for i in e.items],["ad_creative"])
                self.assertEqual(free.search([p+":test"],search_type="ads").status,"failed")
            search.assert_not_called()

    def test_empty_results_are_diagnostic_and_do_not_requery_same_source(self):
        f=SocialFreeProvider(transport=offline)
        f._search_one=Mock(return_value=([], {}, {}))
        p=TieredSocialProvider(free_provider=f,api_key="",
                               official_provider=SocialOfficialProvider(youtube_api_key="example",transport=offline))
        result=p.search(["youtube:missing"])
        self.assertEqual(result.status,"failed")
        self.assertTrue(result.errors)
        f._search_one.assert_called_once()

    def test_douyin_command_and_nested_result(self):
        cmd = Mock(return_value=(0, json.dumps({"ok":True,"data":{"data":{"high_quality_text":"spoken text"}}}),""))
        p=SocialOfficialProvider(douyin_cli_bin="fixture",cmd_runner=cmd)
        with patch("socket.getaddrinfo", side_effect=AssertionError("ID parsing must be offline")) as dns:
            e=p.fetch("post", ["https://www.douyin.com/video/7400000000001"])
            dns.assert_not_called()
        self.assertEqual(cmd.call_args.args[0], ["fixture","video","text","--video-id","7400000000001"])
        self.assertEqual(e.items[0].transcript,"spoken text")
        cmd.return_value=(0,'{"ok":false,"data":{}}',"")
        self.assertEqual(p.fetch("post",["douyin:7400000000001"]).status,"failed")

    def test_kuaishou_collection_and_empty_live_room(self):
        def wire(method,url,headers,body,*_):
            if "graphql" in url:
                self.assertIn("... on PhotoEntity", json.loads(body)["query"])
                return response({"data":{"brilliantData":{"feeds":[{"photo":{"id":"1","caption":"Clip"}}]}}})
            return response("<html></html>")
        p=SocialFreeProvider(transport=wire)
        self.assertEqual(p.fetch("collection",["kuaishou:brilliant"]).items[0].text,"Clip")
        self.assertEqual(p.fetch("profile",["kuaishou:1234567"]).status,"failed")

    def test_bili_season_dedup_pagination_and_limit(self):
        def wire(method,url,*_):
            args=parse_qs(urlparse(url).query)
            self.assertEqual(args["season_id"],["1234"])
            start=1 if args["page_num"]==["1"] else 31
            return response({"code":0,"data":{"archives":[{"bvid":"BV"+str(i),"title":"Clip"}
                           for i in range(start,start+30)],"page":{"total":60}}})
        p=SocialFreeProvider(transport=wire)
        e=p.fetch("collection",["https://space.bilibili.com/946974/lists/1234?type=season"],limit=35)
        self.assertEqual(len(set(i.item_id for i in e.items)),35)
        self.assertEqual(e.items[-1].item_id,"BV35")

    def test_tiktok_collection_over_30(self):
        cmd=Mock(return_value=(0,json.dumps({"entries":[{"id":str(i),"title":"Clip"} for i in range(40)]}),""))
        p=SocialFreeProvider(cmd_runner=cmd,transport=lambda *_:response({"data":{"user":{"nickname":"Example"}}}))
        e=p.fetch("collection",["tiktok:@example"],limit=35)
        self.assertEqual(len(e.items),35)
        self.assertIn("35",cmd.call_args.args[0])
        self.assertTrue(all(i.item_type=="post" for i in e.items))

    def test_weibo_collection_only_requested_author(self):
        items = [NormalizedItem("social","social_free","weibo","search_hit","https://weibo.com/"+path,title="Post")
                 for path in ["1234567/Abc1234de","1234567/profile","7654321/Abc1234de"]]
        p=SocialFreeProvider(transport=offline)
        with patch("yichen_research.providers.social_free.adapter.discover_platform_links",
                   return_value=(items,{},{})):
            e=p.fetch("collection",["weibo:1234567"])
        self.assertEqual([i.canonical_url for i in e.items],["https://weibo.com/1234567/Abc1234de"])
