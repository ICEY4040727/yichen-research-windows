"""Additional public charts. Preserve chart semantics and source timestamps."""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Tuple
from urllib.parse import quote, unquote, urlsplit

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text
from .http_utils import HttpTransport, PRIVATE_TEXT
from .public_data import apizero, fresh, load, require, response
from .quality import visible_body

Result = Tuple[List[NormalizedItem], Any, Dict[str, Any]]

_LINKS = {
    "weibo": r"https://s\.weibo\.com/weibo/?\?[^#]*\bq=[^#]+",
    "zhihu": r"https://www\.zhihu\.com/question/[0-9]+/?",
    "bilibili": r"https://www\.bilibili\.com/video/(BV[a-zA-Z0-9]{10})/?",
    "douyin": r"https://www\.douyin\.com/search/[^/?#]+(?:\?[^#]*)?",
    "kuaishou": r"https://www\.kuaishou\.com/short-video/[a-zA-Z0-9_-]+/?",
}
CHART_SOURCES = {
    "uapi": set(_LINKS),
    "apizero": {"bilibili", "zhihu", "weibo"},
    "xxapi": {"douyin"},
}
SPECIAL_BOARDS = {("douyin", "music-archive"): "douyin-music",
                  ("x", "global-links"): "getdaytrends"}


def chart(source: str, platform: str, board: str, limit: int, transport: HttpTransport) -> Result:
    if (platform, board) in SPECIAL_BOARDS:
        require(SPECIAL_BOARDS[platform, board] == source, "unsupported_filter")
        return _music(limit, transport) if platform == "douyin" else _global_links(limit, transport)
    require(board == "all" and platform in CHART_SOURCES.get(source, set()), "unsupported_filter")
    stamp = None
    if source == "uapi":
        data = load(transport, "https://uapis.cn/api/v1/misc/hotboard", {"type": platform})
        require(data.get("type") == platform)
        stamp = fresh(data.get("update_time"))
        rows = data.get("list") or []
    elif source == "apizero":
        data = apizero(transport, "hot-search", {"platform": platform, "limit": min(20, limit), "timeout": 10})
        stamp = fresh(data.get("generated_at"))
        selected = (data.get("platforms") or {}).get(platform) or {}
        require(platform not in (data.get("failed_platforms") or []), "empty_result")
        rows = selected.get("items") or []
    else:
        data = load(transport, "https://v2.xxapi.cn/api/douyinhot")
        require(str(data.get("code")) in {"200", "0"}, "public_parse_failed")
        rows = data.get("data") or []
        # Event timestamps cannot establish the update time of a chart.
        require(any(isinstance(r, dict) and type(r.get("event_time")) is int
                    and -300 <= time.time() - r["event_time"] <= 86400 for r in rows), "public_stale")
    seen, urls = set(), set()
    items = []
    for row in rows:
        if not isinstance(row, dict) or len(items) >= limit:
            continue
        title = visible_body(row.get("word" if source == "xxapi" else "title"))
        if not title or title.casefold() in seen:
            continue
        link = ("https://www.douyin.com/search/" + quote(title, safe="") if source == "xxapi"
                else str(row.get("url") or ""))
        if link in urls or PRIVATE_TEXT.search(unquote(link)) or not re.fullmatch(_LINKS[platform], link):
            continue
        rank = row.get({"xxapi": "position", "apizero": "rank", "uapi": "index"}[source])
        attrs = {"public_source": source, "content_scope": "aggregated_chart", "chart_updated_at": stamp}
        if type(rank) is int and 0 < rank <= 1000:
            attrs["hot_rank"] = rank
        seen.add(title.casefold())
        urls.add(link)
        is_video = platform == "bilibili"
        items.append(NormalizedItem(
            "social", "social_free", platform, "post" if is_video else "hot_topic", link, title=title,
            item_id=urlsplit(link).path.rstrip("/").split("/")[-1] if is_video else None, extra=attrs))
    require(items, "empty_result")
    warnings = ["chart_fallback_" + source]
    if not stamp:
        warnings.append("chart_time_unconfirmed")
    return items, {"count": len(items)}, {"backend": source, "warnings": warnings, "partial": True}


def _music(limit: int, transport: HttpTransport) -> Result:
    data = load(transport, "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/music/")
    require(data.get("status_code") == 0, "public_parse_failed")
    items = []
    seen = set()
    for row in data.get("music_list") or []:
        song = row.get("music_info") or {}
        sid = str(song.get("mid") or song.get("id") or "")
        if not sid.isdigit() or sid in seen or not visible_body(song.get("title")):
            continue
        seen.add(sid)
        items.append(NormalizedItem(
            "social", "social_free", "douyin", "topic", None, title=visible_body(song["title"]),
            item_id=sid, author_name=clean_text(song.get("author")),
            extra={"content_scope": "music_archive", "public_source": "douyin-music",
                   "chart_label": clean_text(data.get("active_time"), max_chars=48)}))
    require(items, "empty_result")
    return items[:limit], {}, {"backend": "douyin-music", "partial": True, "warnings": ["archive_only"]}


def _global_links(limit: int, transport: HttpTransport) -> Result:
    page = response(transport, "https://getdaytrends.com/", headers={"Accept": "text/html"}).text()
    items = []
    seen = set()
    for name in re.findall(r'href="/trend/([^/?#"]+)/?"', page):
        term = visible_body(unquote(name))
        if (not term or term.casefold() in seen or len(term) > 120 or PRIVATE_TEXT.search(term)
                or term in {".", ".."}):
            continue
        seen.add(term.casefold())
        items.append(NormalizedItem(
            "social", "social_free", "x", "search_hit", "https://x.com/search?q=" + quote(term, safe=""),
            title=term, extra={"content_scope": "trend_link", "public_source": "getdaytrends"}))
    require(items, "empty_result")
    return items[:limit], {}, {"backend": "getdaytrends", "partial": True,
                               "warnings": ["trend_links_only", "chart_time_unconfirmed"]}
