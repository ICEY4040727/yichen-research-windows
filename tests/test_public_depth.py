"""Fallback and secondary reads must preserve scope, user intent and cost."""
import json
from datetime import datetime, timezone
from urllib.parse import urlsplit
import unittest
from unittest.mock import Mock, patch

from yichen_research.core.interface import NormalizedItem
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.discovery import build_site_discovery_query
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_tiered.router import TieredSocialProvider


def reply(body, status=200):
    body = body if isinstance(body, str) else json.dumps(body)
    return HttpResponse(status=status, url="", headers={}, body=body.encode())


def hit(platform, url):
    return NormalizedItem("social","social_free",platform,"search_hit",url,title="Hit",text="Short",
                          extra={"content_scope":"snippet"})


class PublicDepth(unittest.TestCase):
    def test_auto_read_public_article_preserves_excerpt_if_blocked(self):
        calls = []
        def transport(method, url, *_):
            calls.append(url)
            if "only2" in url:
                raise TimeoutError("optional")
            return reply('<div id="js_content"><p>First</p><div>Middle</div><p>Finally</p></div><script></script>')
        free = SocialFreeProvider(transport=transport)
        hits = [hit("wechat", "https://mp.weixin.qq.com/s/only"+str(i)) for i in (1,2,3)]
        free._search_one = Mock(return_value=(hits, {}, {"backend":"public_discovery"}))
        router = TieredSocialProvider(free_provider=free, api_key="fixture")
        router.sba.search = Mock(side_effect=AssertionError("no paid search"))
        e = router.search(["wechat:test"],read_limit=2)
        self.assertEqual(len(calls),2)
        self.assertEqual([i.extra["content_scope"] for i in e.items],["body","snippet","snippet"])
        self.assertIn("Finally", e.items[0].text)
        self.assertEqual(e.items[1].text, "Short")
        router.sba.search.assert_not_called()

    def test_zero_read_limit_is_discovery_only(self):
        wire = Mock(side_effect=AssertionError())
        p = SocialFreeProvider(transport=wire)
        p._search_one = Mock(return_value=([hit("wechat","https://mp.weixin.qq.com/s/xyz")],{},{}))
        e = p.search(["wechat:test"],read_limit=0)
        self.assertEqual(e.items[0].extra["content_scope"], "snippet")
        wire.assert_not_called()

    def test_zhihu_article_and_answer_match_target(self):
        for url in ["https://zhuanlan.zhihu.com/p/123456", "https://www.zhihu.com/question/555/answer/123456"]:
            kind = "articles" if "/p/" in url else "answers"
            data = {"initialState":{"entities":{kind:{"999":{"content":"wrong"},
                                                     "123456":{"content":"<p>Full public text</p>"}}}}}
            html = '<script id="js-initialData" type="text/json">'+json.dumps(data)+'</script>'
            e = SocialFreeProvider(transport=lambda *_:reply(html)).fetch("post",[url])
            self.assertEqual([item.text for item in e.items],["Full public text"])

    def test_native_caption_on_weibo_linkedin_facebook(self):
        for platform,url in [("weibo","https://weibo.com/10001/Ab1234567"),
                             ("linkedin","https://www.linkedin.com/posts/example"),
                             ("facebook","https://www.facebook.com/a/videos/123")]:
            cmd = Mock(return_value=(0,json.dumps({"subtitles":{"en":[{"url":"https://example.com/s.vtt","ext":"vtt"}]}}),""))
            p = SocialFreeProvider(transport=lambda *_:reply("WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nNarration\n"),cmd_runner=cmd)
            p._fetch_one = Mock(return_value=([NormalizedItem("social","social_free",platform,"post",url,title="Video")],{},{}))
            e = p.fetch("post",[url],include_transcript=True)
            self.assertEqual(e.items[0].transcript,"Narration")
            self.assertIn("--skip-download",cmd.call_args.args[0])
            self.assertIn("--no-cookies",cmd.call_args.args[0])

    def test_zhihu_chart_second_fallback_filters_foreign_links(self):
        rows = [{"url": "https://example.org/1", "title": "Noise"},
                {"url": "https://www.zhihu.com/question/123", "title": "Question", "index": 2}]
        chart = {"type": "zhihu", "update_time": datetime.now(timezone.utc).isoformat(), "list": rows}
        wire = Mock(side_effect=[reply({}, 503), reply({}, 503), reply(chart)])
        result = SocialFreeProvider(wire).fetch("hot", ["zhihu"], limit=1)
        self.assertEqual([urlsplit(c.args[1]).hostname for c in wire.call_args_list],
                         ["api.zhihu.com", "newsnow.busiyi.world", "uapis.cn"])
        self.assertEqual([it.title for it in result.items], ["Question"])
        self.assertEqual(result.items[0].extra["hot_rank"], 2)
        self.assertIn("chart_fallback_uapi", result.coverage["warnings"])

    def test_subreddit_preview_is_scoped_and_labelled(self):
        p = SocialFreeProvider(transport=lambda *_:reply({},422))
        hits = [hit("reddit","https://www.reddit.com/r/"+sub+"/comments/abc/a") for sub in ("AI","Chess")]
        with patch("yichen_research.providers.social_free.adapter.discover_platform_links",return_value=(hits,{},{})):
            e=p.fetch("collection",["reddit:r/AI"])
        self.assertEqual((e.status, len(e.items)), ("partial",1))
        self.assertIn("indexed_links_only",e.coverage["warnings"])
        self.assertEqual(build_site_discovery_query("reddit","r/AI","collection"),"site:reddit.com/r/AI/comments/")

    def test_threads_posts_only(self):
        wire = Mock(return_value=reply({"code": 0, "data": {"results": [
            {"title": "Person", "url": "https://www.threads.com/@a", "snippet": "Profile"},
            {"title": "Update", "url": "https://www.threads.com/@a/post/123", "snippet": "Post"},
        ]}}))
        p = SocialFreeProvider(transport=wire)
        self.assertEqual(build_site_discovery_query("threads","topic"), "site:threads.com topic")
        self.assertFalse(p.search(["threads:topic"], limit=1, read_limit=0).items)
        wire.assert_not_called()
        allowed = p.search(["threads:topic"], limit=1, read_limit=0, allow_sources=("anysearch",))
        self.assertEqual([i.title for i in allowed.items], ["Update"])
        wire.assert_called_once()
        self.assertEqual(wire.call_args.args[1], "https://api.anysearch.com/v1/search")
