"""Separate Bilibili titles, season lists, public rooms and suggestions from general search."""
from __future__ import annotations

import re
from urllib.parse import quote

from ...core.interface import NormalizedItem
from ...core.normalize import normalize_timestamp
from .discovery import label_query_match
from .http_utils import HttpTransport, strip_html
from .public_data import load, require
from .quality import visible_body
from .recovery import Result


_API = "https://api.bilibili.com/"
_LIVE = "https://api.live.bilibili.com/room/v1/Room/"


def room(target: str, transport: HttpTransport) -> Result:
    match = re.fullmatch(r"(room|live)/([1-9][0-9]{0,17})", target)
    require(match, "invalid_target")
    mode, number = match.groups()
    if mode == "live":
        data = load(transport, _LIVE + "get_status_info_by_uids", {"uids[]": number})
        row = (data.get("data") or {}).get(number) or {}
        require(str(row.get("uid")) == number)
    else:
        data = load(transport, _LIVE + "get_info", {"room_id": number})
        row = data.get("data") or {}
        require(number in {str(row.get("room_id")), str(row.get("short_id"))})
    room_id = str(row.get("room_id") or "")
    owner = str(row.get("uid") or "")
    require(data.get("code") == 0 and room_id.isdigit() and owner.isdigit() and visible_body(row.get("title")))
    attrs = {"content_scope": "live_room"}
    if type(row.get("live_status")) is int and row["live_status"] in {0, 1, 2}:
        attrs["room_status"] = {0: "offline", 1: "live", 2: "replay"}[row["live_status"]]
    item = NormalizedItem("social", "social_free", "bilibili", "profile", "https://live.bilibili.com/" + room_id,
                          item_id=room_id, author_id=owner, title=visible_body(row["title"]),
                          author_name=visible_body(row.get("uname")), text=visible_body(strip_html(row.get("description"))),
                          extra=attrs)
    return [item], {}, {"backend": "bili-room", "warnings": ["live_room_only"]}


def suggest(query: str, limit: int, transport: HttpTransport) -> Result:
    require(re.fullmatch(r"[\w .-]{1,48}", query), "invalid_target")
    data = load(transport, "https://s.search.bilibili.com/main/suggest", {"term": query, "main_ver": "v1"})
    require(data.get("code") == 0, "public_parse_failed")
    items, seen = [], set()
    for tag in (data.get("result") or {}).get("tag") or []:
        name = visible_body(tag.get("value") or tag.get("term"))
        if not name or name in seen or query.casefold() not in name.casefold():
            continue
        seen.add(name)
        item = NormalizedItem("social", "social_free", "bilibili", "search_hit",
                              "https://search.bilibili.com/all?keyword=" + quote(name, safe=""), title=name,
                              extra={"content_scope": "suggestion"})
        label_query_match(item, query)
        items.append(item)
    require(items, "empty_result")
    return items[:limit], {}, {"backend": "bili-suggest", "warnings": ["suggestions_only"]}


def series(target: str, limit: int, transport: HttpTransport) -> Result:
    match = re.fullmatch(r"(season|season-rank)/([1-9][0-9]{0,12})", target)
    require(match, "invalid_target")
    mode, number = match.groups()
    ranking = mode == "season-rank"
    if ranking:
        require(number in {"1", "2", "3", "4", "5"}, "invalid_target")
        data = load(transport, _API + "pgc/web/rank/list", {"day": 3, "season_type": number})
        rows = (data.get("result") or {}).get("list")
    else:
        data = load(transport, _API + "pgc/view/web/season", {"season_id": number})
        season = data.get("result") or {}
        require(str(season.get("season_id")) == number)
        rows = season.get("episodes")
    require(data.get("code") == 0, "public_parse_failed")
    items, seen = [], set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        key = str(row.get("season_id") if ranking else row.get("id"))
        title = visible_body(row.get("title") if ranking else row.get("long_title") or row.get("title"))
        if not title or not key.isdigit() or key in seen:
            continue
        seen.add(key)
        tag = "ss" if ranking else "ep"
        items.append(NormalizedItem(
            "social", "social_free", "bilibili", "search_hit", "https://www.bilibili.com/bangumi/play/" + tag + key,
            item_id=tag + key, title=title, published_at=None if ranking else normalize_timestamp(row.get("pub_time")),
            extra={"content_scope": "season_ranking" if ranking else "episode_list"}))
    require(items, "empty_result")
    return items[:limit], {}, {"backend": "bili-series", "warnings": ["catalog_only"]}


def video_list(target: str, limit: int, transport: HttpTransport) -> Result:
    """Metadata of one BV lookup. Keep associations separate from search or views."""
    match = re.fullmatch(r"(tags|related)/(BV[a-zA-Z0-9]{10})", target)
    require(match, "invalid_target")
    kind, bv = match.groups()
    tags = kind == "tags"
    path = "x/tag/archive/tags" if tags else "x/web-interface/archive/related"
    data = load(transport, _API + path, {"bvid": bv})
    require(data.get("code") == 0 and isinstance(data.get("data"), list), "public_parse_failed")
    items, seen = [], set()
    for row in data["data"]:
        if not isinstance(row, dict):
            continue
        key = str(row.get("tag_id" if tags else "bvid") or "")
        title = visible_body(row.get("tag_name" if tags else "title"))
        if not title or key in seen or key == bv or row.get("state", 0) != 0:
            continue
        if tags:
            if not re.fullmatch(r"[1-9][0-9]{0,17}", key):
                continue
            link = "https://search.bilibili.com/all?keyword=" + quote(title, safe="")
        else:
            if not re.fullmatch(r"BV[a-zA-Z0-9]{10}", key) or row.get("is_ad") or row.get("is_ugc_pay"):
                continue
            link = "https://www.bilibili.com/video/" + key
        seen.add(key)
        items.append(NormalizedItem(
            "social", "social_free", "bilibili", "search_hit", link, title=title, item_id=key,
            extra={"content_scope": "video_tags" if tags else "related_videos", "parent_id": bv}))
        if len(items) >= limit:
            break
    require(items, "empty_result")
    return items, {}, {"backend": "bili-video-list", "warnings": ["catalog_only"]}


def favorites(target: str, limit: int, transport: HttpTransport) -> Result:
    """A public folder's first page contains many authors. The curator owns only the list."""
    match = re.fullmatch(r"favorites/([1-9][0-9]{0,17})", target)
    require(match, "invalid_target")
    folder = match[1]
    data = load(transport, _API + "x/v3/fav/resource/list",
                {"media_id": folder, "pn": 1, "ps": min(20, max(5, limit)), "platform": "web"})
    page = data.get("data") or {}
    info = page.get("info") or {}
    require(data.get("code") == 0 and str(info.get("id")) == folder)
    # https://github.com/bilibili-plugins/bilibili-api-collect/blob/master/docs/fav/info.md
    require(info.get("state") == 0 and type(info.get("attr")) is int and not info["attr"] & 1,
            "public_access_required")
    items, seen = [], set()
    for row in page.get("medias") or []:
        if not isinstance(row, dict) or row.get("type") != 2 or row.get("attr") != 0:
            continue
        bv = str(row.get("bvid") or "")
        title = visible_body(row.get("title"))
        if (not title or title in {"已失效视频", "已删除视频"} or not re.fullmatch(r"BV[a-zA-Z0-9]{10}", bv)
                or row.get("bv_id", bv) != bv or bv in seen):
            continue
        seen.add(bv)
        author = row.get("upper") or {}
        items.append(NormalizedItem(
            "social", "social_free", "bilibili", "search_hit", "https://www.bilibili.com/video/" + bv,
            item_id=bv, title=title, author_name=visible_body(author.get("name")),
            author_id=str(author["mid"]) if str(author.get("mid")).isdigit() else None,
            extra={"content_scope": "public_favorites", "parent_id": folder}))
        if len(items) >= limit:
            break
    require(items, "empty_result")
    return items, {}, {"backend": "bili-favorites", "warnings": ["catalog_only"]}
