"""Index outages must not turn an account label or an unrelated link into a content match."""
from __future__ import annotations

import json
import unittest
from unittest.mock import Mock

from yichen_research.providers.social_free import meta_posts
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.discovery import PublicSourceError
from yichen_research.providers.social_free.http_utils import HttpResponse, validate_public_url

IG = "https://www.instagram.com/sample/"
CODE = "DXExample_1"
TH = "https://www.threads.com/@other/post/" + CODE
CAP = "New Sample article in this independently tested project."
INDEX_URL = "https://api.anysearch.com/v1/search"


def page(url, blocks, *, og=None, head=""):
    html = (head + '<meta property="og:url" content="' + (og or url) + '">'
            '<script type="application/json" data-sjs>' + json.dumps(blocks) + '</script>')
    return HttpResponse(200, url, {}, html.encode())


def card(code=CODE, **replace):
    pk = 0
    for ch in code:
        pk = pk * 64 + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_".index(ch)
    row = dict(code=code, pk=str(pk), user={"username": "Sample", "id": "1234567"},
               caption={"text": CAP}, media_type=2)
    return dict(row, **replace)


def profile(**change):
    return dict({"username": "sample", "id": "1234567", "pk": "4321",
                 "follower_count": 0, "is_private": False}, **change)


class ProfilePosts(unittest.TestCase):
    def run_case(self, resp, q="Sample", budget=1):
        wire = Mock(return_value=resp)
        env = SocialFreeProvider(wire).search(["instagram:"+q], no_index=True, explain=True, read_limit=budget)
        return env, [c.args[1] for c in wire.call_args_list]

    def test_real_caption_only_one_profile_request(self):
        rows = [card(), card(), card("DXExample_2", caption={"text": "Other message."})]
        result, urls = self.run_case(page(IG, [profile(), rows]))
        self.assertEqual(urls, [IG])
        self.assertEqual(result.status, "partial")
        self.assertEqual([(i.item_id, i.text, i.author_handle) for i in result.items], [(CODE, CAP, "Sample")])
        self.assertEqual(result.items[0].canonical_url, "https://www.instagram.com/p/"+CODE+"/")
        self.assertEqual(result.items[0].extra["content_scope"], "recent_posts_sample")
        self.assertIn("text", result.items[0].extra["match_fields"])
        self.assertIn("scoped_feed_only", result.coverage["warnings"])

    def test_same_code_cannot_hide_another_owners_caption(self):
        for conflict in [dict(username="other"), dict(id="76543"), dict(pk="54321"), dict(is_private=True)]:
            duplicated = card(user=dict(card()["user"], **conflict))
            for rows in [[card(),duplicated], [duplicated,card()]]:
                self.assertFalse(self.run_case(page(IG,[profile(),rows]))[0].items)

    def test_misbound_caption_private_and_navigation(self):
        for post in (card(pk="56789"), card(user={"username": "Sample", "id": "1234566"}),
                     card(user={"username": "Another", "id": "1234567"}),
                     card(caption={"text": CAP, "user_id": "123"}),
                     card(caption={"text": CAP, "media_id": "222"}),
                     card(caption={"text": "@Sample.ax https://example.org/Sample sample.com @sample"}),
                     card(caption={"text": "Includes SampleCorp only."}),
                     card(is_paid_partnership=True), card(caption=None)):
            self.assertFalse(self.run_case(page(IG, [profile(), post]))[0].items)
        for resp in (page(IG, [profile(is_private=True), card()]), page(IG, [profile(), profile(id="123"), card()]),
                     page(IG, [profile(), card()], og=IG+"else"),
                     page(IG+"else", [profile(), card()]),
                     page(IG, [profile(), card()], head="<title>Log in to Instagram</title>")):
            self.assertFalse(self.run_case(resp)[0].items)
        for q, budget in [("other name", 2), ("sample", 0), ("../sample", 2),
                          ("accounts", 1), ("p", 1), ("reels", 1)]:
            self.assertFalse(self.run_case(page(IG, [profile(), card()]), q, budget)[1])

    def test_empty_candidate_import_does_not_fall_through(self):
        tx = Mock(side_effect=AssertionError)
        p = SocialFreeProvider(tx)
        p.candidates = []
        self.assertFalse(p.search(["instagram:Sample"], read_limit=1).items)
        self.assertFalse(p.search(["threads:Sample"], read_limit=1).items)
        tx.assert_not_called()


class ThreadsLinks(unittest.TestCase):
    def run_case(self, posts, budget=2):
        def request(method, url, headers, body, timeout, redirects):
            self.assertEqual(url, TH)
            self.assertEqual((method, body, redirects), ("GET", None, False))
            self.assertFalse(any(k.lower() in ("authorization", "cookie") for k in headers))
            return posts if isinstance(posts, HttpResponse) else page(url, posts)
        wire = Mock(side_effect=request)
        provider = SocialFreeProvider(wire)
        provider.candidates = [{"url": TH.replace("threads.com", "threads.net")}, {"url": TH}]
        result = provider.search(["threads:Sample"], explain=True, read_limit=budget, allow_sources=("anysearch",))
        self.assertEqual([c.args[1] for c in wire.call_args_list], [TH] if budget else [])
        return result

    def test_only_verified_first_party_body(self):
        row = card(user=dict(username="other"))
        result = self.run_case([row])
        self.assertEqual(result.status, "partial")
        self.assertEqual([(v.canonical_url, v.text) for v in result.items], [(TH, CAP)])
        self.assertEqual(result.items[0].extra["content_scope"], "body")
        self.assertIn("supplied_links_only", result.coverage["warnings"])
        self.assertNotIn("cited_posts_only", result.coverage["warnings"])
        self.assertFalse(self.run_case([row], budget=0).items)

    def test_fail_closed(self):
        row = card(user=dict(username="other"))
        for bad in [card(), card("DXExample_2", user={"username": "other"}),
                    dict(row, user={"username": "other", "is_private": True}),
                    dict(row, caption={"text": "https://example.com/sample"}),
                    dict(row, caption={"text": "Irrelevant text."})]:
            self.assertFalse(self.run_case([bad]).items)
        for response in [page(TH+"/wrong", [row]), page(TH, [row], og=TH+"/wrong"),
                         page(TH, [row], head="<title>Log in to Threads</title>")]:
            self.assertFalse(self.run_case(response).items)
        for bad in [TH+"?token=fixture", TH+"#x", TH.replace("www.", "www.evil."), TH+"/details",
                    TH.replace("https", "http"), TH.replace("other",".."), TH.replace("threads.com","threads.com@evil.example")]:
            wire = Mock(side_effect=AssertionError("invalid post URL"))
            with self.assertRaises(PublicSourceError) as error:
                meta_posts.supplied_post("threads", bad, "Sample", wire)
            self.assertEqual(error.exception.code, "invalid_target")
            wire.assert_not_called()

    def test_index_outage_never_sends_search_to_hn(self):
        for status in (429, 503, 200):
            for options in ({}, {"no_index": True}, {"no_primary_index": True}, {"read_limit": 0}):
                with self.subTest(status=status, options=options):
                    wire = Mock(return_value=HttpResponse(status, INDEX_URL, {}, b'{"code":0,"data":{"results":[]}}'))
                    result = SocialFreeProvider(wire).search(["threads:Sample"], explain=True,
                                                             allow_sources=("anysearch",), **options)
                    self.assertFalse(result.items)
                    disabled = options.get("no_index") or options.get("no_primary_index")
                    self.assertEqual([c.args[1] for c in wire.call_args_list], [] if disabled else [INDEX_URL])
                    self.assertNotIn("hn-stories", [a["route"] for a in result.coverage["attempts"]])
        for host in ("hn.algolia.com", "mirror.hn.algolia.com"):
            with self.assertRaises(ValueError):
                validate_public_url("https://" + host + "/", enforce_allowlist=True)


class BareLinks(unittest.TestCase):
    def run_case(self, platform, links, response, *, budget=2, query="Sample", mode="content"):
        from io import StringIO
        from unittest.mock import patch
        from yichen_research.providers.social_free.handoff import load_candidates
        expected = dict(platform=platform, mode=mode, query=query, results=[])
        payload = dict(expected, results=[{"url": url} for url in links])
        wire = Mock(return_value=response)
        provider = SocialFreeProvider(wire)
        with patch("sys.stdin", StringIO(json.dumps(payload))):
            provider.candidates = load_candidates("-", expected)
        result = provider.search([platform+":"+query], search_type=mode, read_limit=budget, explain=True)
        return result, [c.args[1] for c in wire.call_args_list]

    def test_import_is_only_a_queue_for_authorized_reads(self):
        sample = card(user={"username": "other"})
        for p, url, row in [("threads", TH, sample), ("instagram", IG.replace("sample/", "p/"+CODE+"/"), card())]:
            e, urls = self.run_case(p, [url, url], page(url, [row]))
            self.assertEqual(urls, [url])
            self.assertEqual([(r.item_id, r.text) for r in e.items], [(CODE, CAP)])
            self.assertEqual(e.items[0].extra["content_scope"], "body")
            self.assertEqual(e.status, "partial")
            self.assertFalse(self.run_case(p, [url], page(url, [row]), budget=0)[1])
            self.assertFalse(self.run_case(p, [url], page(url, [dict(row, caption={"text":"Other topic"})]))[0].items)
            self.assertFalse(self.run_case(p, [url], page(url, [dict(row, code="DXExample_2")]))[0].items)
            self.assertFalse(self.run_case(p, [url+"?token=redacted"], page(url, [row]))[1])

    def test_facebook_needs_a_bound_post_message(self):
        fb = "https://www.facebook.com/topic/posts/5678901/"
        post = {"__typename":"Story", "post_id":"5678901", "permalink_url":fb, "message":{"text":CAP}}
        good = page(fb, [post])
        r, urls = self.run_case("facebook", [fb], good)
        self.assertEqual(urls, [fb])
        self.assertEqual([(v.item_id, v.text) for v in r.items], [("5678901", CAP)])
        for wrong in [dict(post, post_id="9876543"), dict(post, message={"text":"Read @Sample"}),
                      dict(post, message={"text":"https://sample.net"}), dict(post, message=None)]:
            r, _ = self.run_case("facebook", [fb], page(fb, [wrong], head='<meta property="og:description" content="Sample">'))
            self.assertFalse(r.items)

    def test_bare_urls_no_request_to_untrusted_sources_or_on_zero_budget(self):
        for lab in ["https://evil.invalid/", TH.replace("threads.com/", "threads.com.evil.example/"),
                    TH.replace("@other", ".."), TH.replace("https://", "http://"), TH+"?access_token=redacted"]:
            self.assertFalse(self.run_case("threads", [lab], page(TH, []))[1])
        limited = HttpResponse(429, TH, {"retry-after":"90"}, b"")
        r, urls = self.run_case("threads", [TH, TH[:-1]+"2"], limited)
        self.assertFalse(r.items)
        self.assertEqual(urls, [TH])

    def test_instagram_og_permalink_also_checks_owner(self):
        url = "https://www.instagram.com/reel/"+CODE+"/"
        og = IG+"reel/"+CODE+"/"
        e, urls = self.run_case("instagram", [url], page(url, [card()], og=og))
        self.assertEqual(urls, [url])
        self.assertEqual([i.item_id for i in e.items], [CODE])
        for bad in (og.replace("/sample/", "/wrong/"), og[:-2]+"9/", og.replace("instagram.com", "example.com")):
            self.assertFalse(self.run_case("instagram", [url], page(url, [card()], og=bad))[0].items)

    def test_no_messages_from_quoted_or_commented_stories(self):
        url = "https://www.facebook.com/test/posts/1234567"
        root = dict(__typename="Story", post_id="1234567", permalink_url=url, message={"text":"Nothing relevant."})
        bad = dict(message={"text":CAP})
        for path in [dict(quoted_post=bad),dict(attached_story=bad),dict(feedback=bad),
                     dict(comments={"edges":[{"node":bad}]}),dict(related_posts=[bad])]:
            obj = {**root,**path}
            self.assertFalse(self.run_case("facebook", [url], page(url, obj))[0].items)
        own = dict(post_id="1234567", message={"text":CAP})
        story = dict(root, message=None, comet_sections={"content":{"story":own}})
        e, urls = self.run_case("facebook", [url, url.replace("posts/", "posts/example/")], page(url, story))
        self.assertEqual(len(e.items),1)
        self.assertEqual(urls,[url])

    def test_conflicting_author_caption_and_login_redirects(self):
        for platform, url in (("threads", TH), ("instagram","https://www.instagram.com/p/"+CODE+"/")):
            row = card(user=dict(username="other", pk="123", id="123"))
            for update in [dict(pk="123"), dict(is_ad=True), dict(permalink=url.replace(CODE,"DXExample_5")),
                           dict(caption=dict(text=CAP, user={"username":"another","pk":"999"})),
                           dict(caption=dict(text=CAP, is_caption=False, type="comment")),
                           dict(caption=dict(text="Write to Sample@example.org"))]:
                self.assertFalse(self.run_case(platform, [url], page(url, dict(row, **update)))[0].items)
            self.assertFalse(self.run_case(platform, [url], page(url, [row, dict(row,caption={"text":"No hit"})]))[0].items)
            for field in ["id", "pk"]:
                duplicate = dict(row, user=dict(row["user"], **{field:"999"}))
                self.assertFalse(self.run_case(platform,[url],page(url,[row,duplicate]))[0].items)
            for dst in ["/challenge/", "/accounts/login/"]:
                redir = HttpResponse(302, url, {"location":dst}, b"")
                self.assertEqual(self.run_case(platform, [url,url.replace(CODE,"DXExample_3")], redir)[1],[url])

    def test_read_allowance_is_distinct_from_output_limit(self):
        first = "https://www.instagram.com/p/"+CODE+"/"
        other = first.replace(CODE, "DXExample_2")
        def fetch(method, url, *_):
            if url == first:
                return page(url, card(caption={"text":"Other content"}))
            self.assertEqual(url, other)
            return page(url, card("DXExample_2"))
        wire = Mock(side_effect=fetch)
        p = SocialFreeProvider(wire)
        p.candidates = [{"url":u} for u in [first,first.replace("/p/","/reel/"),other]]
        result = p.search(["instagram:Sample"], limit=1, read_limit=2)
        self.assertEqual([v.item_id for v in result.items], ["DXExample_2"])
        self.assertEqual(wire.call_count,2)


class OptionalRecheck(unittest.TestCase):
    def run_case(self, response, *, opt=True, limit=1, query="Sample", forced=False):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from yichen_research.providers.social_free.discovery import MirrorHealthPool, PublicSourceError
        from yichen_research.core.interface import NormalizedItem
        wire = Mock(return_value=response)
        p = SocialFreeProvider(wire)
        p.recheck_cache = opt
        with TemporaryDirectory() as tmp:
            p.discovery_pool = MirrorHealthPool(state_dir=Path(tmp))
            store = p.discovery_pool.state
            rows = [NormalizedItem("social","social_free","threads","search_hit",TH)]
            store.remember("threads","Sample","content",rows,2)
            first = store.recover("threads","Sample","content",1,2)[0].extra["cached_at"]
            if forced:
                p._search_one = Mock(side_effect=PublicSourceError("public_read_limited", "Limited by host"))
            r = p.search(["threads:"+query], read_limit=limit, cache_hours=2, no_index=True, explain=True)
            last = store.recover("threads","Sample","content",1,2)[0].extra["cached_at"]
            self.assertEqual(first,last)
            self.assertNotIn(CAP.encode(), store.path.read_bytes())
            return r, wire.call_count, first

    def test_history_is_independent_from_revalidation_and_keeps_its_timestamp(self):
        resp = page(TH, card(user=dict(username="other")))
        result, count, stamp = self.run_case(resp)
        self.assertEqual(count,1)
        self.assertEqual(result.status,"partial")
        self.assertEqual(len(result.items),1)
        item=result.items[0]
        self.assertEqual((item.extra["content_scope"],item.text,item.extra["cached_at"]),("body",CAP,stamp))
        self.assertEqual(item.extra["query_match"],"literal")
        self.assertIn("rechecked_public_links",result.coverage["warnings"])
        for opts in [dict(opt=False),dict(limit=0),dict(forced=True)]:
            e, n, _ = self.run_case(resp,**opts)
            self.assertEqual(n,0)
            self.assertEqual(e.items[0].extra["content_scope"],"historical_link")
        e, n, _ = self.run_case(resp,query="Other")
        self.assertFalse(e.items)
        self.assertEqual(n,0)

    def test_no_match_gate_and_limit_do_not_promote_cached_results(self):
        for resp in [page(TH,card(user=dict(username="other"),caption={"text":"No mention"})),
                     HttpResponse(429,TH,{},b""),HttpResponse(403,TH,{},b"")]:
            r, calls, stamp=self.run_case(resp)
            self.assertEqual(calls,1)
            self.assertEqual(r.items[0].extra["content_scope"],"historical_link")
            self.assertFalse(r.items[0].text)
            self.assertEqual(r.items[0].extra["cached_at"],stamp)
            self.assertNotIn("rechecked_public_links",r.coverage["warnings"])

    def test_same_post_aliases_do_not_use_budget_or_truncate_before_verification(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from yichen_research.providers.social_free.discovery import MirrorHealthPool
        from yichen_research.core.interface import NormalizedItem
        newer = TH[:-1] + "2"
        urls = [TH, TH.replace("threads.com", "threads.net"), newer]
        def serve(method, url, *args):
            self.assertIn(url, (TH, newer))
            return page(url, card(url.split("/")[-1], user=dict(username="other"),
                                  caption={"text": CAP if url == newer else "No relevant words here."}))
        for count, limit in [(1,1), (1,2), (2,1), (4,4)]:
            with self.subTest(read_limit=count, limit=limit), TemporaryDirectory() as tmp:
                wire = Mock(side_effect=serve)
                provider = SocialFreeProvider(wire)
                provider.discovery_pool = MirrorHealthPool(state_dir=Path(tmp))
                provider.discovery_pool.state.remember(
                    "threads", "Sample", "content",
                    [NormalizedItem("social", "social_free", "threads", "search_hit", u) for u in urls], 1)
                r = provider.search(["threads:Sample"], cache_hours=1, no_index=True,
                                    recheck_cache=True, limit=limit, read_limit=count)
                self.assertEqual(wire.call_count, min(count,2))
                expected = [newer] if count > 1 else [TH,newer][:limit]
                self.assertEqual([i.canonical_url for i in r.items],expected)
                self.assertEqual(r.items[0].extra["content_scope"], "body" if count > 1 else "historical_link")
