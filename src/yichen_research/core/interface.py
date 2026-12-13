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

    def to_public_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "action": self.action,
            "total_items": self.total_items,
            "valid_items": self.valid_items,
            "invalid_items": self.invalid_items,
        }
        if self.estimated_credits is not None:
            out["estimated_credits"] = self.estimated_credits
        if self.reserved_credits is not None and self.reserved_credits != self.estimated_credits:
            out["reserved_credits"] = self.reserved_credits
        if self.estimated_usd is not None:
            out["estimated_usd"] = self.estimated_usd
        if self.covered_by_signup_bonus is not None:
            out["covered_by_signup_bonus"] = self.covered_by_signup_bonus
        # A caption quote may be only a lower bound. Preserve server-supplied
        # amounts rather than recomputing per-platform caps from page size.
        for key in (
            "estimate_is_minimum", "estimate_may_be_lower", "lowest_possible_total_credits",
            "lowest_possible_total_usd", "max_total_credits_free_tier", "max_total_usd_free_tier",
            "max_total_credits_paid_tier", "max_total_usd_paid_tier", "reserved_total_usd",
            "signup_bonus_coverage", "duplicate_items", "unexpanded_links",
        ):
            if key in self.raw and isinstance(self.raw[key], (int, float, bool, str)):
                out[key] = self.raw[key]
        pricing = self.raw.get("transcript_pricing")
        if isinstance(pricing, dict):
            out["transcript_pricing"] = {
                k: pricing[k] for k in (
                    "caption_addon_credits", "caption_addon_credits_by_platform",
                    "caption_addon_varies_by_platform", "speech_to_text_per_minute_credits",
                    "free_tier_max_minutes_per_item", "paid_tier_max_minutes_per_item",
                    "speech_to_text_per_minute_usd", "caption_addon_usd",
                ) if k in pricing
            }
            if pricing.get("speech_to_text_per_minute_credits"):
                out["transcript_pricing"]["when_no_captions"] = "Speech recognition may be billed per minute instead of the caption add-on."
        if self.invalid_items:
            from ..providers.social_free.http_utils import redact_secrets, sanitize_public_target

            details = []
            for index, it in enumerate(self.items):
                if not isinstance(it, dict) or it.get("valid", True):
                    continue
                entry = {"index": it["index"] if isinstance(it.get("index"), int) else index}
                for key in ("input", "target", "url", "query", "platform"):
                    if it.get(key) not in (None, ""):
                        entry[key] = sanitize_public_target(it[key])
                if it.get("error_code") or it.get("code"):
                    entry["code"] = redact_secrets(it.get("error_code") or it["code"])
                msg = it.get("message") or it.get("error")
                if msg:
                    entry["message"] = redact_secrets(msg)
                details.append(entry)
            if details:
                out["invalid_details"] = details
        return out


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

    def to_public_dict(self) -> Dict[str, Any]:
        """Minimal, zero-noise public dictionary for CLI and AI Agents."""
        out: Dict[str, Any] = {"platform": self.platform, "item_type": self.item_type}
        if self.canonical_url:
            out["canonical_url"] = self.canonical_url
        if self.item_id:
            out["item_id"] = self.item_id
        if self.title:
            out["title"] = self.title
        if self.text:
            out["text"] = self.text
        if self.transcript:
            out["transcript"] = self.transcript
        if self.author_name:
            out["author_name"] = self.author_name
        if self.author_handle:
            out["author_handle"] = self.author_handle
        if self.provider_id == "social_free" and self.platform == "bilibili" and str(self.author_id).isdigit():
            out["author_id"] = str(self.author_id)
        if self.published_at:
            out["published_at"] = self.published_at
        clean_metrics = {k: v for k, v in self.metrics.items() if v is not None}
        if clean_metrics:
            out["metrics"] = clean_metrics
        if self.approx_metrics:
            out["approx_metrics"] = dict(self.approx_metrics)
        _PUBLIC_EXTRA_KEYS = {
            "hot_rank",
            "country_code",
            "video_url",
            "audio_url",
            "audio_urls",
            "embedded_audio_count",
            "image_urls",
            "live_photo_urls",
            "live_streams",
            "most_replayed_peaks",
            "duration",
            "length_seconds",
            "subreddit",
            "non_commercial_only",
            "content_scope",
            "cached_at",
            "chart_updated_at",
            "public_source",
            "match_fields",
            "machine_translation_zh",
            "chart_label",
            "root_id",
            "room_status",
            "search_scope",
            "source_post_url",
            "query_match",
            "parent_id",
            "transcript_source",
            "event_time_text",
            "event_place",
            "embedded_video_ids",
            "embedded_channels_cards",
        }
        pub_extra = {k: v for k, v in self.extra.items() if k in _PUBLIC_EXTRA_KEYS and v not in (None, "", [], {})}
        if pub_extra:
            out["extra"] = pub_extra
        return out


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

    def to_public_dict(self) -> Dict[str, Any]:
        """Minimal public envelope: zero internal backend names, zero redundant metadata."""
        out: Dict[str, Any] = {
            "status": self.status,
            "action": self.action,
            "count": len(self.items),
            "items": [item.to_public_dict() for item in self.items],
        }
        if self.batch_id:
            out["batch_id"] = self.batch_id
        credits = self.billing.get("charged_credits") if self.billing else None
        settlement_unknown = bool(self.billing.get("settlement_unknown")) if self.billing else False
        pending = self.billing.get("settlement_pending") or (
            self.status in {"queued", "processing"} and self.batch_id
        )
        if (credits is not None and self.batch_id) or credits not in (None, 0, 0.0) or settlement_unknown or pending:
            b_out = {
                k: v
                for k, v in self.billing.items()
                if k in {"charged_credits", "charged_usd"} and v is not None
            }
            if settlement_unknown:
                b_out["charged_credits"] = None
                b_out.pop("charged_usd", None)
                b_out["settlement"] = "unknown"
            elif pending:
                b_out.setdefault("charged_credits", None)
                b_out["settlement"] = "pending"
            out["billing"] = b_out
        if self.coverage.get("resume_offset"):
            out["resume_offset"] = self.coverage["resume_offset"]
        if self.coverage.get("warnings"):
            out["warnings"] = list(self.coverage["warnings"])
        if self.provider_id == "social_free":
            for key in ("attempts", "leads"):
                if self.coverage.get(key):
                    out[key] = self.coverage[key]
        if self.coverage.get("incremental_stream"):
            out["incremental"] = {
                "stream": self.coverage.get("incremental_stream"),
                "new_items": self.coverage.get("incremental_new_items"),
                "skipped_seen": self.coverage.get("incremental_skipped_seen"),
            }
        if self.coverage.get("next_offset") is not None:
            out["next_offset"] = self.coverage["next_offset"]
        if self.errors:
            from ..providers.social_free.http_utils import redact_secrets, sanitize_public_target

            clean_errs: List[Dict[str, Any]] = []
            for err in self.errors:
                e_out: Dict[str, Any] = {}
                if err.get("platform") not in (None, ""):
                    e_out["platform"] = err["platform"]
                for tk in ("target", "url", "query"):
                    if err.get(tk) not in (None, ""):
                        e_out[tk] = sanitize_public_target(err[tk])
                if err.get("code") not in (None, ""):
                    e_out["code"] = str(err["code"])
                if err.get("message") not in (None, ""):
                    e_out["message"] = redact_secrets(err["message"])
                if e_out:
                    clean_errs.append(e_out)
            if clean_errs:
                out["errors"] = clean_errs
        return out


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
