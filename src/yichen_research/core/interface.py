"""Standard contracts for pluggable multi-source research providers.

Every information source (social media today; web, ecommerce, SEO, ad libraries,
academic papers, financial filings in the future) implements ``ResearchProvider``
and emits ``ResearchEnvelope`` so the orchestration layer and Agent recipes stay
completely source-agnostic.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


SCHEMA_VERSION = "1.0.0"


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class ProviderCapabilities:
    """Declares what a provider can do and whether credentials are configured."""

    provider_id: str
    domain: str
    display_name: str
    actions: List[str]
    supports_quote: bool = False
    supports_batch: bool = False
    supports_zero_key_preview: bool = False
    requires_api_key: bool = True
    configured: bool = False
    platforms: List[str] = field(default_factory=list)
    paused_actions: List[str] = field(default_factory=list)
    docs_url: Optional[str] = None
    pricing_url: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class QuoteResult:
    """Zero-cost preflight validation and cost estimate before spending credits."""

    provider_id: str
    action: str
    total_items: int
    valid_items: int
    invalid_items: int
    estimated_credits: Optional[int] = None
    estimated_usd: Optional[float] = None
    reserved_credits: Optional[int] = None
    covered_by_signup_bonus: Optional[bool] = None
    items: List[Dict[str, Any]] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class NormalizedItem:
    """Unified, token-pruned research item for AI Agents.

    Core invariants:
    - Unknown numeric metrics remain ``None`` (never coerced to ``0``).
    - Timestamps are normalized to ISO-8601 UTC when parseable.
    - Text fields are stripped of invisible/bidi control characters.
    """

    source_domain: str
    provider_id: str
    platform: str
    item_type: str  # post | profile | comment | search_hit | document
    canonical_url: Optional[str]
    item_id: Optional[str] = None
    title: Optional[str] = None
    text: Optional[str] = None
    transcript: Optional[str] = None
    author_name: Optional[str] = None
    author_handle: Optional[str] = None
    author_id: Optional[str] = None
    published_at: Optional[str] = None
    fetched_at: str = field(default_factory=utc_now_iso)
    metrics: Dict[str, Optional[int]] = field(default_factory=dict)
    approx_metrics: Dict[str, bool] = field(default_factory=dict)
    missing_fields: List[str] = field(default_factory=list)
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ResearchEnvelope:
    """Top-level response envelope returned by all research operations."""

    provider_id: str
    domain: str
    action: str
    status: str  # completed | queued | partial | failed | preview
    items: List[NormalizedItem] = field(default_factory=list)
    coverage: Dict[str, Any] = field(default_factory=dict)
    billing: Dict[str, Any] = field(default_factory=dict)
    hygiene: Dict[str, Any] = field(default_factory=dict)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    batch_id: Optional[str] = None
    fetched_at: str = field(default_factory=utc_now_iso)
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "provider_id": self.provider_id,
            "domain": self.domain,
            "action": self.action,
            "status": self.status,
            "batch_id": self.batch_id,
            "fetched_at": self.fetched_at,
            "coverage": self.coverage,
            "billing": self.billing,
            "hygiene": self.hygiene,
            "errors": self.errors,
            "items": [item.to_dict() for item in self.items],
        }


class ResearchProvider(ABC):
    """Abstract base class for pluggable data source providers."""

    provider_id: str
    domain: str
    display_name: str

    @abstractmethod
    def capabilities(self, refresh: bool = False) -> ProviderCapabilities:
        """Return live or static provider capabilities."""

    def quote(self, action: str, targets: List[Any], **options: Any) -> QuoteResult:
        """Optional zero-cost preflight cost estimate."""
        raise NotImplementedError(f"Provider '{self.provider_id}' does not support quote().")

    @abstractmethod
    def search(self, queries: List[Dict[str, Any]], **options: Any) -> ResearchEnvelope:
        """Keyword or structured discovery across this provider's source domain."""

    @abstractmethod
    def fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
        """Fetch known items (e.g. posts, profiles, comments, or documents)."""
