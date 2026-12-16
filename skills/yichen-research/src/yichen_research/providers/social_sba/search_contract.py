"""Scope and settlement checks shared by paid search, lookup and batch recovery."""

from __future__ import annotations

import hashlib
import json
import re

from ..social_free.catalog import normalize_platform
from .client import SocialBatchError, search_mode


TOPIC_BOARDS = frozenset(("tiktok", "douyin", "threads", "x", "weibo", "kuaishou"))


def account_row(row):
    """The server returns flat profile fields. A work ID or an author block is not an account."""
    if row.get("item_type", "profile") not in ("profile", "account", "user"):
        return False
    if re.search(r"/(?:status|posts?|video|reel|p|explore|shorts)/|/watch\?v=", str(row.get("url") or "")):
        return False
    if any(key in row for key in ("title", "author", "author_id", "author_name", "author_handle",
                                  "text", "caption", "published_at", "post_id", "video_id", "transcript")):
        return False
    for value in (row.get("id"), row.get("handle")):
        if type(value) in (str, int):
            identity = str(value).strip().lstrip("@").strip().lower()
            if identity.strip("0") and identity not in ("null", "none", "undefined", "unknown", "n/a", "-"):
                return True
    return False


def check_quote(raw, queries, mode, limit):
    """Reject a server that silently treated a specialized request as a post search."""
    if raw.get("search_type", "posts") != mode:
        raise SocialBatchError("The quote is for another search type.", code="invalid_quote")
    if mode == "posts":
        return
    rows = raw.get("items")
    if (raw.get("action") != "search" or not isinstance(rows, list) or len(rows) != len(queries)
            or raw.get("requested_limit") != (20 if limit is None else limit)):
        raise SocialBatchError("Search quote does not match the request.", code="invalid_quote")
    for query, row in zip(queries, rows):
        if not isinstance(row, dict):
            raise SocialBatchError("Malformed search quote.", code="invalid_quote")
        if row.get("valid") and (row.get("platform") != query["platform"]
                                 or row.get("canonical") != query["query"]
                                 or row.get("input", query["query"]) != query["query"]
                                 or row.get("search_type", mode) != mode):
            raise SocialBatchError("Search quote changed the target.", code="invalid_quote")


def check_terms(row, rate, limit):
    """Use the platform's current offer. Never substitute the keyword price."""
    effective = min(limit, rate["max_items"])
    unit = rate["items_per_block"]
    pages = 0 if "duplicate_of" in row else (effective + unit - 1) // unit
    if (row.get("billing_basis") != rate["billing_basis"]
            or row.get("effective_limit") != effective or row.get("billing_unit_items") != unit
            or row.get("reserved_pages") != pages or row.get("estimated_credits") != pages * rate["credits"]):
        raise SocialBatchError("The search quote and platform terms differ.", code="invalid_quote")


def _target_hash(platform, query):
    target = [normalize_platform(platform), query]
    return hashlib.sha256(json.dumps(target).encode()).hexdigest()


def binding(queries, params):
    """Save the actual paid subset in wire order, without storing the queries."""
    return dict(search_type=search_mode(params.get("search_type")), limit=params["limit"], sort=params["sort"],
                targets=[_target_hash(q["platform"], q["query"]) for q in queries])


def batch_mode(batch, jobs, expected=None, offset=0):
    """A missing marker in an old receipt is allowed. Conflicting evidence is never merged."""
    scope = batch.get("scope")
    if scope is not None and not isinstance(scope, dict):
        return None
    mode = scope.get("search_type", "posts") if scope is not None else None
    if scope is not None and mode not in ("posts", "accounts", "collection", "trending"):
        return None
    if expected:
        if (batch.get("action", "search") != "search" or batch.get("total", len(expected["targets"])) != len(expected["targets"])
                or (scope is not None and any(scope.get(k, expected[k]) != expected[k] for k in ("sort", "limit")))):
            return None
        if expected["search_type"] != "posts" and jobs and (not scope or "limit" not in scope):
            return None
    for index, job in enumerate(jobs, offset):
        if not isinstance(job, dict) or job.get("action", "search") != "search":
            return None
        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        marker = job.get("search_type", result.get("search_type", mode if scope is not None else "posts"))
        if (marker not in ("posts", "accounts", "trending", "collection")
                or (mode is not None and marker != mode) or result.get("search_type", marker) != marker):
            return None
        mode = marker
        if "billing_basis" in result and mode != "posts":
            allowed = ("searched_units", "delivered_accounts") if mode == "accounts" else ("nonempty_list",)
            if result["billing_basis"] not in allowed:
                return None
        target = job.get("target") or job.get("query") or job.get("input")
        if expected and (target or mode != "posts"):
            if (index >= len(expected["targets"]) or not isinstance(job.get("platform"), str)
                    or _target_hash(job["platform"], target) != expected["targets"][index]):
                return None
        if mode != "posts" and target and result.get("query", target) != target:
            return None
    if expected and mode is not None and mode != expected["search_type"]:
        return None
    return mode or (expected["search_type"] if expected else "posts")


def terms(entry):
    result = entry.get("result") if isinstance(entry.get("result"), dict) else {}
    terms = {}
    if result.get("billing_basis") in ("searched_units", "delivered_accounts", "nonempty_list"):
        terms["billing_basis"] = result["billing_basis"]
    units = result.get("billable_units")
    if type(units) is int and units >= 0:
        terms["billable_units"] = units
    return terms


def receipt(entry, job, mode, index):
    """Keep returned units separate from the debit. A reused result can have units and cost zero."""
    row = dict(input=index, platform=job["platform"], search_type=mode, state=job["state"],
               delivered=job["stop"] - job["start"])
    for key in ("charged_credits", "charged_usd"):
        if type(entry.get(key)) in (int, float) and entry[key] >= 0:
            row[key] = entry[key]
    for key in ("billing_basis", "billable_units"):
        if key in job:
            row[key] = job[key]
    return row
