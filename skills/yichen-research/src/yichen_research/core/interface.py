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
import hashlib
import re
import unicodedata
from typing import Any, Dict, List, Optional


SCHEMA_VERSION = "1.0.0"
CHARGE_FIELDS = ("idempotent_replayed", "batch_lookup", "new_charged_credits", "new_charged_usd",
                 "search_type", "search_receipts")


# Keep a compact, shared subset usable by both Python and the visible page reader.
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


def _frame_line(row: dict, duration: float) -> bool:
    """Whitelist observations only. Never carry images or tool output into agent formats."""
    if not (isinstance(row, dict) and set(row) == {"text", "reads"} and isinstance(row["text"], str)
            and re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9，。、？！：；“”《》‘’?!,.:·\-]{4,32}", row["text"])
            and isinstance(row["reads"], list) and 2 <= len(row["reads"]) <= 30):
        return False
    last, peak, seen = -1, 0, set()
    for reading in row["reads"]:
        if not (isinstance(reading, dict) and set(reading) == {"sha", "at", "confidence"}
                and type(reading["at"]) in (float, int) and 0 <= reading["at"] <= min(duration, 18)
                and reading["at"] - last >= .15
                and type(reading["confidence"]) in (float, int) and .5 <= reading["confidence"] <= 1
                and isinstance(reading["sha"], str) and re.fullmatch(r"[0-9a-f]{16}", reading["sha"])
                and reading["sha"] not in seen):
            return False
        last = reading["at"]
        peak = max(peak, reading["confidence"])
        seen.add(reading["sha"])
    return peak >= .9


def _observations(rows: Any, duration: float, title: str) -> bool:
    if not (isinstance(rows, list) and 2 <= len(rows) <= 8 and isinstance(title, str) and title.strip()):
        return False

    def key(line: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKC", line).casefold() if c.isalnum())

    texts, frames, times = set(), {}, {}
    for row in rows:
        if not _frame_line(row, duration):
            return False
        line = row["text"]
        norm = key(line)
        if (len(re.findall(r"[\u3400-\u9fff]", line)) < 4 or norm in texts or norm in key(title)
                or access_prompt(line) or re.search(r"登录|验证码|请先|打开抖音|访问受限|扫码|验证身份|下载应用|验证后继续|"
                             r"人机验证|相关推荐|更多作品|\d{7,}", line)):
            return False
        texts.add(norm)
        for sample in row["reads"]:
            stamp, digest = sample["at"], sample["sha"]
            if times.setdefault(stamp, digest) != digest or frames.setdefault(digest, stamp) != stamp:
                return False
    order = sorted(times)
    return (len(times) <= 30 and sum(map(len, texts)) >= 16
            and all(b - a >= .15 for a, b in zip(order, order[1:])))


def valid_speech_lines(title: str, transcript: str, seconds: float) -> bool:
    """Use identical text thresholds on live output and saved result re-imports."""
    lines = transcript.splitlines()
    if not 2 <= len(lines) <= 140 or any(not line.strip() or len(line) > 300 for line in lines):
        return False
    if re.search(r"https?://|www\.|\d{9,}|字幕由|字幕提供|amara\.org|subtitles by|[\x00-\x09\x0b-\x1f]",
                 transcript, re.I):
        return False
    words = re.sub(r"\W", "", unicodedata.normalize("NFKC", transcript)).casefold()
    heading = re.sub(r"\W", "", unicodedata.normalize("NFKC", title)).casefold()
    compact = [re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", line)).casefold() for line in lines]
    if (not 12 <= len(words) <= min(1800, 15*seconds) or len(set(words)) < 8
            or access_prompt(transcript) or len(set(compact)) <= len(lines)*.55
            or re.search(r"https?://|www\.", re.sub(r"\s+", "", unicodedata.normalize("NFKC", transcript)), re.I)
            or not any(v and v not in heading for v in compact)
            or re.search(r"请(?:先)?登录|登录(?:后|即|以|抖音)|请验证本人|验证后继续|访问验证|验证码|"
                         r"请完成验证|拖动滑块|滑动验证|完成验证|人机验证|访问受限|扫码登录|打开抖音|"
                         r"signintocontinue|captcha|logintocontinue", "".join(compact))
            or words in heading
            or len(re.findall(r"[\u3400-\u9fff]", words)) < 8 or re.search(r"(.{2,24})\1{3,}", words)):
        return False
    return True


def speech_digest(key: str, title: str, duration: float, transcript: str, proof: dict,
                  description: Optional[str] = None) -> str:
    """Consistency checksum for saved results, not a signature of their origin."""
    values = [str(key), str(title), f"{duration:.3f}", transcript]
    values.extend(f"{proof[k]:.3f}" for k in ("start", "end", "seconds", "first", "last", "segments"))
    if description is not None:
        values.extend(("douyin_ytdlp", description))
    return hashlib.sha256("\0".join(values).encode()).hexdigest()


def _speech_valid(row, key, title, duration, transcript, description, source) -> bool:
    if (not isinstance(row, dict) or set(row) != {"start", "end", "seconds", "first", "last", "segments", "digest"}
            or not isinstance(title, str) or not title.strip() or not isinstance(transcript, str)
            or not ((description is None and source is None) or
                    (isinstance(description, str) and description.strip() and source == "douyin_ytdlp"))
            or not 12 <= len(transcript) <= 2600 or not 3 <= duration <= 60
            or type(row["segments"]) is not int or not 2 <= row["segments"] <= 140
            or row["segments"] != len(transcript.splitlines())
            or not all(type(row[k]) in (int, float) and 0 <= row[k] <= 61
                       for k in ("start", "end", "seconds", "first", "last"))):
        return False
    return (row["start"] <= .45 and duration-.35 <= row["end"] <= duration+.01
            and abs(row["seconds"]-(row["end"]-row["start"])) <= .45 and abs(duration-row["seconds"]) <= .85
            and row["first"] < row["last"] <= row["seconds"]+.45
            and row["last"] - row["first"] >= 1.79 and valid_speech_lines(title, transcript, row["seconds"])
            and row["digest"] == speech_digest(key, title, duration, transcript, row, description))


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
        if (self.platform == "x" and self.item_type == "search_hit" and source == "fx" and scope == "body"
                and self.extra.get("reference_source") == "aihot" and isinstance(self.text, str) and self.text
                and isinstance(self.author_handle, str) and re.fullmatch(r"[A-Za-z0-9_]{1,15}", self.author_handle)
                and re.fullmatch(r"[1-9][0-9]{0,23}", str(self.item_id))
                and re.fullmatch(r"https://(?:www\.)?(?:twitter|x)\.com/" + re.escape(self.author_handle)
                                 + r"/status/" + str(self.item_id) + r"/?", str(self.canonical_url), re.I | re.ASCII)):
            # Reconstruct attribution. Never forward arbitrary URLs from a saved response.
            proof.update(reference_source="aihot", reference_home="https://aihot.news/", usage_restricted=True)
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
            if (scope in ("video_metadata", "video_frame_text", "video_local_asr") and self.extra.get("frame_loaded") is True
                    and (not imported or source == "ego")):
                stamp = self.extra.get("publication_time_displayed")
                duration = self.extra.get("duration")
                width, height = self.extra.get("video_width"), self.extra.get("video_height")
                if not (isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", stamp)
                        and type(duration) in (float, int) and 0 < duration <= 86400
                        and all(type(x) is int and 0 < x < 20000 for x in (width, height))):
                    return proof
                try:
                    datetime.fromisoformat(stamp)
                except ValueError:
                    return proof
                proof.update(frame_loaded=True, video_width=width, video_height=height, duration=duration,
                             publication_time_displayed=stamp)
                speech = self.extra.get("speech")
                if (scope == "video_local_asr" and source == "ego" and self.item_type == "post"
                        and self.extra.get("transcript_source") == "local_whisper"
                        and _speech_valid(speech, self.item_id, self.title, duration, self.transcript, self.text,
                                          self.extra.get("description_source"))):
                    proof.update(speech=speech)
                    if self.text:
                        proof.update(description_source="douyin_ytdlp")
                rows = self.extra.get("frame_text")
                if (scope == "video_frame_text" and self.extra.get("frame_same_video") is True
                        and width >= 280 and height >= 200 and source == "ego"
                        and _observations(rows, duration, self.title)):
                    proof.update(frame_same_video=True, frame_text=rows)
        return proof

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
                if k in ("charged_credits", "charged_usd", "monid_alert", *CHARGE_FIELDS) and v is not None
            }
            if settlement_unknown:
                b_out["charged_credits"] = None
                b_out.pop("charged_usd", None)
                b_out["settlement"] = "unknown"
            elif pending:
                b_out.setdefault("charged_credits", None)
                b_out["settlement"] = "pending"
            out["billing"] = b_out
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
