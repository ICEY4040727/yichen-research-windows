"""Recovery must verify the same resource and respect all free read boundaries."""
import json
import unittest
from unittest.mock import Mock, patch

from yichen_research.providers.social_free import discovery as d
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_free.platforms_global import facebook_ssr


def html(url, payload, *, ld=True, og=""):
    meta = f'<meta property="og:url" content="{og}">' if og else ""
    kind = "ld+json" if ld else "json"
    text = f'{meta}<script type="application/{kind}">{json.dumps(payload)}</script>'
    return HttpResponse(200, url, {}, text.encode())


def rpc(text):
    return HttpResponse(200, d.EXA_FREE_MCP_URL, {}, json.dumps({
        "jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": text}]}
    }).encode())


class PersonTests(unittest.TestCase):
    base = "https://www.linkedin.com/in/test-user"
    person = {"@type": "Person", "name": "Test User", "url": base, "description": "Profile text"}

    def lookup(self, data, *, link=None, og="", end=None):
        wire = Mock(return_value=html(end or self.base, data, og=og))
        p = SocialFreeProvider(wire)
        p.candidates = [{"url": link or self.base, "title": self.person["name"]}]
        res = p.search(["linkedin:Test User"], search_type="user", limit=1, read_limit=1)
        self.assertLessEqual(wire.call_count, 1)
        return [i for i in res.items if i.extra.get("content_scope") == "verified_profile"]

    def test_regional_person_page_must_agree_with_the_profile(self):
        region = self.base.replace("www.", "tw.")
        for link in (self.base, region, self.base.replace("www.", "")):
            with self.subTest(link=link):
                item, = self.lookup(dict(self.person, url=region), link=link, og=region + "/")
                self.assertEqual(item.canonical_url, self.base)
                self.assertEqual(item.text, "Profile text")
        for og in (self.base + "-else", "https://evil.example/in/test-user"):
            self.assertFalse(self.lookup(self.person, og=og))

    def test_conflicting_evidence_is_rejected(self):
        for other in (self.base + "-else", "https://www.linkedin.com.evil.org/in/test-user",
                      "https://www.linkedin.com@evil.example/in/test-user"):
            self.assertFalse(self.lookup(dict(self.person, **{"@id": other + "#person"})))
            self.assertFalse(self.lookup(dict(self.person, mainEntityOfPage={"url": other})))
        self.assertFalse(self.lookup(self.person, end=self.base + "-redirect"))
        self.assertFalse(self.lookup({"@graph": [self.person, dict(self.person, name="Different")]}))
        self.assertFalse(self.lookup({"@graph": [self.person, {"@type": "ProfilePage", "url": self.base,
                                                             "mainEntity": {"@id": self.base + "-else"}}]}))
        self.assertEqual(len(self.lookup([self.person])), 1)
        self.assertFalse(self.lookup({"@type": "Person", "name": self.person["name"]}))

    def test_graph_order_and_profile_page(self):
        unrelated = {"@type": "Person", "@id": self.base + "-other#person", "name": "Other"}
        for data in ({"@graph": [unrelated, self.person]}, {"@graph": [self.person, unrelated]},
                     dict(self.person, **{"@type": ["Person"]}),
                     {"@type": "ProfilePage", "url": self.base, "mainEntity": self.person}):
            self.assertEqual(len(self.lookup(data)), 1)
        self.assertFalse(self.lookup({"@type": "ProfilePage", "url": self.base + "-else",
                                      "mainEntity": self.person}))


class ParentTests(unittest.TestCase):
    url = "https://www.facebook.com/fixture/posts/123456/"

    def read(self, obj, og=""):
        return facebook_ssr(self.url, action="comments",
                            transport=lambda *_: html(self.url, obj, ld=False, og=og))[0]

    def test_conflict_cannot_be_rebound_by_descendant_link(self):
        cm = {"id": "7", "author": {}, "body": {"text": "unrelated"}, "feedback": {"url": self.url}}
        for parent in ("999999", None):
            self.assertFalse(self.read({"__typename": "Story", "post_id": parent,
                                       "comments": [dict(cm, __typename="Comment")]}))
        story = {"__typename": "Story", "post_id": "123456", "page_notice": cm}
        self.assertFalse(self.read(story))
        story["top_level_comments"] = {"edges": [{"node": dict(cm, id="8")}]}
        self.assertEqual([i.item_id for i in self.read(story)], ["8"])
        with self.assertRaises(d.PublicSourceError):
            facebook_ssr(self.url, action="comments",
                         transport=lambda *_: html(self.url.replace("123456", "123457"), story, ld=False))
        for nested in ({"suggested": {"comment": cm}}, {"comments": [dict(cm, parent_story={"post_id": "456"})]}):
            self.assertFalse(self.read({"__typename": "Story", "post_id": "123456", **nested}))
        with self.assertRaises(d.PublicSourceError):
            self.read(story, og=self.url.replace("123456", "999999"))

    def test_related_and_conflicting_feedback_do_not_confirm_an_empty_or_positive_list(self):
        zero = {"count": 0, "edges": []}
        comment = {"__typename": "Comment", "author": {}, "id": "19", "body": {"text": "Unrelated"}}
        other = {"__typename": "Story", "post_id": "33333"}
        cases = [{"comments": dict(zero, **bad)} for bad in (
            {"post_id": "33333"}, {"parent_story": other}, {"total_count": 6}, {"page_info": {"has_next_page": True}})]
        cases += [{"related_posts": [{"comment": comment}]},
                  {"comments": [dict(comment, feedback={"target": other})]}]
        for feedback in cases:
            payload = {"__typename": "Story", "post_id": "123456", "feedback": feedback}
            env = SocialFreeProvider(lambda *_: html(self.url, payload, ld=False)).fetch("comments", [self.url])
            self.assertFalse(env.items)
            self.assertEqual(env.errors[0]["code"], "empty_result")

    def test_positive_comment_total_is_not_proof_of_a_readable_comment(self):
        for total in (1, 17):
            empty = {"count": 0, "total_count": total, "edges": [], "page_info": {"has_next_page": False}}
            story = {"__typename": "Story", "post_id": "123456", "feedback": {"comments": empty}}
            env = SocialFreeProvider(lambda *_: html(self.url, story, ld=False)).fetch(
                "comments", [self.url], explain=True)
            self.assertFalse(env.items)
            self.assertEqual(env.status, "failed")
            self.assertIn("public_comment_count_only", env.coverage["warnings"])
            self.assertEqual(env.coverage["attempts"][-1]["reported_total"], total)
            self.assertIn(str(total), env.errors[0]["message"])
            empty["post_id"] = "33333"
            unbound = SocialFreeProvider(lambda *_: html(self.url, story, ld=False)).fetch("comments", [self.url])
            self.assertNotIn("public_comment_count_only", unbound.coverage["warnings"])

    def test_only_matching_story_can_report_explicit_zero(self):
        story = {"__typename": "Story", "post_id": "123456",
                 "feedback": {"comments": {"count": 0, "edges": []}}}
        env = SocialFreeProvider(lambda *_: html(self.url, story, ld=False)).fetch("comments", [self.url])
        self.assertFalse(env.items)
        self.assertEqual(env.errors[0]["code"], "public_comments_empty")
        for extra in ({"comment": {"__typename": "Comment", "feedback": story["feedback"]}},
                      {"attachment": {"feedback": story["feedback"]}},
                      {"feedback": dict(story["feedback"], comment_count={"total_count": 2})}):
            payload = {"__typename": "Story", "post_id": "123456", **extra}
            env = SocialFreeProvider(lambda *_: html(self.url, payload, ld=False)).fetch("comments", [self.url])
            self.assertEqual(env.errors[0]["code"], "empty_result")
        story["post_id"] = "999999"
        env = SocialFreeProvider(lambda *_: html(self.url, story, ld=False)).fetch("comments", [self.url])
        self.assertEqual(env.errors[0]["code"], "empty_result")


class MediaTests(unittest.TestCase):
    def search(self, name, read_limit=2):
        def row(i, text, author="Subject"):
            return {"id": str(i), "url": f"https://x.com/Subject/status/{i}",
                    "author": {"screen_name": author}, "text": text, "media": {"photos": [{"url": "https://pbs.twimg.com/media/img.jpg"}]}}
        rows = [row(5, "See https://x.com/subject/status/34"), row(6, "Only @SubjectAlt"),
                row(20, "Contact Subject@example.org"), row(21, "Email other+Subject@news.example.org"),
                row(10, "Only x.com/Subject/status/123"), row(11, "Only t.co/Subject"),
                row(12, "Only Subject.com"), row(9, "Only @Subject"), row(7, "Subjective"), dict(row(8, "Subject"), media={"photos": []}),
                row(1, "Other"), row(2, "subject with wrong author", "foreign"),
                row(3, "Verified SUBJECT result"), row(4, "subject second")]
        wire = Mock(return_value=HttpResponse(200, "", {}, json.dumps({"code": 200, "results": rows}).encode()))
        p = SocialFreeProvider(wire)
        p.no_index = True
        with patch("yichen_research.providers.social_free.adapter.x_search_nitter_rss",
                   side_effect=d.PublicSourceError("public_search_unavailable", "offline")):
            res = p.search(["x:" + name], limit=1, read_limit=read_limit, explain=True)
        return res, wire

    def test_same_handle_media_requires_body_match_before_limit(self):
        res, wire = self.search("Subject")
        self.assertEqual([i.item_id for i in res.items], ["3"])
        self.assertEqual(res.status, "partial")
        self.assertIn("author_media_only", res.coverage["warnings"])
        self.assertEqual(wire.call_args.args[1], "https://api.fxtwitter.com/2/profile/Subject/media")

    def test_media_search_is_bounded(self):
        for name, n in (("Subject", 0), ("two words", 1), ("Subject/other", 2)):
            res, wire = self.search(name, n)
            self.assertFalse(res.items)
            wire.assert_not_called()


class PageTests(unittest.TestCase):
    note = "https://www.rednote.com/discovery/item/" + "abcdef123456" * 2
    zh = "https://zhuanlan.zhihu.com/p/12345678"
    term = "Keyword"
    title = "Keyword note"
    paragraph = "Real Keyword body. This paragraph is distinct from the heading and the discovery record."

    def page(self, url=None, body=None):
        url = url or self.note
        zh = url.startswith("https://zhuanlan.")
        title = self.title + (" - 知乎" if zh else " - rednote")
        data = "# " + self.title if zh else "© 2026 rednote"
        return (f"# {title}\nURL: {url}\nPublished: 2025-12-02\n\n{title}\n\n{data}\n\n" +
                (self.paragraph if body is None else body))

    def run_page(self, url, reply, **options):
        def http(method, dst, headers, data, *_):
            self.assertFalse({k.lower() for k in headers} & {"authorization", "cookie", "x-api-key"})
            if dst != d.EXA_FREE_MCP_URL:
                self.assertIn("zhihu.com", dst)
                return HttpResponse(403, dst, {}, b"")
            params = json.loads(data)["params"]
            if params["name"] == "web_search_exa":
                return rpc(f"Title: {self.title}\nURL: {url}\nHighlights:\nKeyword snippet")
            self.assertEqual(params["name"], "web_fetch_exa")
            self.assertEqual(params["arguments"]["urls"], [url])
            return reply if isinstance(reply, HttpResponse) else rpc(reply)
        wire = Mock(side_effect=http)
        free = SocialFreeProvider(wire)
        name = "zhihu" if "zhihu" in url else "xiaohongshu"
        if options.pop("supplied", False):
            free.candidates = [{"title": self.title, "url": url}]
        env = free.search([name + ":" + self.term], limit=1, explain=True, **options)
        return free, env, wire

    def test_comment_headings_and_urls_are_never_a_body_keyword(self):
        self.title = "网络安全基础知识讲解"
        body = "这是一篇讨论日常账号管理的小文章，主要介绍如何正确地存放密码。"
        for url in (self.zh, self.note):
            for tail in ("## 评论\nKeyword", "## 12条评论\nKeyword", "## 热门评论\nKeyword",
                         "## Comments\nKeyword", "[其他文章](https://example.net/Keyword)",
                         "更多信息见 example.net/Keyword", "参考资料：https://example.net/Keyword"):
                _, env, _ = self.run_page(url, self.page(url, body + "\n" + tail), read_limit=1)
                hit = env.items[0]
                self.assertEqual(hit.extra["query_match"], "unverified", tail)
                self.assertIn(body, hit.text)
            _, env, _ = self.run_page(url, self.page(url, body + "\n## 评论分析技术\nKeyword"), read_limit=1)
            self.assertEqual(env.items[0].extra["query_match"], "literal")

    def test_articles_and_notes_only_gain_text_on_a_separate_read(self):
        for url in (self.zh, self.note):
            _, env, wire = self.run_page(url, self.page(url), read_limit=1)
            hit, = env.items
            self.assertEqual(hit.item_id, url.rsplit("/", 1)[1])
            self.assertEqual(hit.text, self.paragraph)
            self.assertEqual(hit.title, self.title)
            self.assertEqual(hit.extra["content_scope"], "extracted_text")
            self.assertIn("third_party_text", env.coverage["warnings"])
            self.assertEqual(env.status, "partial")
            self.assertEqual(sum(1 for c in wire.call_args_list if c.args[1] == d.EXA_FREE_MCP_URL), 2)

    def test_do_not_upgrade_echoes_wrong_targets_or_gates(self):
        for response in (self.page(body=self.title), self.page(body="登录后查看更多内容" * 6),
                         self.page(body="即将进入小红书" * 8), self.page(body=""),
                         self.page(self.note[:-1] + "b"), self.page(self.zh), self.page() + "\n" + self.page(),
                         "Title: Keyword\nURL: " + self.note + "\nHighlights:\n" + self.paragraph):
            _, env, _ = self.run_page(self.note, response, read_limit=1)
            self.assertEqual(env.items[0].extra["content_scope"], "snippet")

    def test_no_material_from_navigation_comments_or_other_sites(self):
        for url, suffix in ((self.zh, "知乎"), (self.note, "rednote")):
            for body in ("共 5 条评论\nUser\n" + self.paragraph,
                         "## 你可能还喜欢\n" + self.paragraph, self.title * 6, "[" + self.title + "](" + url + ")",
                         "#Keyword #景点推荐 #上海旅行攻略 #亲子周末打卡地", "验证后继续访问，为保障您的账户安全，请点击下方按钮完成验证。",
                         "Log in to continue reading this post. Sign up with Google.", self.paragraph * 20 + "\n请先登录后继续访问"):
                with self.subTest(url=url, body=body[:12]):
                    _, env, _ = self.run_page(url, self.page(url, body=body), read_limit=1)
                    self.assertEqual(env.items[0].extra["content_scope"], "snippet")
            for other in (self.page(url).replace(" - " + suffix, " - 抖音"),
                          self.page(url).replace(self.title, "Unrelated title")):
                _, env, _ = self.run_page(url, other, read_limit=1)
                self.assertEqual(env.items[0].extra["content_scope"], "snippet")

    def test_read_boundaries(self):
        for options, expected_calls in (({"read_limit": 0}, 1), ({"supplied": True}, 0),
                                        ({"no_index": True, "supplied": True}, 0),
                                        ({"no_primary_index": True, "supplied": True}, 0)):
            _, env, wire = self.run_page(self.note, self.page(), **options)
            self.assertEqual(wire.call_count, expected_calls)
            self.assertEqual(env.items[0].extra["content_scope"], "snippet")

    def test_secret_query_is_never_passed_to_a_reader(self):
        for suffix in ("?xsec_token=pretend", "#secret", "?next=https://example.net"):
            _, _, wire = self.run_page(self.note + suffix, self.page(), read_limit=1)
            self.assertFalse(any(c.args[3] and b"web_fetch_exa" in c.args[3] for c in wire.call_args_list))

    def test_page_rate_limit_suppresses_search_and_respects_retry_after(self):
        for reply in (HttpResponse(429, "", {"Retry-After": "940"}, b""),
                      HttpResponse(200, "", {"Retry-After": "940"}, b'{"id":1,"error":{"message":"rate limit"}}')):
            free, env, _ = self.run_page(self.note, reply, read_limit=1)
            self.assertGreaterEqual(free.discovery_pool.remaining("exa_free_mcp"), 939)
            self.assertEqual(env.items[0].extra["content_scope"], "snippet")


class NoteRecoveryTests(unittest.TestCase):
    v = "https://www.douyin.com/video/12345678909876543"
    u = "https://www.douyin.com/note/12345678909876544"
    head = "科普测试和日常生活的关系"
    long = head + "。动手观察折射现象需要准备一根筷子、一个透明水杯，然后对比杯子里有水和没有水时的差异。"
    when = "发布时间：2026-05-01 10:17"

    def page(self, url=None, caption=None):
        return (f"# {self.head} - 抖音\nURL: {url or self.u}\nPublished: 2026-05-01\n\n"
                f"{self.head} - 抖音\n{self.when}\n# {caption or self.long}")

    def run_query(self, page, *, budget=2, supplied=False, **opts):
        def http(method, dst, headers, payload, *_):
            self.assertEqual(dst, d.EXA_FREE_MCP_URL)
            params = json.loads(payload)["params"]
            if params["name"] == "web_fetch_exa":
                self.assertEqual(params["arguments"]["urls"], [self.u])
                return rpc(page)
            urls = params["arguments"]["query"]
            if "/note" in urls:
                self.assertEqual(urls, "site:douyin.com/note 科普")
                return rpc(f"Title: {self.head} - 抖音\nURL: {self.u}\nHighlights:\n{self.head} - 抖音\n"
                           f"{self.when}\n# {self.long}")
            return rpc(f"Title: 科普原视频\nURL: {self.v}\nHighlights:\n科普原视频")
        from yichen_research.core.interface import NormalizedItem
        title = NormalizedItem("social", "social_free", "douyin", "post", self.v,
                               item_id=self.v.split("/")[-1], title="科普原视频", extra={"content_scope": "title"})
        wire = Mock(side_effect=http)
        p = SocialFreeProvider(wire)
        if supplied:
            p.candidates = [{"url": self.v, "title": "科普原视频"}]
        with patch.object(p, "_fetch_one", return_value=([title], {}, {})) as native:
            env = p.search(["douyin:科普"], limit=1, read_limit=budget, **opts)
        self.assertLessEqual(native.call_count + sum(b"web_fetch_exa" in c.args[3] for c in wire.call_args_list), budget)
        return env, wire

    def test_original_query_requires_an_independent_note_permanent_link_and_body(self):
        env, wire = self.run_query(self.page())
        item, = env.items
        self.assertEqual(wire.call_count, 3)
        self.assertEqual(item.canonical_url, self.u)
        self.assertEqual(item.text, self.long)
        self.assertEqual(item.extra["query_match"], "literal")
        self.assertEqual(item.extra["content_scope"], "extracted_text")
        self.assertEqual(item.extra["work_type"], "note")
        self.assertNotIn("title_only", env.coverage["warnings"])
        self.assertEqual(env.status, "partial")

    def test_do_not_upgrade_a_different_note_tag_list_or_recommendation(self):
        for page in (self.page(self.v), self.page(self.u + "0"), self.page(caption=self.head),
                     self.page(caption=self.head + " #科普 #科学实验 " * 7),
                     self.page(caption="另一条完全不同的内容" * 7), self.page(caption=self.head * 5),
                     self.page(caption=self.head + " ＃长标签一二三四五六七八九十" * 3),
                     self.page(caption=self.head + "。内容已下架，建议去看其他作品，精彩短视频尽在抖音，快来看看吧。"),
                     self.page(caption=self.head + "。大家都在搜 相关推荐 你可能还喜欢 更多作品 一起来分享精彩生活"),
                     self.page().replace(self.when, self.when + "\n相关推荐"),
                     self.page().replace(self.head, "不同的标题内容")):
            env, wire = self.run_query(page)
            self.assertEqual(wire.call_count, 3)
            self.assertEqual(env.items[0].canonical_url, self.v)
            self.assertEqual(env.items[0].extra["content_scope"], "title")

    def test_no_secondary_query_for_supplied_links_and_small_budgets(self):
        for opts, count in (({"budget": 0}, 1), ({"budget": 1}, 1), ({"supplied": True}, 0),
                            ({"supplied": True, "no_index": True}, 0)):
            _, wire = self.run_query(self.page(), **opts)
            self.assertEqual(wire.call_count, count)


class VisibleFieldsTests(unittest.TestCase):
    def show(self, platform, url, data):
        from yichen_research.providers.social_free.visible import read
        runner = Mock(return_value=(0, json.dumps({"ok": True, "space_closed": True, "data": data}), ""))
        return read(platform, url, runner, profile=platform == "zhihu")[0][0]

    def test_browser_gate_stops_the_source_for_this_batch_only(self):
        runner = Mock(return_value=(0, json.dumps({"ok": True, "space_closed": True, "data": {"blocked": True}}), ""))
        p = SocialFreeProvider(Mock(return_value=HttpResponse(403, "", {}, b"")), runner)
        p.fetch("profile", ["zhihu:one", "zhihu:two"], browser_read=True)
        self.assertEqual(runner.call_count, 1)
        p.fetch("profile", ["zhihu:three"], browser_read=True)
        self.assertEqual(runner.call_count, 2)

    def test_profile_only_uses_matching_visible_board_links(self):
        u = "https://www.zhihu.com/people/demo"
        data = dict(page_kind="profile", origin="https://www.zhihu.com", path="/people/demo", id="demo",
                    title="Demo", title_matches=True, blocked=False, counts=[
                        {"path": "/people/demo/followers", "value": "2.1万"},
                        {"path": "/people/other/following", "value": "99"}])
        item = self.show("zhihu", u, data)
        self.assertEqual(item.metrics["followers"], 21000)
        self.assertTrue(item.approx_metrics["followers"])
        self.assertIsNone(item.metrics["following"])
        data["counts"].append({"path": "/people/demo/followers", "value": "0"})
        self.assertIsNone(self.show("zhihu", u, data).metrics.get("followers"))

    def test_video_metadata_cannot_fabricate_body_or_media_url(self):
        u = "https://www.douyin.com/video/12345678909876543"
        data = dict(origin="https://www.douyin.com", path=u[22:], id=u.split("/")[-1], title="Video title",
                    blocked=False, media={"width": 720, "height": 1280, "duration": 31.2, "ready": 4,
                                          "time": "2026-06-05 10:11", "seconds": 31})
        item = self.show("douyin", u, data)
        self.assertEqual(item.extra["content_scope"], "video_metadata")
        self.assertEqual(item.extra["duration"], 31.2)
        self.assertIsNone(item.text)
        self.assertNotIn("video_url", item.extra)
        for mismatch in ({"duration": float("nan")}, {"width": 0}, {"seconds": 44}, {"ready": 1}):
            bad = dict(data, media=dict(data["media"], **mismatch))
            self.assertEqual(self.show("douyin", u, bad).extra["content_scope"], "title")


    def test_optional_media_details_can_follow_a_player_title_without_overwriting_conflicts(self):
        vid = "12345678909876543"
        url = "https://www.douyin.com/video/" + vid
        card = {"err_no": 0, "data": {"video_title": "Video title", "video_width": 720, "video_height": 1280,
                "iframe_code": '<iframe src="https://open.douyin.com/player/video?vid=' + vid + '"></iframe>'}}
        data = dict(origin="https://www.douyin.com", path="/video/" + vid, id=vid, title="Video title",
                    blocked=False, media={"width": 720, "height": 1280, "duration": 31.2, "ready": 4,
                                          "time": "2026-06-05 10:11", "seconds": 31})
        for opt, change, scope in ((False, {}, "title"), (True, {}, "video_metadata"),
                                   (True, {"blocked": True}, "title"), (True, {"id": "other"}, "title"),
                                   (True, {"title": "Other title"}, "title")):
            runner = Mock(return_value=(0, json.dumps({"ok": True, "space_closed": True,
                                                       "data": dict(data, **change)}), ""))
            p = SocialFreeProvider(Mock(return_value=HttpResponse(200, "", {}, json.dumps(card).encode())), runner)
            with patch.object(p, "_primary_fetch", side_effect=d.PublicSourceError("empty_result", "empty")):
                res = p.fetch("post", [url], browser_read=opt)
            self.assertEqual(res.items[0].extra["content_scope"], scope)
            self.assertEqual(res.items[0].item_id, vid)
            self.assertEqual(runner.call_count, int(opt))
            if scope == "title":
                self.assertNotIn("frame_loaded", res.items[0].extra)
                self.assertEqual(res.items[0].extra["player_width"], 720)
                self.assertEqual(res.items[0].extra["player_url"], "https://open.douyin.com/player/video?vid=" + vid)


class PublicFieldsTests(unittest.TestCase):
    def test_new_evidence_survives_cli_compression_but_arbitrary_url_fields_do_not(self):
        from yichen_research.core.interface import NormalizedItem, ResearchEnvelope
        from yichen_research.core.state import aggregate_for_agent
        from yichen_research.core.normalize import render_envelope_markdown
        url = "https://www.linkedin.com/in/example"
        person = NormalizedItem("social", "social_free", "linkedin", "profile", url, author_name="Example",
                                extra={"profile_identity": url, "profile_url_present": True, "type": "Person"})
        vid = "1234567890987654321"
        video = NormalizedItem("social", "social_free", "douyin", "post", "https://www.douyin.com/video/" + vid,
                               item_id=vid, title="Fixture", extra={"player_width": 720, "frame_loaded": True,
                               "duration": 44, "content_scope": "video_metadata", "video_height": 1280,
                               "player_url": "https://open.douyin.com/player/video?vid=" + vid,
                               "publication_time_displayed": "2026-06-05 11:10", "video_width": 720})
        env = ResearchEnvelope("social_free", "social", "search", "partial", [person, video])
        for output in (json.dumps(env.to_public_dict()), json.dumps(aggregate_for_agent(env.items)),
                       render_envelope_markdown(env)):
            for key in ("profile_identity", "video_height", "frame_loaded", "player_url", "publication_time_displayed"):
                self.assertIn(key, output)
        for it, key in ((person, "profile_identity"), (video, "player_url")):
            it.extra[key] += "?secret=private"
            self.assertNotIn("private", str(it.to_public_dict()))
            self.assertNotIn("private", str(aggregate_for_agent([it])))
            self.assertNotIn("private", render_envelope_markdown(env))


class SearchPriorityTests(unittest.TestCase):
    def test_compact_profile_slug_reaches_recheck_even_when_card_uses_middle_initial(self):
        base = "https://www.linkedin.com/in/"
        names = ["Test User", "Test User", "Test Q. User"]
        urls = [base + "test-user-01", base + "test-user-02", base.replace("www.", "") + "testquser"]
        page = html(base + "testquser", {"@type": "Person", "url": base + "testquser", "name": "Test User",
                                          "description": "Independent profile"})
        wire = Mock(side_effect=[rpc("\n---\n".join(f"Title: {n}\nURL: {u}\nHighlights:\n{n}" for n, u in zip(names, urls))),
                                 page])
        env = SocialFreeProvider(wire).search(["linkedin:Test User"], search_type="user", limit=2, read_limit=1)
        self.assertEqual(env.items[0].canonical_url, base + "testquser")
        self.assertEqual(env.items[0].extra["content_scope"], "verified_profile")
        self.assertEqual(wire.call_count, 2)

    def test_page_references_are_hints_only_and_never_requested(self):
        name, key = "Subject", "1234567890123456789"
        link = "https://x.com/" + name + "/status/" + key
        reference = "https://nitter.net/Subject/status/" + key
        def http(method, url, headers, data, *_):
            if url == d.EXA_FREE_MCP_URL:
                return rpc("Title: Info\nURL: https://nitter.net/Subject\nHighlights:\n" + reference)
            if "/media" in url:
                return HttpResponse(200, url, {}, b'{"code":200,"results":[]}')
            self.assertEqual(url, "https://api.fxtwitter.com/Subject/status/" + key)
            tweet = dict(id=key, author={"screen_name": name}, url=link, text="Here is the Subject")
            return HttpResponse(200, url, {}, json.dumps({"code": 200, "tweet": tweet}).encode())
        p = SocialFreeProvider(Mock(side_effect=http))
        with patch("yichen_research.providers.social_free.adapter.x_search_nitter_rss",
                   side_effect=d.PublicSourceError("empty_result", "none")), patch.object(
                       p, "_discover", side_effect=d.PublicSourceError("empty_result", "no links")):
            env = p.search(["x:" + name], read_limit=2)
        self.assertEqual([v.canonical_url for v in env.items], [link])
        self.assertEqual(p.transport.call_count, 3)


class PublicAuthorRecovery(unittest.TestCase):
    key = "MS4" + "A" * 38
    url = "https://www.douyin.com/user/" + key

    def probe(self, **changes):
        page = dict(origin="https://www.douyin.com", path="/user/" + self.key, id=self.key, blocked=False,
                    page_kind="profile", title="Example", title_matches=True, counts=[
                        {"label": "关注", "value": "0"}, {"label": "粉丝", "value": "8.6万"}, {"label": "获赞", "value": "132"}])
        page.update(changes)
        cli = Mock(return_value=(0, json.dumps(dict(data=page, space_closed=True, ok=True)), ""))
        api = Mock(return_value=HttpResponse(429, "", {"Retry-After": "966"}, b""))
        return SocialFreeProvider(api, cmd_runner=cli), cli, api

    def test_standalone_visible_profile_validates_all_author_references(self):
        p, cli, api = self.probe()
        result = p.fetch("profile", [self.url], free_source="ego", include_posts=False)
        self.assertEqual([i.author_id for i in result.items], [self.key])
        item = result.items[0]
        self.assertEqual(item.metrics["following"], 0)
        self.assertEqual(item.metrics["followers"], 86000)
        self.assertEqual(item.metrics["likes"], 132)
        self.assertEqual(item.extra["content_scope"], "visible_profile")
        self.assertEqual(cli.call_args.args[0][3], self.url)
        self.assertNotIn("drawImage", str(cli.call_args))
        api.assert_not_called()
        for bad in (dict(path="/user/other"), dict(origin="https://example.com"), dict(id="not-user"),
                    dict(title_matches=False), dict(blocked=True), dict(counts=[]),
                    dict(counts=[{"label":"粉丝","value":"4"}, {"label":"粉丝","value":"5"}])):
            p, cli, api = self.probe(**bad)
            result = p.fetch("profile", [self.url], free_source="ego", include_posts=False)
            self.assertFalse(result.items, bad)
            api.assert_not_called()

    def test_limit_does_not_allow_browser_unless_enabled_or_repeat_third_party(self):
        p, cli, api = self.probe()
        r = p.fetch("profile", [self.url], include_posts=False, explain=True)
        self.assertFalse(r.items)
        self.assertIn("public_read_limited", r.coverage["warnings"])
        self.assertGreaterEqual(p.discovery_pool.remaining("apizero"), 965)
        cli.assert_not_called()
        r = p.fetch("profile", [self.url], include_posts=False, browser_read=True, explain=True)
        self.assertEqual(r.status, "partial")
        self.assertEqual(r.items[0].canonical_url, self.url)
        self.assertEqual([a["outcome"] for a in r.coverage["attempts"]], ["cooldown", "ok"])
        api.assert_called_once()
        cli.assert_called_once()

    def test_restricted_target_and_mismatch_do_not_get_sent_to_browser(self):
        for url in (self.url + "?token=secret", self.url + "#part", "douyin:bad_user"):
            p, cli, api = self.probe()
            self.assertFalse(p.fetch("profile", [url], browser_read=True).items)
            cli.assert_not_called()
            api.assert_not_called()
        p, cli, api = self.probe()
        with patch("yichen_research.providers.social_free.china_sources.douyin_author",
                   side_effect=d.PublicSourceError("public_identity_mismatch", "Wrong profile")):
            self.assertFalse(p.fetch("profile", [self.url], browser_read=True).items)
            cli.assert_not_called()

class GroupedVisibleNumbers(unittest.TestCase):
    def test_comma_groups_before_suffix_are_not_decimal_fractions(self):
        from yichen_research.providers.social_free.visible import _counts
        for label, value in [("1,234+", 1234), ("1,234万", 12340000), ("1,234.5K", 1234500)]:
            self.assertEqual(_counts({"counts":[{"label":"粉丝","value":label}]}, "/user/test")[0]["followers"], value)
        self.assertIsNone(_counts({"counts":[{"label":"粉丝","value":"12,34万"}]}, "/user/test")[0].get("followers"))

class SavedEvidence(unittest.TestCase):
    def test_public_items_round_trip_without_trusting_provider_labels(self):
        import copy
        from yichen_research.cli import _item_from_dict
        from yichen_research.core.state import aggregate_for_agent
        def restored(raw):
            return aggregate_for_agent([_item_from_dict(raw)])["top_items"][0]
        def line(index, text):
            return dict(text=text, reads=[dict(sha=str(index+offset)*16, at=index+.3*offset,
                                              confidence=.98) for offset in (1,2)])
        key = "1234567890123456789"
        url = "https://www.douyin.com/video/"+key
        player = "https://open.douyin.com/player/video?vid="+key
        rows = [line(1, "我在这里记录第一幕"),line(3,"这是接下来的第二幕")]
        video = dict(platform="douyin", item_type="post", item_id=key, title="试验",
                     canonical_url=url, extra=dict(content_scope="video_frame_text", public_source="ego",
                     frame_text=rows, frame_loaded=True, frame_same_video=True, player_url=player,
                     video_width=720, video_height=1280, duration=40, publication_time_displayed="2026-07-21 06:19"))
        self.assertEqual(restored(video).get("frame_text"),rows)
        self.assertNotIn("text",restored(video))
        for key2, val in [("player_url", player+"0"), ("public_source", "archive"), ("video_width", True),
                          ("publication_time_displayed", "2026-15-83 34:88"), ("frame_text", [rows[0]]*2),
                          ("frame_text", [rows[0], line(2, "请登录后再继续浏览")])]:
            bad = copy.deepcopy(video)
            bad["provider_id"] = "social_free"
            bad["extra"][key2] = val
            self.assertNotIn("frame_text", restored(bad))
        for key2,val in [("canonical_url",url+"4"),("item_id",[key]),("item_id",int(key)),("title",rows[0]["text"])]:
            self.assertNotIn("frame_text",restored({**video,key2:val}))
        link = "https://www.linkedin.com/in/demo"
        person = dict(platform="linkedin", item_type="profile", canonical_url=link, author_name="Example",
                      extra=dict(content_scope="verified_profile", profile_identity=link, identity_property="Person"))
        self.assertEqual(restored(person).get("profile_identity"),link)
        person["extra"].update(identity_property="Organization", type="Person", profile_url_present=True)
        self.assertNotIn("profile_identity", restored(dict(person,provider_id="social_free")))
        note = dict(platform="douyin",item_type="search_hit",item_id=key,text="示例图文，今天给大家介绍地球不同纬度的太阳角度与气温变化。",title="示例图文",
                    canonical_url=url.replace("/video/","/note/"),
                    extra=dict(content_scope="extracted_text",work_type="note",public_source="exa-page"))
        self.assertEqual(restored(note).get("work_type"),"note")
        note["extra"]["public_source"]="ego"
        self.assertNotIn("work_type",restored(note))

    def test_profile_count_conflict_cannot_hide_in_aggregate(self):
        from yichen_research.cli import _item_from_dict
        item = dict(platform="zhihu", item_type="profile", title="星图", author_name="星图", author_handle="demo",
                    canonical_url="https://www.zhihu.com/people/demo", item_id="demo", metrics={"followers":15},
                    extra={"public_source":"ego","content_scope":"visible_profile"})
        self.assertEqual(_item_from_dict(item).metrics["followers"],15)
        for bad in (dict(item_id="other"), dict(title="changed"), dict(provider_id="social_sba"),
                    dict(canonical_url=item["canonical_url"]+"a"), dict(metrics={"followers":True})):
            row = _item_from_dict({**item, **bad})
            self.assertFalse(row.metrics)
            self.assertNotEqual(row.extra.get("content_scope"), "visible_profile")


class LinkBoundaries(unittest.TestCase):
    def test_link_keywords_and_chinese_punctuation_are_separate(self):
        from yichen_research.providers.social_free.quality import without_links
        from yichen_research.providers.social_free.discovery import label_query_match
        from yichen_research.core.interface import NormalizedItem
        txt = "使用 Vue.js 和 Node.js。说明见 https://example.org/Keyword。后续文字有效。"
        item = NormalizedItem("social","social_free","zhihu","search_hit",None,text=txt)
        self.assertIn("Vue.js", without_links(txt))
        self.assertIn("Node.js", without_links(txt))
        self.assertNotIn("Keyword", without_links(txt))
        label_query_match(item, "Keyword")
        self.assertEqual(item.extra["query_match"], "unverified")
        label_query_match(item, "后续")
        self.assertEqual(item.extra["match_fields"], ["text"])

    def test_visible_body_rejects_headline_and_link_only(self):
        from yichen_research.providers.social_free.visible import read
        from yichen_research.providers.social_free.discovery import PublicSourceError
        url = "https://zhuanlan.zhihu.com/p/123456"
        title = "这是一篇测试文章的标题用于检验回声"
        for body in [title, title+title, "https://example.org/Keyword", "参考资料 https://example.org/"+title]:
            data = dict(blocked=False,origin="https://zhuanlan.zhihu.com",path="/p/123456",id="123456",
                        title=title,body=body)
            runner = Mock(return_value=(0,json.dumps(dict(ok=True,space_closed=True,data=data)),""))
            with self.assertRaises(PublicSourceError):
                read("zhihu",url,runner)


class DouyinDescriptionCoverage(unittest.TestCase):
    def test_no_false_body_from_title_or_repeated_text_and_preserve_measured_metrics(self):
        from yichen_research.providers.social_free import platforms_cn
        from unittest.mock import patch
        key = "1234567890123456789"
        title = "科普观察关于月球的发现"
        uri = "https://www.douyin.com/video/"+key
        for desc in ("", title, title+"。", title+" "+title, title+" #科普", title+"#实验#光学", title+"＃科普", title+"@创作者",
                     title+" - 抖音", "https://example.com/description"):
            wire = Mock(side_effect=AssertionError("Do not reread the player when a title is available."))
            with patch.object(platforms_cn, "run_ytdlp_json", return_value=dict(
                    id=key, title=title, description=desc, view_count=121, uploader="Example")):
                result = SocialFreeProvider(wire).fetch("post", [uri])
                self.assertEqual(result.status, "partial")
                self.assertEqual(result.items[0].extra.get("content_scope"), "title")
                self.assertIsNone(result.items[0].text)
                self.assertEqual(result.items[0].author_name, "Example")
                self.assertEqual(result.items[0].metrics["views"], 121)
                self.assertIn("metadata_only",result.coverage["warnings"])
                wire.assert_not_called()
        with patch.object(platforms_cn,"run_ytdlp_json",return_value=dict(id=key,title=title,description="独立内容")):
            self.assertEqual(SocialFreeProvider(Mock()).fetch("post",[uri]).items[0].text, "独立内容")
