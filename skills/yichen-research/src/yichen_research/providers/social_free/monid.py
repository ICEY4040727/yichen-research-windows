"""Opt-in Monid SFT public reads. Only fixed, currently zero-priced routes."""
from __future__ import annotations

import json
import subprocess
import re
from urllib.parse import unquote, urlsplit, parse_qs

from ...core.interface import NormalizedItem, access_prompt
from ...core.normalize import clean_text, normalize_timestamp
from .catalog import detect_platform_from_url
from .discovery import PublicSourceError, label_query_match, record
from .http_utils import PRIVATE_TEXT, resolve_binary

# resource -> (input parameter, maximum rows). No caller-supplied endpoint.
ROUTES = {
    "reddit": {"search": ("query", 10), "post": ("post", 0), "comments": ("post", 25),
               "subreddit-posts": ("subreddit", 25), "user": ("handle", 0)},
    "youtube": {"search": ("query", 10), "video": ("video", 0), "comments": ("video", 20),
                "channel": ("channel", 0), "channel-videos": ("channel", 10), "transcript": ("video", 0)},
    "tiktok": {"search": ("query", 20), "video": ("video", 0), "comments": ("video", 20),
               "profile": ("handle", 0), "videos": ("handle", 10), "transcript": ("video", 0)},
}
ZERO = {"type": "PER_CALL", "amount": {"value": 0, "currency": "USD"}}


def _unavailable(code="monid_unavailable"):
    return PublicSourceError(code, "Monid free source unavailable. Check CLI login, quota or source coverage.")


def _call(runner, platform, resource, value, limit):
    key, maximum = ROUTES[platform][resource]
    path = f"/free/{platform}/{resource}"
    binary = resolve_binary("monid")
    if not binary:
        raise _unavailable("monid_not_installed")
    body = {key: value}
    if maximum:
        body["limit"] = min(limit, maximum)
    if platform == "reddit" and resource == "search":
        body["postedWithin"] = "all-time"

    def invoke(command, *args):
        try:
            rc, out, err = runner([binary, command, "-p", "sft", "-e", path, "-j", *args], 35)
            data = json.loads(out) if out else {}
        except (TimeoutError, subprocess.TimeoutExpired):
            raise _unavailable("monid_timeout" if command == "inspect" else "monid_billing_unknown") from None
        except Exception:
            raise _unavailable("monid_unavailable" if command == "inspect" else "monid_billing_unknown") from None
        if not isinstance(data, dict):
            data = {}
        if command == "run":
            bill = data.get("billing")
            report = bill.get("reportedCost") if isinstance(bill, dict) else None
            cost = report.get("value") if isinstance(report, dict) else None
            if type(cost) not in (int, float):
                if isinstance(data.get("error"), dict) and data["error"].get("code") == "NOT_FOUND":
                    raise _unavailable("monid_not_found_billing_unknown")
                raise _unavailable("monid_billing_unknown")
            if cost != 0:
                raise _unavailable("monid_nonzero_cost")
        if rc:
            reason = str(err).lower() + str(data.get("error", "")).lower()
            if any(k in reason for k in ("login", "unauthorized", "401", "not logged")):
                raise _unavailable("monid_login_required")
            if any(k in reason for k in ("quota", "rate limit", "429")):
                raise _unavailable("monid_quota_exhausted")
            raise _unavailable()
        if (data.get("provider") != "sft" or data.get("endpoint") != path
                or data.get("price") != ZERO or type(data["price"]["amount"]["value"]) not in (int, float)):
            raise _unavailable("monid_price_unverified")
        return data

    if invoke("inspect").get("method") != "POST":
        raise _unavailable("monid_price_unverified")
    res = invoke("run", "-i", json.dumps(body, ensure_ascii=False), "--wait", "25")
    response = res.get("providerResponse")
    status = response.get("httpStatus") if isinstance(response, dict) else None
    if status in (401, 403, 404, 429):
        raise _unavailable({401: "monid_login_required", 403: "public_access_required",
                            404: "monid_not_found", 429: "monid_quota_exhausted"}[status])
    if (res.get("status") != "COMPLETED" or status != 200
            or res.get("billing", {}).get("reportedCost", {}).get("value") != 0
            or not isinstance(res.get("output"), dict)):
        raise _unavailable()
    return res["output"]


def _target(platform, value, action):
    if (not value or len(value) > 200 or PRIVATE_TEXT.search(unquote(value))
            or re.search(r"[\x00-\x1f]|\S+@\S+\.\S+|(?i:bearer\s|sb_live_|sk-[a-z0-9]{12})", value)):
        raise _unavailable("invalid_target")
    if action == "search":
        if "://" in value or "://" in unquote(value):
            raise _unavailable("invalid_target")
        return value
    if value.startswith(("https://", "http://")):
        u = urlsplit(value)
        if u.username or u.password or u.port or detect_platform_from_url(value) != platform:
            raise _unavailable("invalid_target")
        if platform == "youtube" and u.path == "/watch":
            value = parse_qs(u.query).get("v", [""])[0]
        elif platform == "reddit" and action in {"post", "comments"}:
            m = re.search(r"/comments/([a-z0-9]+)", u.path)
            value = m[1] if m else ""
        else:
            value = u.path.rstrip("/").split("/")[-1]
    if platform == "reddit" and value.startswith(("r/", "u/")):
        value = value[2:]
    pattern = r"@?[\w.-]{1,100}"
    if action in {"post", "comments"}:
        pattern = {"youtube": r"[\w-]{11}", "reddit": r"[a-z0-9]+", "tiktok": r"[0-9]{10,25}"}[platform]
    if not re.fullmatch(pattern, value, re.ASCII):
        raise _unavailable("invalid_target")
    return value


def _row(p, kind, row, parent=None):
    url = row.get("url") or parent
    if isinstance(url, str) and url.startswith("http://www.youtube.com/"):
        url = "https://" + url[7:]
    if (not isinstance(url, str) or detect_platform_from_url(url) != p or not url.startswith("https://")
            or urlsplit(url).username is not None or PRIVATE_TEXT.search(unquote(url))):
        raise _unavailable("monid_invalid_source")
    author = row.get("author") or {}
    if isinstance(author, str):
        author = {"handle": author}
    title = clean_text(row.get("title") or row.get("displayName"))
    text = clean_text(row.get("text") or row.get("bio"))
    if row.get("private") or access_prompt(text or "") or access_prompt(title or ""):
        raise _unavailable("public_access_required")
    metrics = {k: row[k] for k in ("likes", "views", "comments", "shares", "replies", "followers", "following", "posts")
               if type(row.get(k)) is int and not (p == "reddit" and k == "followers")}
    extra = {"public_source": "monid-sft"}
    if p == "reddit":
        extra["non_commercial_only"] = True
    if row.get("subreddit"):
        extra["subreddit"] = row["subreddit"]
    ident = row.get("id") or row.get("channelId") or row.get("handle")
    return NormalizedItem("social", "social_free", p, kind, url, item_id=str(ident) if ident else None,
                          title=title, text=text, metrics=metrics, extra=extra,
                          author_name=clean_text(author.get("displayName") or row.get("displayName")),
                          author_handle=clean_text(author.get("handle") or row.get("handle")),
                          published_at=normalize_timestamp(row.get("postedAt")))


def read(runner, platform, action, value, limit, options):
    p = platform
    if p not in ROUTES or action not in {"search", "profile", "post", "comments", "collection"}:
        raise _unavailable("unsupported_filter")
    if (action == "collection" and p != "reddit" or options.get("include_replies")
            or options.get("limit", 1) < 1 or options.get("no_index") or options.get("within")
            or options.get("sort", "popular" if action == "comments" else "relevance")
            != ("popular" if action == "comments" else "relevance")
            or options.get("include_media") or options.get("feed_kind", "all") != "all"
            or action == "search" and options.get("search_type", "content") != "content"):
        raise _unavailable("unsupported_filter")
    original = value
    value = _target(p, value, action)
    key = {"search": "search", "post": "post" if p == "reddit" else "video",
           "comments": "comments", "collection": "subreddit-posts",
           "profile": {"tiktok": "profile", "youtube": "channel", "reddit": "user"}[p]}[action]
    attempts = options.get("_attempts")
    warnings = []

    state = options.setdefault("_monid", {})

    def get(resource):
        if "stop" in state:
            raise _unavailable(state["stop"])
        identity = (p, resource, value, limit)
        cache = state.setdefault("cache", {})
        if identity in cache:
            return cache[identity]
        try:
            data = _call(runner, p, resource, value, limit)
        except PublicSourceError as exc:
            if exc.code not in {"monid_not_found", "public_access_required"}:
                state["stop"] = exc.code
            record(attempts, "monid", exc.code)
            raise
        cache[identity] = data
        rows = next((data[k] for k in ("posts", "comments", "videos") if isinstance(data.get(k), list)), None)
        record(attempts, "monid", "ok", len(rows) if rows is not None else 1)
        return data

    data = get(key)
    if action == "collection" and str(data.get("subreddit")).casefold() != value.casefold():
        raise _unavailable("monid_target_mismatch")
    if action in {"search", "collection"}:
        kind = "search_hit" if action == "search" else "post"
        rows = data.get("posts" if p == "reddit" else "videos", [])
        items = [_row(p, kind, r) for r in rows[:limit]]
        if action == "search":
            for item in items:
                label_query_match(item, value)
            if items and all(i.extra.get("query_match") == "unverified" for i in items):
                warnings.append("query_match_unconfirmed")
    elif action == "comments":
        if str(data.get("postId" if p == "reddit" else "videoId")) != value:
            raise _unavailable("monid_target_mismatch")
        parent = {"reddit": f"https://www.reddit.com/comments/{value}/",
                  "youtube": f"https://www.youtube.com/watch?v={value}",
                  "tiktok": f"https://www.tiktok.com/video/{value}"}[p]
        if p == "tiktok" and original.startswith("https://") and "/video/" in original:
            parent = original.split("?")[0].split("#")[0]
        items = [_row(p, "comment", r, parent) for r in data.get("comments", [])[:limit]]
        warnings.append("monid_first_page")
    elif action == "post":
        if str(data.get("id")) != value:
            raise _unavailable("monid_target_mismatch")
        items = [_row(p, "post", data)]
        if options.get("include_transcript") and p != "reddit":
            try:
                transcript = get("transcript")
                if str(transcript.get("videoId")) == value:
                    items[0].transcript = clean_text(transcript.get("text"))
            except PublicSourceError:
                warnings.append("transcript_unavailable")
    else:
        handle = str(data.get("handle") or "").lstrip("@").casefold()
        if value != data.get("channelId") and value.lstrip("@").casefold() != handle:
            raise _unavailable("monid_target_mismatch")
        items = [_row(p, "profile", data)]
        if options.get("include_posts", True) and p != "reddit":
            try:
                videos = get("videos" if p == "tiktok" else "channel-videos")
                if (p == "youtube" and (not data.get("channelId") or data["channelId"] != videos.get("channelId"))
                        or p == "tiktok" and str(videos.get("handle")).lstrip("@").casefold() != handle):
                    raise _unavailable("monid_target_mismatch")
                items.extend([_row(p, "post", r) for r in videos.get("videos", [])[:limit]])
            except PublicSourceError:
                warnings.append("recent_posts_unavailable")
    return items, data, {"backend": "monid", "warnings": warnings}


def supplement(runner, p, query, limit, options, items, errors, warnings, start, error_start):
    """Keep native results on any failure. Never retry access or scope restrictions."""
    if (options.get("region") or options.get("location") or options.get("candidates") is not None
            or options.get("browser_read") or options.get("no_index") or options.get("within")):
        return
    if p not in ROUTES or any(e.get("code") not in {"empty_result", "search_unavailable", "fetch_failed", "yt_dlp_missing",
                                                      "no_results", "not_found"} for e in errors[error_start:]):
        return
    if any(a.get("outcome") in {"public_access_required", "public_login_required", "public_read_limited", "public_search_limited",
                                "browser_gate", "cooldown"} for a in options["_attempts"]):
        return
    current = items[start:]
    weak = bool(current) and all(i.extra.get("query_match") == "unverified" for i in current)
    if len(current) >= limit and not weak:
        return
    try:
        more, _, meta = read(runner, p, "search", query, limit, options)
    except Exception as exc:
        if isinstance(exc, PublicSourceError):
            warnings.append(exc.code)
        warnings.append("monid_skipped")
        return
    ids = {i.item_id for i in current if i.item_id}
    urls = {i.canonical_url for i in current}
    promoted = 0
    for item in more:
        if item.canonical_url in urls or (item.item_id and item.item_id in ids):
            continue
        if len(items) - start >= limit:
            if item.extra.get("query_match") != "literal":
                continue
            displaced = next((j for j in range(len(items) - 1, start - 1, -1)
                              if items[j].extra.get("query_match") == "unverified"), None)
            if displaced is None or len(options["_leads"]) >= 20:
                break
            options["_leads"].append(items[displaced])
            items[displaced] = item
            promoted += 1
        else:
            items.append(item)
        ids.add(item.item_id)
        urls.add(item.canonical_url)
        if len(items) - start >= limit and not weak:
            break
    added = len(items) - start - len(current) + promoted
    record(options["_attempts"], "monid", "added" if added else "duplicates", added)
    if added:
        del errors[error_start:]
        warnings.extend(meta["warnings"])

def settlement(options, errors):
    code = options["_monid"].get("stop")
    if code in {"monid_nonzero_cost", "monid_billing_unknown", "monid_not_found_billing_unknown"}:
        if not any(e.get("code") == code for e in errors):
            errors.append(dict(code=code, message="Monid stopped. Check Monid billing before retrying."))
        return {"settlement_unknown": True, "monid_alert": code}
    return {"charged_credits": 0, "charged_usd": 0.0}
