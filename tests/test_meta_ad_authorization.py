"""Meta ads authorization error shape observed on 2026-12-12, without account data."""
import json
import unittest
from unittest.mock import Mock

from yichen_research.core.doctor import render_doctor_markdown, run_doctor
from yichen_research.core.registry import ProviderRegistry
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_official.adapter import SocialOfficialProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider


def provider_for(body, status=400):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    official = SocialOfficialProvider(
        meta_graph_token="fixture", transport=Mock(return_value=HttpResponse(status, "", {}, raw)))
    official.configured_channels = Mock(return_value={"meta_graph_and_ads": True})
    return official


def check(official):
    reg = ProviderRegistry()
    reg.register(TieredSocialProvider(official_provider=official))
    report = run_doctor(reg, tier="official", live=True)
    return report["official_keys"]["checks"]["meta_graph_and_ads"], render_doctor_markdown(report)


class MetaAdAuthorization(unittest.TestCase):
    def test_denial_guidance_separates_delivery_region_from_applicant_location(self):
        provider = provider_for({"error": {"code": 10, "error_subcode": 2332002}})
        state, report = check(provider)
        self.assertIn("中国大陆", report)
        self.assertIn("真实", report)
        self.assertIn("--region", report)
        self.assertIn("https://www.facebook.com/ads/library/", report)
        self.assertIn("https://www.facebook.com/ads/library/", state["guidance"])
        for country in ("CN", "DE", "US"):
            with self.subTest(country=country):
                result = provider.search(["instagram:example"], search_type="ads", region=country)
                self.assertEqual(result.items, [])
                error = result.to_public_dict()["errors"][0]
                self.assertEqual(error["code"], "meta_ad_library_permission_denied")
                self.assertIn("--region", error["message"])
                self.assertIn("https://www.facebook.com/ads/library/", error["message"])
                self.assertNotIn("blocked in", error["message"])

    def test_regional_guidance_is_only_for_explicit_ad_access_denial(self):
        for status, body in ((401, {"error": {"code": 190}}),
                             (429, b"busy"), (200, {"data": []}),
                             (200, {"data": [{"id": "123", "page_name": "Example"}]})):
            with self.subTest(status=status, body=body):
                state, report = check(provider_for(body, status))
                self.assertNotIn("guidance", state)
                self.assertNotIn("中国大陆", report)

    def test_ad_library_permission_denied_is_not_an_expired_login(self):
        provider = provider_for({"error": {"code": 10, "error_subcode": 2332002,
                                           "message": "upstream text must stay private"}})
        state, markdown = check(provider)
        self.assertIs(state["authorized"], False)
        self.assertIs(state["data_ok"], False)
        self.assertEqual(state["sample"]["reason"], "meta_ad_library_permission_denied")
        self.assertIn("广告库权限", markdown)
        router = TieredSocialProvider(official_provider=provider, api_key="fixture")
        router.sba.search = Mock(side_effect=AssertionError("no paid fallback"))
        result = router.search(["facebook:technology", "instagram:technology"], search_type="ads", region="DE")
        router.sba.search.assert_not_called()
        self.assertEqual(len(result.errors), 2)
        for error in result.errors:
            self.assertEqual(error["code"], "meta_ad_library_permission_denied")
            self.assertIn("2332002", error["message"])
        self.assertNotIn("upstream text", json.dumps(result.to_public_dict()) + markdown)

    def test_invalid_login_is_actionable_without_reusing_server_messages(self):
        state, text = check(provider_for({"error": {"code": 190, "message": "ignored"}}, 401))
        self.assertIs(state["authorized"], False)
        self.assertEqual(state["sample"]["reason"], "meta_graph_token_invalid")
        self.assertIn("口令", text)
        self.assertNotIn("ignored", text)

    def test_inconclusive_failures_do_not_claim_missing_permissions(self):
        for status, body in ((400, {"error": {"code": 100}}), (503, b"unavailable"),
                             (400, {"error": None}), (429, b""), (200, {"data": []})):
            with self.subTest(status=status, body=body):
                state, text = check(provider_for(body, status))
                self.assertIsNone(state["authorized"])
                self.assertFalse(state["data_ok"])
                self.assertNotIn("广告库权限", text)

    def test_success_still_requires_an_ad_result(self):
        state, text = check(provider_for({"data": [{"id": "123", "page_name": "Example"}]}, 200))
        self.assertIs(state["authorized"], True)
        self.assertTrue(state["data_ok"])
        self.assertNotIn("广告库权限", text)
