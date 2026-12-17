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


def post(key=ONE, text="We are studying OpenAI today."):
    return dict(code=200, tweet=dict(id=key, url="https://x.com/writer/status/" + key, text=text,
                author=dict(id="37", name="Reporter", screen_name="writer", protected=False)))


class OriginalLinkValidation(TestCase):
    def test_retired_routes_never_contact_any_host(self):
        from yichen_research import cli
        from contextlib import redirect_stderr
        import io
        for options in (["--allow-aihot"], ["--free-source","aihot"], ["--free-source","apizero-archive"]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.build_parser().parse_args(["--tier","free","search","--query","x:OpenAI"]+options)

    def index_case(self, wire, *, budget, allow=False, keys=(ONE, TWO), author="writer"):
        from yichen_research.providers.social_free.discovery import PublicSourceError
        error = PublicSourceError("empty_result", "No links")
        rows = [{"url": cite(key, author)["links"]["original"], "snippet": "OpenAI in the index"}
                for key in keys]
        index = Mock(return_value=response({"code": 0, "data": {"results": rows}}))

        def transport(method, url, *args):
            if url == "https://api.anysearch.com/v1/search":
                return index(method, url, *args)
            return wire(method, url, *args)

        with patch("yichen_research.providers.social_free.adapter.x_search_nitter_rss", side_effect=error):
            result = SocialFreeProvider(transport).search(
                ["x:OpenAI"], read_limit=budget, allow_sources=("anysearch","nitter") if allow else ("anysearch",), explain=True)
        index.assert_called_once()
        self.assertEqual(json.loads(index.call_args.args[3])["query"], "site:x.com OpenAI")
        return result

    def test_media_and_post_stop_on_access_and_mismatch(self):
        for allow in (False, True):
            for gate in [response({}, 403), response({}, 302, {"location": "/login"})]:
                for before in ([], [response(dict(code=200, results=[]))]):
                    wire = Mock(side_effect=before + [gate, response(post())])
                    out = self.index_case(wire, budget=4, allow=allow)
                    self.assertEqual([r.extra["content_scope"] for r in out.items], ["snippet", "snippet"])
                    self.assertEqual(wire.call_count, len(before)+1)
            wire = Mock(side_effect=[response(dict(code=200, results=[])), response(post()), response(post(TWO))])
            out = self.index_case(wire, budget=4, allow=allow, author="OpenAI")
            self.assertFalse(any(r.extra.get("content_scope") == "body" for r in out.items))
            self.assertEqual(wire.call_count, 2)

    def test_media_and_index_consume_the_same_read_budget(self):
        for allow in (False, True):
            for budget in (1, 2):
                wire = Mock(side_effect=[response(dict(code=200, results=[])), response(post()), response(post(TWO))])
                out = self.index_case(wire, budget=budget, allow=allow)
                self.assertEqual(wire.call_count, budget)
                self.assertEqual(sum(i.extra.get("content_scope") == "body" for i in out.items), budget-1)
                wire = Mock(side_effect=[response(dict(code=200, results=[])), response({}, 404),
                                         response(post(TWO)), response(post())])
                self.index_case(wire, budget=budget+1, allow=allow, keys=(ONE, ONE, TWO))
                self.assertEqual(wire.call_count, budget+1)
                if budget == 2:
                    self.assertTrue(wire.call_args_list[-1].args[1].endswith("/" + TWO))
            for gate in (response({}, 403), response({"code": 401}), response({}, 302, {"location": "/login"})):
                wire = Mock(side_effect=[gate, response(post()), response(post(TWO))])
                out = self.index_case(wire, budget=3, allow=allow)
                self.assertEqual(wire.call_count, 1)
                self.assertTrue(all(i.extra.get("content_scope") == "snippet" for i in out.items))

    def test_indexed_posts_require_owner_link_and_success_code(self):
        empty_media = response(dict(code=200, results=[]))
        for bad in [json.loads(json.dumps(post()).replace("writer", "wrong")), post(TWO),
                    dict(post(), code=403), dict(post(), code=429),
                    dict(tweet={**post()["tweet"], "url": cite(TWO)["links"]["original"]})]:
            trial = Mock(side_effect=[empty_media, response(bad), response(post(TWO))])
            out = self.index_case(trial, budget=4, allow=True)
            self.assertEqual(trial.call_count, 2)
            self.assertFalse(any(i.extra.get("content_scope") == "body" for i in out.items))
        missing = Mock(side_effect=[empty_media, response({}, 404), response({}, 404), response(post(TWO))])
        self.index_case(missing, budget=2)
        self.assertEqual(missing.call_count, 2)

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
            wire = Mock(side_effect=[response(dict(code=200, results=[])), response(post(text=body))])
            out = self.index_case(wire, budget=2)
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
