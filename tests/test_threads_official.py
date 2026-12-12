"""Threads Graph response shapes observed 2026-12-12, with synthetic content."""
import json
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from yichen_research.core.doctor import render_doctor_markdown, run_doctor
from yichen_research.core.registry import ProviderRegistry
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_official.adapter import SocialOfficialProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider


def reply(payload, status=200):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return HttpResponse(status, "", {}, body)


def example(**responses):
    def transport(method, url, headers, body, timeout, follow):
        path = urlsplit(url)
        operation = path.path.split("/")[-1]
        if operation == "trending_topics" and "country_code" not in parse_qs(path.query):
            return reply({"error": {"code": 100, "message": "The parameter country_code is required."}}, 400)
        return responses[operation]
    official = SocialOfficialProvider(threads_token="fixture", transport=Mock(side_effect=transport))
    official.configured_channels = Mock(return_value={"threads_api": True})
    return official


def doctor(official, live=True):
    reg = ProviderRegistry()
    reg.register(TieredSocialProvider(official_provider=official))
    report = run_doctor(reg, tier="official", live=live)
    return report, report["official_keys"]["checks"]["threads_api"], render_doctor_markdown(report)


class ThreadsOfficial(unittest.TestCase):
    def test_country_and_real_trends_shape(self):
        provider = example(trending_topics=reply({"trends": [
            {"title": "  A & B  ", "description": "Summary", "trend_id": "987"},
            {"title": "Second", "trend_id": "876"}]}))
        for region in [None, "jp", "TW", "BR", "VN"]:
            with self.subTest(region=region):
                options = {"region": region} if region else {}
                result = provider.fetch("hot", ["threads"], limit=1, **options)
                self.assertEqual(result.status, "completed")
                self.assertEqual(len(result.items), 1)
                item = result.items[0]
                self.assertEqual((item.item_id, item.title, item.text), ("987", "A & B", "Summary"))
                self.assertEqual(item.extra["hot_rank"], 1)
                self.assertEqual(result.billing, {"charged_credits": 0, "charged_usd": 0.0})
                self.assertNotIn("billing", result.to_public_dict())
                self.assertEqual(item.to_public_dict()["extra"]["country_code"], (region or "US").upper())
                self.assertEqual(parse_qs(urlsplit(item.canonical_url).query)["q"], ["A & B"])
                method, url, headers, _, _, follow = provider.transport.call_args.args
                self.assertEqual(method, "GET")
                self.assertEqual(parse_qs(urlsplit(url).query), {"country_code": [(region or "US").upper()]})
                self.assertEqual(headers["Authorization"], "Bearer fixture")
                self.assertFalse(follow)

    def test_invalid_region_makes_no_request(self):
        provider = example()
        for region in ["ZZ", "US&foo=1", ""]:
            result = provider.fetch("hot", ["threads"], region=region)
            self.assertEqual(result.errors[0]["code"], "unsupported_filter")
        provider.transport.assert_not_called()

    def test_missing_descriptions_bad_rows_and_empty_lists(self):
        provider = example(trending_topics=reply({"trends": [
            None, {"title": " "}, {"title": "Useful", "trend_id": "100"}]}))
        item, = provider.fetch("hot", ["threads"], limit=1).items
        self.assertEqual((item.title, item.extra["hot_rank"], item.text), ("Useful", 3, None))
        self.assertFalse(provider.fetch("hot", ["threads"], limit=0).items)
        for body, code in [({"trends": [], "data": [{"name": "stale"}]}, "empty_result"),
                           ({"trends": {}}, "official_channel_failed"), ({}, "official_channel_failed")]:
            result = example(trending_topics=reply(body)).fetch("hot", ["threads"])
            self.assertEqual(result.errors[0]["code"], code)

    def test_readiness_is_per_operation(self):
        denied = reply({"error": {"code": 10, "message": "upstream private message"}}, 403)
        provider = example(trending_topics=reply({"trends": [{"title": "sample title"}]}),
                           keyword_search=denied, profile_lookup=denied)
        report, state, markdown = doctor(provider)
        self.assertFalse(report["ok"])
        self.assertTrue(state["partial"])
        self.assertIsNone(state["authorized"])
        self.assertFalse(state["data_ok"])
        ops = state["operations"]
        self.assertEqual(state["sample"], ops["search"])
        self.assertTrue(ops["hot"]["ok"])
        self.assertEqual(ops["search"]["reason"], "threads_keyword_search_permission_denied")
        self.assertEqual(ops["profile"]["reason"], "threads_profile_discovery_permission_denied")
        self.assertIn("部分通过", markdown)
        self.assertIn("热榜", markdown)
        for text in ["sample title", "upstream private message", "fixture"]:
            self.assertNotIn(text, json.dumps(report) + markdown)
        urls = [call.args[1] for call in provider.transport.call_args_list]
        self.assertEqual(len(urls), 3)
        self.assertTrue(all("access_token" not in url for url in urls))
        self.assertIn("threads", next(parse_qs(urlsplit(u).query)["username"] for u in urls if "profile_lookup" in u))

    def test_offline_skip_and_live_success(self):
        provider = example(trending_topics=reply({"trends": [{"title": "hot"}]}),
                           keyword_search=reply({"data": [{"text": "match"}]}),
                           profile_lookup=reply({"username": "threads"}))
        self.assertIsNone(doctor(provider, live=False)[1]["data_ok"])
        provider.transport.assert_not_called()
        report, state, _ = doctor(provider)
        self.assertTrue(report["ok"])
        self.assertTrue(state["data_ok"])
        self.assertTrue(state["authorized"])
        self.assertFalse(state["partial"])

    def test_empty_search_can_use_one_public_test_term_without_hiding_first_result(self):
        provider = example(trending_topics=reply({"trends": [{"title": "hot"}]}),
                           keyword_search=reply({"data": []}), profile_lookup=reply({"username": "threads"}))
        handle = provider.transport.side_effect

        def by_term(method, url, *args):
            if parse_qs(urlsplit(url).query).get("q") == ["AI"]:
                return reply({"data": [{"text": "example post"}]})
            return handle(method, url, *args)
        provider.transport.side_effect = by_term
        report, state, markdown = doctor(provider)
        self.assertTrue(report["ok"])
        self.assertEqual(state["sample"]["reason"], "empty_result")
        self.assertEqual(state["operations"]["search"]["sample_query"], "AI")
        self.assertEqual(provider.transport.call_count, 4)
        self.assertIn("technology", markdown)
        self.assertIn("AI", markdown)
        self.assertNotIn("example post", markdown)

    def test_incomplete_search_payload_is_not_a_valid_empty_response(self):
        provider = example(keyword_search=reply({"data": {}}))
        result = provider.search(["threads:technology"])
        self.assertEqual(result.errors[0]["code"], "official_channel_failed")

    def test_expired_token_and_inconclusive_errors(self):
        for response, auth, reason in [
                (reply({"error": {"code": 190}}, 401), False, "threads_token_invalid"),
                (reply({"error": {"code": 100}}, 400), None, "official_channel_failed"),
                (reply(b"unknown", 503), None, "official_channel_failed"),
                (reply({"data": []}), None, "empty_result")]:
            with self.subTest(reason=reason):
                provider = example(trending_topics=response, keyword_search=response, profile_lookup=response)
                report, state, _ = doctor(provider)
                self.assertFalse(report["ok"])
                self.assertIs(state["authorized"], auth)
                self.assertEqual(state["sample"]["reason"], reason)
                self.assertFalse(state["partial"])
