"""Keyless REST quotes and approval checks for TikTok comments."""
from __future__ import annotations

import hashlib
import json
import re
import time
from decimal import Decimal

from .client import DEFAULT_BASE_URL, SocialBatchClient


def estimate(urls: list[str], limit: int) -> tuple[str, dict]:
    # An explicit empty key also prevents ambient credentials crossing transports.
    client = SocialBatchClient(api_key="", base_url=DEFAULT_BASE_URL, timeout=15)
    return "POST /v1/quote", client.quote("comments", urls=urls, limit=limit)


def _credits(value) -> Decimal:
    if type(value) not in (int, float) or not 0 <= value < 10**12:
        raise ValueError("Invalid estimate.")
    amount = Decimal(str(value))
    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("Unexpected credit precision.")
    return amount


def checked_cost(raw: dict, urls: list[str], limit: int):
    """Reject incomplete, lower-bound, wrong-target and different-limit estimates."""
    total = len(urls)
    rows = raw.get("items")
    counts = {"total_items": total, "valid_items": total, "invalid_items": 0, "requested_limit": limit,
              "unexpanded_links": 0, "duplicate_items": 0}
    if (raw.get("action") != "comments" or not isinstance(rows, list) or len(rows) != total
            or any(type(raw.get(k)) is not int or raw[k] != v for k, v in counts.items())
            or raw.get("estimate_is_minimum") is not False):
        raise ValueError("Incomplete or mismatched quote. Check the selected links and limit.")
    summed = Decimal(0)
    for item, url in zip(rows, urls):
        if (not isinstance(item, dict) or item.get("valid") is not True or item.get("input") != url
                or item.get("platform") != "tiktok" or item.get("unexpanded") or "duplicate_of" in item
                or type(item.get("effective_limit")) is not int or not 1 <= item["effective_limit"] <= limit):
            raise ValueError("Quote has an invalid or unexpected item.")
        summed += _credits(item.get("estimated_credits"))
    if any(_credits(raw.get(k)) != summed for k in ("estimated_total_credits", "reserved_total_credits")):
        raise ValueError("Quote totals do not match the selected items.")
    return raw["reserved_total_credits"]


def _code(urls: list[str], part: str, limit: int, units: int, issued: int) -> str:
    data = json.dumps(["comments", part, urls, limit, "popular", units, issued]).encode()
    return f"{issued}-{units}-{hashlib.sha256(data).hexdigest()[:24]}"


def approval(urls: list[str], part: str, limit: int, cost, issued: int) -> str:
    return _code(urls, part, limit, int(_credits(cost) * 100), issued)


def verify_scope(code: str, urls: list[str], part: str, limit: int, budget: int) -> None:
    """Check user intent before sharing any targets. This code is not an authentication token."""
    match = re.fullmatch(r"([0-9]{10})-([0-9]{1,14})-[a-f0-9]{24}", code or "")
    if not match or type(budget) is not int or budget < 1:
        raise ValueError("Paid REST requires --confirm from the approved quote and a positive --max-credits.")
    issued, units = map(int, match.groups())
    if code != _code(urls, part, limit, units, issued) or not 0 <= time.time() - issued <= 900:
        raise ValueError("Expired or different selection. Quote again and request fresh approval.")
    if units > budget * 100:
        raise ValueError("The quoted reservation exceeds the approved budget.")


def quote_summary(source: str, raw: dict, urls: list[str], part: str, limit: int) -> dict:
    cost = checked_cost(raw, urls, limit)
    return {"source": source, "part": part, "urls": urls, "limit": limit, "sort": "popular",
            "effective_limits": [row["effective_limit"] for row in raw["items"]],
            "reserved_total_credits": cost, "submitted": False, "server_enforced_per_call_cap": False,
            "confirmation_code": approval(urls, part, limit, cost, int(time.time())),
            "valid_for_seconds": 900}
