"""Zero-key public single-item preview helpers (X via FxTwitter, YouTube via oEmbed).

Lets new users verify the Agent data cleaning pipeline on 1 public URL immediately
before registering for a SocialBatchAPI key for multi-platform batch runs.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional, Tuple

from ... import __version__
from ...core.interface import NormalizedItem, ResearchEnvelope
from ...core.normalize import (
    clean_text,
    compute_hygiene_stats,
    extract_metrics,
    normalize_timestamp,
)

from ..social_free.http_utils import default_http_transport, redact_secrets

_X_STATUS_RE = re.compile(r"^https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com)/([^/]+)/status/([0-9]+)")
_YT_URL_RE = re.compile(r"^https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?v=|shorts/)|youtu\.be/)([A-Za-z0-9_-]{6,})")


def _get_json(url: str, timeout: float = 12.0) -> Dict[str, Any]:
    resp = default_http_transport(
        "GET",
        url,
        {"User-Agent": f"yichen-research-skill/{__version__}", "Accept": "application/json"},
        None,
        timeout,
        True,
    )
    if resp.status != 200:
        raise RuntimeError(f"Preview upstream returned HTTP {resp.status}")
    return resp.json()


def preview_single_url(url: str) -> ResearchEnvelope:
    """Fetch a single public X post or YouTube video without an API key."""
    url = url.strip()
    x_match = _X_STATUS_RE.match(url)
    if x_match:
        handle, tweet_id = x_match.groups()
        api_url = f"https://api.fxtwitter.com/{urllib.parse.quote(handle)}/status/{tweet_id}"
        try:
            raw = _get_json(api_url)
        except Exception as exc:
            return ResearchEnvelope(
                provider_id="social_preview",
                domain="social",
                action="preview",
                status="failed",
                errors=[{"url": url, "code": "preview_fetch_failed", "message": redact_secrets(exc)}],
            )
        tweet = raw.get("tweet") or {}
        author = tweet.get("author") or {}
        metrics, approx, missing = extract_metrics(
            {
                "views": tweet.get("views"),
                "likes": tweet.get("likes"),
                "comments": tweet.get("replies"),
                "shares": tweet.get("retweets"),
                "bookmarks": tweet.get("bookmarks"),
            }
        )
        item = NormalizedItem(
            source_domain="social",
            provider_id="social_preview",
            platform="x",
            item_type="post",
            canonical_url=tweet.get("url") or url,
            item_id=str(tweet.get("id") or tweet_id),
            title=None,
            text=clean_text(tweet.get("text")),
            author_name=clean_text(author.get("name")),
            author_handle=clean_text(author.get("screen_name") or handle),
            author_id=str(author.get("id")) if author.get("id") else None,
            published_at=normalize_timestamp(tweet.get("created_timestamp") or tweet.get("created_at")),
            metrics=metrics,
            approx_metrics=approx,
            missing_fields=missing,
        )
        return ResearchEnvelope(
            provider_id="social_preview",
            domain="social",
            action="preview",
            status="preview",
            items=[item],
            coverage={"mode": "zero_key_public_preview", "total": 1, "completed": 1},
            billing={"charged_credits": 0, "charged_usd": 0.0},
            hygiene=compute_hygiene_stats(raw, [item]),
        )

    yt_match = _YT_URL_RE.match(url)
    if yt_match:
        vid = yt_match.group(1)
        oembed_url = f"https://www.youtube.com/oembed?url={urllib.parse.quote(url, safe='')}&format=json"
        try:
            raw = _get_json(oembed_url)
        except Exception as exc:
            return ResearchEnvelope(
                provider_id="social_preview",
                domain="social",
                action="preview",
                status="failed",
                errors=[{"url": url, "code": "preview_fetch_failed", "message": redact_secrets(exc)}],
            )
        metrics, approx, missing = extract_metrics({})
        item = NormalizedItem(
            source_domain="social",
            provider_id="social_preview",
            platform="youtube",
            item_type="post",
            canonical_url=f"https://www.youtube.com/watch?v={vid}",
            item_id=vid,
            title=clean_text(raw.get("title")),
            text=None,
            author_name=clean_text(raw.get("author_name")),
            author_handle=None,
            metrics=metrics,
            approx_metrics=approx,
            missing_fields=missing,
            extra={"note": "Zero-key oEmbed preview omits metrics and transcript; set SOCIALBATCH_API_KEY for full batch data."},
        )
        return ResearchEnvelope(
            provider_id="social_preview",
            domain="social",
            action="preview",
            status="preview",
            items=[item],
            coverage={"mode": "zero_key_public_preview", "total": 1, "completed": 1},
            billing={"charged_credits": 0, "charged_usd": 0.0},
            hygiene=compute_hygiene_stats(raw, [item]),
        )

    return ResearchEnvelope(
        provider_id="social_preview",
        domain="social",
        action="preview",
        status="failed",
        errors=[
            {
                "url": url,
                "code": "preview_unsupported_platform",
                "message": (
                    "Zero-key preview only supports single public X or YouTube URLs. "
                    "Use `quote` to check batch credits for all platforms, or set SOCIALBATCH_API_KEY "
                    "(https://socialbatchapi.com/pricing)."
                ),
            }
        ],
    )
