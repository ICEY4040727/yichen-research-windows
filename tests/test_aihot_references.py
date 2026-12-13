"""Anonymous discovery only. A cited URL still needs an exact X body read."""
from datetime import datetime, timedelta, timezone
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse


TERM = "OpenAI"
ONE, TWO = ("1780123456789012345", "1770987654321098765")


def response(data, status=200, headers=None):
    return HttpResponse(status=status, url="", headers=headers or {}, body=json.dumps(data).encode())


def cite(key=ONE, author="writer", title="OpenAI research"):
    return dict(id="entry-" + key, publishedAt=datetime.now(timezone.utc).isoformat(),
                title=title, links=dict(original="https://x.com/" + author + "/status/" + key))


def page(*rows):
    return dict(schemaVersion=1, query=dict(mode="all", q=TERM, category=None, window="7d",
                                           by="published", ordering="publishedAtDesc"),
                page=dict(count=len(rows), hasMore=False), items=list(rows))


def post(key=ONE, text="We are studying OpenAI today."):
    return dict(code=200, tweet=dict(id=key, url="https://x.com/writer/status/" + key, text=text,
                author=dict(id="37", name="Reporter", screen_name="writer", protected=False)))


def run(*data, **opts):
    wire = Mock(side_effect=[x if isinstance(x, HttpResponse) else response(x) for x in data])
    provider = SocialFreeProvider(wire)
    result = provider.search(["x:" + TERM], free_source="aihot", explain=True, **opts)
    return result, wire


class AIHOTPointers(TestCase):
    def test_one_page_one_original_no_title_or_raw_envelope_promotion(self):
        result, wire = run(page(cite(), cite(), cite(TWO)), post(), read_limit=1)
        self.assertEqual((result.status, len(result.items), wire.call_count), ("partial", 1, 2))
        link, read = [r.args for r in wire.call_args_list]
        self.assertEqual(urlsplit(link[1]).netloc, "aihot.news")
        self.assertEqual(parse_qs(urlsplit(link[1]).query),
                         dict(q=[TERM], mode=["all"], window=["7d"], limit=["30"], by=["published"]))
        self.assertEqual(link[2]["Accept-Encoding"], "gzip")
        for method, url, headers, body, _, redirects in (link, read):
            self.assertEqual((method, body, redirects), ("GET", None, False))
            self.assertFalse({"authorization", "x-api-key", "cookie"} & {k.lower() for k in headers})
        self.assertEqual(read[1], "https://api.fxtwitter.com/writer/status/" + ONE)
        row = result.items[0]
        self.assertEqual((row.item_id, row.author_handle, row.text), (ONE, "writer", post()["tweet"]["text"]))
        self.assertEqual([row.extra[k] for k in ("content_scope", "public_source", "reference_source", "query_match")],
                         ["body", "fx", "aihot", "literal"])
        self.assertIn("aihot_usage_restricted", result.coverage["warnings"])
        self.assertNotIn("OpenAI research", json.dumps(result.to_dict()))

    def test_no_fetch_for_invalid_keywords_and_unsupported_combinations(self):
        for query, options in [
                (["x:OpenAI", "x:Other"], {}), (["x:@OpenAI"], {}), (["x:a@example.org"], {}),
                (["x:https://example.org"], {}), (["x:123456789012"], {}), (["x:OpenAI"], {"read_limit": 0}),
                (["x:OpenAI"], {"no_index": True}), (["x:OpenAI"], {"within": ["profile:x:writer"]}),
                (["x:OpenAI"], {"cache_hours": 2}), (["x:OpenAI"], {"search_type": "user"}),
                (["facebook:OpenAI"], {})]:
            for params in (dict(allow_aihot=True), dict(free_source="aihot")):
                transport = Mock(side_effect=AssertionError("not expected"))
                result = SocialFreeProvider(transport).search(query, **params, **options)
                self.assertFalse(result.items)
                transport.assert_not_called()

    def test_reject_wrong_hosts_and_conflicting_status_owners(self):
        for url in ["http://x.com/writer/status/" + ONE, "https://x.com.bad/writer/status/" + ONE,
                    "https://user@x.com/writer/status/" + ONE, "https://x.com/i/status/" + ONE,
                    "https://x.com/writer/status/" + ONE + "?token=secret", "https://x.com/WRİTER/status/" + ONE]:
            result, wire = run(page(dict(cite(), links={"original": url})))
            self.assertEqual((result.status, wire.call_count), ("failed", 1))
        result, wire = run(page(cite(), cite(author="different"), cite()))
        self.assertEqual((result.status, wire.call_count), ("failed", 1))

    def test_reject_incorrect_keyword_old_entry_and_wrong_page_shape(self):
        data = page(cite())
        old = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
        for invalid in [dict(data, schemaVersion=True), dict(data, page={"count": 2, "hasMore": True}),
                        dict(data, query=dict(data["query"], q="Other")), dict(data, items=[dict(cite(), publishedAt=old)]),
                        dict(data, items=[dict(cite(), publishedAt=None)]), dict(data, query={})]:
            out, wire = run(invalid)
            self.assertEqual((out.status, wire.call_count), ("failed", 1))

    def test_reject_wrong_authors_wrong_ids_and_bare_mentions(self):
        bad = post()
        bad["tweet"]["author"]["screen_name"] = "Other"
        for tweet in [bad, post(TWO), post(text="See https://openai.com/"), post(text="Ask @OpenAI"),
                      post(text="Read OpenAItools"), post(text="Unrelated publication")]:
            out, wire = run(page(cite()), tweet)
            self.assertEqual((out.status, wire.call_count), ("failed", 2))

    def test_throttle_and_maintenance_stop_the_route(self):
        for status, delay in [(429, 71), (503, 71), (566, 3600), (567, 3600)]:
            provider = SocialFreeProvider(Mock(return_value=response({}, status, {"retry-after": "71"})))
            for n in range(2):
                out = provider.search(["x:" + TERM], free_source="aihot", read_limit=2)
                self.assertEqual(out.status, "failed")
            self.assertGreaterEqual(provider.discovery_pool.remaining("aihot"), delay-1)
            self.assertEqual(provider.transport.call_count, 1)

    def test_limit_after_one_verified_post_keeps_it_without_overspending(self):
        links = page(cite(), cite(TWO), cite("1698765432109876543"))
        out, wire = run(links, post(), response({}, 429), post(TWO), read_limit=3)
        self.assertEqual((out.status, len(out.items), wire.call_count), ("partial", 1, 3))
        self.assertIn("public_read_limited", out.coverage["warnings"])

    def test_last_resort_opt_in_skips_exhausted_reads_and_success(self):
        from yichen_research.providers.social_free.discovery import PublicSourceError
        error = PublicSourceError("empty_result", "No links")
        for allow, budget, expected in [(True, 2, 1), (False, 2, 0), (True, 1, 0)]:
            transport = Mock(side_effect=[response(page(cite(), cite(TWO))), response(post())])
            prov = SocialFreeProvider(transport)
            with patch("yichen_research.providers.social_free.adapter.x_search_nitter_rss", side_effect=error), \
                    patch("yichen_research.providers.social_free.adapter.discover_platform_links", side_effect=error), \
                    patch("yichen_research.providers.social_free.adapter.x_sources.search_media", side_effect=error):
                out = prov.search(["x:OpenAI"], allow_aihot=allow, read_limit=budget, no_primary_index=True)
            self.assertEqual(len(out.items), expected)
            self.assertEqual(transport.call_count, 2*expected)
        result, _ = run(page(cite()), post())
        transport = Mock(side_effect=AssertionError("already satisfied"))
        with patch("yichen_research.providers.social_free.adapter.x_search_nitter_rss",
                   return_value=(result.items, {}, {"backend": "rss"})):
            got = SocialFreeProvider(transport).search(["x:OpenAI"], allow_aihot=True)
        self.assertEqual(len(got.items), 1)
        transport.assert_not_called()

    def test_reference_label_survives_export_import_and_small_aggregates(self):
        from yichen_research.cli import _item_from_dict
        from yichen_research.core.normalize import render_envelope_markdown
        from yichen_research.core.state import aggregate_for_agent
        result, _ = run(page(cite()), post())
        data = result.items[0].to_public_dict()
        self.assertEqual(data["extra"].get("reference_source"), "aihot")
        data["extra"]["reference_home"] = "https://injected.invalid/"
        row = _item_from_dict(data)
        expected = dict(reference_source="aihot", reference_home="https://aihot.news/", usage_restricted=True)
        row.text = "OpenAI" * 300
        for entry in [row.to_public_dict()["extra"], aggregate_for_agent([row])["top_items"][0]]:
            self.assertEqual({k: entry[k] for k in expected}, expected)
        full = aggregate_for_agent([row])
        short = aggregate_for_agent([row], token_budget=full["estimated_tokens"]-1)
        self.assertEqual(short["top_items"][0]["reference_source"], "aihot")
        result.items = [row]
        md = render_envelope_markdown(result)
        self.assertIn("[AIHOT](https://aihot.news/)", md)
        self.assertIn("https://aihot.news/terms", md)
        self.assertNotIn("injected.invalid", md)
        for key, value in (("platform", "reddit"), ("canonical_url", "https://x.com/writer/status/" + TWO),
                           ("author_handle", "alias"), ("item_type", "profile")):
            bad = _item_from_dict(data)
            setattr(bad, key, value)
            self.assertNotIn("reference_source", bad.to_public_dict()["extra"])

    @staticmethod
    def auto(wire, budget=3, allow=True):
        from yichen_research.providers.social_free.discovery import PublicSourceError
        error = PublicSourceError("empty_result", "No links")
        refs = ["https://x.com/OpenAI/status/" + ONE, "https://x.com/OpenAI/status/" + TWO]
        base = "yichen_research.providers.social_free.adapter."
        with patch(base + "x_search_nitter_rss", side_effect=error), \
                patch(base + "discover_platform_links", side_effect=error), \
                patch(base + "x_sources.status_references", return_value=(refs, {}, {})):
            return SocialFreeProvider(wire).search(["x:OpenAI"], read_limit=budget, allow_aihot=allow)

    def test_media_and_post_stop_on_access_and_mismatch(self):
        for allow in (False, True):
            for gate in [response({}, 403), response({}, 302, {"location": "/login"})]:
                for before in ([], [response(dict(code=200, results=[]))]):
                    wire = Mock(side_effect=before + [gate, response(post())])
                    self.assertFalse(self.auto(wire, budget=4, allow=allow).items)
                    self.assertEqual(wire.call_count, len(before)+1)
            wire = Mock(side_effect=[response(dict(code=200, results=[])), response(post()), response(post(TWO))])
            self.assertFalse(self.auto(wire, budget=4, allow=allow).items)
            self.assertEqual(wire.call_count, 2)

    def test_cited_post_previously_attempted_is_not_read_twice(self):
        for budget in (3, 4):
            for missing in (response({}, 404), response(json.loads(json.dumps(
                    post(text="Unrelated story")).replace("writer", "OpenAI")))):
                wire = Mock(side_effect=[response(dict(code=200, results=[])), missing,
                                         response(page(cite(author="OpenAI"), cite(TWO))), response(post(TWO))])
                base = "yichen_research.providers.social_free.adapter."
                from yichen_research.providers.social_free.discovery import PublicSourceError
                error = PublicSourceError("empty_result", "No links")
                with patch(base + "x_search_nitter_rss", side_effect=error), \
                        patch(base + "discover_platform_links", side_effect=error), \
                        patch(base + "x_sources.status_references",
                              return_value=(["https://x.com/OpenAI/status/" + ONE], {}, {})):
                    out = SocialFreeProvider(wire).search(["x:OpenAI"], allow_aihot=True, read_limit=budget)
                self.assertEqual([r.item_id for r in out.items], [TWO])
                self.assertEqual(wire.call_count, 4)
                self.assertTrue(wire.call_args_list[-1].args[1].endswith("/" + TWO))

    def index_case(self, wire, *, budget, spare, allow=False, with_ref=False):
        from yichen_research.providers.social_free.discovery import PublicSourceError
        from yichen_research.providers.social_free.platforms_global import _fx_tweet_to_item
        error = PublicSourceError("empty_result", "No links")

        def discovery(*a, **kwargs):
            if bool(kwargs.get("spare")) != spare:
                raise error
            rows = [_fx_tweet_to_item(post(key)["tweet"]) for key in (ONE, TWO)]
            for row in rows:
                row.item_type, row.text = "search_hit", "OpenAI in the index"
                row.extra.update(content_scope="snippet", query_match="literal")
            return rows, {}, {"backend": "public_discovery"}

        base = "yichen_research.providers.social_free.adapter."
        refs = ["https://x.com/OpenAI/status/" + ONE] if with_ref else []
        with patch(base + "x_search_nitter_rss", side_effect=error), \
                patch(base + "discover_platform_links", side_effect=discovery), \
                patch(base + "x_sources.status_references", return_value=(refs, {}, {})):
            return SocialFreeProvider(wire).search(["x:OpenAI"], read_limit=budget, allow_aihot=allow, explain=True)

    def test_generic_and_spare_consume_the_same_read_budget(self):
        for allow in (False, True):
            for budget in (1, 2):
                wire = Mock(side_effect=[response(dict(code=200, results=[])), response(post()), response(post(TWO))])
                out = self.index_case(wire, budget=budget, spare=True, allow=allow)
                self.assertEqual(wire.call_count, budget)
                self.assertEqual(sum(i.extra.get("content_scope") == "body" for i in out.items), budget-1)
                wire = Mock(side_effect=[response(dict(code=200, results=[])), response({}, 404),
                                         response(post(TWO)), response(post())])
                self.index_case(wire, budget=budget+1, spare=True, allow=allow, with_ref=True)
                self.assertEqual(wire.call_count, budget+1)
                if budget == 2:
                    self.assertTrue(wire.call_args_list[-1].args[1].endswith("/" + TWO))
            for gate in (response({}, 403), response({"code": 401}), response({}, 302, {"location": "/login"})):
                wire = Mock(side_effect=[gate, response(post()), response(post(TWO))])
                out = self.index_case(wire, budget=3, spare=True, allow=allow)
                self.assertEqual(wire.call_count, 1)
                self.assertTrue(all(i.extra.get("content_scope") == "snippet" for i in out.items))

    def test_indexed_posts_require_owner_link_and_success_code(self):
        for bad in [json.loads(json.dumps(post()).replace("writer", "wrong")), post(TWO),
                    dict(post(), code=403), dict(post(), code=429),
                    dict(tweet={**post()["tweet"], "url": cite(TWO)["links"]["original"]})]:
            trial = Mock(side_effect=[response(bad), response(post(TWO))])
            out = self.index_case(trial, budget=3, spare=False, allow=True)
            self.assertEqual(trial.call_count, 1)
            self.assertFalse(any(i.extra.get("content_scope") == "body" for i in out.items))
        missing = Mock(side_effect=[response({}, 404), response({}, 404), response(post(TWO))])
        self.index_case(missing, budget=1, spare=False)
        self.assertEqual(missing.call_count, 1)

    def test_new_citations_after_misleading_index_snippets(self):
        key = "1676543210987654321"
        wire = Mock(side_effect=[response(post(text="Unrelated")), response(post(TWO, text="Unrelated")),
                                 response(page(cite(), cite(key))), response(post(key))])
        out = self.index_case(wire, budget=3, spare=False, allow=True)
        self.assertEqual(wire.call_count, 4)
        self.assertEqual([(i.item_id, i.extra.get("reference_source")) for i in out.items], [(key, "aihot")])

    def test_direct_status_reply_and_embed_must_bind_identity(self):
        link = cite()["links"]["original"]
        for bad in (dict(post(), code=403), dict(post(), code=429),
                    json.loads(json.dumps(post()).replace("writer", "wrong")),
                    dict(tweet={**post()["tweet"], "url": cite(TWO)["links"]["original"]})):
            transport = Mock(return_value=response(bad))
            self.assertFalse(SocialFreeProvider(transport).fetch("post", [link]).items)
            self.assertEqual(transport.call_count, 1)
        other = link.replace("writer", "impostor")
        wire = Mock(side_effect=[response({}, 403), response(dict(url=other, html="<p>wrong</p>"))])
        self.assertFalse(SocialFreeProvider(wire).fetch("post", [link]).items)
        reply = post(TWO)["tweet"]
        root = post()["tweet"]
        for data in ({"status": root, "replies": [reply]},
                     {"status": root, "replies": [dict(reply, replying_to={"status": ONE, "screen_name": "wrong"})]},
                     {"status": dict(root, url=other), "replies": [dict(reply, replying_to={"status": ONE})]},
                     {"code": 403, "status": root, "replies": [dict(reply, replying_to={"status": ONE})]}):
            self.assertFalse(SocialFreeProvider(Mock(return_value=response(data))).fetch("comments", [link]).items)

    def test_author_mentions_urls_and_substrings_cannot_end_discovery(self):
        for body in ("Thanks @OpenAI", "https://example.invalid/OpenAI", "OpenAIResearch",
                     "x.com/OpenAI/status/123", "See openai@example.invalid"):
            wire = Mock(side_effect=[response(post(text=body))])
            out = self.index_case(wire, budget=1, spare=False)
            read = out.items[-1]
            self.assertEqual(read.extra["content_scope"], "body")
            self.assertEqual(read.extra["query_match"], "unverified", body)
            self.assertFalse(read.extra["match_fields"])

    def test_reject_conflicting_thread_and_embed_owner_or_root(self):
        link = cite()["links"]["original"]
        first, second = post()["tweet"], post(TWO)["tweet"]
        second["author"]["id"] = "439"
        for data in [dict(status=first, thread=[first, second]),
                     dict(status=first, tweet=second), dict(status=second, thread=[first])]:
            with self.subTest(keys=list(data)):
                out = SocialFreeProvider(Mock(return_value=response(data))).fetch("post", [link], expand_thread=True)
                self.assertFalse(out.items)
        for bad in (dict(code=403), dict(author_url="https://x.com/elsewhere")):
            wire = Mock(side_effect=[response({}, 503), response(dict(url=link, html="<p>wrong</p>", **bad)),
                                     response({}, 404), response({}, 404)])
            self.assertFalse(SocialFreeProvider(wire).fetch("post", [link]).items)
        reply = dict(second, replying_to={"status": ONE, "screen_name": "writer"})
        for bad in [dict(tweet=second, status=first), dict(status=first, tweet={"id": TWO})]:
            wire = Mock(return_value=response(dict(replies=[reply], **bad)))
            self.assertFalse(SocialFreeProvider(wire).fetch("comments", [link]).items)

    def test_index_retry_is_not_a_way_around_cooldown_for_direct_reads(self):
        transport = Mock(side_effect=[response({}, 429, {"Retry-After": "100"}), response(post())])
        provider = SocialFreeProvider(transport)
        for action in ("post", "comments", "post"):
            self.assertFalse(provider.fetch(action, [cite()["links"]["original"]]).items)
        self.assertEqual(transport.call_count, 1)
