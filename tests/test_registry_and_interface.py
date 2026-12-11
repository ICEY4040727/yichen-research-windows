"""Unit tests for pluggable ProviderRegistry, interfaces, and template scaffold."""

from __future__ import annotations

import unittest
from typing import Any, Dict, List

from yichen_research.core.interface import (
    NormalizedItem,
    ProviderCapabilities,
    ResearchEnvelope,
    ResearchProvider,
)
from yichen_research.core.registry import PLANNED_DOMAINS, ProviderRegistry, default_registry
from yichen_research.providers._template.adapter import TemplateProvider


class _MockWebProvider(ResearchProvider):
    provider_id = "web_mock"
    domain = "web"
    display_name = "Mock Web Provider"

    def capabilities(self, refresh: bool = False) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider_id=self.provider_id,
            domain=self.domain,
            display_name=self.display_name,
            actions=["search", "document"],
            supports_quote=False,
            supports_batch=False,
            requires_api_key=False,
            configured=True,
        )

    def search(self, queries: List[Dict[str, Any]], **options: Any) -> ResearchEnvelope:
        item = NormalizedItem(
            source_domain=self.domain,
            provider_id=self.provider_id,
            platform="web",
            item_type="document",
            canonical_url="https://example.com/article",
            title="Mock Web Result",
            text=str(queries[0].get("query", "")) if queries else None,
        )
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action="search",
            status="completed",
            items=[item],
        )

    def fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action=action,
            status="completed",
            items=[],
        )


class _MockEcommerceProvider(_MockWebProvider):
    provider_id = "ecom_mock"
    domain = "ecommerce"
    display_name = "Mock Ecommerce Provider"


class TestRegistryAndInterface(unittest.TestCase):
    def test_default_registry_activates_only_social_layer(self) -> None:
        reg = default_registry(api_key="")
        self.assertEqual(reg.list_ids(), ["social_free", "social_official", "social_sba", "social_tiered"])
        self.assertEqual(reg.list_domains(), ["social"])

        by_domain = reg.get("social")
        by_tiered = reg.get("social_tiered")
        by_sba = reg.get("social_sba")
        self.assertIs(by_domain, by_tiered)
        self.assertEqual(by_sba.provider_id, "social_sba")

        caps = {c.provider_id: c for c in reg.list_capabilities(refresh=False)}
        self.assertEqual(len(caps), 4)
        self.assertTrue(caps["social_tiered"].configured)
        self.assertTrue(caps["social_free"].configured)
        self.assertEqual(len(caps["social_free"].platforms), 17)
        self.assertEqual(caps["social_sba"].domain, "social")
        self.assertFalse(caps["social_sba"].configured)

    def test_register_future_domains_without_touching_core(self) -> None:
        reg = default_registry(api_key="")
        web = _MockWebProvider()
        ecom = _MockEcommerceProvider()
        reg.register(web)
        reg.register(ecom)

        self.assertEqual(reg.list_domains(), ["ecommerce", "social", "web"])
        self.assertIs(reg.get("web"), web)
        self.assertIs(reg.get("web_mock"), web)
        self.assertIs(reg.get("ecommerce"), ecom)

        env = reg.get("web").search([{"query": "agent research"}])
        self.assertEqual(env.domain, "web")
        self.assertEqual(env.items[0].title, "Mock Web Result")
        with self.assertRaises(NotImplementedError):
            reg.get("web").quote("search", ["agent research"])

    def test_unknown_domain_raises_key_error(self) -> None:
        reg = ProviderRegistry()
        reg.register(_MockWebProvider())
        with self.assertRaises(KeyError) as ctx:
            reg.get("academic")
        self.assertIn("academic", str(ctx.exception))

    def test_planned_domains_listed(self) -> None:
        planned = {d["domain"] for d in PLANNED_DOMAINS}
        self.assertTrue({"web", "ecommerce", "seo", "ad_library", "academic"}.issubset(planned))

    def test_template_provider_contract(self) -> None:
        tpl = TemplateProvider()
        caps = tpl.capabilities()
        self.assertEqual(caps.provider_id, "template_example")
        self.assertEqual(caps.domain, "custom")
        with self.assertRaises(NotImplementedError):
            tpl.search([{"query": "hello"}])
        with self.assertRaises(NotImplementedError):
            tpl.fetch("document", ["https://example.com"])


if __name__ == "__main__":
    unittest.main()
