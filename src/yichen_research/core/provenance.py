"""Local evidence rules, independent of pricing and credential state."""
from collections import Counter
from typing import Iterable
import re

FLAGS = ("non_commercial_only", "usage_restricted")


def _reddit_record(row):
    # Older plan results may have a post URL but no platform. Check the host,
    # never the comment text, using the same resolver as comment evidence.
    from ..providers.social_free.catalog import detect_platform_from_url
    if str(row.get("platform", "")).strip().lower() == "reddit":
        return True
    for name in ("url", "post_url", "canonical_url", "target", "source_post_url", "original_url"):
        value = row.get(name)
        if isinstance(value, str) and len(value) <= 4096:
            try:
                if detect_platform_from_url(value) == "reddit":
                    return True
            except ValueError:
                continue
    return False


# Historical receipts must keep their non-commercial restrictions on import.
FREE_RECEIPT_LABELS = frozenset({"social_free", "monid", "monid_sft"})


def _free_record(row):
    return (row.get("source_tier") == "free" or any(
        str(row.get(key) or "").strip().lower().replace("-", "_") in FREE_RECEIPT_LABELS
        for key in ("source", "provider_id", "original_source", "public_source")
    ))


def restrictions(raw, *, free=False):
    """Treat a restriction at any level as binding, including legacy discovery records."""
    if not isinstance(raw, dict):
        raise ValueError("Invalid evidence record.")
    extra = raw.get("extra") or {}
    if not isinstance(extra, dict):
        raise ValueError("Invalid evidence metadata.")
    result = {key: True for key in FLAGS if raw.get(key) or extra.get(key)}
    if (free or _free_record(raw) or _free_record(extra)) and (_reddit_record(raw) or _reddit_record(extra)):
        result["non_commercial_only"] = True
    for part in (raw, extra):
        if part.get("reference_source") or part.get("reference_home"):
            result["usage_restricted"] = True
    return result


def nested_limits(data):
    """Carry explicit flags across server envelopes, stage results and original receipts."""
    limits = {}
    pending = [(data, False, False)]
    while pending:
        row, free, reddit = pending.pop()
        if isinstance(row, (list, tuple)):
            pending.extend((child, free, reddit) for child in row)
        elif isinstance(row, dict):
            extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
            free = free or _free_record(row) or _free_record(extra)
            reddit = reddit or _reddit_record(row) or _reddit_record(extra)
            if free and reddit:
                limits["non_commercial_only"] = True
            if row.get("reference_source") or row.get("reference_home"):
                limits["usage_restricted"] = True
            for key in FLAGS:
                value = row.get(key)
                if value and str(value).strip().lower() not in ("0", "false", "off", "no", "否"):
                    limits[key] = True
            pending.extend((child, free, reddit) for child in row.values() if isinstance(child, (dict, list)))
    return limits


def enforce(flags, commercial):
    if commercial and any(flags.get(k) for k in FLAGS):
        raise ValueError("Restricted evidence is excluded from commercial use. Use separately authorised data.")


def inherit(dest, origin):
    """Union origin lists and restrictions even when the later duplicate adds no fields."""
    for field in FLAGS:
        if origin.get(field):
            dest[field] = True
    for key in ("retrieved_at", "source_credit", "public_source"):
        if origin.get(key):
            dest.setdefault(key, origin[key])
    for key in ("source_chain", "evidence_providers"):
        values = []
        for part in (dest, origin):
            entries = part.get(key)
            if isinstance(entries, list):
                values.extend(v for v in entries if isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", v))
            if key == "evidence_providers":
                name = part.get("public_source")
                if isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", name):
                    values.append(name)
        unique = list(dict.fromkeys(values))
        if unique and (key == "source_chain" or len(unique) > 1):
            dest[key] = unique


def contributions(items: Iterable):
    """Per-source delivery counts. Unknown routes are never credited to the last HTTP host."""
    from .state import IncrementalCursorStore

    counts = Counter()
    unique = {}
    restricted = Counter()
    for item in items:
        extra = item.extra
        source = extra.get("public_source") or "unattributed"
        label = item.platform + "/" + source
        counts[label] += 1
        unique.setdefault(label, set()).add(IncrementalCursorStore.item_key(item))
        if any(extra.get(k) for k in FLAGS):
            restricted[label] += 1
    return {label: dict(rows=n, distinct=len(unique[label]), restricted=restricted[label])
            for label, n in counts.items()}
