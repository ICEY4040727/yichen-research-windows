"""Scaffold template for adding a future information source provider.

To plug in a new domain (e.g. ``web``, ``ecommerce``, ``seo``, ``ad_library``,
``academic``):
1. Copy ``providers/_template/`` to ``providers/<your_provider>/``.
2. Implement ``capabilities()``, ``search()``, and ``fetch()`` returning
   ``NormalizedItem`` / ``ResearchEnvelope`` using ``core.normalize`` helpers.
3. Register the new provider in ``core/registry.py`` inside ``default_registry()``.
"""

from __future__ import annotations

from typing import Any, Dict, List

from ...core.interface import (
    ProviderCapabilities,
    ResearchEnvelope,
    ResearchProvider,
)


class TemplateProvider(ResearchProvider):
    """Reference skeleton for future non-social providers."""

    provider_id = "template_example"
    domain = "custom"
    display_name = "Example Future Source Provider"

    def capabilities(self, refresh: bool = False) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider_id=self.provider_id,
            domain=self.domain,
            display_name=self.display_name,
            actions=["search", "document"],
            supports_quote=False,
            supports_batch=False,
            requires_api_key=False,
            configured=False,
        )

    def search(self, queries: List[Dict[str, Any]], **options: Any) -> ResearchEnvelope:
        raise NotImplementedError("Implement search() for your source domain.")

    def fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
        raise NotImplementedError("Implement fetch() for your source domain.")
