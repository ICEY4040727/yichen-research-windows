"""Public discussions. Require a target-bound parent, not just a plausible body."""
from __future__ import annotations

import re

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics, normalize_timestamp
from .http_utils import HttpTransport, strip_html
from .platforms_global import _ARCTIC_BASE, reddit_comments
from .public_data import fresh, load, require, response
from .quality import visible_body
from .recovery import Result


def _via_listing(name: str, transport: HttpTransport, *, user: bool) -> str:
    field, ref, prefix = (("author", "author_fullname", "t2_") if user else
                          ("subreddit", "subreddit_id", "t5_"))
    data = load(transport, "https://api.pullpush.io/reddit/search/submission/", {field: name, "size": 5})
    ids = {r[ref] for r in data.get("data") or [] if isinstance(r, dict)
           and str(r.get(field) or "").casefold() == name.casefold()
           and re.fullmatch(prefix + r"[a-z0-9]{1,14}", str(r.get(ref)))}
    require(ids, "empty_result")
    require(len(ids) == 1)
    return ids.pop()


def reddit_author(target: str, transport: HttpTransport, *, via_posts: bool = False) -> Result:
    m = re.fullmatch(r"(?:https://(?:www\.)?reddit\.com/)?(?:(?:u|user)/|@)?([a-zA-Z0-9_-]{1,32})/?", target)
    require(m, "invalid_target")
    name = m[1]
    if via_posts:
        uid = _via_listing(name, transport, user=True)
    else:
        posts = load(transport, _ARCTIC_BASE + "/posts/search",
                     {"author": name, "limit": 2, "sort": "desc", "fields": "author,author_fullname,id"})
        ids = {p["author_fullname"] for p in posts.get("data") or [] if isinstance(p, dict)
               and str(p.get("author")).casefold() == name.casefold()
               and re.fullmatch(r"t2_[a-z0-9]{1,14}", str(p.get("author_fullname")))}
        require(ids, "empty_result")
        require(len(ids) == 1)
        uid = ids.pop()
    users = load(transport, _ARCTIC_BASE + "/users/ids", {"ids": uid}).get("data") or []
    require(len(users) == 1 and isinstance(users[0], dict))
    row = users[0]
    require(str(row.get("author")).casefold() == name.casefold() and
            str(row.get("id") or row.get("author_fullname")) in {uid, uid[3:]})
    meta = row.get("_meta") or {}
    metrics, approx, missing = extract_metrics({"posts": meta.get("num_posts"), "comments": meta.get("num_comments")})
    item = NormalizedItem("social", "social_free", "reddit", "profile", f"https://www.reddit.com/user/{name}/",
                          item_id=uid, title=name, author_handle=name, metrics=metrics,
                          approx_metrics=approx, missing_fields=missing,
                          extra={"non_commercial_only": True, "content_scope": "archive_summary"})
    return [item], {}, {"backend": "reddit_archived_user_id", "warnings": ["exact_user_only"]}


def reddit_verified(target: str, limit: int, transport: HttpTransport, *, pullpush: bool = False) -> Result:
    m = re.fullmatch(r"(?:https://(?:www\.)?reddit\.com/(?:r/[\w-]+/)?comments/)?([a-z0-9]{2,13})(?:/[^?#]*)?", target, re.I)
    require(m, "invalid_target")
    pid = m[1].lower()
    url = "https://www.reddit.com/comments/" + pid + "/"
    expected = {}
    if pullpush:
        payload = load(transport, "https://api.pullpush.io/reddit/search/comment/",
                       {"link_id": pid, "size": min(100, limit * 3)})
    else:
        rows, _, _ = reddit_comments(url, limit=min(60, limit * 3), transport=transport)
        expected = {i.item_id: i.text for i in rows if re.fullmatch(r"[a-z0-9]+", i.item_id or "")}
        require(expected, "empty_result")
        payload = load(transport, _ARCTIC_BASE + "/comments/ids", {"ids": ",".join(expected)})
    items = []
    seen = set()
    for row in payload.get("data") or []:
        if not isinstance(row, dict) or row.get("link_id") != "t3_" + pid:
            continue
        key = str(row.get("id") or "")
        text = visible_body(row.get("body"))
        if not text or key in seen or not re.fullmatch(r"[a-z0-9]+", key):
            continue
        if not pullpush and (key not in expected or text.split() != expected[key].split()):
            continue
        seen.add(key)
        metrics, approx, missing = extract_metrics({"score": row.get("score")})
        items.append(NormalizedItem(
            "social", "social_free", "reddit", "comment", url, item_id=key, text=text,
            author_handle=clean_text(row.get("author")), published_at=normalize_timestamp(row.get("created_utc")),
            metrics=metrics, approx_metrics=approx, missing_fields=missing,
            extra={"non_commercial_only": True, "content_scope": "archived_comment",
                   "parent_id": row.get("parent_id") if re.fullmatch(r"t[13]_[a-z0-9]+", str(row.get("parent_id"))) else None}))
    require(items, "empty_result")
    return items[:limit], {}, {"backend": "pullpush" if pullpush else "arctic_by_id", "warnings": ["archive_only"]}


_HANDLE = r"([a-zA-Z0-9_.]{1,40})"
THREAD_LINK = r"https://(?:www\.)?threads\.(?:com|net)/@" + _HANDLE + r"/post/([a-zA-Z0-9_-]{1,50})/?"
_PROFILE = r"https://(?:www\.)?threads\.(?:com|net)/@" + _HANDLE + r"/?"
_FED = "https://mastodon.social/api/v1/"


def _public(row: dict) -> bool:
    return row.get("visibility") == "public" and not row.get("reblog") and not row.get("sensitive")


def _fed_author(row: dict, name: str) -> bool:
    return str((row.get("account") or {}).get("acct")).lower() in {
        name.lower() + "@threads.net", name.lower() + "@threads.com"}


def federated(target: str, action: str, limit: int, transport: HttpTransport) -> Result:
    match = re.fullmatch(THREAD_LINK, target)
    require(match, "invalid_target")
    handle, code = match.groups()
    member = load(transport, _FED + "accounts/lookup", {"acct": handle + "@threads.net"})
    aid = str(member.get("id") or "")
    require(aid.isdigit() and _fed_author({"account": member}, handle))
    rows = response(transport, _FED + "accounts/" + aid + "/statuses", {"limit": 40}).json()
    require(isinstance(rows, list), "public_parse_failed")

    def same(row: dict) -> bool:
        m = re.fullmatch(THREAD_LINK, str(row.get("url") or ""))
        return bool(m and m[1].casefold() == handle.casefold() and m[2] == code and _public(row)
                    and _fed_author(row, handle) and str(row["account"].get("id")) == aid)

    ids = {str(r.get("id")) for r in rows if isinstance(r, dict) and same(r) and str(r.get("id")).isdigit()}
    require(len(ids) == 1, "empty_result")
    root_id = ids.pop()
    endpoint = _FED + "statuses/" + root_id
    root = load(transport, endpoint)
    require(same(root) and str(root.get("id")) == root_id)
    comments = action == "comments"
    posts = (load(transport, endpoint + "/context").get("descendants") or []) if comments else [root]
    items = []
    seen = set()
    for row in posts:
        if not isinstance(row, dict) or not _public(row):
            continue
        link = str(row.get("url") or "")
        m = re.fullmatch(THREAD_LINK, link)
        if not m or not _fed_author(row, m[1]) or m[2] in seen:
            continue
        if comments and (str(row.get("in_reply_to_id")) != root_id or m[2] == code):
            continue
        text = visible_body(strip_html(row.get("content")))
        if not text:
            continue
        seen.add(m[2])
        metrics, approx, missing = extract_metrics({"likes": row.get("favourites_count"),
                                                     "comments": row.get("replies_count"), "shares": row.get("reblogs_count")})
        items.append(NormalizedItem(
            "social", "social_free", "threads", "comment" if comments else "post", link, item_id=m[2], text=text,
            author_handle=m[1], published_at=normalize_timestamp(row.get("created_at")),
            metrics=metrics, approx_metrics=approx, missing_fields=missing,
            extra={"content_scope": "federated_reply" if comments else "federated_post",
                   "parent_id": code if comments else None}))
    require(items, "empty_result")
    return items[:limit], {}, {"backend": "threads_fediverse", "warnings": ["federated_sample"]}


def carryfeed(target: str, action: str, limit: int, include_posts: bool, transport: HttpTransport) -> Result:
    match = re.fullmatch(THREAD_LINK if action == "post" else _PROFILE, target)
    if not match and action != "post":
        match = re.fullmatch(r"@?" + _HANDLE, target)
    require(match and not match[1].startswith("."), "invalid_target")
    user = match[1].casefold()
    url = "https://www.threads.com/@" + user
    data = load(transport, "https://api.carryfeed.com/api/threads/resolve", {"url": url})
    link = re.fullmatch(_PROFILE, str(data.get("canonicalUrl") or ""))
    profile = data.get("profile") or {}
    require(data.get("platform") == "threads" and data.get("kind") == "profile" and link
            and link[1].casefold() == user and str(profile.get("username")).casefold() == user
            and profile.get("isPrivate") is False)
    fresh(data.get("fetchedAt"), hours=24)
    items = []
    if action == "profile":
        counts = profile.get("metrics") or {}
        metrics, approx, missing = extract_metrics({"followers": counts.get("followers"), "posts": counts.get("posts")})
        items.append(NormalizedItem(
            "social", "social_free", "threads", "profile", url, title=clean_text(profile.get("name") or user),
            text=clean_text(profile.get("biography")), author_handle=user, metrics=metrics,
            approx_metrics=approx, missing_fields=missing, extra={"content_scope": "profile_metadata"}))
    seen = set()
    if action != "profile" or include_posts:
        for row in data.get("recentPosts") or []:
            url = str(row.get("url") or "")
            post = re.fullmatch(THREAD_LINK, url)
            if not post or post[1].casefold() != user or post[2] != row.get("shortcode") or post[2] in seen:
                continue
            if action == "post" and post[2] != match[2]:
                continue
            text = visible_body(row.get("text"))
            if not text:
                continue
            seen.add(post[2])
            items.append(NormalizedItem(
                "social", "social_free", "threads", "post", url, item_id=post[2], author_handle=user,
                text=text, published_at=normalize_timestamp(row.get("createdAt")),
                extra={"content_scope": "recent_posts_sample"}))
            if len(seen) >= limit:
                break
    require(items, "empty_result")
    return items, {}, {"backend": "carryfeed_threads", "warnings": ["public_feed_sample"]}


def reddit_submissions(target: str, limit: int, transport: HttpTransport) -> Result:
    """PullPush is an archive. Validate the returned subreddit AND each post permalink."""
    from .platforms_global import _reddit_norm_post
    match = re.fullmatch(r"(?:https://(?:www\.)?reddit\.com/)?r/([A-Za-z0-9_]{1,32})/?", target, re.I)
    require(match, "invalid_target")
    sub = match[1]
    data = load(transport, "https://api.pullpush.io/reddit/search/submission/",
                {"subreddit": sub, "size": min(100, max(limit, 5))})
    items, seen = [], set()
    for row in data.get("data") or []:
        if (not isinstance(row, dict) or str(row.get("subreddit")).casefold() != sub.casefold()
                or row.get("removed_by_category") or not visible_body(row.get("title"))):
            continue
        key = str(row.get("id") or "")
        path = str(row.get("permalink") or "")
        if not re.fullmatch(r"[a-z0-9]+", key) or key in seen or not re.fullmatch(
                rf"/r/{re.escape(sub)}/comments/{key}/[^?#/]+/?", path, re.I):
            continue
        seen.add(key)
        item = _reddit_norm_post(row, "pullpush")
        item.extra.update(content_scope="archived_post", public_source="pullpush")
        items.append(item)
    require(items, "empty_result")
    return items[:limit], {}, {"backend": "pullpush", "warnings": ["archive_only"]}


def community(target: str, limit: int, transport: HttpTransport, *, via_posts: bool = False) -> Result:
    match = re.fullmatch(r"r/([A-Za-z0-9_]{1,32})/(about|rules|wiki)", target)
    require(match, "invalid_target")
    name, section = match.groups()
    endpoint = _ARCTIC_BASE + "/subreddits/"
    base = "https://www.reddit.com/r/" + name + "/"
    items = []
    extra = {"non_commercial_only": True, "content_scope": "community_" + section}
    if section == "wiki":
        rows = load(transport, endpoint + "wikis/list", {"subreddit": name}).get("data") or []
        paths = set()
        for path in rows:
            match = re.fullmatch(rf"/r/{re.escape(name)}/wiki/([a-zA-Z0-9_/-]{{1,100}})/?", str(path), re.I)
            if not match:
                continue
            key = match[1].rstrip("/")
            if not key or key.startswith("/") or "//" in key or key in paths:
                continue
            paths.add(key)
            items.append(NormalizedItem("social", "social_free", "reddit", "search_hit",
                                        base + "wiki/" + key, title=key, extra=dict(extra)))
    elif section == "about":
        if via_posts:
            sid = _via_listing(name, transport, user=False)
            rows = load(transport, endpoint + "ids", {"ids": sid}).get("data") or []
            require(len(rows) == 1 and str(rows[0].get("id")) in {sid, sid[3:]})
        else:
            rows = load(transport, endpoint + "search", {"subreddit": name, "limit": 1}).get("data") or []
        for row in rows:
            if (row.get("subreddit_type") == "public" and str(row.get("display_name")).casefold() == name.casefold()
                    and visible_body(row.get("title"))):
                items.append(NormalizedItem("social", "social_free", "reddit", "search_hit", base,
                                            title=clean_text(row.get("title")), text=visible_body(row.get("public_description")),
                                            extra=dict(extra)))
    else:
        rows = load(transport, endpoint + "rules", {"subreddits": name}).get("data") or []
        for row in rows:
            if str(row.get("subreddit")).casefold() != name.casefold():
                continue
            for rule in row.get("rules") or []:
                if visible_body(rule.get("short_name")):
                    items.append(NormalizedItem(
                        "social", "social_free", "reddit", "search_hit", base + "about/rules",
                        title=clean_text(rule.get("short_name")), text=visible_body(rule.get("description")),
                        item_id=name.lower() + "_rule_" + str(len(items) + 1), extra=dict(extra)))
    require(items, "empty_result")
    return items[:limit], {}, {"backend": "arctic_community", "warnings": ["community_reference_only", "archive_only"]}
