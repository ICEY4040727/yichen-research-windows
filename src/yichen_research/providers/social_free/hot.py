"""Tier-1 zero-config live trending / hot-list adapters for 8+ social platforms.

All endpoints below were live-verified on 2026-12-10 ~ 2026-12-11 with zero login
and zero API key:
- douyin: 6 official web sub-boards (hot/ent/social/challenge/seeding/city)
- bilibili: popular, ranking/v2, search/square hotwords
- weibo: bare hot_band + s.weibo socialevent
- zhihu: api.zhihu.com/topstory/hot-list (<=30) + top_search
- kuaishou: GraphQL visionHotRank (50 items with associated photoIds)
- xiaohongshu: www.rednote.com/en/trends SSR (includes searchUv & noteCount; unified Xiaohongshu/RedNote)
- tiktok: TikWM /api/feed/list?region=...
- x: FxTwitter /2/trends (fallback trends24.in HTML)
- wechat: qnmlgb.tech curated articles (with chksm)
"""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from ...core.interface import NormalizedItem, ResearchEnvelope
from ...core.normalize import clean_text, compute_hygiene_stats, extract_metrics, normalize_timestamp
from .catalog import normalize_platform
from .http_utils import (
    DEFAULT_UA,
    HttpTransport,
    default_http_transport,
    extract_assigned_json,
    strip_html,
)


HOT_SUPPORTED_PLATFORMS: Tuple[str, ...] = (
    "douyin",
    "bilibili",
    "weibo",
    "zhihu",
    "kuaishou",
    "xiaohongshu",
    "tiktok",
    "x",
    "wechat",
)

# Douyin official 6 hot sub-board query params (must include Referer + version_code=170400).
DOUYIN_BOARDS: Dict[str, Dict[str, str]] = {
    "all": {"board_type": "0"},
    "ent": {"board_type": "2", "board_sub_type": "2"},
    "social": {"board_type": "2", "board_sub_type": "4"},
    "challenge": {"board_type": "2", "board_sub_type": "hotspot_challenge"},
    "seeding": {"board_type": "2", "board_sub_type": "seeding"},
    "city": {"board_type": "1", "board_sub_type": "110000"},
}


def fetch_hot(
    platform: str,
    *,
    limit: int = 30,
    board: str = "all",
    region: str = "US",
    transport: HttpTransport = default_http_transport,
) -> ResearchEnvelope:
    """Fetch zero-login trending/hot list for a supported platform."""
    plat = normalize_platform(platform)
    dispatch = {
        "douyin": _hot_douyin,
        "bilibili": _hot_bilibili,
        "weibo": _hot_weibo,
        "zhihu": _hot_zhihu,
        "kuaishou": _hot_kuaishou,
        "xiaohongshu": _hot_xiaohongshu,
        "tiktok": _hot_tiktok,
        "x": _hot_x,
        "wechat": _hot_wechat,
    }
    fn = dispatch.get(plat)
    if fn is None:
        return ResearchEnvelope(
            provider_id="social_free",
            domain="social",
            action="hot",
            status="failed",
            coverage={"platform": plat, "tier": "tier1_free"},
            billing={"charged_credits": 0, "charged_usd": 0.0},
            errors=[
                {
                    "platform": plat,
                    "code": "hot_unsupported_in_tier1",
                    "message": (
                        f"Platform '{plat}' has no verified zero-login hot list in Tier-1. "
                        f"Supported Tier-1 hot platforms: {', '.join(HOT_SUPPORTED_PLATFORMS)}."
                    ),
                }
            ],
        )
    try:
        items, raw_payload, meta = fn(limit=max(1, min(limit, 100)), board=board, region=region, transport=transport)
    except Exception as exc:
        return ResearchEnvelope(
            provider_id="social_free",
            domain="social",
            action="hot",
            status="failed",
            coverage={"platform": plat, "tier": "tier1_free", "board": board},
            billing={"charged_credits": 0, "charged_usd": 0.0},
            errors=[{"platform": plat, "code": "hot_fetch_failed", "message": str(exc)}],
        )

    return ResearchEnvelope(
        provider_id="social_free",
        domain="social",
        action="hot",
        status="completed",
        items=items[:limit],
        coverage={
            "platform": plat,
            "tier": "tier1_free",
            "returned": len(items[:limit]),
            **meta,
        },
        billing={"charged_credits": 0, "charged_usd": 0.0},
        hygiene=compute_hygiene_stats(raw_payload, items[:limit]),
    )


def _newsnow_fallback(
    newsnow_id: str,
    platform: str,
    *,
    limit: int,
    transport: HttpTransport,
    primary_err: str = "",
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    nn = transport(
        "GET",
        f"https://newsnow.busiyi.world/api/s?id={urllib.parse.quote(newsnow_id)}",
        {"Accept": "application/json"},
        None,
        15.0,
        True,
    )
    if nn.status != 200:
        raise RuntimeError(f"{platform} primary hot failed ({primary_err}) and NewsNow fallback returned HTTP {nn.status}")
    nn_payload = nn.json()
    nn_rows = nn_payload.get("items") or []
    items: List[NormalizedItem] = []
    for idx, row in enumerate(nn_rows[:limit], 1):
        extra_obj = row.get("extra") if isinstance(row.get("extra"), dict) else {}
        heat_raw = str(extra_obj.get("info") or "").replace("热度", "").strip()
        metrics, approx, missing = extract_metrics({"views": heat_raw or None})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform=platform,
                item_type="hot_topic",
                canonical_url=clean_text(row.get("url")),
                item_id=str(row.get("id") or idx),
                title=clean_text(row.get("title")),
                text=clean_text(extra_obj.get("hover"), max_chars=400),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"hot_rank": idx, "detail_text": clean_text(extra_obj.get("info"))},
            )
        )
    return items, nn_payload, {"backend": f"{platform}_newsnow_fallback", "newsnow_id": newsnow_id}


def _hot_douyin(
    *,
    limit: int,
    board: str,
    region: str,
    transport: HttpTransport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    board_key = board.lower() if board.lower() in DOUYIN_BOARDS else "all"
    params = {
        "device_platform": "webapp",
        "aid": "6383",
        "channel": "channel_pc_web",
        "detail_list": "1",
        "version_code": "170400",
        "version_name": "17.4.0",
        **DOUYIN_BOARDS[board_key],
    }
    url = "https://www.douyin.com/aweme/v1/web/hot/search/list/?" + urllib.parse.urlencode(params)
    resp = transport(
        "GET",
        url,
        {"Referer": "https://www.douyin.com/hot", "Accept": "application/json"},
        None,
        15.0,
        True,
    )
    if resp.status != 200 or not resp.body:
        return _newsnow_fallback("douyin", "douyin", limit=limit, transport=transport, primary_err=f"HTTP {resp.status}")
    payload = resp.json()
    data = payload.get("data") or {}
    words = list(data.get("word_list") or [])
    items: List[NormalizedItem] = []
    for idx, entry in enumerate(words[:limit], 1):
        word = clean_text(entry.get("word"))
        if not word:
            continue
        metrics, approx, missing = extract_metrics({"views": entry.get("hot_value")})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="douyin",
                item_type="hot_topic",
                canonical_url=f"https://www.douyin.com/hot/{urllib.parse.quote(str(entry.get('sentence_id') or word))}",
                item_id=str(entry.get("sentence_id") or idx),
                title=word,
                text=clean_text(entry.get("hot_tag") or entry.get("label")),
                published_at=normalize_timestamp(entry.get("event_time")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={
                    "hot_rank": entry.get("position") or idx,
                    "board": board_key,
                    "video_count": entry.get("video_count"),
                },
            )
        )
    return items, payload, {"backend": "douyin_web_hot_api", "board": board_key}


def _hot_bilibili(
    *,
    limit: int,
    board: str,
    region: str,
    transport: HttpTransport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    b = board.lower()
    headers = {"Referer": "https://www.bilibili.com/", "Accept": "application/json"}
    if b in {"search", "hotword"}:
        url = f"https://api.bilibili.com/x/web-interface/wbi/search/square?limit={min(limit, 50)}"
        resp = transport("GET", url, headers, None, 15.0, True)
        payload = resp.json()
        rows = (((payload.get("data") or {}).get("trending") or {}).get("list")) or []
        items: List[NormalizedItem] = []
        for idx, row in enumerate(rows[:limit], 1):
            kw = clean_text(row.get("show_name") or row.get("keyword"))
            if not kw:
                continue
            metrics, approx, missing = extract_metrics({"views": row.get("hot_id")})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="bilibili",
                    item_type="hot_topic",
                    canonical_url=f"https://search.bilibili.com/all?keyword={urllib.parse.quote(kw)}",
                    item_id=str(row.get("keyword") or idx),
                    title=kw,
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"hot_rank": row.get("position") or idx, "board": "hotword"},
                )
            )
        return items, payload, {"backend": "bilibili_search_square", "board": "hotword"}

    if b == "ranking":
        url = "https://api.bilibili.com/x/web-interface/ranking/v2?rid=0&type=all"
        backend = "bilibili_ranking_v2"
    else:
        url = f"https://api.bilibili.com/x/web-interface/popular?ps={min(limit, 50)}&pn=1"
        backend = "bilibili_popular"

    resp = transport("GET", url, headers, None, 15.0, True)
    if resp.status != 200:
        return _newsnow_fallback("bilibili-hot-search", "bilibili", limit=limit, transport=transport, primary_err=f"HTTP {resp.status}")
    payload = resp.json()
    if payload.get("code") != 0:
        return _newsnow_fallback("bilibili-hot-search", "bilibili", limit=limit, transport=transport, primary_err=f"code={payload.get('code')}")
    rows = (payload.get("data") or {}).get("list") or []
    items = []
    for idx, row in enumerate(rows[:limit], 1):
        bvid = str(row.get("bvid") or "")
        owner = row.get("owner") or {}
        stat = row.get("stat") or {}
        metrics, approx, missing = extract_metrics(
            {
                "views": stat.get("view"),
                "likes": stat.get("like"),
                "comments": stat.get("reply"),
                "shares": stat.get("share"),
                "bookmarks": stat.get("favorite"),
            }
        )
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="bilibili",
                item_type="post",
                canonical_url=f"https://www.bilibili.com/video/{bvid}/" if bvid else None,
                item_id=bvid or str(row.get("aid") or idx),
                title=clean_text(row.get("title")),
                text=clean_text(row.get("desc"), max_chars=400),
                author_name=clean_text(owner.get("name")),
                author_id=str(owner.get("mid")) if owner.get("mid") is not None else None,
                published_at=normalize_timestamp(row.get("pubdate")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={
                    "hot_rank": idx,
                    "board": b,
                    "tname": row.get("tname"),
                    "danmaku": stat.get("danmaku"),
                    "coin": stat.get("coin"),
                    "duration": row.get("duration"),
                },
            )
        )
    return items, payload, {"backend": backend, "board": b}


def _hot_weibo(
    *,
    limit: int,
    board: str,
    region: str,
    transport: HttpTransport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    if board.lower() in {"social", "socialevent", "news"}:
        s_resp = transport(
            "GET",
            "https://s.weibo.com/top/summary?cate=socialevent",
            {"User-Agent": DEFAULT_UA, "Referer": "https://s.weibo.com/top/summary"},
            None,
            15.0,
            True,
        )
        if s_resp.status == 200:
            matches = re.findall(
                r'<a[^>]+href=["\'](/weibo\?q=[^"\']+)["\'][^>]*>(.*?)</a>',
                s_resp.text(),
                re.IGNORECASE | re.DOTALL,
            )
            s_items: List[NormalizedItem] = []
            seen_w = set()
            for href, raw_t in matches:
                t = clean_text(strip_html(raw_t))
                if not t or t in seen_w or t in {"首页", "发现", "游戏", "登录"}:
                    continue
                seen_w.add(t)
                idx = len(s_items) + 1
                metrics, approx, missing = extract_metrics({})
                s_items.append(
                    NormalizedItem(
                        source_domain="social",
                        provider_id="social_free",
                        platform="weibo",
                        item_type="hot_topic",
                        canonical_url="https://s.weibo.com" + href.replace("&amp;", "&"),
                        item_id=str(idx),
                        title=t,
                        metrics=metrics,
                        approx_metrics=approx,
                        missing_fields=missing,
                        extra={"hot_rank": idx, "board": "socialevent"},
                    )
                )
                if len(s_items) >= limit:
                    break
            if s_items:
                return s_items, {"board": "socialevent", "count": len(s_items)}, {"backend": "weibo_s_socialevent", "board": "social"}

    headers = {"Referer": "https://weibo.com/hot/search", "Accept": "application/json"}
    url = "https://weibo.com/ajax/statuses/hot_band"
    resp = transport("GET", url, headers, None, 15.0, True)
    if resp.status != 200:
        return _newsnow_fallback("weibo", "weibo", limit=limit, transport=transport, primary_err=f"HTTP {resp.status}")
    payload = resp.json()
    band_list = (payload.get("data") or {}).get("band_list") or []
    items: List[NormalizedItem] = []
    for idx, entry in enumerate(band_list[:limit], 1):
        word = clean_text(entry.get("word") or entry.get("note"))
        if not word:
            continue
        metrics, approx, missing = extract_metrics({"views": entry.get("raw_hot") or entry.get("num")})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="weibo",
                item_type="hot_topic",
                canonical_url=f"https://s.weibo.com/weibo?q={urllib.parse.quote('#' + word + '#')}",
                item_id=str(entry.get("realpos") or idx),
                title=word,
                text=clean_text(entry.get("category") or entry.get("label_name")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={
                    "hot_rank": entry.get("realpos") or idx,
                    "category": entry.get("category"),
                    "flag_desc": entry.get("icon_desc"),
                },
            )
        )
    return items, payload, {"backend": "weibo_ajax_hot_band", "board": board}


def _hot_zhihu(
    *,
    limit: int,
    board: str,
    region: str,
    transport: HttpTransport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    if board.lower() == "search":
        url = "https://api.zhihu.com/search/top_search"
        resp = transport("GET", url, {"Accept": "application/json"}, None, 15.0, True)
        payload = resp.json()
        rows = (payload.get("top_search") or {}).get("words") or []
        items: List[NormalizedItem] = []
        for idx, row in enumerate(rows[:limit], 1):
            q = clean_text(row.get("display_query") or row.get("query"))
            if not q:
                continue
            metrics, approx, missing = extract_metrics({})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="zhihu",
                    item_type="hot_topic",
                    canonical_url=f"https://www.zhihu.com/search?type=content&q={urllib.parse.quote(q)}",
                    item_id=str(idx),
                    title=q,
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"hot_rank": idx, "board": "top_search"},
                )
            )
        return items, payload, {"backend": "zhihu_top_search", "board": "search"}

    url = f"https://api.zhihu.com/topstory/hot-list?limit={min(limit, 50)}"
    resp = transport("GET", url, {"Accept": "application/json"}, None, 15.0, True)
    if resp.status == 200:
        payload = resp.json()
        rows = payload.get("data") or []
        items = []
        for idx, row in enumerate(rows[:limit], 1):
            target = row.get("target") or {}
            qid = target.get("id")
            raw_url = str(target.get("url") or "")
            canonical = (
                f"https://www.zhihu.com/question/{qid}"
                if qid and ("questions" in raw_url or target.get("type") == "question")
                else raw_url.replace("api.zhihu.com/questions/", "www.zhihu.com/question/")
            )
            heat_str = str(row.get("detail_text") or "").replace("热度", "").strip()
            metrics, approx, missing = extract_metrics(
                {
                    "views": heat_str or None,
                    "comments": target.get("answer_count"),
                    "bookmarks": target.get("follower_count"),
                }
            )
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="zhihu",
                    item_type="hot_topic",
                    canonical_url=canonical or None,
                    item_id=str(qid or idx),
                    title=clean_text(target.get("title")),
                    text=clean_text(target.get("excerpt"), max_chars=400),
                    published_at=normalize_timestamp(target.get("created")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"hot_rank": idx, "detail_text": clean_text(row.get("detail_text"))},
                )
            )
        if items:
            return items, payload, {"backend": "zhihu_open_hot_list", "max_available": 30}

    # Zero-login edge-cached fallback: NewsNow public Zhihu hot feed
    nn = transport("GET", "https://newsnow.busiyi.world/api/s?id=zhihu", {"Accept": "application/json"}, None, 15.0, True)
    if nn.status != 200:
        raise RuntimeError(f"Zhihu hot-list returned HTTP {resp.status} and NewsNow fallback HTTP {nn.status}")
    nn_payload = nn.json()
    nn_rows = nn_payload.get("items") or []
    items = []
    for idx, row in enumerate(nn_rows[:limit], 1):
        extra_obj = row.get("extra") if isinstance(row.get("extra"), dict) else {}
        heat_raw = str(extra_obj.get("info") or "").replace("热度", "").strip()
        metrics, approx, missing = extract_metrics({"views": heat_raw or None})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="zhihu",
                item_type="hot_topic",
                canonical_url=clean_text(row.get("url")),
                item_id=str(row.get("id") or idx),
                title=clean_text(row.get("title")),
                text=clean_text(extra_obj.get("hover"), max_chars=400),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"hot_rank": idx, "detail_text": clean_text(extra_obj.get("info"))},
            )
        )
    return items, nn_payload, {"backend": "zhihu_newsnow_fallback"}


def _hot_kuaishou(
    *,
    limit: int,
    board: str,
    region: str,
    transport: HttpTransport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    gql_body = json.dumps(
        {
            "operationName": "visionHotRank",
            "variables": {"page": "home"},
            "query": (
                "query visionHotRank($page: String) {"
                "  visionHotRank(page: $page) {"
                "    result"
                "    items { rank name hotValue iconUrl photoIds }"
                "  }"
                "}"
            ),
        }
    ).encode("utf-8")
    resp = transport(
        "POST",
        "https://www.kuaishou.com/graphql",
        {
            "Content-Type": "application/json",
            "Referer": "https://www.kuaishou.com/?isHome=1",
            "Origin": "https://www.kuaishou.com",
        },
        gql_body,
        15.0,
        True,
    )
    if resp.status != 200:
        raise RuntimeError(f"Kuaishou visionHotRank returned HTTP {resp.status}")
    payload = resp.json()
    rows = (((payload.get("data") or {}).get("visionHotRank") or {}).get("items")) or []
    items: List[NormalizedItem] = []
    for idx, row in enumerate(rows[:limit], 1):
        name = clean_text(row.get("name"))
        if not name:
            continue
        photo_ids = list(row.get("photoIds") or [])
        first_url = (
            f"https://www.kuaishou.com/short-video/{photo_ids[0]}"
            if photo_ids
            else f"https://www.kuaishou.com/search/video?searchKey={urllib.parse.quote(name)}"
        )
        metrics, approx, missing = extract_metrics({"views": row.get("hotValue")})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="kuaishou",
                item_type="hot_topic",
                canonical_url=first_url,
                item_id=str(photo_ids[0] if photo_ids else idx),
                title=name,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={
                    "hot_rank": row.get("rank") or idx,
                    "hot_value_raw": row.get("hotValue"),
                    "photo_ids": photo_ids[:10],
                },
            )
        )
    return items, payload, {"backend": "kuaishou_graphql_visionHotRank"}


def _hot_xiaohongshu(
    *,
    limit: int,
    board: str,
    region: str,
    transport: HttpTransport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    url = "https://www.rednote.com/en/trends"
    resp = transport(
        "GET",
        url,
        {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"},
        None,
        15.0,
        True,
    )
    if resp.status != 200:
        raise RuntimeError(f"Xiaohongshu/RedNote /en/trends returned HTTP {resp.status}")
    html_text = resp.text()
    state = extract_assigned_json(html_text, "window.__INITIAL_STATE__=") or {}
    trends_state = state.get("trends") or {}
    # Live SSR uses trends.keywords; keep fallbacks for other build shapes
    raw_list: List[Dict[str, Any]] = []
    for key in ("keywords", "trendList", "hotList", "list", "topics", "items"):
        candidate = trends_state.get(key)
        if isinstance(candidate, list) and candidate:
            raw_list = candidate
            break
    if not raw_list:
        for val in trends_state.values():
            if isinstance(val, list) and val and isinstance(val[0], dict):
                raw_list = val
                break

    items: List[NormalizedItem] = []
    for idx, entry in enumerate(raw_list[:limit], 1):
        title = clean_text(entry.get("query") or entry.get("title") or entry.get("name") or entry.get("word"))
        if not title:
            continue
        slug = entry.get("queryId") or entry.get("id") or entry.get("slug") or urllib.parse.quote(title)
        metrics, approx, missing = extract_metrics(
            {
                "views": entry.get("searchUv") or entry.get("hotScore") or entry.get("score"),
                "posts": entry.get("noteCount") or entry.get("count"),
            }
        )
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="xiaohongshu",
                item_type="hot_topic",
                canonical_url=f"https://www.rednote.com/en/trends?topic={urllib.parse.quote(str(slug))}",
                item_id=str(entry.get("queryId") or entry.get("id") or idx),
                title=title,
                text=clean_text(entry.get("desc") or entry.get("summary")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={
                    "hot_rank": entry.get("rank") or idx,
                    "search_uv": entry.get("searchUv"),
                    "note_count": entry.get("noteCount"),
                },
            )
        )
    return items, trends_state, {"backend": "xiaohongshu_rednote_en_trends_ssr"}


def _hot_tiktok(
    *,
    limit: int,
    board: str,
    region: str,
    transport: HttpTransport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    params = urllib.parse.urlencode({"region": (region or "US").upper(), "count": min(limit, 30)})
    url = f"https://www.tikwm.com/api/feed/list?{params}"
    resp = transport("GET", url, {"Accept": "application/json"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"TikWM feed/list returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("code") not in (0, None):
        raise RuntimeError(f"TikWM error code={payload.get('code')}: {payload.get('msg')}")
    rows = payload.get("data") or []
    items: List[NormalizedItem] = []
    for idx, row in enumerate(rows[:limit], 1):
        vid = str(row.get("video_id") or row.get("id") or "")
        author = row.get("author") or {}
        handle = clean_text(author.get("unique_id"))
        metrics, approx, missing = extract_metrics(
            {
                "views": row.get("play_count"),
                "likes": row.get("digg_count"),
                "comments": row.get("comment_count"),
                "shares": row.get("share_count"),
                "bookmarks": row.get("collect_count"),
            }
        )
        canonical = f"https://www.tiktok.com/@{handle}/video/{vid}" if handle and vid else None
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="tiktok",
                item_type="post",
                canonical_url=canonical,
                item_id=vid or str(idx),
                title=clean_text(row.get("title"), max_chars=120),
                text=clean_text(row.get("title")),
                author_name=clean_text(author.get("nickname")),
                author_handle=handle,
                author_id=str(author.get("id")) if author.get("id") else None,
                published_at=normalize_timestamp(row.get("create_time")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={
                    "hot_rank": idx,
                    "region": (region or "US").upper(),
                    "duration": row.get("duration"),
                },
            )
        )
    return items, payload, {"backend": "tikwm_feed_list", "region": (region or "US").upper()}


def _hot_x(
    *,
    limit: int,
    board: str,
    region: str,
    transport: HttpTransport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    # Primary: FxTwitter /2/trends; Fallback: trends24.in HTML
    resp = transport("GET", "https://api.fxtwitter.com/2/trends", {"Accept": "application/json"}, None, 15.0, True)
    if resp.status == 200:
        try:
            payload = resp.json()
            raw_trends = payload.get("trends") or (payload.get("data") or {}).get("trends") or []
            if isinstance(raw_trends, list) and raw_trends:
                items: List[NormalizedItem] = []
                for idx, entry in enumerate(raw_trends[:limit], 1):
                    name = clean_text(entry.get("name") or entry.get("title") or entry.get("query"))
                    if not name:
                        continue
                    metrics, approx, missing = extract_metrics({"posts": entry.get("tweet_volume") or entry.get("posts")})
                    items.append(
                        NormalizedItem(
                            source_domain="social",
                            provider_id="social_free",
                            platform="x",
                            item_type="hot_topic",
                            canonical_url=f"https://x.com/search?q={urllib.parse.quote(name)}",
                            item_id=str(idx),
                            title=name,
                            text=clean_text(entry.get("context") or entry.get("category")),
                            metrics=metrics,
                            approx_metrics=approx,
                            missing_fields=missing,
                            extra={"hot_rank": entry.get("rank") or idx},
                        )
                    )
                if items:
                    return items, payload, {"backend": "fxtwitter_v2_trends"}
        except ValueError:
            pass

    t_resp = transport("GET", "https://trends24.in/", {"Accept": "text/html"}, None, 15.0, True)
    if t_resp.status != 200:
        raise RuntimeError(f"X trends fallback trends24.in returned HTTP {t_resp.status}")
    html_text = t_resp.text()
    matches = re.findall(
        r'<a[^>]+href=["\']https?://(?:twitter|x)\.com/search[^"\']*["\'][^>]*>(.*?)</a>',
        html_text,
        re.IGNORECASE | re.DOTALL,
    )
    if not matches:
        matches = re.findall(r'<a[^>]+class="[^"]*trend-link[^"]*"[^>]*>(.*?)</a>', html_text, re.IGNORECASE | re.DOTALL)
    seen = set()
    items = []
    for raw_name in matches:
        name = clean_text(strip_html(raw_name))
        if not name or name in seen:
            continue
        seen.add(name)
        idx = len(items) + 1
        metrics, approx, missing = extract_metrics({})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="x",
                item_type="hot_topic",
                canonical_url=f"https://x.com/search?q={urllib.parse.quote(name)}",
                item_id=str(idx),
                title=name,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"hot_rank": idx},
            )
        )
        if len(items) >= limit:
            break
    return items, {"source": "trends24.in", "count": len(items)}, {"backend": "trends24_html"}


def _hot_wechat(
    *,
    limit: int,
    board: str,
    region: str,
    transport: HttpTransport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    # Primary: curated public WeChat articles from qnmlgb.tech (links carry full chksm!)
    resp = transport("GET", "https://qnmlgb.tech/", {"Accept": "text/html"}, None, 15.0, True)
    items: List[NormalizedItem] = []
    seen = set()
    if resp.status == 200:
        html_text = resp.text()
        pattern = re.compile(
            r'<a[^>]+href=["\'](https?://mp\.weixin\.qq\.com/s[^"\']+)["\'][^>]*>(.*?)</a>',
            re.IGNORECASE | re.DOTALL,
        )
        for href, raw_title in pattern.findall(html_text):
            clean_url = href.replace("&amp;", "&")
            if clean_url in seen:
                continue
            title = clean_text(strip_html(raw_title))
            if not title:
                continue
            seen.add(clean_url)
            idx = len(items) + 1
            metrics, approx, missing = extract_metrics({})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="wechat",
                    item_type="post",
                    canonical_url=clean_url,
                    item_id=str(idx),
                    title=title,
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"hot_rank": idx, "has_chksm": "chksm=" in clean_url},
                )
            )
            if len(items) >= limit:
                break
        if items:
            return items, {"source": "qnmlgb.tech", "count": len(items)}, {"backend": "wechat_qnmlgb_curated"}

    # Fallback: TopHub WeChat 24h hot articles board
    th = transport("GET", "https://tophub.today/n/WnBe01o371", {"User-Agent": DEFAULT_UA, "Accept": "text/html"}, None, 15.0, True)
    if th.status != 200:
        raise RuntimeError(f"WeChat hot sources failed (qnmlgb HTTP {resp.status}, tophub HTTP {th.status})")
    rows = re.findall(
        r'<td class="al"><a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a></td>',
        th.text(),
        re.IGNORECASE | re.DOTALL,
    )
    for href, raw_title in rows:
        title = clean_text(strip_html(raw_title))
        if not title or title in seen:
            continue
        seen.add(title)
        idx = len(items) + 1
        full_href = href if href.startswith("http") else f"https://tophub.today{href}"
        metrics, approx, missing = extract_metrics({})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="wechat",
                item_type="hot_topic",
                canonical_url=full_href,
                item_id=str(idx),
                title=title,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"hot_rank": idx},
            )
        )
        if len(items) >= limit:
            break
    return items, {"source": "tophub_wechat_24h", "count": len(items)}, {"backend": "wechat_tophub_24h_fallback"}
