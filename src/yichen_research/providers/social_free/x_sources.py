"""Secondary FxTwitter representations. These share one provider and its cooldown."""
from __future__ import annotations

import re

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics
from . import page_extract
from .http_utils import HttpTransport
from .platforms_global import _fx_asset, _fx_check_author, _fx_counts, _fx_matches, _fx_profile_page, _fx_tweet_to_item
from .public_data import load, require
from .quality import literal_post_text, visible_body
from .recovery import Result


_BASE = "https://api.fxtwitter.com/"
_PROFILE = r"(?:https://(?:www\.)?(?:twitter|x)\.com/)?@?([a-zA-Z0-9_]{1,15})/?"
POST = r"https://(?:www\.)?(?:twitter|x)\.com/([A-Za-z0-9_]{1,15})/status/([0-9]{1,24})/?"


def media(target: str, limit: int, transport: HttpTransport) -> Result:
    match = re.fullmatch(r"media/([A-Za-z0-9_]{1,15})", target)
    require(match, "invalid_target")
    name = match[1]
    data = load(transport, _BASE + "2/profile/" + name + "/media")
    require(str(data.get("code")) not in {"401", "403"}, "public_access_required")
    require(data.get("code") == 200, "public_parse_failed")
    items, seen = [], set()
    for post in data.get("results") or []:
        if not isinstance(post, dict) or not post.get("media"):
            continue
        key = str(post.get("id") or "")
        if key in seen or not _fx_matches(post, name, key):
            continue
        item = _fx_tweet_to_item(post)
        if not (item.text or item.title or item.extra.get("image_urls") or item.extra.get("video_url")):
            continue
        seen.add(key)
        item.extra["content_scope"] = "author_media"
        items.append(item)
    require(items, "empty_result")
    return items[:limit], {}, {"backend": "fx_media", "warnings": ["author_media_only"]}


def media_author(target: str, transport: HttpTransport) -> Result:
    """After two missing profiles, corroborate an author across distinct public media posts."""
    match = re.fullmatch(_PROFILE, target)
    require(match, "invalid_target")
    handle = match[1]
    data = _fx_profile_page(transport, handle, "media")
    posts = data.get("results")
    require(isinstance(posts, list), "public_parse_failed")
    authors = {}
    for post in posts[:50]:
        if not isinstance(post, dict) or not isinstance(post.get("media"), dict):
            continue
        key = str(post.get("id") or "")
        if not _fx_matches(post, handle, key):
            continue
        media = post["media"]
        if not any(isinstance(asset, dict) and _fx_asset(asset.get("url"))
                   for field in ("photos", "videos") if isinstance(media.get(field), list)
                   for asset in media[field]):
            continue
        author = post["author"]
        _fx_check_author(author, handle, linked=True)
        if key in authors:
            require(author == authors[key])
        authors[key] = author
    require(len(authors) >= 2, "empty_result")
    rows = list(authors.values())
    first = rows[0]
    require(all(str(a["id"]) == str(first["id"]) and a["name"] == first["name"] for a in rows))
    description = first.get("description")
    if not isinstance(description, str) or any(a.get("description") != description for a in rows):
        description = None
    counts = {}
    for key, field in (("followers", "followers"), ("following", "following"),
                       ("posts", "statuses"), ("likes", "likes")):
        n = first.get(field)
        if type(n) is int and n >= 0 and all(type(a.get(field)) is int and a[field] == n for a in rows):
            counts[key] = n
    text = visible_body(description)
    require(text or counts, "empty_result")
    metrics, approx, missing = extract_metrics(counts)
    name = clean_text(first["name"])
    item = NormalizedItem("social", "social_free", "x", "profile", "https://x.com/" + first["screen_name"],
                          title=name, author_name=name, text=text, author_handle=first["screen_name"],
                          item_id=str(first["id"]), author_id=str(first["id"]), metrics=metrics,
                          approx_metrics=approx, missing_fields=missing,
                          extra={"public_source": "fx-media", "content_scope": "post_author",
                                 "corroborating_posts": len(authors)})
    return [item], {}, {"backend": "fx_media_author", "warnings": ["author_media_only"]}


def literal_body(item: NormalizedItem, term: str) -> bool:
    """Remove links. A longer username or a URL containing the handle is not a match."""
    return literal_post_text(item.text or "", term)


def status_references(name: str, transport: HttpTransport) -> tuple:
    """Extract ID hints, never visit an index result or trust its text as post content."""
    require(re.fullmatch(r"[A-Za-z0-9_]{1,15}", name), "invalid_target")
    rows = page_extract.references("site:nitter.net " + name, 6, transport)
    pattern = re.compile(
        r"https?://(?:www\.)?(?:x\.com|twitter\.com|nitter\.(?:net|gq|cf))/"
        + re.escape(name) + r"/status/([0-9]{16,22})(?![0-9A-Za-z_/])", re.I)
    ids = {}
    for row in rows:
        for field in ("url", "description"):
            for key in pattern.findall(row.get(field) or ""):
                ids.setdefault(key, "https://x.com/" + name + "/status/" + key)
    return list(ids.values()), {}, {}


def search_media(name: str, limit: int, transport: HttpTransport) -> Result:
    """One media page on a matching handle. A name match alone is not a post match."""
    rows, _, _ = media("media/" + name, 20, transport)
    hits = [it for it in rows if literal_body(it, name)
            and (it.extra.get("image_urls") or it.extra.get("video_url"))]
    for it in hits:
        it.extra["public_source"] = "fx-media"
    return hits[:limit], {"examined": len(rows)}, {
        "backend": "scoped_feed", "warnings": ["scoped_feed_only", "author_media_only"],
    }


def read(target: str, action: str, transport: HttpTransport, *, chinese: bool = False) -> Result:
    if action == "profile":
        match = re.fullmatch(_PROFILE, target)
        require(match, "invalid_target")
        name = match[1]
        data = _fx_profile_page(transport, name, "member")
        row = data.get("user") or {}
        _fx_check_author(row, name)
        metrics, approx, missing = _fx_counts(row)
        item = NormalizedItem("social", "social_free", "x", "profile", "https://x.com/" + name,
                              item_id=str(row["id"]), author_handle=name, author_name=clean_text(row.get("name")),
                              title=clean_text(row.get("name")), text=visible_body(row.get("description")),
                              metrics=metrics, approx_metrics=approx, missing_fields=missing)
        return [item], {}, {"backend": "fx_user"}
    match = re.fullmatch(POST, target)
    require(match, "invalid_target")
    name, key = match.groups()
    data = load(transport, _BASE + name + "/status/" + key + ("/zh" if chinese else ""))
    require(str(data.get("code")) not in {"401", "403"}, "public_access_required")
    row = data.get("tweet") or {}
    require(data.get("code") == 200 and _fx_matches(row, name, key))
    item = _fx_tweet_to_item(row)
    require(item.title or item.text or item.extra.get("image_urls") or item.extra.get("video_url"), "empty_result")
    if chinese:
        translation = row.get("translation") or {}
        require(translation.get("target_lang") in {"zh", "zh-cn", "zh-tw"} and visible_body(translation.get("text")),
                "empty_result")
        # Never overwrite the original with a machine-generated translation.
        item.extra["machine_translation_zh"] = clean_text(translation["text"])
    return [item], {}, {"backend": "fx_status", "warnings": ["machine_translation"] if chinese else []}
