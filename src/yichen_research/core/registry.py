"""Pluggable provider registry.

Currently active domain:
- ``social`` -> ``TieredSocialProvider`` (auto cost-saving ladder:
  ``social_free`` Tier-1 zero-config 16 platforms -> ``social_official`` Tier-2
  optional official free BYOK -> ``social_sba`` Tier-3 SocialBatchAPI).

Planned future domains (drop adapters under ``providers/`` and register here):
- ``web`` (public web search & article extraction)
- ``ecommerce`` (product catalogs, reviews, pricing signals)
- ``seo`` (SERP, keyword volumes, competitor domains)
- ``ad_library`` (creative & sponsorship signals)
- ``academic`` (papers, preprints, citations)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

from .interface import ProviderCapabilities, ResearchProvider

PLANNED_DOMAINS: List[Dict[str, str]] = [
    {"domain": "web", "status": "planned", "note": "Public web search and clean document extraction"},
    {"domain": "ecommerce", "status": "planned", "note": "Marketplace product, price, and review signals"},
    {"domain": "seo", "status": "planned", "note": "SERP rankings, keyword volumes, and backlink intel"},
    {"domain": "ad_library", "status": "planned", "note": "Public ad creatives and sponsorship disclosures"},
    {"domain": "academic", "status": "planned", "note": "Preprints, papers, and technical citations"},
]


class ProviderRegistry:
    """In-memory registry mapping provider IDs and source domains to adapters."""

    def __init__(self) -> None:
        self._providers: Dict[str, ResearchProvider] = {}
        self._domain_defaults: Dict[str, str] = {}

    def register(self, provider: ResearchProvider, set_domain_default: bool = True) -> None:
        pid = provider.provider_id.strip().lower()
        dom = provider.domain.strip().lower()
        if not pid or not dom:
            raise ValueError("Provider must define non-empty provider_id and domain.")
        self._providers[pid] = provider
        if set_domain_default or dom not in self._domain_defaults:
            self._domain_defaults[dom] = pid

    def get(self, provider_or_domain: str = "social") -> ResearchProvider:
        key = provider_or_domain.strip().lower()
        if key in self._providers:
            return self._providers[key]
        if key in self._domain_defaults:
            return self._providers[self._domain_defaults[key]]
        available = sorted(self._providers.keys())
        domains = sorted(self._domain_defaults.keys())
        raise KeyError(
            f"Unknown provider or domain '{provider_or_domain}'. "
            f"Active providers: {available}; active domains: {domains}."
        )

    def list_capabilities(self, refresh: bool = False) -> List[ProviderCapabilities]:
        return [p.capabilities(refresh=refresh) for p in self._providers.values()]

    def list_ids(self) -> List[str]:
        return sorted(self._providers.keys())

    def list_domains(self) -> List[str]:
        return sorted(self._domain_defaults.keys())


def default_registry(
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    *,
    include_local: Optional[bool] = None,
    receipt_dir: Optional[Path] = None,
) -> ProviderRegistry:
    """Build the default registry with the 3-tier social media layer activated.

    Both paid entry points share one journal. Use the same stable directory across
    processes that may resume one another's work. Discovery creates no state.

    When ``include_local=True`` or ``YICHEN_ENABLE_LOCAL_EXT=1`` (personal full-power mode),
    ``social_local`` is also exposed as a top-level provider ID in addition to ``--tier local``.
    """
    from ..providers.social_free.adapter import SocialFreeProvider
    from ..providers.social_local_ext.adapter import SocialLocalExtProvider
    from ..providers.social_official.adapter import SocialOfficialProvider
    from ..providers.social_sba.adapter import SocialBatchProvider
    from ..providers.social_tiered.router import TieredSocialProvider

    free_p = SocialFreeProvider()
    official_p = SocialOfficialProvider()
    local_p = SocialLocalExtProvider()
    sba_p = SocialBatchProvider(api_key=api_key, base_url=base_url, receipt_dir=receipt_dir)
    tiered_p = TieredSocialProvider(
        free_provider=free_p,
        official_provider=official_p,
        local_provider=local_p,
        sba_provider=sba_p,
    )

    reg = ProviderRegistry()
    reg.register(tiered_p, set_domain_default=True)
    reg.register(free_p, set_domain_default=False)
    reg.register(official_p, set_domain_default=False)
    reg.register(sba_p, set_domain_default=False)

    expose_local = local_p.auto_enabled if include_local is None else bool(include_local)
    if expose_local:
        reg.register(local_p, set_domain_default=False)
    return reg
