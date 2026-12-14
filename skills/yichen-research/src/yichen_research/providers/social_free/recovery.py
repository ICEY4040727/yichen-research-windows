"""Bounded public fallbacks. A feed, exact hashtag or related trend is never a full search."""
from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

from ... import __version__
from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics, normalize_timestamp
from .catalog import detect_platform_from_url
from .discovery import (PublicSourceError, _term_position, classify, is_deep_platform_content_url,
                        label_query_match, query_term, record)
from .enrichment import OPTIONAL_ERRORS
from .free_state import retry_after
from .hot import fetch_hot
from .http_utils import HttpTransport
from .platforms_cn import (kuaishou_collection, kuaishou_post, xiaohongshu_collection,
                           zhihu_suggest)
from .platforms_global import tiktok_search_user_or_topic

Result = Tuple[List[NormalizedItem], Any, Dict[str, Any]]
_REDLIB = "redlib.hbubli.cc"


def _get(transport: HttpTransport, url: str, accept: str) -> Any:
    headers = {"Accept": accept}
    if "application/rss+xml" in accept:
        headers["User-Agent"] = f"yichen-research/{__version__} (public RSS reader)"
    resp = transport("GET", url, headers, None, 12.0, False)
    if resp.status == 429:
        raise PublicSourceError("public_search_limited", "Public feed rate limited.", delay=retry_after(resp.headers))
    if resp.status in {401, 403}:
        raise PublicSourceError("public_access_required", "Anonymous feed access unavailable.")
    if resp.status != 200:
        raise PublicSourceError("public_search_unavailable", f"Public feed returned HTTP {resp.status}.")
    return resp


def subreddit_query(raw: str) -> Tuple[Optional[str], str]:
    m = re.fullmatch(r"(?:https?://(?:www\.)?reddit\.com/)?r/([A-Za-z0-9_]{1,32})/?(?:\s+(.*))?",
                     raw.strip(), re.I)
    return (m[1], (m[2] or "").strip()) if m else (None, raw.strip())


def _rss(path: str, transport: HttpTransport) -> ET.Element:
    resp = _get(transport, f"https://{_REDLIB}{path}", "application/rss+xml, application/xml")
    if len(resp.body) > 2_000_000 or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", resp.text(), re.I):
        raise PublicSourceError("public_parse_failed", "Unsupported public RSS response.")
    try:
        root = ET.fromstring(resp.text())
    except ET.ParseError:
        raise PublicSourceError("public_parse_failed", "Invalid RSS response.") from None
    if root.tag != "rss" or root.find("channel") is None:
        raise PublicSourceError("public_parse_failed", "No RSS channel.")
    return root


def reddit_user_feed(target: str, *, transport: HttpTransport) -> Result:
    path = urllib.parse.urlsplit(target).path if target.startswith(("https://", "http://")) else target
    handle = re.sub(r"^/?(?:u|user)/", "", path.strip("/"), flags=re.I).lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", handle):
        raise PublicSourceError("invalid_target", "A public Reddit handle is required.")
    root = _rss(f"/user/{handle}.rss", transport)
    title = (root.findtext("./channel/title") or "").strip()
    url = urllib.parse.urlsplit((root.findtext("./channel/link") or "").strip())
    if (title.casefold() != "u/" + handle.casefold() or url.scheme != "https"
            or url.netloc.lower() not in {_REDLIB, "www.reddit.com", "reddit.com"}
            or url.path.rstrip("/").casefold() != "/user/" + handle.casefold()
            or not any((n.findtext("author") or "").strip().casefold() == handle.casefold()
                       for n in root.findall("./channel/item")[:100])):
        raise PublicSourceError("public_identity_mismatch", "The public feed does not confirm this exact user.")
    name = title[2:]
    item = NormalizedItem("social", "social_free", "reddit", "profile", f"https://www.reddit.com/user/{name}/",
                          title=name, item_id=name, author_handle=name,
                          extra={"content_scope": "feed_identity", "non_commercial_only": True})
    return [item], {}, {"backend": "reddit_feed_identity", "warnings": ["exact_user_only"]}


def reddit_feed(query: str, *, limit: int, transport: HttpTransport, collection: bool = False) -> Result:
    sub, term = subreddit_query(query)
    if (collection and not sub) or term.startswith(("http://", "https://")):
        raise PublicSourceError("invalid_target", "Expected a public keyword or subreddit.")
    path = f"/r/{sub}.rss" if sub else "/search.rss?" + urllib.parse.urlencode({"q": term})
    root = _rss(path, transport)
    seen = set()
    hits = []
    nodes = root.findall("./channel/item")[:100]
    for node in nodes:
        title = clean_text(node.findtext("title"), 500)
        link = (node.findtext("link") or "").strip()
        if (not title or title.casefold() in {"[removed]", "[deleted]"} or
                any(c in link for c in ("\\", " ", "\n", "\r", "\t", "..", "%2f", "%2F"))):
            continue
        try:
            p = urllib.parse.urlsplit(urllib.parse.urljoin("https://" + _REDLIB + "/", link))
        except ValueError:
            continue
        if p.scheme != "https" or p.netloc.lower() not in {_REDLIB, "reddit.com", "www.reddit.com", "old.reddit.com"}:
            continue
        m = re.fullmatch(r"/r/([A-Za-z0-9_]+)/comments/([a-z0-9]+)(?:/[^/]*)?/?", p.path, re.I)
        if not m or (sub and sub.casefold() != m[1].casefold()) or m[2].lower() in seen:
            continue
        if term and _term_position(title, term) < 0:
            continue
        pid = m[2].lower()
        canonical = f"https://www.reddit.com/r/{m[1]}/comments/{pid}/"
        seen.add(pid)
        item = NormalizedItem("social", "social_free", "reddit", "post" if collection else "search_hit",
                              canonical, item_id=pid, title=title,
                              published_at=normalize_timestamp(node.findtext("pubDate")),
                              extra={"content_scope": "community_feed" if sub else "feed_title",
                                     "non_commercial_only": True, "subreddit": m[1]})
        label_query_match(item, term)
        hits.append(item)
        if len(hits) >= limit:
            break
    return hits, {"examined": len(nodes)}, {"backend": "reddit_feed", "warnings": ["feed_only"]}


def tiktok_tag_posts(query: str, *, limit: int, transport: HttpTransport) -> Result:
    term = query.removeprefix("#")
    if not re.fullmatch(r"[\w]{1,80}", term):
        return [], {}, {}
    topics, _, _ = tiktok_search_user_or_topic(term, mode="topic", limit=10, transport=transport)
    tag = next((i for i in topics if (i.title or "").casefold() == term.casefold()
                and re.fullmatch(r"[0-9]{1,24}", i.item_id or "")), None)
    if not tag:
        return [], {}, {}
    params = urllib.parse.urlencode({"challenge_id": tag.item_id, "count": min(max(limit, 5), 20), "cursor": 0})
    resp = _get(transport, "https://www.tikwm.com/api/challenge/posts?" + params, "application/json")
    payload = resp.json()
    if not isinstance(payload, dict) or payload.get("code") not in (0, "0"):
        raise PublicSourceError("public_search_unavailable", "Public topic unavailable.")
    rows = (payload.get("data") or {}).get("videos")
    if not isinstance(rows, list):
        raise PublicSourceError("public_parse_failed", "No topic videos array.")
    seen = set()
    posts = []
    pattern = re.compile(r"#" + re.escape(term) + r"(?!\w)", re.I)
    for row in rows[:30]:
        if not isinstance(row, dict) or not isinstance(row.get("author"), dict):
            continue
        pid = str(row.get("video_id") or "")
        author = row["author"]
        name = clean_text(author.get("unique_id"))
        caption = clean_text(row.get("title"))
        if (not name or not re.fullmatch(r"[\w.-]{1,64}", name) or name.endswith(".")
                or not re.fullmatch(r"[0-9]{10,24}", pid) or pid in seen or not pattern.search(caption or "")):
            continue
        seen.add(pid)
        metrics, approx, missing = extract_metrics({"views": row.get("play_count"), "likes": row.get("digg_count"),
                                                     "comments": row.get("comment_count"), "shares": row.get("share_count")})
        posts.append(NormalizedItem(
            "social", "social_free", "tiktok", "search_hit", f"https://www.tiktok.com/@{name}/video/{pid}",
            item_id=pid, text=caption, author_name=clean_text(author.get("nickname")), author_handle=name,
            published_at=normalize_timestamp(row.get("create_time")), metrics=metrics,
            approx_metrics=approx, missing_fields=missing, extra={"content_scope": "topic_posts", "query_match": "literal"}))
        if len(posts) == limit:
            break
    return posts, {"examined": len(rows)}, {"backend": "tag_posts", "warnings": ["exact_topic_only"]}


def scoped_posts(platform: str, query: str, *, limit: int, read_limit: int, transport: HttpTransport,
                 attempts: List[dict], leads: List[NormalizedItem]) -> List[NormalizedItem]:
    """Match visible titles/text only. Never insert a topic, suggestion or arbitrary chart row into posts."""
    term = query_term(platform, query, "content")
    if not term or platform not in {"douyin", "kuaishou", "weibo", "wechat", "zhihu", "xiaohongshu"}:
        return []
    found: List[NormalizedItem] = []
    if platform in {"kuaishou", "xiaohongshu"}:
        feed = kuaishou_collection if platform == "kuaishou" else xiaohongshu_collection
        scopes = ["featured_feed", "discovery_feed"] if platform == "kuaishou" else ["featured_feed"]
        for scope in scopes:
            try:
                opts = {"discovery": True} if scope == "discovery_feed" else {}
                rows, _, _ = feed(limit=50, transport=transport, **opts)
                for row in rows:
                    if (row.item_type == "post" and is_deep_platform_content_url(row.canonical_url or "", platform)
                            and any(_term_position(s or "", term) >= 0 for s in (row.title, row.text))):
                        row.item_type = "search_hit"
                        row.extra.update(content_scope=scope, query_match="literal")
                        found.append(row)
                record(attempts, scope, "ok" if found else "empty_result", len(found))
                if found:
                    return found[:limit]
            except OPTIONAL_ERRORS as exc:
                record(attempts, scope, classify(exc).code)
                if classify(exc).code in {"public_read_limited", "public_search_limited"}:
                    return []
    chart = fetch_hot(platform, limit=50, transport=transport)
    matches = [it for it in chart.items if _term_position(it.title or "", term) >= 0 and
               detect_platform_from_url(it.canonical_url or "") == platform]
    record(attempts, "hot", ("matched" if matches else "empty_result") if chart.items else "public_search_unavailable",
           len(matches))
    remaining = min(read_limit, limit, 2)
    for item in matches[:limit]:
        if platform in {"wechat", "zhihu"} and is_deep_platform_content_url(item.canonical_url or "", platform):
            item.item_type = "search_hit"
            item.extra.update(content_scope="chart_title", query_match="literal")
            found.append(item)
            continue
        item.extra.update(content_scope="trend_match", query_match="literal")
        leads.append(item)
        if platform == "kuaishou" and remaining > 0 and is_deep_platform_content_url(item.canonical_url or "", platform):
            remaining -= 1
            try:
                rows, _, _ = kuaishou_post(item.canonical_url or "", transport=transport)
                for row in rows:
                    if row.item_id == item.item_id and _term_position(row.text or "", term) >= 0:
                        row.item_type = "search_hit"
                        row.extra.update(content_scope="trend_post", query_match="literal")
                        found.append(row)
                record(attempts, "trend_post", "ok" if found else "unverified", len(found))
            except OPTIONAL_ERRORS as exc:
                record(attempts, "trend_post", classify(exc).code)
    if platform == "zhihu" and not found:
        try:
            topics, _, _ = zhihu_suggest(term, limit=min(5, limit), transport=transport)
            suggestions = [i for i in topics if _term_position(i.title or "", term) >= 0]
            for topic in suggestions:
                topic.extra.update(content_scope="suggestion", query_match="literal")
            leads.extend(suggestions)
            record(attempts, "suggest", "matched" if suggestions else "empty_result", len(suggestions))
        except OPTIONAL_ERRORS as exc:
            record(attempts, "suggest", classify(exc).code)
    return found[:limit]
