"""Keep the public input and the requested search product together across tiers."""
from __future__ import annotations

import re

from ..social_free.catalog import PLATFORM_FUNCTION_MATRIX, normalize_platform, parse_target_with_platform


MODES = {"user": "accounts", "accounts": "accounts", "collection": "collection", "trending": "trending"}
LIST_ACTIONS = {"hot": "trending", "collection": "collection", "collections": "collection"}
_COLLECTION_IDS = {
    "youtube": r"[A-Za-z0-9_-]{10,80}",
    "tiktok": r"[1-9][0-9]{5,24}",
    "douyin": r"[1-9][0-9]{5,24}",
    "wechat_channels": r"[A-Za-z0-9_-]{5,128}@finder:[1-9][0-9]{5,24}",
}


def collection_id(platform, value):
    # A channel ID and its automatically generated uploads feed are not a playlist purchase.
    if platform == "youtube" and re.fullmatch(r"(?:UC|UU)[A-Za-z0-9_-]{22}", value):
        return False
    return platform in _COLLECTION_IDS and bool(re.fullmatch(_COLLECTION_IDS[platform], value))


def filters_match(options):
    return (options.get("board", "all") == "all" and options.get("region") is None
            and not options.get("location") and options.get("feed_kind", "all") == "all"
            and options.get("sort") in (None, "relevance") and not options.get("within"))


def query_key(raw, default=None):
    """Split only the platform prefix. Structured queries already contain a literal value."""
    fallback = normalize_platform(default)
    if isinstance(raw, dict):
        if set(raw) - {"platform", "query", "keyword"} or ("query" in raw and "keyword" in raw):
            raise ValueError("Use a single query per input. Specify search type and filters at the top level.")
        platform = normalize_platform(raw.get("platform") or fallback)
        value = raw.get("query") or raw.get("keyword") or ""
        if not isinstance(value, str):
            raise ValueError("A search query must be a string.")
        value = value.strip()
    elif isinstance(raw, str):
        platform, value = parse_target_with_platform(raw, fallback)
    else:
        raise ValueError("Supply platform:query or --platform.")
    if fallback and platform != fallback:
        raise ValueError("Conflicting search platforms.")
    return platform, value


def canonical_queries(queries, mode, default=None):
    values = []
    for raw in queries:
        p, q = query_key(raw, default)
        if p not in PLATFORM_FUNCTION_MATRIX or not q:
            raise ValueError("Supply platform:query or --platform.")
        if mode == "collection" and not collection_id(p, q):
            raise ValueError("Supply a playlist or creator collection ID. Channels needs username@finder:topic_id.")
        if mode == "trending" and q != "hot":
            raise ValueError("Use platform:hot for the default trending list.")
        values.append(p + ":" + q)
    if not values:
        raise ValueError("Supply at least one target.")
    return values


def list_queries(action, targets, options):
    if action == "hot":
        return canonical_queries([normalize_platform(p) + ":hot" for p in targets], "trending")
    return canonical_queries(targets, "collection", options.get("platform"))


def query_options(options, mode):
    # Every canonical string carries its own platform. Do not prefix it a second time.
    result = dict(options, search_type=mode)
    for name in ("platform", "board", "region", "location", "feed_kind", "sort"):
        result.pop(name, None)
    return result
