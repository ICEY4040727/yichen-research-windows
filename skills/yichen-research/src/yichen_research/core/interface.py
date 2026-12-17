"""Standard contracts for pluggable multi-source research providers.

Every information source (social media today; web, ecommerce, SEO, ad libraries,
academic papers, financial filings in the future) implements ``ResearchProvider``
and emits ``ResearchEnvelope`` so the orchestration layer and clients stay
completely source-agnostic.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import re
import unicodedata
from typing import Any, Dict, List, Optional


SCHEMA_VERSION = "1.0.0"
CHARGE_FIELDS = ("idempotent_replayed", "batch_lookup", "new_charged_credits", "new_charged_usd",
                 "search_type", "search_receipts")


# Scan imperative messages even below long comment threads. Mentions of an airport
# check or authentication in a tutorial are insufficient on their own.
_CHECK = r"(?:安全(?:检查|檢查)|身份(?:验证|驗證))"
ACCESS_REQUIRED = (r"(?:请|請|需|先|完成|通过|通過|进行|進行|正在|立即|进行一次|進行一次)" + _CHECK +
                   r"|" + _CHECK + r"(?:后继续|後繼續|后才能|後才能|失败|失敗|中请|中請)|"
                   r"安全(?:验证|驗證)|验证身份|驗證身份|人(?:机验证|機驗證)|(?:完成|滑动|滑块)验证|"
                   r"verificationrequired|securityverification|verifyyouarehuman|signintocontinue|logintocontinue")
ACCESS_PROMPT = (ACCESS_REQUIRED + r"|^" + _CHECK + r"$|暂无权限|页面不存在|视频已删除|"
                 r"(?:访问|本人|真人)验证|拖动滑块|验证后继续|访问受限|请先登录|扫码登录|"
                 r"captcha|securitycheck")


def access_prompt(value: str) -> bool:
    compact = re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", value)).casefold()
    if re.search(ACCESS_PROMPT, compact):
        return True
    return any(re.fullmatch(_CHECK, re.sub(r"[\W_]", "", line)) for line in value.splitlines())


def _saved_note(title: Any, text: Any) -> bool:
    if not isinstance(text, str) or not isinstance(title, str) or not title.strip():
        return False
    if re.search(r"请登录|登录后|请先登录|安全验证|人机验证|安全检查|验证码|相关推荐|更多作品|"
                 r"你可能还喜欢|大家都在搜|sign in to|captcha", text, re.I):
        return False
    def compact(value: str) -> str:
        normalized = unicodedata.normalize("NFKC", value).casefold()
        return "".join(c for c in normalized if c.isalnum())
    head, body = compact(title), compact(text)
    prose = re.sub(r"(?:https?://|www\.|[#@])\S+", " ", unicodedata.normalize("NFKC", text), flags=re.I)
    rest = compact(prose).replace(head, "")
    return bool(head and head in body and len(rest) >= 16 and len(set(rest)) >= 8)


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

    @property
    def products(self) -> List[str]:
        """Declared products, independent of credential presence or endpoint health."""
        from ..providers.social_free.catalog import PLATFORM_FUNCTION_MATRIX
        from .products import PRODUCTS, PAID_PRODUCTS
        if self.provider_id == "social_tiered":
            return list(PRODUCTS)
        if self.provider_id == "social_sba":
            return [k for k, action in PAID_PRODUCTS.items() if action]
        layer = {"social_local": "local", "social_free": "free", "social_official": "official"}.get(self.provider_id)
        return [k for k in PRODUCTS if layer and any(row["products"][k][layer] != "unsupported"
                                                    for row in PLATFORM_FUNCTION_MATRIX.values())]

    def to_dict(self) -> Dict[str, Any]:
        return dict(asdict(self), products=self.products)


TRANSCRIPT_BUDGET_HELP = (
    "The initial hold can increase. Ask for a per-video total in the budget field "
    "(post, media and transcription). Requote with --transcript-budget-credits. "
    "Obtain separate approval for the batch and --max-credits before ordering. "
    "当前仅为起价。请用户在预算字段填写单条总上限，重新询价后另行确认整单上限。"
)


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

    def needs_transcript_budget(self) -> bool:
        terms = self.raw.get("transcript_pricing")
        return bool(self.action == "post" and self.valid_items and not self.invalid_items
                    and isinstance(terms, dict) and terms.get("paid_billing_mode") == "metered"
                    and terms.get("transcript_budget_credits") is None)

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
        # Report coverage separately from the requested limit, without
        # echoing public inputs or untrusted provider text into agent prompts.
        if self.action == "search" and self.raw.get("search_type") in ("accounts", "collection", "trending", "posts"):
            out["search_type"] = self.raw["search_type"]
        units = []
        for index, row in enumerate(self.items):
            if not isinstance(row, dict) or not row.get("valid", True):
                continue
            terms = {key: row[key] for key in ("effective_limit", "billing_unit_items", "reserved_pages")
                     if type(row.get(key)) is int}
            if self.action == "search" and row.get("billing_basis") in ("searched_units", "delivered_accounts", "nonempty_list"):
                terms["billing_basis"] = row["billing_basis"]
            if terms:
                units.append({"index": index, **terms})
        if units:
            out["billing_terms"] = units
        hint = self.raw.get("planning")
        if isinstance(hint, dict) and hint.get("scope") == "profile_and_posts":
            out["planning"] = {"scope": "profile_and_posts", "command": "plan",
                               **{k: hint[k] for k in ("directory_credits", "directory_max")
                                  if type(hint.get(k)) is int}}
        pricing = self.raw.get("transcript_pricing")
        if isinstance(pricing, dict):
            out["transcript_pricing"] = {
                k: pricing[k] for k in (
                    "caption_addon_credits", "caption_addon_credits_by_platform",
                    "caption_addon_varies_by_platform", "speech_to_text_per_minute_credits",
                    "free_tier_max_minutes_per_item", "paid_tier_max_minutes_per_item",
                    "speech_to_text_per_minute_usd", "caption_addon_usd",
                    "transcript_budget_credits", "default_transcription_credits", "stt_media_credits_by_platform",
                ) if k in pricing
            }
            if pricing.get("speech_to_text_per_minute_credits"):
                out["transcript_pricing"]["when_no_captions"] = "Speech recognition may be billed per minute instead of the caption add-on."
            if pricing.get("paid_billing_mode") in ("metered", "capped"):
                out["transcript_pricing"]["paid_billing_mode"] = pricing["paid_billing_mode"]
            if self.needs_transcript_budget():
                out.update(status="needs_transcript_budget", submitted=False,
                           required_field="transcript_budget_credits",
                           next_step=TRANSCRIPT_BUDGET_HELP)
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

    def public_evidence(self) -> Dict[str, Any]:
        """Emit validated resource identities and measurements consistently across output formats."""
        proof: Dict[str, Any] = {}
        imported = self.provider_id == "saved_public"
        if not imported and self.provider_id != "social_free":
            return proof
        identity = self.extra.get("profile_identity")
        scope, source = self.extra.get("content_scope"), self.extra.get("public_source")
        if self.platform == "x" and self.item_type == "profile" and source == "fx-media" and scope == "post_author":
            count = self.extra.get("corroborating_posts")
            handle = self.author_handle
            if (type(count) is int and 2 <= count <= 50 and isinstance(handle, str)
                    and re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle)
                    and re.fullmatch(r"[1-9][0-9]{0,23}", str(self.item_id))
                    and self.canonical_url == "https://x.com/" + handle
                    and (self.author_id is None or str(self.author_id) == str(self.item_id))):
                proof["corroborating_posts"] = count
        if imported:
            person = (self.extra.get("identity_property") == "Person" and scope in (None, "verified_profile")
                      and source in (None, "wikidata") and bool(self.author_name or self.title))
        else:
            person = self.extra.get("type") == "Person" and self.extra.get("profile_url_present") is True
        if (self.platform == "linkedin" and self.item_type == "profile" and isinstance(identity, str) and person
                and identity == self.canonical_url and re.fullmatch(r"https://www\.linkedin\.com/in/[\w-]+", identity)):
            proof.update(profile_identity=identity, identity_property="Person")
        if (self.platform == "douyin" and self.item_type in ("post", "search_hit")
                and isinstance(self.item_id, str) and re.fullmatch(r"[0-9]{17,22}", self.item_id)):
            if self.canonical_url == "https://www.douyin.com/note/" + self.item_id:
                if (self.extra.get("work_type") == "note" and scope == "extracted_text"
                        and source == "exa-page" and self.text and (not imported or _saved_note(self.title, self.text))):
                    proof["work_type"] = "note"
                return proof
            if self.canonical_url != "https://www.douyin.com/video/" + self.item_id:
                return proof
            player = "https://open.douyin.com/player/video?vid=" + self.item_id
            if imported and self.extra.get("player_url") not in (None, player):
                return proof
            if self.extra.get("player_url") == player:
                proof["player_url"] = player
                for k in ("player_width", "player_height"):
                    if type(self.extra.get(k)) is int and 0 < self.extra[k] < 20000:
                        proof[k] = self.extra[k]
        return proof

    def to_public_dict(self) -> Dict[str, Any]:
        """Minimal, zero-noise public dictionary for CLI and AI Agents."""
        out: Dict[str, Any] = {"platform": self.platform, "item_type": self.item_type}
        if self.platform == "reddit" and self.provider_id in ("social_free", "social_official", "social_sba"):
            out["source_tier"] = self.provider_id.split("_", 1)[1]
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
        if (self.provider_id == "social_free" and self.platform == "youtube" and self.item_type == "post"
                and self.author_id == self.extra.get("verified_channel_id")
                and re.fullmatch(r"UC[A-Za-z0-9_-]{22}", str(self.author_id))
                and re.fullmatch(r"[A-Za-z0-9_-]{11}", str(self.item_id))
                and self.canonical_url == f"https://www.youtube.com/watch?v={self.item_id}"):
            out["author_id"] = self.author_id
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
            "usage_restricted",
            "source_chain",
            "evidence_providers",
            "source_credit",
            "retrieved_at",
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
            "article_products",
            "query_match",
            "parent_id",
            "transcript_source",
            "event_time_text",
            "event_place",
            "embedded_video_ids",
            "embedded_channels_cards",
        }
        pub_extra = {k: v for k, v in self.extra.items() if k in _PUBLIC_EXTRA_KEYS and v not in (None, "", [], {})}
        if self.provider_id in ("social_free", "social_sba") and self.extra.get("_collection_member") is True:
            pub_extra["collection_member"] = True
        if self.provider_id == "social_sba":
            if self.extra.get("search_type") in ("accounts", "collection", "trending"):
                pub_extra["search_type"] = self.extra["search_type"]
            for key in ("position", "hot_value", "volume", "video_count", "post_count"):
                if type(self.extra.get(key)) is int:
                    pub_extra[key] = self.extra[key]
            if type(self.extra.get("verified")) is bool:
                pub_extra["verified"] = self.extra["verified"]
        pub_extra.update(self.public_evidence())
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
    coverage: Dict[str, Any] = field(default_factory=dict, repr=False)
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
            "coverage": {k: v for k, v in self.coverage.items() if k != "_jobs"},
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
                if k in ("charged_credits", "charged_usd", *CHARGE_FIELDS) and v is not None
            }
            if settlement_unknown:
                b_out["charged_credits"] = None
                b_out.pop("charged_usd", None)
                b_out["settlement"] = "unknown"
            elif pending:
                b_out.setdefault("charged_credits", None)
                b_out["settlement"] = "pending"
            out["billing"] = b_out
        if self.coverage.get("third_party_billing"):
            out["third_party_billing"] = self.coverage["third_party_billing"]
        if self.coverage.get("product_delivery"):
            out["product_delivery"] = self.coverage["product_delivery"]
        if self.coverage.get("input_delivery"):
            out["input_delivery"] = self.coverage["input_delivery"]
        if self.coverage.get("resume_offset"):
            out["resume_offset"] = self.coverage["resume_offset"]
        if self.coverage.get("warnings"):
            out["warnings"] = list(self.coverage["warnings"])
        if self.coverage.get("follow_up"):
            out["follow_up"] = self.coverage["follow_up"]
        if self.coverage.get("supplement_inputs"):
            out["supplement_inputs"] = self.coverage["supplement_inputs"]
            out["supplement_plan"] = self.coverage.get("supplement_plan")
        if self.coverage.get("source_contribution"):
            from .provenance import contributions
            out["source_contribution"] = contributions(it for it in self.items if it.provider_id == "social_free")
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
        pages = self.coverage.get("history_pages")
        if pages and self.provider_id == "social_sba":
            if len(pages) == 1 and self.coverage.get("total_targets") == 1:
                out.update({k: pages[0][k] for k in ("history_status", "has_more", "next_cursor") if k in pages[0]})
                out["article_count"] = pages[0]["articles"]
            else:
                out["history_pages"] = pages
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


@dataclass(repr=False)
class _DeliveryTrace:
    inputs: dict = field(default_factory=dict)
    paid: Optional[list] = None
    fallbacks: dict = field(default_factory=dict)


delivery_trace = ContextVar("delivery_trace", default=None)


@contextmanager
def capture_inputs():
    """Keep lookup keys and in-flight item references local to one request."""
    trace = _DeliveryTrace()
    token = delivery_trace.set(trace)
    try:
        yield trace
    finally:
        delivery_trace.reset(token)


class ResearchProvider(ABC):
    """Abstract base class for pluggable data source providers."""

    provider_id: str
    domain: str
    display_name: str

    def record_input(self, platform, value, items, warnings=()):
        trace = delivery_trace.get()
        if trace is None:
            return
        slots = trace.inputs.setdefault((platform, value), [])
        # Equal input values are distinct occurrences. A later tier visits only
        # unsuccessful positions, in their original order. Keep empty slots.
        for index, (records, _, visited) in enumerate(slots):
            if not records and self.provider_id not in visited:
                slots[index] = (items, tuple(warnings), visited | {self.provider_id})
                return
        slots.append((items, tuple(warnings), {self.provider_id}))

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
