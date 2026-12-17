"""Regression evidence for purpose, outbound destinations, and attribution."""
import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import Mock, patch
from pathlib import Path
from urllib.parse import urlsplit

from yichen_research import cli
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free import http_utils, source_policy
from yichen_research.providers.social_free.discovery import PublicSourceError
from yichen_research.core.interface import NormalizedItem
from yichen_research.providers.social_free.routes import SOURCES, routes
from yichen_research.gap_merge import merge_gaps

class UsePolicyTest(unittest.TestCase):
    def test_retired_routes(self):
        self.assertFalse(set(SOURCES).intersection({"aihot","apizero","apizero-archive","xxapi"}))
        article = "https://mp.weixin.qq.com/s/abcdefghijklmnopqrst"
        self.assertEqual(routes("wechat", "post", article, {}, Mock(), Mock(), ""), [])
        self.assertNotIn("v1.apizero.cn", source_policy.SOURCES)

    def test_commercial_reddit_stops_before_request(self):
        wire = Mock(side_effect=RuntimeError("unexpected request"))
        provider = SocialFreeProvider(wire)
        provider.commercial = True
        for result in [provider.search(["reddit:coffee"]), provider.fetch("post", ["reddit:1abcdef"]),
                       provider.fetch("comments", ["https://www.reddit.com/comments/1abcdef/"])]:
            self.assertFalse(result.items)
            self.assertEqual(result.errors[0]["code"], "source_restricted")
        wire.assert_not_called()

    def test_index_and_external_rss_not_sent_by_default(self):
        wire = Mock(side_effect=RuntimeError("offline"))
        SocialFreeProvider(wire).search(["x:coffee", "facebook:coffee"])
        hosts = {urlsplit(c.args[1]).hostname for c in wire.call_args_list}
        self.assertFalse(hosts.intersection({"api.anysearch.com","nitter.mie.foundation"}))

    def test_purpose_survives_duplicate(self):
        plan = "g1.1."+"a"*32
        base = dict(platform="reddit", item_type="post", item_id="abc")
        a = dict(items=[base], count=1, action="post", follow_up={"plan":plan})
        b = dict(status="completed", items=[dict(base,extra={"usage_restricted": True})],
                 count=1, action="post", supplement_plan=plan, supplement_inputs=[1],
                 billing={"charged_credits":1},batch_id="receipt")
        result = merge_gaps(a,b)
        self.assertTrue(result["items"][0]["extra"]["non_commercial_only"])
        self.assertTrue(result["items"][0]["extra"]["usage_restricted"])
        self.assertNotIn("extra",base)
        with self.assertRaises(ValueError):
            merge_gaps(a,b,commercial=True)

    def test_untrusted_cwd_not_read(self):
        with patch.object(Path, "is_file", return_value=True), patch.object(Path,"read_text",return_value="SOCIALBATCH_API_KEY=synthetic") as read:
            self.assertEqual(cli._autoload_dotenv(),{})
            read.assert_not_called()


    def test_roster_and_strict_mode_cover_every_helper(self):
        roster = source_policy.catalog()["auxiliary_http"]
        hosts = {row["host"] for row in roster}
        self.assertEqual(hosts, http_utils._PUBLIC_SOURCE_HOSTS - {"www.googleapis.com", "socialbatchapi.com"})
        self.assertEqual(len(hosts), 17)
        wire, runner = Mock(), Mock()
        provider = SocialFreeProvider(wire, runner)

        @source_policy.scoped
        def probe(provider, **options):
            for host in hosts | {"socialbatchapi.com"}:
                with self.assertRaises(PublicSourceError):
                    provider.transport("GET", "https://" + host + "/")
            with self.assertRaises(PublicSourceError):
                provider.cmd_runner(["yt-dlp"])
            provider.transport("GET", "https://www.bilibili.com/")

        probe(provider, platform_only=True)
        wire.assert_called_once_with("GET", "https://www.bilibili.com/")
        runner.assert_not_called()
        self.assertIsNone(source_policy.current())

    def test_scoped_grants_and_redirects(self):
        wire = Mock()
        provider = SocialFreeProvider(wire)
        index = "https://api.anysearch.com/v1/search"
        feed = "https://api.carryfeed.com/api/threads/resolve"
        article = "https://api.fetch.tinyfish.ai"

        @source_policy.scoped
        def read(provider, url, **options):
            return provider.transport("GET", url)

        read(provider, index, allow_sources=["anysearch"])
        read(provider, feed, allow_sources=["carryfeed"])
        with self.assertRaises(ValueError):
            read(provider, article, allow_sources=["tinyfish-fetch"])
        for url in (index, feed, article):
            with self.assertRaises(PublicSourceError):
                read(provider, url)
        with self.assertRaises(PublicSourceError):
            read(provider, index, allow_sources=["anysearch"], no_primary_index=True)
        self.assertEqual(wire.call_count, 2)

        @source_policy.scoped
        def redirect(provider):
            source_policy.check_hop("https://uapis.cn/", "https://www.bilibili.com/")

        with self.assertRaises(PublicSourceError):
            redirect(provider)
        self.assertIsNone(source_policy.current())

    def test_distinct_delivery_does_not_credit_failed_attempt(self):
        from yichen_research.core.provenance import contributions
        row = NormalizedItem(source_domain="social", provider_id="social_free", platform="zhihu",
                             item_type="hot_topic", canonical_url="https://www.zhihu.com/question/1")
        scope = source_policy.ReadScope(SocialFreeProvider(), {})
        scope.attempted = ["trends24", "newsnow"]
        scope.finish([row], {"backend": "zhihu_newsnow_fallback"}, [], [])
        self.assertEqual(contributions([row, row]), {
            "zhihu/newsnow": dict(rows=2, distinct=1, restricted=0)})
        self.assertEqual(row.to_public_dict()["extra"]["source_chain"], ["trends24", "newsnow"])
        self.assertIn("retrieved_at", row.extra)

    def test_legacy_reference_cannot_be_repackaged_for_client(self):
        data = {"items": [{"platform": "x", "item_type":"post", "text":"sample",
                           "extra":{"reference_source":"old"}}]}
        output = io.StringIO()
        with patch.object(Path, "read_text", return_value=json.dumps(data)), redirect_stdout(output), redirect_stderr(io.StringIO()):
            result = cli.main(["--commercial", "aggregate", "example.json"])
        self.assertNotEqual(result, 0)
        self.assertNotIn("sample", output.getvalue())

    def test_nested_read_inherits_per_call_grant_and_does_not_retain_it(self):
        wire = Mock()
        provider = SocialFreeProvider(wire)

        @source_policy.scoped
        def child(provider):
            return provider.transport("GET", "https://api.carryfeed.com/api/threads/resolve")

        @source_policy.scoped
        def parent(provider, **options):
            return child(provider)

        parent(provider, allow_sources=["carryfeed"])
        with self.assertRaises(PublicSourceError):
            child(provider)
        wire.assert_called_once()

    def test_index_alias_same_result_in_python_api(self):
        wire = Mock(side_effect=AssertionError)
        def result(**options):
            data = SocialFreeProvider(wire).search(["facebook:example"], **options)
            return [e["code"] for e in data.errors]
        self.assertEqual(result(no_primary_index=True), result(no_index=True))
        wire.assert_not_called()

    def test_recovered_supplement_restriction_survives_batch_lookup(self):
        plan = "g1.1."+"a"*32
        item = dict(platform="x", item_type="post", item_id="123")
        saved = [
            dict(items=[], count=0, action="post", follow_up={"plan":plan}),
            dict(status="completed", items=[item], count=1, action="post", batch_id="receipt",
                 billing={"charged_credits":1, "batch_lookup":True}),
            dict(batch_id="receipt", action="post", supplement_plan=plan,
                 supplement_inputs=[1], extra={"usage_restricted": True})]
        argv = ["merge-gaps", "free", "paid", "--original-supplement", "receipt"]
        for flag in ([], ["--commercial"]):
            stream = io.StringIO()
            with patch.object(Path, "read_text", side_effect=list(map(json.dumps,saved))), redirect_stdout(stream):
                code = cli.main(argv + flag)
            if flag:
                self.assertNotEqual(code, 0)
                self.assertNotIn("123", stream.getvalue())
            else:
                self.assertEqual(code, 0)
                self.assertTrue(json.loads(stream.getvalue())["items"][0]["extra"]["usage_restricted"])

    def test_plan_status_nested_restricted_data_not_emitted(self):
        stream = io.StringIO()
        fake = Mock()
        fake.plan_status.return_value = {"results":[{"result":{"comments":[
            {"extra":{"usage_restricted": True}, "text":"restricted-example"}]}}]}
        with patch.object(cli, "_require_client", return_value=fake), redirect_stdout(stream):
            code = cli.main(["plan-status", "plan_example", "--commercial"])
        fake.plan_status.assert_called_once()
        self.assertNotEqual(code, 0)
        self.assertNotIn("restricted-example", stream.getvalue())

    def test_saved_paid_and_official_reddit_are_distinct_from_legacy_free(self):
        for provider in ("social_sba", "social_official", "social_free"):
            row = NormalizedItem("social", provider, "reddit", "post", canonical_url=None, item_id="id", text="sample")
            loaded = cli._item_from_dict(row.to_public_dict())
            self.assertEqual(bool(loaded.extra.get("non_commercial_only")), provider == "social_free")
        item = cli._item_from_dict({"platform":"reddit","text":"sample"})
        self.assertTrue(item.extra["non_commercial_only"])

    def test_multi_input_explain_survives_tier_merge(self):
        from yichen_research.providers.social_tiered.router import TieredSocialProvider
        from yichen_research.core.interface import ResearchEnvelope
        results = [ResearchEnvelope("social_free", "social", "search", "completed",
                    items=[NormalizedItem("social","social_free","x","profile",canonical_url=None,item_id=str(i),
                                           extra={"public_source":"fx"})],
                    coverage={"source_contribution":True}) for i in range(2)]
        merged = TieredSocialProvider()._merge_envelopes("search", [("free", e) for e in results])
        self.assertEqual(merged.to_public_dict()["source_contribution"]["x/fx"]["distinct"],2)

    def test_batch_restrictions_do_not_leak_into_other_jobs_or_change_settlement(self):
        from yichen_research.core.registry import default_registry
        provider = default_registry(api_key="").get("social_sba")
        def job(number):
            return dict(platform="x", target=f"https://x.com/example/status/{number}",
                        status="completed", action="post", charged_credits=12,
                        result=dict(id=str(number), platform="x", text="example post"))
        data = {"batch": {"id":"example", "status":"completed", "charged_credits":24, "action":"post"},
                "items":[job(11), job(12)]}
        original = provider._to_envelope("post", data, 200)
        data["items"][0]["result"]["extra"] = {"usage_restricted":True}
        after = provider._to_envelope("post", data, 200)
        self.assertEqual(len(after.items), 2)
        self.assertTrue(after.items[0].extra["usage_restricted"])
        self.assertNotIn("usage_restricted", after.items[1].extra)
        self.assertEqual(original.billing, after.billing)

    def test_link_cache_cannot_strip_usage_restrictions(self):
        from yichen_research.providers.social_free.free_state import FreeState
        state = FreeState(Path("unused"))
        items = [NormalizedItem("social", "social_free", "x", "post",
                 "https://x.com/example/status/12345", extra={key: True})
                 for key in ("usage_restricted", "non_commercial_only", "reference_source")]
        with patch.object(state, "_open", side_effect=AssertionError("no private cache entry")):
            state.remember("x", "example", "content", items, 1)

    def test_plan_status_legacy_reddit_url_inherits_source_even_without_platform(self):
        for origin in ("source", "provider_id"):
            for field, url in (("url", "https://www.reddit.com/r/test/comments/abc123/sample/"),
                               ("post_url", "https://redd.it/abc123")):
                with self.subTest(origin=origin, field=field):
                    fake = Mock()
                    fake.plan_status.return_value = {
                        origin: "social_free", "status": "completed", "delivered_stage": "comments",
                        "results": [{field:url, "comments":[{"source":"other", "text":"private-example"}]}]}
                    stream = io.StringIO()
                    with patch.object(cli, "_require_client", return_value=fake), redirect_stdout(stream):
                        code = cli.main(["plan-status", "plan_example", "--commercial"])
                    fake.plan_status.assert_called_once()
                    self.assertNotEqual(code, 0)
                    self.assertNotIn("private-example", stream.getvalue())

    def test_plan_status_free_sources_are_not_applied_to_unrelated_platforms(self):
        from yichen_research.core.provenance import nested_limits
        data = [{"source":"social_free", "results":[{"url":"https://www.youtube.com/watch?v=abcdefghijk"}]},
                {"provider_id":"social_official", "results":[{"url":"https://redd.it/abc123"}]}]
        self.assertEqual(nested_limits(data), {})
