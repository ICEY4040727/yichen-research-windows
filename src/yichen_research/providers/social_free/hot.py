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

import html
import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from ...core.interface import NormalizedItem, ResearchEnvelope
from ...core.normalize import clean_text, compute_hygiene_stats, extract_metrics, normalize_timestamp
from .catalog import normalize_platform, detect_platform_from_url
from .discovery import PublicSourceError, classify, record
from .chart_sources import CHART_SOURCES, SPECIAL_BOARDS, chart
from .enrichment import OPTIONAL_ERRORS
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

_BOARDS = {
    "douyin": set(DOUYIN_BOARDS) | {"music-archive"},
    "x": {"all", "global-links"},
    "bilibili": {"all", "popular", "ranking", "search", "hotword", "precious"},
    "weibo": {"all", "social", "socialevent", "news"},
    "zhihu": {"all", "search"},
}


def _first_value(*values: Any) -> Any:
    return next((v for v in values if v is not None and v != ""), None)


# Each fallback must describe the same type of chart. Never mix videos and hot words.
_CHART_MIRRORS = {
    ("bilibili", "hotword"): ("bilibili-hot-search", None),
    ("bilibili", "search"): ("bilibili-hot-search", None),
    ("weibo", "all"): ("weibo", "KqndgxeLl9"),
    ("zhihu", "all"): ("zhihu", "mproPpoq6O"),
    ("douyin", "all"): ("douyin", "DpQvNABoNE"),
    ("wechat", "all"): (None, "WnBe01o371"),
    **{("weibo", b): (None, "Om4ejl3vxE") for b in ("social", "socialevent", "news")},
}


def fetch_hot(
    platform: str,
    *,
    limit: int = 30,
    board: str = "all",
    region: str = "US",
    transport: HttpTransport = default_http_transport,
    attempts: Optional[List[dict]] = None,
    free_source: str = "",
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
    board = board.strip().lower()
    allowed = _BOARDS.get(plat, {"all"})
    if board not in allowed:
        return ResearchEnvelope(
            provider_id="social_free", domain="social", action="hot", status="failed",
            coverage={"platform": plat}, billing={"charged_credits": 0, "charged_usd": 0.0},
            errors=[{"platform": plat, "code": "unsupported_filter",
                     "message": f"Supported --board values for {plat} are {', '.join(sorted(allowed))}."}],
        )
    limit = max(1, min(limit, 100))
    selected = free_source or SPECIAL_BOARDS.get((plat, board), "")
    routes = [selected] if selected else ["hot"]
    if not selected:
        if (plat, board) in _CHART_MIRRORS:
            routes.append("mirrors")
        if board == "all":
            routes.extend(source for source, platforms in CHART_SOURCES.items() if plat in platforms)
    try:
        for route in routes:
            try:
                if route == "hot":
                    items, raw_payload, meta = fn(limit=limit, board=board, region=region, transport=transport)
                elif route == "mirrors":
                    items, raw_payload, meta = _chart_fallback(plat, board, limit, transport, attempts)
                else:
                    items, raw_payload, meta = chart(route, plat, board, limit, transport)
                items = [i for i in items if i.title or i.text]
                if not items:
                    raise RuntimeError("The public chart returned no entries.")
                if route != "mirrors":
                    record(attempts, route, "ok", len(items[:limit]))
                break
            except OPTIONAL_ERRORS as exc:
                failure = classify(exc)
                if route != "mirrors":
                    record(attempts, route, failure.code, wait=failure.delay or 0)
                if route == routes[-1]:
                    raise
    except Exception as exc:
        from .http_utils import redact_secrets

        return ResearchEnvelope(
            provider_id="social_free",
            domain="social",
            action="hot",
            status="failed",
            coverage={"platform": plat},
            billing={"charged_credits": 0, "charged_usd": 0.0},
            errors=[{"platform": plat, "code": exc.code if selected and isinstance(exc, PublicSourceError) else "hot_fetch_failed",
                     "message": redact_secrets(exc)}],
        )

    return ResearchEnvelope(
        provider_id="social_free",
        domain="social",
        action="hot",
        status="partial" if meta.get("partial") else "completed",
        items=items[:limit],
        coverage={
            "platform": plat,
            "returned": len(items[:limit]),
            "warnings": meta.get("warnings", []),
        },
        billing={"charged_credits": 0, "charged_usd": 0.0},
        hygiene=compute_hygiene_stats(raw_payload, items[:limit]),
    )


def _chart_link(url: str, platform: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme not in {"https", "http"} or parsed.username is not None or
                parsed.port is not None or detect_platform_from_url(url) != platform):
            return False
        if platform == "wechat":
            return parsed.hostname == "mp.weixin.qq.com" and (
                parsed.path.startswith("/s/") or (parsed.path == "/s" and bool(parsed.query)))
        return True
    except ValueError:
        return False


def _tophub_rows(page: str, platform: str, board: str) -> List[Dict[str, Any]]:
    page = re.sub(r"<script\b[^>]*>.*?</script\s*>|<!--.*?-->", "", page, flags=re.I | re.S)
    if platform == "weibo" and board != "all" and not re.search(r"<title>\s*微博社会榜", page, re.I):
        return []
    # Current tables use plain cells. Older pages wrap titles in a div or use class="al".
    row = re.compile(r'<td\b[^>]*>\s*(?:<div\b[^>]*>\s*)?<a\b[^>]*\shref=["\x27]([^"\x27]+)["\x27][^>]*>'
                     r'(.*?)</a\s*>', re.I | re.S)
    rows = []
    seen = set()
    for target, label in row.findall(page):
        url = html.unescape(target)
        if url in seen or re.fullmatch(r"\s*<i\b[^>]*>.*?</i>\s*", label, re.I | re.S):
            continue
        title = clean_text(strip_html(label))
        if title and _chart_link(url, platform):
            rows.append({"title": title, "url": url})
            seen.add(url)
    return rows


def _chart_fallback(
    platform: str, board: str, limit: int, transport: HttpTransport, attempts: Optional[List[dict]] = None,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    if (platform, board) == ("douyin", "all"):
        try:
            result = _douyin_light(limit, transport)
            record(attempts, "chart_light", "ok", len(result[0]))
            return result
        except OPTIONAL_ERRORS as exc:
            record(attempts, "chart_light", classify(exc).code)
    newsnow_id, board_id = _CHART_MIRRORS[(platform, board)]
    rows: List[Dict[str, Any]] = []
    source = "newsnow"
    if newsnow_id:
        try:
            nn = transport("GET", f"https://newsnow.busiyi.world/api/s?id={newsnow_id}",
                           {"Accept": "application/json"}, None, 10.0, True)
            payload = nn.json() if nn.status == 200 else {}
            rows = [x for x in payload.get("items") or [] if isinstance(x, dict) and
                    clean_text(x.get("title")) and _chart_link(str(x.get("url") or ""), platform)]
            outcome = "ok" if rows else "empty_result" if nn.status == 200 else "public_search_unavailable"
            record(attempts, "chart_newsnow", outcome, min(len(rows), limit))
        except OPTIONAL_ERRORS as exc:
            record(attempts, "chart_newsnow", classify(exc).code)
            rows = []
    if not rows and board_id:
        source = "tophub"
        try:
            response = transport("GET", f"https://tophub.today/n/{board_id}", {"User-Agent": DEFAULT_UA}, None, 10.0, True)
            if response.status == 200:
                rows = _tophub_rows(response.text(), platform, board)
            outcome = "ok" if rows else "empty_result" if response.status == 200 else "public_search_unavailable"
            record(attempts, "chart_tophub", outcome, min(len(rows), limit))
        except OPTIONAL_ERRORS as exc:
            record(attempts, "chart_tophub", classify(exc).code)
            raise
    if not rows:
        raise RuntimeError(f"No matching public chart available for {platform} ({board}).")
    items: List[NormalizedItem] = []
    for idx, row in enumerate(rows[:limit], 1):
        extra_obj = row.get("extra") if isinstance(row.get("extra"), dict) else {}
        heat_raw = str(extra_obj.get("info", "")).replace("热度", "").strip()
        metrics, approx, missing = extract_metrics({"heat": heat_raw or None})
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
    return items, {"items": rows}, {"backend": f"{platform}_{source}_fallback", "board": board,
                                    "warnings": [f"chart_fallback_{source}"]}


def _douyin_light(limit: int, transport: HttpTransport) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """The lightweight first-party list covers only the general chart."""
    resp = transport("GET", "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/",
                     {"Referer": "https://www.iesdouyin.com/", "Accept": "application/json"}, None, 10.0, False)
    payload = resp.json() if resp.status == 200 else {}
    if payload.get("status_code") != 0 or not isinstance(payload.get("word_list"), list):
        raise RuntimeError("No public general chart.")
    zone = timezone(timedelta(hours=8))
    stamp = datetime.strptime(payload["active_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=zone)
    if not -300 <= (datetime.now(zone) - stamp).total_seconds() <= 86400:
        raise RuntimeError("Outdated public chart.")
    items = []
    seen = set()
    for entry in payload["word_list"][:100]:
        title = clean_text(entry.get("word")) if isinstance(entry, dict) else None
        if not title or title in seen:
            continue
        seen.add(title)
        metrics, approx, missing = extract_metrics({"heat": entry.get("hot_value")})
        items.append(NormalizedItem(
            "social", "social_free", "douyin", "hot_topic",
            "https://www.douyin.com/search/" + urllib.parse.quote(title, safe=""), title=title,
            metrics=metrics, approx_metrics=approx, missing_fields=missing,
            extra={"hot_rank": len(items) + 1, "chart_updated_at": stamp.isoformat(), "content_scope": "general_chart"}))
        if len(items) >= limit:
            break
    if not items:
        raise RuntimeError("Empty public chart.")
    return items, {"count": len(items)}, {"backend": "douyin_light", "warnings": ["chart_fallback_light"]}


def _hot_douyin(
    *,
    limit: int,
    board: str,
    region: str,
    transport: HttpTransport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    board_key = board.lower()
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
        if board_key != "all":
            raise RuntimeError(f"Douyin {board_key} chart unavailable. No general chart was substituted.")
        raise RuntimeError("Douyin public chart unavailable.")
    payload = resp.json()
    data = payload.get("data") or {}
    words = list(data.get("word_list") or [])
    items: List[NormalizedItem] = []
    for idx, entry in enumerate(words[:limit], 1):
        word = clean_text(entry.get("word"))
        if not word:
            continue
        metrics, approx, missing = extract_metrics({"heat": entry.get("hot_value")})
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
        payload = resp.json() if resp.status == 200 and resp.body else {}
        rows = (((payload.get("data") or {}).get("trending") or {}).get("list")) or []
        if not rows or payload.get("code", 0) != 0:
            raise RuntimeError("Bilibili hot words unavailable.")
        items: List[NormalizedItem] = []
        for idx, row in enumerate(rows[:limit], 1):
            kw = clean_text(row.get("show_name") or row.get("keyword"))
            if not kw:
                continue
            metrics, approx, missing = extract_metrics({})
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

    if b == "precious":
        url = "https://api.bilibili.com/x/web-interface/popular/precious?page=1&page_size=5"
        backend = "bilibili_precious"
    elif b == "ranking":
        url = "https://api.bilibili.com/x/web-interface/ranking/v2?rid=0&type=all"
        backend = "bilibili_ranking_v2"
    else:
        url = f"https://api.bilibili.com/x/web-interface/popular?ps={min(limit, 50)}&pn=1"
        backend = "bilibili_popular"

    resp = transport("GET", url, headers, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Bilibili video chart returned HTTP {resp.status}. Use --board hotword for keywords.")
    payload = resp.json()
    if payload.get("code") != 0:
        raise RuntimeError("Bilibili video chart is unavailable. Use --board hotword for keywords.")
    rows = (payload.get("data") or {}).get("list") or []
    items = []
    for idx, row in enumerate(rows[:limit], 1):
        bvid = str(row.get("bvid") or "")
        if b == "precious" and not re.fullmatch(r"BV[A-Za-z0-9]{10}", bvid):
            continue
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
    if b == "precious":
        for item in items:
            item.extra.update(content_scope="curated_collection", public_source="bili-precious")
            item.extra.pop("hot_rank", None)
        return items, payload, {"backend": backend, "partial": True, "warnings": ["curated_collection_only"]}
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
        raise RuntimeError("Weibo social chart unavailable. Request --board all separately for general trends.")

    headers = {"Referer": "https://weibo.com/hot/search", "Accept": "application/json"}
    url = "https://weibo.com/ajax/statuses/hot_band"
    resp = transport("GET", url, headers, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError("Weibo general chart unavailable.")
    payload = resp.json()
    band_list = (payload.get("data") or {}).get("band_list") or []
    items: List[NormalizedItem] = []
    for idx, entry in enumerate(band_list[:limit], 1):
        word = clean_text(entry.get("word") or entry.get("note"))
        if not word:
            continue
        metrics, approx, missing = extract_metrics({"heat": _first_value(entry.get("raw_hot"), entry.get("num"))})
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
                    "heat": heat_str or None,
                    "answers": target.get("answer_count"),
                    "question_followers": target.get("follower_count"),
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

    raise RuntimeError("Zhihu public chart unavailable.")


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
        metrics, approx, missing = extract_metrics({"heat": row.get("hotValue")})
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
        raise RuntimeError(f"Xiaohongshu hot trends returned HTTP {resp.status}")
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
        slug = entry.get("queryId") or entry.get("id") or entry.get("slug") or title
        metrics, approx, missing = extract_metrics(
            {
                "search_users": entry.get("searchUv"),
                "heat": _first_value(entry.get("hotScore"), entry.get("score")),
                "posts": _first_value(entry.get("noteCount"), entry.get("count")),
            }
        )
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="xiaohongshu",
                item_type="hot_topic",
                canonical_url=f"https://www.rednote.com/en/trends?topic={urllib.parse.quote(str(slug), safe='')}",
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
        raise RuntimeError(f"TikTok hot feed returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("code") not in (0, None):
        raise RuntimeError("TikTok hot feed temporarily unavailable.")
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
                    metrics, approx, missing = extract_metrics({"posts": _first_value(entry.get("tweet_volume"), entry.get("posts"))})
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
    return items, {"source": "trends24.in", "count": len(items)}, {"backend": "trends24_html",
                                                                "warnings": ["chart_fallback_trends24"]}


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
            clean_url = "https:" + href.split(":", 1)[1].replace("&amp;", "&")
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
                    extra={"hot_rank": idx, "content_scope": "curated_collection"},
                )
            )
            if len(items) >= limit:
                break
    return items, {"count": len(items)}, {"backend": "wechat_curated_articles"}
