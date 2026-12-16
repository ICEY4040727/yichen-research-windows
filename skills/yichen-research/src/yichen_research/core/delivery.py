"""Evidence for requested products, independent of route availability and billing."""
from __future__ import annotations

from typing import Iterable

from .interface import NormalizedItem, access_prompt
from .products import PRODUCTS, SEARCH_PRODUCTS


# A partial response on one input must not obscure evidence on another.
_LIMITS = {
    "search_accounts": {"identity_candidates_only", "exact_user_only"},
    "search_posts": {"query_match_unconfirmed", "indexed_links_only", "scoped_feed_only", "feed_only",
                     "exact_topic_only", "supplied_links_only"},
    "profile": {"profile_unavailable"},
    "account_posts": {"recent_posts_unavailable", "season_preview_only", "channel_videos_only",
                      "photo_posts_only", "unlinked_posts_skipped"},
    "collection": {"incomplete_collection", "season_preview_only", "discovery_feed_only"},
    "post": {"title_only", "description_only", "body_unavailable"},
    "comments": {"replies_unavailable", "public_comment_count_only", "public_comment_sample"},
    "transcript": {"transcript_unavailable"},
    "trending": {"chart_time_unconfirmed", "archive_only", "trend_links_only", "curated_collection_only"},
}

def limitation_reasons(product, warnings):
    """Only known product-specific codes may enter an exported sample."""
    return sorted({w for w in warnings if isinstance(w, str) and w in _LIMITS.get(product, ())})


# In particular, a list of links recovered from history is not a fresh read.
_LEADS = {"historical_link", "indexed_links", "snippet", "suggestion", "embed_link", "embedded_card",
          "share_metadata", "trend_link", "topic_metadata", "rss_excerpt", "season_preview"}


def _text(value) -> bool:
    return (isinstance(value, str) and bool(value.strip())
            and value.strip().lower() not in {"[deleted]", "[removed]"} and not access_prompt(value))


def _search_product(row):
    """Identify an actual list or account row, without guessing from a query or a post author."""
    extra = row.extra
    mode = extra.get("search_type")
    if isinstance(mode, str) and mode in SEARCH_PRODUCTS:
        return SEARCH_PRODUCTS[mode]
    if extra.get("_collection_member") is True or extra.get("collection_member") is True:
        return "collection"
    if row.item_type == "profile":
        return "search_accounts"
    if row.item_type == "hot_topic" or extra.get("hot_rank") is not None:
        return "trending"
    return None


def _evidence(product: str, row: NormalizedItem, action: str) -> str:
    kind, extra = row.item_type, row.extra
    scope = extra.get("content_scope")
    linked = bool(row.item_id or row.canonical_url)
    actual = _search_product(row)
    # Paid search may reuse the normalized profile/post shape. A typed hit
    # only proves the search product that returned it.
    typed = isinstance(extra.get("search_type"), str) and extra["search_type"] in SEARCH_PRODUCTS
    if actual and actual != product and (typed or product in SEARCH_PRODUCTS.values()):
        return "missing"
    if product == "transcript":
        if kind != "post" or not _text(row.transcript):
            return "missing"
        local_asr = scope == "video_local_asr" or extra.get("transcript_source") == "local_whisper"
        if local_asr and not row.public_evidence().get("speech"):
            return "limited"
        return "observed"
    if product == "comments":
        if kind != "comment":
            return "missing"
        if scope in _LEADS:
            return "limited"
        return "observed" if _text(row.text) else "limited"
    if product == "trending":
        if scope in {"aggregated_chart", "curated_collection", "music_archive", "trend_link"}:
            return "limited"
        if kind not in {"hot_topic", "topic", "post", "search_hit"}:
            return "missing"
        rank = extra.get("hot_rank")
        ranked = ((type(rank) is int and rank > 0)
                  or (isinstance(rank, str) and rank.isdecimal() and bool(rank.strip("0"))))
        # Some native boards have no published ranks. A position is valid only
        # on a board entry and must never become a rank on an ordinary result.
        pos = extra.get("position")
        ordered = actual == "trending" and type(pos) is int and pos > 0
        return "observed" if (ranked or ordered) and (_text(row.title) or _text(row.text)) else "limited"

    if product in {"profile", "search_accounts"}:
        if kind != "profile":
            if product == "search_accounts" and kind == "search_hit" and action == "search" and (
                    scope in _LEADS or extra.get("query_match") == "unverified"):
                return "limited"
            return "missing"
        if scope in _LEADS or scope in {"feed_title", "feed_identity", "post_author"}:
            return "limited"
        if product == "search_accounts":
            identity = linked or row.author_handle
            named = row.author_handle or row.author_name or row.title
            return "observed" if identity and named and extra.get("query_match") != "unverified" else "limited"
        metric = any(type(value) in (int, float) for value in row.metrics.values())
        identified = linked or row.author_handle or row.author_name or row.title
        return "observed" if identified and (metric or _text(row.text)) else "limited"

    if kind not in {"post", "search_hit"}:
        return "missing"
    if scope in _LEADS or extra.get("query_match") == "unverified":
        return "limited"
    if product == "collection":
        member = (extra.get("_collection_member") is True or extra.get("collection_member") is True
                  or scope in {"public_favorites", "episode_list"})
        return "observed" if member and linked else "limited"
    if product == "search_posts":
        if row.platform == "linkedin" and "/jobs/" in (row.canonical_url or ""):
            return "limited"
        return "observed" if linked and (_text(row.title) or _text(row.text)) else "limited"
    if kind != "post":
        return "missing"
    if product == "account_posts":
        if scope in {"discovery_feed", "community_feed", "related_videos"} or extra.get("_collection_member"):
            return "limited"
        return "observed" if linked and (_text(row.title) or _text(row.text)) else "limited"

    # Details and captions are separate deliverables. A title or a caption
    # alone is not a body, even if a successful request returned both.
    if action == "preview" or scope in {"title", "video_description", "video_metadata", "video_frame_text"}:
        return "limited"
    articles = extra.get("article_products")
    if isinstance(articles, dict):
        failed, delivered = articles.get("failed", []), articles.get("delivered", [])
        if not isinstance(failed, list) or not isinstance(delivered, list):
            return "limited"
        if any(field != "comments" for field in failed):
            return "limited"
        if "content" in delivered and not _text(row.text) and not extra.get("image_urls"):
            return "limited"
        if "metrics" in delivered and any(v is not None for v in row.metrics.values()):
            return "observed"
    if _text(row.text) or any(extra.get(k) for k in ("image_urls", "video_url", "audio_url", "audio_urls")):
        return "observed"
    return "limited"


def delivery_report(product_ids: Iterable[str], items: Iterable[NormalizedItem], *,
                    action: str = "", warnings: Iterable[str] = ()) -> dict:
    """Count substantive records only. No inference about requested totals or endpoint health."""
    rows = tuple(items)
    flags = {w for w in warnings if isinstance(w, str)}
    report = {}
    for product in product_ids:
        if not isinstance(product, str) or product not in PRODUCTS:
            continue
        states = [_evidence(product, row, action) for row in rows]
        count = states.count("observed")
        limited = "limited" in states or (count > 0 and not flags.isdisjoint(_LIMITS.get(product, ())))
        if product == "transcript" and count and count < sum(i.item_type == "post" for i in rows):
            limited = True
        state = "limited" if limited else "observed" if count else "missing"
        report[product] = {"evidence_items": count, "state": state}
    return report


def _article_fields(article, name):
    fields = article.get(name)
    if not isinstance(fields, list):
        return set()
    names = (k.get("product") if isinstance(k, dict) else k for k in fields)
    return {k for k in names if k in ("content", "metrics", "comments")}


def confirmed_empty_comments(result):
    """A legacy comment result needs an explicit list and count; never infer zero."""
    return (isinstance(result, dict) and result.get("comments") == [] and not result.get("items")
            and type(result.get("count")) is int and result["count"] == 0
            and not any(result.get(k) for k in ("partial", "failed", "error", "error_code")))


def receipt_products(action, items):
    """Older receipts lack request options. Only report demonstrable fields."""
    from .products import requested_products

    if action == "search":
        # Older receipts can omit batch.scope. Preserve the product carried by
        # the normalized rows, not the default transport mode.
        products = {_search_product(item) or "search_posts" for item in items}
        if products:
            return tuple(key for key in PRODUCTS if key in products)
    article_fields = set()
    for item in items:
        article = item.extra.get("article_products")
        if isinstance(article, dict):
            article_fields.update(_article_fields(article, "delivered"))
            article_fields.update(_article_fields(article, "failed"))
            if type(article.get("comment_count_returned")) is int:
                article_fields.add("comments")
    return requested_products(action, dict(products=article_fields,
        include_posts=any(i.item_type == "post" for i in items),
        include_transcript=any(i.transcript for i in items)))


def input_report(products, items, *, action, warnings=(), status=None, article_fields=()):
    """One input. Explicit empty evidence is distinct from a missing payload."""
    report = delivery_report(products, items, action=action, warnings=warnings)
    if status in ("failed", "pending", "empty") and not items:
        for entry in report.values():
            entry["state"] = status
        return report
    if (report.get("account_posts", {}).get("state") == "missing"
            and any(i.item_type == "profile" and type(i.metrics.get("posts")) is int
                    and i.metrics["posts"] == 0 for i in items)):
        report["account_posts"]["state"] = "empty"

    articles = [i.extra["article_products"] for i in items if isinstance(i.extra.get("article_products"), dict)]
    if articles:
        for product, fields in (("post", {"content", "metrics"}), ("comments", {"comments"})):
            if product not in report:
                continue
            entry = report[product]
            failures = sum(bool(_article_fields(a, "failed") & fields) for a in articles)
            delivered = [a for a in articles if _article_fields(a, "delivered") & fields
                         or (product == "comments" and a.get("comment_count_returned") == 0
                             and "comments" not in _article_fields(a, "failed"))]
            if failures:
                entry["state"] = ("failed" if not delivered and failures == len(articles)
                                  and not entry["evidence_items"] else "limited")
            elif len(delivered) != len(articles):
                entry["state"] = "limited" if delivered or entry["evidence_items"] else "missing"
            elif product == "post" and any(not (set(article_fields) & fields) <= _article_fields(a, "delivered")
                                           for a in articles):
                entry["state"] = "limited"
            elif product == "comments":
                counts = [a.get("comment_count_returned") for a in delivered]
                if all(n == 0 for n in counts) and not entry["evidence_items"]:
                    entry["state"] = "empty"
                elif entry["evidence_items"] and (None in counts or sum(counts) != entry["evidence_items"]):
                    entry["state"] = "limited"
    return report


def summarize_inputs(rows):
    """A successful input must not hide another pending, failed or missing one."""
    grouped = {}
    for row in rows:
        platform = grouped.setdefault(row["platform"], {})
        for key, product in row["products"].items():
            platform.setdefault(key, []).append(product)
    for platform in grouped.values():
        for key, entries in platform.items():
            states = {v["state"] for v in entries}
            if len(states) == 1:
                state = next(iter(states))
            elif states == {"observed", "empty"}:
                state = "observed"
            else:
                state = "limited"
            platform[key] = dict(state=state, evidence_items=sum(v["evidence_items"] for v in entries))
    return grouped
