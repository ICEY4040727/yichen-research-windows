"""Author, root post, units and metadata boundaries for limited public readers."""
import json
import unittest
from unittest.mock import Mock, patch

from yichen_research.core.interface import NormalizedItem
from yichen_research.core.state import aggregate_for_agent
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_official.adapter import SocialOfficialProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider


def reply(value, status=200):
    text = value if isinstance(value, str) else json.dumps(value)
    return HttpResponse(status, "", {}, text.encode())


def page(data):
    return '<script>window.__INITIAL_STATE__='+json.dumps(data)+'</script>'


class ProfileAndPostScope(unittest.TestCase):
    def test_featured_author_requires_match_without_live_claim(self):
        def wire(method,url,*_):
            return reply(page({"home":{"homeLiveStream":[
                {"author":{"name":"other","id":"unrelated"}},
                {"author":{"name":"Creator","id":"a1234","description":"bio","counts":{"fan":0}}}]}})
                if url=="https://live.kuaishou.com/" else page({"liveroom":{"author":{}}}))
        free=SocialFreeProvider(transport=wire)
        for target in ("kuaishou:a1234","https://www.kuaishou.com/profile/a1234"):
            env=free.fetch("profile",[target],include_posts=False)
            self.assertEqual([i.author_name for i in env.items],["Creator"])
            self.assertEqual(env.items[0].extra["content_scope"],"featured_author")
            self.assertEqual(env.items[0].author_id,"a1234")
            self.assertFalse(env.items[0].extra.get("is_live"))
        self.assertFalse(free.fetch("profile",["kuaishou:nobody"]).items)

    def test_kuaishou_post_author_is_a_scoped_profile(self):
        def wire(method,url,*_):
            self.assertIn("photo/simple/info",url)
            return reply({"result":1,"photo":{"userEid":"abc123","userId":7,"userName":"Author",
                           "caption":"Clip","photoId":"12345677888"},"counts":{"fanCount":0,"photoCount":33}})
        free=SocialFreeProvider(transport=wire)
        url="https://www.kuaishou.com/short-video/3abc789"
        profile=free.fetch("profile",[url],include_posts=False).items[0]
        self.assertEqual((profile.author_id,profile.author_name),("abc123","Author"))
        self.assertEqual(profile.extra["content_scope"],"post_author")
        self.assertEqual(profile.metrics["followers"],0)
        self.assertEqual(profile.metrics["posts"],33)
        self.assertEqual(profile.canonical_url,"https://www.kuaishou.com/profile/abc123")
        self.assertEqual(profile.to_public_dict()["extra"]["source_post_url"],url)

    def test_kuaishou_invalid_photo_never_completes(self):
        for data in ({"result":2,"photo":{"caption":"no"}},{"result":1,"photo":{}},{}):
            env=SocialFreeProvider(transport=lambda *_:reply(data)).fetch(
                "post",["https://www.kuaishou.com/short-video/3abc789"])
            self.assertFalse(env.items)

    def test_douyin_share_content_requires_matching_aweme(self):
        def source(aweme_id):
            record={"aweme_id":aweme_id,"desc":"Public caption","author":{"nickname":"Example"},
                    "statistics":{"digg_count":0,"comment_count":12},"create_time":1729012345}
            data={"loaderData":{"video_(id)/page":{"itemId":"789","videoInfoRes":{"item_list":[record]}}}}
            return '<script>window._ROUTER_DATA = '+json.dumps(data)+'</script>'
        cmd=Mock(return_value=(1,"",""))
        for payload,worked in [(source("789"),True),(source("123"),False),
                               ('<meta name="description" content="于20261212发布在抖音，已经收获了0个喜欢">',False)]:
            free=SocialFreeProvider(transport=lambda *_:reply(payload),cmd_runner=cmd)
            env=free.fetch("post",["douyin:789"])
            self.assertEqual(bool(env.items),worked)
            if worked:
                self.assertEqual((env.items[0].text,env.items[0].metrics["likes"]),("Public caption",0))
                self.assertEqual(env.items[0].extra["content_scope"],"share_metadata")
            else:
                self.assertIn("setup douyin",str(env.errors))

    def test_douyin_wrong_ytdlp_id_and_empty_shell(self):
        for data in ({"id":"321","title":"other"},{"id":"789"}):
            free=SocialFreeProvider(cmd_runner=lambda *_:(0,json.dumps(data),""),
                                    transport=lambda *_:reply(""))
            self.assertFalse(free.fetch("post",["douyin:789"]).items)

    def test_threads_unavailable_timeline_retains_profile(self):
        def wire(method,url,*_):
            if "/lookup" in url:
                return reply({"id":"42","acct":"demo@threads.net","display_name":"Demo"})
            raise TimeoutError("optional")
        env=SocialFreeProvider(transport=wire).fetch("profile",["threads:@demo"])
        self.assertEqual([i.item_type for i in env.items],["profile"])
        self.assertEqual(env.status,"partial")

    def test_threads_rejects_other_profiles_and_unrelated_feed(self):
        def wire(method,url,*_):
            if "mastodon" in url:
                return reply({"id":"42","acct":"other@threads.net","display_name":"Other"} if "/lookup" in url
                             else [{"url":"https://www.threads.com/@other/post/example","content":"wrong"}])
            return reply('<meta property="og:title" content="Demo on Threads"/>')
        env=SocialFreeProvider(transport=wire).fetch("collection",["threads:@demo"])
        self.assertFalse(env.items)
        self.assertEqual(env.status,"failed")

    def test_threads_wrong_root_and_duplicate_replies(self):
        def thread(codes):
            rows=[{"post":{"code":code,"user":{"username":"demo"},"caption":{"text":code}}} for code in codes]
            return '<script type="application/json" data-sjs>'+json.dumps({"thread_items":rows})+'</script>'
        url="https://www.threads.com/@demo/post/abc"
        free=SocialFreeProvider(transport=lambda *_:reply(thread(["abc","abc","reply","reply"])))
        self.assertEqual([i.item_id for i in free.fetch("comments",[url]).items],["reply"])
        free=SocialFreeProvider(transport=lambda *_:reply(thread(["xxx","fake"])))
        self.assertFalse(free.fetch("post",[url]).items)
        self.assertFalse(free.fetch("comments",[url]).items)


class OriginalAndReplyScope(unittest.TestCase):
    def test_ad_link_is_never_converted_to_a_regular_post_or_paid_request(self):
        free=SocialFreeProvider(transport=lambda *_:reply('<meta property="og:title" content="Meta Ad Library">'),
                                cmd_runner=lambda *_:(1,"","unavailable"))
        provider=TieredSocialProvider(free_provider=free,api_key="fixture")
        with patch.object(provider,"_safe_sba_call",side_effect=AssertionError("no paid ad read")):
            for suffix in ("?id=111","?q=abc","?id=111&id=222"):
                out=provider.fetch("post",["https://www.facebook.com/ads/library/"+suffix],include_media=True)
                self.assertEqual(out.status,"failed")
                self.assertIn("setup meta",str(out.errors))

    def test_x_repost_is_attributed_to_original(self):
        root={"id":"111","text":"text","author":{"screen_name":"origin"},
              "reposted_by":{"screen_name":"demo"},"reposts":0,"retweets":70}
        target="https://x.com/demo/status/222"
        client=SocialFreeProvider(transport=lambda *_:reply({"status":root,"thread":[root]}))
        for expand in (False,True):
            out=client.fetch("post",[target],expand_thread=expand)
            self.assertEqual(out.status,"partial")
            item=out.items[0]
            self.assertEqual(item.canonical_url,"https://x.com/origin/status/111")
            self.assertEqual(item.metrics["shares"],0)
            self.assertEqual(item.extra["content_scope"],"repost_original")
            self.assertEqual(item.to_public_dict()["extra"]["source_post_url"],target)
        root["reposted_by"]=None
        for expand in (False,True):
            self.assertFalse(client.fetch("post",[target],expand_thread=expand).items)

    def test_x_reply_root_and_parent(self):
        target="https://x.com/demo/status/222"
        root={"id":"222","text":"root"}
        direct={"id":"333","text":"reply","replying_to":{"status":"222"}}
        data={"status":root,"replies":[root,{"id":"555","text":"other","replying_to":{"status":"999"}},direct,direct]}
        client=SocialFreeProvider(transport=lambda *_:reply(data))
        comments=client.fetch("comments",[target],limit=2).items
        self.assertEqual([(c.item_id,c.extra.get("parent_id")) for c in comments],[("333","222")])
        data["status"]={"id":"123","text":"unrelated"}
        self.assertFalse(client.fetch("comments",[target]).items)

    def test_x_public_embed_fallback_is_only_a_snippet(self):
        target="https://x.com/demo/status/222"
        data={"url":target,"author_name":"Demo","html":"<blockquote><p>Public &amp; short</p></blockquote>"}
        def wire(_method,url,*_):
            if "oembed" in url:
                return reply(data)
            return reply({},403)
        client=SocialFreeProvider(transport=wire)
        env=client.fetch("post",[target])
        self.assertEqual(env.status,"partial")
        self.assertEqual(env.items[0].text,"Public & short")
        self.assertEqual(env.items[0].extra["content_scope"],"snippet")
        data["url"]="https://x.com/demo/status/111"
        self.assertFalse(client.fetch("post",[target]).items)

    def test_ig_handles_and_media_require_match_and_fullest_representation(self):
        data=[{"username":"wrong","follower_count":4},{"username":"Demo","follower_count":0},
              {"code":"other","like_count":56},{"shortcode":"desired","caption":"caption"},
              {"code":"desired","like_count":0,"caption":{"text":"complete"},"display_url":"https://example.org/ok"}]
        client=SocialFreeProvider(transport=lambda *_:reply('<script type="application/json">'+json.dumps(data)+'</script>'))
        self.assertEqual(client.fetch("profile",["instagram:demo"],include_posts=False).items[0].metrics["followers"],0)
        post=client.fetch("post",["https://www.instagram.com/p/desired/"]).items[0]
        self.assertEqual((post.item_id,post.text,post.metrics["likes"]),("desired","complete",0))
        self.assertFalse(client.fetch("post",["https://www.instagram.com/p/missing/"]).items)
        self.assertFalse(client.fetch("profile",["instagram:missing"]).items)

    def test_ig_replies_exclude_captions_recommendations_and_duplicate_comments(self):
        caption={"text":"caption","user":{"username":"creator"},"created_at":10}
        other={"text":"unrelated","pk":"a","user":{},"comment_like_count":100,"media_id":"foreign"}
        direct={"text":"correct","pk":"b","user":{},"comment_like_count":0,"media_id":"right"}
        data={"code":"wanted","pk":"right","caption":caption,"comments":[other,caption,direct,direct]}
        client=SocialFreeProvider(transport=lambda *_:reply('<script type="application/json">'+json.dumps(data)+'</script>'))
        out=client.fetch("comments",["https://www.instagram.com/p/wanted/"],limit=3)
        self.assertEqual([c.text for c in out.items],["correct"])
        self.assertFalse(client.fetch("comments",["https://www.instagram.com/p/other/"]).items)

    def test_facebook_page_likes_reactions_and_followers_are_distinct(self):
        def wire(*_):
            return reply('<meta property="og:title" content="Demo"><meta property="og:description" content="5,040 likes. 2.1K followers">')
        item=SocialFreeProvider(transport=wire).fetch("profile",["facebook:demo"],include_posts=False).items[0]
        self.assertEqual((item.metrics["likes"],item.metrics["followers"]),(5040,2100))
        self.assertTrue(item.approx_metrics["followers"])
        comment={"id":"c","body":{"text":"ok"},"author":{"name":"A"},"feedback":{"reactors":{"count":4}}}
        data={"post_id":"12345","message":{"text":"test"},"reaction_count":{"count":8},"comments":[comment,comment]}
        client=SocialFreeProvider(transport=lambda *_:reply('<script type="application/json">'+json.dumps(data)+'</script>'))
        url="https://www.facebook.com/demo/posts/12345"
        post=client.fetch("post",[url]).items[0]
        self.assertEqual(post.metrics["reactions"],8)
        self.assertIsNone(post.metrics["likes"])
        cm=client.fetch("comments",[url]).items
        self.assertEqual(len(cm),1)
        self.assertEqual(cm[0].metrics["reactions"],4)


class NumericScope(unittest.TestCase):
    def test_reddit_score_is_a_distinct_unit(self):
        sample={"id":"example","title":"Post","score":0,"ups":7,"permalink":"/r/example/comments/example/"}
        free=SocialFreeProvider(transport=lambda *_:reply({"data":[sample]}))
        for item in (free.fetch("post",["reddit:example"]).items[0],
                     SocialOfficialProvider()._reddit_child_to_item(sample)):
            self.assertEqual(item.metrics["score"],0)
            self.assertEqual(item.metrics["upvotes"],7)
            self.assertIsNone(item.metrics["likes"])
            self.assertIsNone(aggregate_for_agent([item])["median_likes"])

    def test_profile_totals_and_topic_bools_do_not_bias_posts(self):
        samples=[NormalizedItem("social","social_free","tiktok",kind,None,item_id=str(i),metrics={"views":value})
                 for i,(kind,value) in enumerate([("post",True),("post",20),("profile",800),("topic",100)])]
        stats=aggregate_for_agent(samples)
        self.assertEqual(stats["median_views"],20)
        self.assertEqual(stats["view_samples"],1)

    def test_unrelated_chart_links_are_filtered_in_both_mirrors(self):
        def wire(method,url,*_):
            if "newsnow" in url:
                return reply({"items":[{"title":"Unrelated","url":"https://example.com/no"},
                                       {"title":"Real","url":"https://www.zhihu.com/question/123","extra":{"info":0}}]})
            return reply("",403)
        env=SocialFreeProvider(transport=wire).fetch("hot",["zhihu"],limit=1)
        self.assertEqual([x.title for x in env.items],["Real"])
        self.assertEqual(env.items[0].metrics["heat"],0)

    def test_reddit_oembed_only_is_labelled(self):
        def wire(method,url,*_):
            return reply({"title":"Preview","author_name":"sample"}) if "oembed" in url else reply({},422)
        env=SocialFreeProvider(transport=wire).fetch("post",["https://www.reddit.com/r/test/comments/abc/title/"])
        self.assertEqual(env.items[0].extra["content_scope"],"snippet")
        self.assertIn("metadata_only",env.coverage["warnings"])
        self.assertEqual(env.status,"partial")

    def test_youtube_oembed_only_is_labelled(self):
        def wire(method,url,*_):
            return reply({"title":"Video","author_name":"sample"}) if "oembed" in url else reply("",403)
        env=SocialFreeProvider(transport=wire,cmd_runner=lambda *_:(1,"","")).fetch(
            "post",["https://youtu.be/dQw4w9WgXcQ"])
        self.assertEqual(env.items[0].extra["content_scope"],"snippet")
        self.assertEqual(env.status,"partial")
        self.assertIn("metadata_only",env.coverage["warnings"])

    def test_no_oembed_empty_rows(self):
        for p,url in (("youtube","https://youtu.be/dQw4w9WgXcQ"),
                      ("reddit","https://www.reddit.com/r/example/comments/test/")):
            env=SocialFreeProvider(transport=lambda *_:reply({}),cmd_runner=lambda *_:(1,"","")).fetch("post",[url])
            self.assertFalse(env.items,p)

    def test_reddit_prefix_timeout_can_return_one_exact_user_only(self):
        def wire(method,url,*_):
            if "author_prefix=" in url:
                return reply({"error":"Timeout. Maybe slow down a bit"},422)
            self.assertIn("author=Example",url)
            return reply({"data":[{"author":"exampleOther"},{"author":"example","_meta":{"num_posts":8}}]})
        result=SocialFreeProvider(transport=wire).search(["reddit:Example"],search_type="user",limit=2)
        self.assertEqual([it.author_handle for it in result.items],["example"])
        self.assertEqual(result.status,"partial")
        self.assertIn("exact_user_only",result.coverage["warnings"])
