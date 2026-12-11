"""Agent-ready data cleaning, deterministic normalization, and token pruning.

Design principles:
1. Clean UTF-8 text: remove invisible/zero-width/bidi control chars and collapse noise.
2. Deterministic counts: parse localized shorthands ("1.2万", "3.4K", "2.1M") into
   integers while recording ``approx=True`` when the source string was rounded.
3. Strict null vs zero: missing or unparseable metrics stay ``None``, never ``0``.
4. ISO-8601 UTC timestamps across every platform.
5. Compact Markdown rendering so AI Agents spend tokens on signal, not raw JSON bloat.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .interface import NormalizedItem, ResearchEnvelope

# Zero-width, bidi isolation/override, BOM, and tag characters stripped for clean UTF-8.
_INVISIBLE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\U000e0000-\U000e007f]"
)
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_COUNT_RE = re.compile(
    r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*([kKmMbBwW万亿千]?)\s*(\+)?\s*$"
)

_METRIC_KEYS = ("views", "likes", "comments", "shares", "bookmarks", "followers", "following", "posts")


def clean_text(value: Any, max_chars: Optional[int] = None) -> Optional[str]:
    """Normalize arbitrary text into clean UTF-8 suitable for LLM contexts."""
    if value is None:
        return None
    text = str(value)
    text = _INVISIBLE_RE.sub("", text)
    # Remove non-whitespace ASCII/Unicode control chars (Cc) while keeping \n and \t.
    text = "".join(
        ch for ch in text if ch in ("\n", "\t") or unicodedata.category(ch) != "Cc"
    )
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _MULTI_SPACE_RE.sub(" ", text)
    text = _MULTI_NEWLINE_RE.sub("\n\n", text).strip()
    if not text:
        return None
    if max_chars is not None and len(text) > max_chars:
        return text[: max(0, max_chars - 1)].rstrip() + "…"
    return text


def parse_metric_count(value: Any) -> Tuple[Optional[int], bool]:
    """Parse platform count values without ever turning missing data into 0.

    Returns ``(parsed_int_or_None, is_approximate)``.
    Examples:
        - ``None`` / ``""`` -> ``(None, False)``
        - ``0`` -> ``(0, False)``
        - ``"12,345"`` -> ``(12345, False)``
        - ``"1.2万"`` -> ``(12000, True)``
        - ``"3.4K+"`` -> ``(3400, True)``
    """
    if value is None or isinstance(value, bool):
        return None, False
    if isinstance(value, int):
        return value, False
    if isinstance(value, float):
        if value != value:  # NaN
            return None, False
        return int(round(value)), False

    raw = str(value).strip()
    if not raw or raw.lower() in {"null", "none", "n/a", "-", "--"}:
        return None, False

    # Plain integer with commas or spaces (e.g. "12,345")
    digits_only = raw.replace(",", "").replace("_", "")
    if re.fullmatch(r"[0-9]+", digits_only):
        return int(digits_only), False

    match = _COUNT_RE.match(raw)
    if not match:
        return None, False

    num_str, unit, plus = match.groups()
    num = float(num_str.replace(",", "."))
    unit_lower = unit.lower()
    multipliers = {
        "": 1,
        "k": 1_000,
        "千": 1_000,
        "w": 10_000,
        "万": 10_000,
        "m": 1_000_000,
        "亿": 100_000_000,
        "b": 1_000_000_000,
    }
    mult = multipliers.get(unit_lower)
    if mult is None:
        return None, False

    approx = bool(unit_lower or plus or "." in num_str)
    return int(round(num * mult)), approx


def normalize_timestamp(value: Any) -> Optional[str]:
    """Normalize Unix epoch (s/ms) or ISO string to ISO-8601 UTC."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts <= 0:
            return None
        if ts > 1e12:  # milliseconds
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).replace(microsecond=0).isoformat()
        except (OSError, OverflowError, ValueError):
            return None

    raw = str(value).strip()
    if not raw:
        return None
    if re.fullmatch(r"[0-9]{10,13}", raw):
        return normalize_timestamp(int(raw))
    try:
        iso_candidate = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except ValueError:
        return None


def estimate_tokens(text_or_obj: Any) -> int:
    """Rough deterministic token estimator (~4 chars per token for mixed JSON/prose)."""
    if isinstance(text_or_obj, str):
        raw = text_or_obj
    else:
        raw = json.dumps(text_or_obj, ensure_ascii=False, separators=(",", ":"))
    return max(1, (len(raw) + 3) // 4) if raw else 0


def compute_hygiene_stats(raw_payload: Any, cleaned_items: Iterable[NormalizedItem]) -> Dict[str, Any]:
    """Measure byte and token reduction between raw upstream payload and cleaned items."""
    raw_str = json.dumps(raw_payload, ensure_ascii=False, separators=(",", ":"))
    clean_str = json.dumps(
        [item.to_dict() for item in cleaned_items],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    raw_bytes = len(raw_str.encode("utf-8"))
    clean_bytes = len(clean_str.encode("utf-8"))
    raw_tokens = estimate_tokens(raw_str)
    clean_tokens = estimate_tokens(clean_str)
    reduction_pct = (
        round((1.0 - clean_bytes / raw_bytes) * 100.0, 1) if raw_bytes > 0 else 0.0
    )
    return {
        "raw_bytes": raw_bytes,
        "cleaned_bytes": clean_bytes,
        "raw_tokens_est": raw_tokens,
        "cleaned_tokens_est": clean_tokens,
        "byte_reduction_pct": max(0.0, reduction_pct),
    }


def extract_metrics(stats: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Optional[int]], Dict[str, bool], List[str]]:
    """Normalize a raw stats dict into strict nullable integers + missing-field list."""
    metrics: Dict[str, Optional[int]] = {}
    approx_flags: Dict[str, bool] = {}
    missing: List[str] = []
    source = stats if isinstance(stats, dict) else {}

    aliases = {
        "views": ("views", "play_count", "view_count", "plays"),
        "likes": ("likes", "like_count", "digg_count", "favorite_count"),
        "comments": ("comments", "comment_count", "reply_count"),
        "shares": ("shares", "share_count", "repost_count", "retweets"),
        "bookmarks": ("bookmarks", "collect_count", "bookmark_count", "saves"),
        "followers": ("followers", "follower_count", "subscribers"),
        "following": ("following", "following_count"),
        "posts": ("posts", "post_count", "video_count", "statuses_count"),
    }

    for canonical_key in _METRIC_KEYS:
        found = False
        for alias in aliases[canonical_key]:
            if alias in source:
                parsed, is_approx = parse_metric_count(source.get(alias))
                metrics[canonical_key] = parsed
                if is_approx:
                    approx_flags[canonical_key] = True
                if parsed is None:
                    missing.append(f"metrics.{canonical_key}")
                found = True
                break
        if not found:
            metrics[canonical_key] = None
            missing.append(f"metrics.{canonical_key}")

    return metrics, approx_flags, missing


def render_envelope_markdown(envelope: ResearchEnvelope, max_items: int = 50) -> str:
    """Render a compact, high-signal Markdown view optimized for AI Agent contexts."""
    lines: List[str] = [
        f"# Research Envelope (`{envelope.provider_id}` / `{envelope.action}`)",
        f"- status: `{envelope.status}` | fetched_at: `{envelope.fetched_at}` | items: `{len(envelope.items)}`",
    ]
    if envelope.billing:
        credits = envelope.billing.get("charged_credits")
        usd = envelope.billing.get("charged_usd")
        lines.append(f"- billing: `{credits}` credits (`${usd}`)" if usd is not None else f"- billing: `{envelope.billing}`")
    if envelope.hygiene:
        lines.append(
            f"- hygiene: `{envelope.hygiene.get('cleaned_bytes')}` B "
            f"(~`{envelope.hygiene.get('cleaned_tokens_est')}` tokens, "
            f"`{envelope.hygiene.get('byte_reduction_pct')}%` smaller than raw)"
        )
    if envelope.errors:
        lines.append(f"- errors: `{len(envelope.errors)}`")

    for idx, item in enumerate(envelope.items[:max_items], 1):
        head = item.title or (item.text[:80] if item.text else item.canonical_url or item.item_id or "untitled")
        lines.append(f"\n## {idx}. [{item.platform}] {head}")
        meta_bits = []
        if item.author_handle or item.author_name:
            meta_bits.append(f"author: {item.author_name or ''} (@{item.author_handle})" if item.author_handle else f"author: {item.author_name}")
        if item.published_at:
            meta_bits.append(f"published: {item.published_at}")
        if item.canonical_url:
            meta_bits.append(f"url: {item.canonical_url}")
        if meta_bits:
            lines.append("- " + " | ".join(meta_bits))

        metric_bits = [
            f"{k}={v}{'*' if item.approx_metrics.get(k) else ''}"
            for k, v in item.metrics.items()
            if v is not None
        ]
        if metric_bits:
            lines.append("- metrics: " + ", ".join(metric_bits))
        if item.text:
            lines.append(f"- text: {clean_text(item.text, max_chars=400)}")
        if item.transcript:
            lines.append(f"- transcript: {clean_text(item.transcript, max_chars=600)}")

    if len(envelope.items) > max_items:
        lines.append(f"\n... ({len(envelope.items) - max_items} additional items omitted from Markdown preview)")
    return "\n".join(lines) + "\n"
