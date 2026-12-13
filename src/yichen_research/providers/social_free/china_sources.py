"""Scoped anonymous metadata, archive and collection reads for Chinese platforms."""
from __future__ import annotations

from datetime import datetime, timedelta
import re

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics, normalize_timestamp
from .discovery import PublicSourceError
from .enrichment import OPTIONAL_ERRORS
from .http_utils import HttpTransport, strip_html
from .platforms_cn import bilibili_post
from .public_data import apizero, load, require
from .quality import visible_body
from .recovery import Result


_BILI = "https://uapis.cn/api/v1/social/bilibili/"
ARTICLE = r"https://mp\.weixin\.qq\.com/s/[A-Za-z0-9_-]{16,40}"
BILI_CREATOR = r"(?:https://space\.bilibili\.com/)?([1-9][0-9]{0,17})/?"
BILI_VIDEO = r"(?:https://(?:www\.|m\.)?bilibili\.com/video/)?(BV[A-Za-z0-9]{10}|av[0-9]{1,15})/?"


def bilibili_author(target: str, transport: HttpTransport, *, include_posts: bool, limit: int,
                    collection: bool = False, live: bool = False) -> Result:
    match = re.fullmatch(BILI_CREATOR, target)
    require(match, "invalid_target")
    uid = match[1]
    items = []
    warnings = ["third_party_metadata"]
    if live:
        data = load(transport, _BILI + "liveroom", {"mid": uid})
        room = str(data.get("room_id") or "")
        require(str(data.get("uid")) == uid and room.isdigit() and int(room) and visible_body(data.get("title")))
        item = NormalizedItem("social", "social_free", "bilibili", "profile", "https://live.bilibili.com/" + room,
                              item_id=room, author_id=uid, title=visible_body(data["title"]),
                              text=clean_text(strip_html(data.get("description") or "")),
                              extra={"content_scope": "live_room"})
        return [item], {}, {"backend": "uapi_live", "warnings": ["live_room_only"]}
    if not collection:
        data = load(transport, _BILI + "userinfo", {"uid": uid})
        require(str(data.get("mid")) == uid and visible_body(data.get("name")))
        metrics, approx, missing = extract_metrics({"followers": data.get("follower"), "following": data.get("following"),
                                                     "posts": data.get("archive_count")})
        items.append(NormalizedItem("social", "social_free", "bilibili", "profile", "https://space.bilibili.com/" + uid,
                                    item_id=uid, author_id=uid, author_name=clean_text(data["name"]),
                                    title=clean_text(data["name"]), text=clean_text(data.get("sign")),
                                    metrics=metrics, approx_metrics=approx, missing_fields=missing))
    if include_posts or collection:
        try:
            listing = load(transport, _BILI + "archives", {"mid": uid, "pn": 1, "ps": 5})
            seen = set()
            # No owner is included in the listing. Resolve at most five candidate videos.
            for row in (listing.get("videos") or [])[:5]:
                bv = str(row.get("bvid") or "")
                if (bv in seen or not re.fullmatch(r"BV[A-Za-z0-9]{10}", bv)
                        or row.get("is_ugc_pay") or not visible_body(row.get("title"))):
                    continue
                seen.add(bv)
                try:
                    post = bilibili_post(bv, transport=transport, source="bili-basic")[0][0]
                except OPTIONAL_ERRORS as exc:
                    if isinstance(exc, PublicSourceError) and exc.code == "public_identity_mismatch":
                        continue
                    post = bilibili_post(bv, transport=transport, source="uapi")[0][0]
                if post.author_id == uid and post.item_id == bv and post.title == clean_text(row["title"]):
                    items.append(post)
                    if len(items) >= min(5, limit) + (0 if collection else 1):
                        break
            warnings.append("recent_posts_sample")
        except OPTIONAL_ERRORS as exc:
            if not items:
                raise
            warnings.append(exc.code if isinstance(exc, PublicSourceError) else "recent_posts_unavailable")
    require(items, "empty_result")
    return items, {"count": len(items)}, {"backend": "uapi_author", "warnings": warnings}


def douyin_author(target: str, transport: HttpTransport) -> Result:
    match = re.fullmatch(r"(?:https://www\.douyin\.com/user/)?(MS4[A-Za-z0-9_-]{20,140})/?", target)
    require(match, "invalid_target")
    uid = match[1]
    url = "https://www.douyin.com/user/" + uid
    data = apizero(transport, "douyin-user", {"url": url})
    require(data.get("sec_uid") == uid and visible_body(data.get("nickname")))
    metrics, approx, missing = extract_metrics({"followers": data.get("follower_count"),
                                                 "following": data.get("following_count"),
                                                 "posts": data.get("aweme_count")})
    item = NormalizedItem("social", "social_free", "douyin", "profile", url, item_id=uid, author_id=uid,
                          title=clean_text(data["nickname"]), author_name=clean_text(data["nickname"]),
                          author_handle=clean_text(data.get("unique_id")), text=clean_text(data.get("signature")),
                          metrics=metrics, approx_metrics=approx, missing_fields=missing,
                          extra={"content_scope": "profile_metadata"})
    return [item], {}, {"backend": "apizero_douyin", "warnings": ["third_party_metadata"]}


def public_article(target: str, transport: HttpTransport, *, archive: bool = False) -> Result:
    """No signed, parameterised, preview or private URL can be relayed."""
    require(re.fullmatch(ARTICLE, target), "invalid_target")
    if archive:
        data = apizero(transport, "wechat-archive", {"url": target, "format": "text", "timeout": 10})
        meta = data.get("meta") or {}
        body = (data.get("content") or {}).get("text")
    else:
        meta = apizero(transport, "content-extract", {"url": target})
        body = meta.get("content")
    require(meta.get("url") == target and meta.get("final_url", target) == target)
    text = visible_body(body)
    require(visible_body(meta.get("title")) and text and len(text) >= 40 and not any(
        t in text[:250] for t in ("环境异常", "请完成下方验证", "该内容已被发布者删除", "访问过于频繁")), "empty_result")
    item = NormalizedItem("social", "social_free", "wechat", "post", target,
                          title=clean_text(meta["title"]), text=text, published_at=normalize_timestamp(meta.get("publish_time")),
                          extra={"content_scope": "extracted_text"})
    return [item], {}, {"backend": "apizero_archive" if archive else "apizero_text",
                        "warnings": ["third_party_text"]}


def zhihu_list(target: str, limit: int, transport: HttpTransport) -> Result:
    match = re.fullmatch(r"(daily|related)/([1-9][0-9]{0,18})", target)
    require(match, "invalid_target")
    kind, ident = match.groups()
    daily = kind == "daily"
    if daily:
        try:
            day = datetime.strptime(ident, "%Y%m%d")
            before = (day + timedelta(days=1)).strftime("%Y%m%d")
        except (ValueError, OverflowError):
            raise PublicSourceError("invalid_target", "Use daily/YYYYMMDD.") from None
        require(len(ident) == 8, "invalid_target")
        data = load(transport, "https://daily.zhihu.com/api/4/news/before/" + before)
        require(str(data.get("date")) == ident)
        rows = data.get("stories")
        scope, base = "daily_archive", "https://daily.zhihu.com/story/"
    else:
        data = load(transport, f"https://www.zhihu.com/api/v4/questions/{ident}/similar-questions", {"limit": min(10, limit)})
        rows = data.get("data")
        scope, base = "related_questions", "https://www.zhihu.com/question/"
    seen = set()
    items = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        key = str(row.get("id") or "")
        title = visible_body(row.get("title"))
        if not key.isdigit() or not title or key in seen or (not daily and (
                key == ident or row.get("type") != "question")):
            continue
        seen.add(key)
        items.append(NormalizedItem("social", "social_free", "zhihu", "search_hit",
                                    base + key, item_id=key, title=title, extra={"content_scope": scope}))
    require(items, "empty_result")
    return items[:limit], {}, {"backend": scope, "warnings": [scope]}
