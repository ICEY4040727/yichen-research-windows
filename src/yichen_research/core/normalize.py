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
# Only surface these units on sources that supply them. A missing heat score is
# not an omission on a normal post, and a chart score is never a play count.
_SOURCE_METRICS = ("heat", "search_users", "answers", "question_followers", "participants", "score", "upvotes", "reactions")


def clean_text(value: Any, max_chars: Optional[int] = None) -> Optional[str]:
    """Normalize arbitrary text into clean UTF-8 suitable for LLM contexts."""
    if value is None:
        return None
    text = str(value)
    text = _INVISIBLE_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Remove non-whitespace ASCII/Unicode control chars (Cc) while keeping \n and \t.
    text = "".join(
        ch for ch in text if ch in ("\n", "\t") or unicodedata.category(ch) != "Cc"
    )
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


def _mail_year(raw: str) -> Optional[str]:
    """The field that email.utils reads as the year. It follows the first steps of that parser and nothing else."""
    data = raw.split()
    if not data:
        return None
    if data[0].endswith(",") or data[0].lower() in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"):
        del data[0]
    else:
        comma = data[0].rfind(",")
        if comma >= 0:
            data[0] = data[0][comma + 1:]
    if len(data) == 3:  # the older form 06-Nov-94
        parts = data[0].split("-")
        if len(parts) == 3:
            data = parts + data[1:]
    if len(data) == 4:
        sign = data[3].find("+")
        if sign == -1:
            sign = data[3].find("-")
        data[3:] = [data[3][:sign], data[3][sign:]] if sign > 0 else [data[3], ""]
    if len(data) < 5:
        return None
    year, clock, zone = data[2], data[3], data[4]
    if year.find(":") > 0:
        year, clock = clock, year
    if year.endswith(","):
        year = year[:-1]
    if year and not year[0].isdigit():
        year, zone = zone, year
    return year or None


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
    except OverflowError:  # a date at the edge of the calendar cannot be shifted to UTC
        return None
    except ValueError:
        pass
    for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%d %H:%M:%S"):
        try:
            dt2 = datetime.strptime(raw, fmt)
            if dt2.tzinfo is None:
                dt2 = dt2.replace(tzinfo=timezone.utc)
            return dt2.astimezone(timezone.utc).replace(microsecond=0).isoformat()
        except OverflowError:  # the format matched. Do not let a looser parser guess another year
            return None
        except ValueError:
            continue
    try:
        from email.utils import parsedate_to_datetime

        plain = raw
        while "(" in plain:  # a note in brackets is not part of the date, and never its year
            shorter = re.sub(r"\([^()]*\)", " ", plain)
            if shorter == plain:
                break
            plain = shorter
        dt3 = parsedate_to_datetime(plain)
        # The mail parser moves any year below 100 into 1969-2068, even one written as 0000 or 099, and it
        # can take a zone offset for the year. Keep the date only if the field it read as the year is a plain
        # number that gives this very year, written with two digits or in full.
        year = _mail_year(plain)
        if not year or not re.fullmatch(r"[0-9]{1,4}", year) or (len(year) > 2 and int(year) < 100):
            return None
        if int(year) + (0 if int(year) >= 100 else 1900 if int(year) > 68 else 2000) != dt3.year:
            return None
        if dt3.tzinfo is None:
            dt3 = dt3.replace(tzinfo=timezone.utc)
        return dt3.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except Exception:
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
        "comments": ("comments", "comment_count", "reply_count", "replies_count"),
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

    for key in _SOURCE_METRICS:
        if key in source:
            count, is_approx = parse_metric_count(source[key])
            metrics[key] = count
            if is_approx:
                approx_flags[key] = True
            if count is None:
                missing.append(f"metrics.{key}")
    return metrics, approx_flags, missing


def render_envelope_markdown(envelope: ResearchEnvelope, max_items: Optional[int] = 50) -> str:
    """Render a minimal, high-signal Markdown view for humans and AI Agents."""
    header_bits = [f"status: `{envelope.status}`", f"items: `{len(envelope.items)}`"]
    if envelope.batch_id:
        header_bits.append(f"batch_id: `{envelope.batch_id}`")
    if envelope.billing:
        credits = envelope.billing.get("charged_credits")
        usd = envelope.billing.get("charged_usd")
        if envelope.billing.get("idempotent_replayed"):
            header_bits.append("Idempotent replay · original batch")
        elif envelope.billing.get("batch_lookup"):
            header_bits.append("Existing batch")
        if envelope.billing.get("settlement_unknown"):
            header_bits.append("credits: `unknown`")
        elif credits not in (None, 0, 0.0):
            header_bits.append(f"credits: `{credits}` (`${usd}`)" if usd is not None else f"credits: `{credits}`")
        if envelope.billing.get("settlement_pending") or (
            envelope.status in {"queued", "processing"} and envelope.batch_id and not envelope.billing.get("settlement_unknown")
        ):
            header_bits.append("credits: `pending`")
        if "new_charged_credits" in envelope.billing:
            header_bits.append(f"new credits charged `{envelope.billing['new_charged_credits']}`")
    if envelope.coverage.get("next_offset") is not None:
        header_bits.append(f"next_offset: `{envelope.coverage['next_offset']}`")

    lines: List[str] = [
        f"# {envelope.action} ({len(envelope.items)})",
        "- " + " | ".join(header_bits),
    ]

    from .products import PRODUCTS
    labels = {"observed": "有实质记录", "limited": "受限", "missing": "缺失", "pending": "等待返回",
              "failed": "失败", "empty": "已确认空结果"}
    for platform, report in envelope.coverage.get("product_delivery", {}).items():
        parts = [f"{PRODUCTS[k].label} {labels[row['state']]}（{row['evidence_items']}）" for k, row in report.items()]
        lines.append(f"- {platform} · " + "，".join(parts))
    for row in envelope.coverage.get("input_delivery", []):
        position = f"#{row['input']}" if "input" in row else f"批内 #{row['batch_input']}"
        if "input" in row and "batch_input" in row:
            position += f"（批内 #{row['batch_input']}）"
        parts = [f"{PRODUCTS[k].label} {labels[v['state']]}（{v['evidence_items']}）"
                 for k, v in row["products"].items()]
        suffix = " · 原范围未记录" if row.get("scope_unknown") else ""
        if type(row.get("billable_units")) is int:
            suffix += f" · 计费 {row['billable_units']} 档"
        if "charged_credits" in row:
            suffix += f" · 原单实扣 {row['charged_credits']} 积分"
        lines.append(f"- {position} {row['platform']} · " + "，".join(parts) + suffix)
    for page in envelope.coverage.get("history_pages", []):
        line = f"- WeChat input {page['input']} · {page['articles']} articles · history_status `{page['history_status']}`"
        if page.get("next_cursor"):
            line += f" · next_cursor `{page['next_cursor']}`"
        lines.append(line)
    if envelope.coverage.get("supplement_inputs"):
        lines.append("- 补查原输入序号 " + ", ".join(map(str, envelope.coverage["supplement_inputs"])))
    review = envelope.coverage.get("follow_up")
    if review:
        lines.append("- " + review["notice"])
        for field, kind in (("candidates", "可询价"), ("manual", "需核对")):
            for row in review[field]:
                blocked = " · " + row["blocked_by"] if row.get("blocked_by") else ""
                cooldown = " · 部分来源冷却中" if row.get("cooldown") else ""
                lines.append(f"- {kind} · #{row['input']} {row['platform']} · {row['reason']}{blocked}{cooldown}")
        for gap in review.get("product_gaps", []):
            for state, label in (("missing", "缺失"), ("limited", "受限")):
                if gap[state]:
                    lines.append(f"- #{gap['input']} {gap['platform']} · {label}　" +
                                 "、".join(PRODUCTS[k].label for k in gap[state]))
        if review.get("plan"):
            lines.append("- 询价范围 `" + review["plan"] + "`")
        if review.get("pricing"):
            lines.append("- [试用资格与积分规则](" + review["pricing"] + ")")
    for warning in envelope.coverage.get("warnings", []):
        lines.append(f"- {warning}")
    for step in envelope.coverage.get("attempts", []):
        wait = f" · retry in {step['retry_after_seconds']}s" if step.get("retry_after_seconds") else ""
        lines.append(f"- [{step['platform']}] {step['route']} · {step['outcome']} · {step['count']}{wait}")
    if envelope.coverage.get("leads"):
        lines.append("\n## Related leads (excluded from results)")
        for lead in envelope.coverage["leads"]:
            detail = " · ".join(dict.fromkeys(x for x in (lead.get("title"), lead.get("text")) if x))
            lines.append(f"- [{lead['platform']}] {detail[:400]} · {lead.get('canonical_url', '')}")
    shown = envelope.items if max_items is None else envelope.items[:max_items]
    for idx, item in enumerate(shown, 1):
        head = item.title or (item.text[:80] if item.text else item.canonical_url or item.item_id or "item")
        lines.append(f"\n## {idx}. [{item.platform}] {head}")
        meta_bits = []
        for field, label in (("position", "位置"), ("hot_rank", "排名")):
            value = item.extra.get(field)
            if type(value) is int and value > 0:
                meta_bits.append(f"{label} {value}")
        if item.author_handle or item.author_name:
            if item.author_name and item.author_handle and item.author_name != item.author_handle:
                meta_bits.append(f"author: {item.author_name} (@{item.author_handle})")
            else:
                meta_bits.append(f"author: {item.author_handle or item.author_name}")
        if item.published_at:
            meta_bits.append(f"published: {item.published_at}")
        if item.canonical_url:
            meta_bits.append(f"url: {item.canonical_url}")
        if item.extra.get("content_scope"):
            meta_bits.append(f"scope: {item.extra['content_scope']}")
        for field in ("public_source", "chart_updated_at", "chart_label", "root_id"):
            if item.extra.get(field):
                meta_bits.append(f"{field}={item.extra[field]}")
        public = item.public_evidence()
        if item.extra.get("usage_restricted"):
            meta_bits.append("usage: restricted")
        if item.extra.get("source_credit"):
            meta_bits.append(item.extra["source_credit"])
        for field, value in public.items():
            if field not in {"frame_text", "frame_same_video", "reference_source", "reference_home", "usage_restricted"}:
                meta_bits.append(f"{field}={value}")
        if item.extra.get("match_fields"):
            meta_bits.append("matched=" + ",".join(item.extra["match_fields"]))
        if item.extra.get("search_scope"):
            meta_bits.append(f"within {item.extra['search_scope']}")
        if item.extra.get("cached_at"):
            meta_bits.append(f"historical link · {item.extra['cached_at']}")
        if item.extra.get("query_match"):
            meta_bits.append(f"query_match={item.extra['query_match']}")
        if item.extra.get("source_post_url"):
            meta_bits.append(f"source_post_url={item.extra['source_post_url']}")
        if item.extra.get("parent_id"):
            meta_bits.append(f"reply to {item.extra['parent_id']}")
        if item.extra.get("non_commercial_only"):
            meta_bits.append("usage: non-commercial archive")
        if meta_bits:
            lines.append("- " + " | ".join(meta_bits))

        if public.get("frame_text"):
            lines.append("- 画面文字取样（本地 OCR，可能有误，非完整转写）")
            for row in public["frame_text"]:
                hits = row["reads"]
                lines.append(f"  - {hits[0]['at']:.2f}–{hits[-1]['at']:.2f}s · {row['text']}")
        if item.extra.get("machine_translation_zh"):
            lines.append("- 中文机译　" + item.extra["machine_translation_zh"])
        metric_bits = [
            f"{k}={v}{'*' if item.approx_metrics.get(k) else ''}"
            for k, v in item.metrics.items()
            if v is not None
        ]
        if metric_bits:
            lines.append("- metrics: " + ", ".join(metric_bits))
        if item.text:
            full = envelope.action == "post" and item.platform == "wechat" and item.provider_id == "social_sba"
            lines.append(f"- text: {clean_text(item.text, max_chars=None if full else 400)}")
        if item.transcript:
            lines.append(f"- transcript: {clean_text(item.transcript, max_chars=600)}")

        media_bits: List[str] = []
        if item.extra.get("article_products"):
            breakdown = item.extra["article_products"]
            lines.append("- WeChat: " + ", ".join(breakdown.get("delivered", [])) +
                         " · " + str(breakdown.get("charged_credits", 0)) + " credits")
        if item.extra.get("video_url"):
            media_bits.append(f"video: {item.extra['video_url']}")
        if item.extra.get("audio_url"):
            media_bits.append(f"audio: {item.extra['audio_url']}")
        elif item.extra.get("audio_urls"):
            media_bits.append(f"audio: {item.extra['audio_urls'][0]}")
        if item.extra.get("image_urls"):
            imgs = item.extra["image_urls"]
            media_bits.append(f"images({len(imgs)}): {imgs[0]}")
        if item.extra.get("live_photo_urls"):
            lps = item.extra["live_photo_urls"]
            media_bits.append(f"live_photo({len(lps)}): {lps[0]}")
        if media_bits:
            lines.append("- media: " + " | ".join(media_bits))

    if max_items is not None and len(envelope.items) > max_items:
        lines.append(f"\n... ({len(envelope.items) - max_items} more items omitted)")

    if envelope.errors:
        from ..providers.social_free.http_utils import redact_secrets, sanitize_public_target

        lines.append("\n## Errors")
        for err in envelope.errors:
            raw_tgt = err.get("target") or err.get("url") or err.get("query") or err.get("platform") or "request"
            tgt = sanitize_public_target(raw_tgt) or "request"
            code = err.get("code") or "error"
            msg = redact_secrets(err.get("message") or err.get("error") or "failed")
            lines.append(f"- `{tgt}` (`{code}`): {msg}")

    return "\n".join(lines) + "\n"
