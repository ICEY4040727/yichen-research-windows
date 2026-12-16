"""Canonical social platform and product catalog, plus transport compatibility views."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from copy import deepcopy

from ...core.products import PRODUCTS, PAID_PRODUCTS, SEARCH_TARIFFS, rate_details, tariff_field
from .product_sources import source_info


CN_PLATFORMS: Tuple[str, ...] = (
    "bilibili",
    "weibo",
    "wechat",
    "zhihu",
    "douyin",
    "xiaohongshu",
    "wechat_channels",
    "kuaishou",
)

GLOBAL_PLATFORMS: Tuple[str, ...] = (
    "youtube",
    "reddit",
    "x",
    "tiktok",
    "linkedin",
    "instagram",
    "facebook",
    "threads",
)

ALL_SOCIAL_PLATFORMS: Tuple[str, ...] = CN_PLATFORMS + GLOBAL_PLATFORMS

PLATFORM_DISPLAY_NAMES: Dict[str, str] = {
    "bilibili": "Bilibili (B站)",
    "weibo": "Weibo (微博)",
    "wechat": "WeChat Official Account (微信公众号)",
    "zhihu": "Zhihu (知乎)",
    "douyin": "Douyin (抖音)",
    "xiaohongshu": "Xiaohongshu / RedNote (小红书)",
    "wechat_channels": "WeChat Channels (微信视频号)",
    "kuaishou": "Kuaishou (快手)",
    "youtube": "YouTube",
    "reddit": "Reddit",
    "x": "X (Twitter)",
    "tiktok": "TikTok",
    "linkedin": "LinkedIn (领英)",
    "instagram": "Instagram",
    "facebook": "Facebook",
    "threads": "Threads",
}

# Aliases (note: rednote / rednote.com are unified under canonical `xiaohongshu`).
PLATFORM_ALIASES: Dict[str, str] = {
    "bili": "bilibili",
    "b站": "bilibili",
    "哔哩哔哩": "bilibili",
    "wb": "weibo",
    "微博": "weibo",
    "wechat_mp": "wechat",
    "mp_weixin": "wechat",
    "wechat_oa": "wechat",
    "gzh": "wechat",
    "公众号": "wechat",
    "微信公众号": "wechat",
    "知乎": "zhihu",
    "dy": "douyin",
    "抖音": "douyin",
    "xhs": "xiaohongshu",
    "小红书": "xiaohongshu",
    "rednote": "xiaohongshu",
    "rednote.com": "xiaohongshu",
    "小红书国际版": "xiaohongshu",
    "sph": "wechat_channels",
    "channels": "wechat_channels",
    "视频号": "wechat_channels",
    "微信视频号": "wechat_channels",
    "ks": "kuaishou",
    "快手": "kuaishou",
    "yt": "youtube",
    "油管": "youtube",
    "红迪": "reddit",
    "twitter": "x",
    "x.com": "x",
    "推特": "x",
    "tt": "tiktok",
    "li": "linkedin",
    "领英": "linkedin",
    "ig": "instagram",
    "ins": "instagram",
    "fb": "facebook",
    "脸书": "facebook",
    "threads.net": "threads",
    "threads.com": "threads",
}

# Legacy imports only. Never use these codes to decide coverage.
FUNCTION_CODES: Dict[str, str] = {
    "F01": "Keyword search (posts/videos/articles/jobs)",
    "F02": "Account/creator/topic search",
    "F03": "Live trending / hot lists",
    "F04": "Creator / company profile metadata",
    "F05": "Creator historical posts / timeline",
    "F06": "Collections / subreddits / playlists / lists / topics",
    "F07": "Single item full details & body text",
    "F08": "Engagement metrics (likes/comments/shares/bookmarks/views)",
    "F09": "Comments & nested replies",
    "F10": "Native subtitles / transcripts",
    "F11": "Watermark-free media URLs (images/LivePhoto/video/audio)",
    "F12": "Platform-specific unique signals (JD/ads/danmaku/live/heatmap)",
}

# Fine-grained search engine `site:` subpath templates for fallback discovery.
SITE_QUERY_TEMPLATES: Dict[str, Dict[str, str]] = {
    "bilibili": {"default": "site:bilibili.com/video", "profile": "site:space.bilibili.com"},
    "weibo": {"default": "site:weibo.com", "profile": "site:weibo.com/u/"},
    "wechat": {"default": "site:mp.weixin.qq.com/s"},
    "zhihu": {"default": "(site:zhihu.com/question OR site:zhuanlan.zhihu.com/p)", "profile": "site:zhihu.com/people"},
    "douyin": {"default": "site:douyin.com/video", "profile": "site:douyin.com/user"},
    "xiaohongshu": {
        "default": "(site:xiaohongshu.com/explore OR site:rednote.com/discovery/item)",
        "profile": "(site:xiaohongshu.com/user/profile OR site:rednote.com/en/user/profile)",
        "topic": "(site:rednote.com/beauty OR site:rednote.com/travel OR site:rednote.com/foodie OR site:rednote.com/kpop OR site:rednote.com/drama)",
    },
    "wechat_channels": {"default": "site:channels.weixin.qq.com"},
    "kuaishou": {"default": "site:kuaishou.com/short-video"},
    "youtube": {"default": "site:youtube.com/watch", "profile": "site:youtube.com/@"},
    "reddit": {"default": "site:reddit.com/r/", "profile": "site:reddit.com/user/"},
    "x": {"default": "site:x.com", "profile": "site:x.com"},
    "tiktok": {"default": "site:tiktok.com/*/video", "profile": "site:tiktok.com/@"},
    "linkedin": {
        "default": "(site:linkedin.com/posts OR site:linkedin.com/pulse)",
        "profile": "site:linkedin.com/in/",
        "company": "site:linkedin.com/company/",
        "jobs": "site:linkedin.com/jobs/view/",
    },
    "instagram": {"default": "(site:instagram.com/p/ OR site:instagram.com/reel/)", "profile": "site:instagram.com"},
    "facebook": {"default": "site:facebook.com", "events": "site:facebook.com/events/"},
    "threads": {"default": "site:threads.com", "profile": "site:threads.com/@"},
}

# Legacy classifications retained for callers predating the product catalog.
ACTION_TO_FUNCTION: Dict[str, str] = {
    "search": "F01",
    "search_user": "F02",
    "hot": "F03",
    "profile": "F04",
    "profiles": "F04",
    "author_posts": "F05",
    "collection": "F06",
    "post": "F07",
    "posts": "F07",
    "preview": "F07",
    "comments": "F09",
    "comment": "F09",
}


@dataclass(frozen=True)
class PlatformTierCoverage:
    """Explicit capability coverage for one platform across Tier-1, Tier-2, and Tier-3."""

    platform: str
    tier1_native: Tuple[str, ...]  # High-signal native zero-config actions (prefer Tier-1 over paid!)
    tier1_limited: Tuple[str, ...]  # Partial / first-page / fallback-only actions in Tier-1
    tier2_official: Tuple[str, ...]  # Actions unlocked or boosted by official free BYOK
    tier3_sba_live: bool  # Has a paid transport mapping, not live authorization
    notes: str = ""
    non_commercial_tier1: bool = False  # True for Reddit Arctic Shift公益库


# Offline eligibility only. No tariff or live availability is cached here.
_SEARCH_PLATFORMS = {
    "search_accounts": frozenset(ALL_SOCIAL_PLATFORMS) - {"linkedin", "wechat_channels"},
    "collection": {"youtube", "tiktok", "douyin", "wechat_channels"},
    "trending": {"tiktok", "threads", "x", "reddit", "xiaohongshu", "douyin",
                 "bilibili", "weibo", "zhihu", "kuaishou"},
}


def _cells(platform: str) -> dict:
    result = {}
    for product, spec in PRODUCTS.items():
        cell = dict(source_info(platform, product))
        eligible = spec.paid_action and platform in _SEARCH_PLATFORMS.get(product, ALL_SOCIAL_PLATFORMS)
        cell["paid"] = "unknown" if eligible else "unavailable"
        if eligible and product == "collection":
            cell["paid_input"] = {"wechat_channels": "用户名@finder:合集ID", "douyin": "作者合集 ID"}.get(
                platform, "播放列表 ID")
        elif eligible and product == "trending":
            cell["paid_input"] = "平台默认榜单，查询值固定为 hot"
        elif eligible and product == "search_accounts":
            cell["paid_input"] = "账号关键词，支持 user 或 accounts"
        if platform == "linkedin" and product == "search_posts":
            cell["free_command"] = "search --search-type posts --query"
        if product in ("comments", "account_posts", "search_posts") or product in SEARCH_TARIFFS:
            cell["paid_pagination"] = ("unavailable" if not eligible else
                                       "if_cursor" if platform == "wechat" and product == "account_posts"
                                       else "single_request")
        result[product] = cell
    return result


def _transport(platform: str, cells: dict) -> PlatformTierCoverage:
    """Project compatibility commands from product coverage. A feed is not a named collection."""
    keys = {"hot": "trending", "search": "search_posts", "search_user": "search_accounts",
            "profile": "profile", "post": "post", "preview": "post",
            "comments": "comments", "collection": "collection"}
    public = {act: cells[k]["free"] for act, k in keys.items()}
    # Legacy collection also accepts communities, media timelines and discovery feeds.
    if platform in ("reddit", "threads", "xiaohongshu", "kuaishou", "x", "zhihu", "youtube"):
        public["collection"] = "native"
    elif platform in ("tiktok", "weibo"):
        public["collection"] = "limited"
    if platform == "linkedin":
        public["search"] = "native"  # default job search, not a public post search
    official = [act for act, k in keys.items() if act != "preview" and cells[k]["official"] != "unsupported"]
    if platform in ("instagram", "facebook") and "search" not in official:
        official.append("search")  # explicit ads only
    return PlatformTierCoverage(platform, tuple(k for k, v in public.items() if v == "native"),
                                tuple(k for k, v in public.items() if v == "limited"),
                                tuple(official), any(c["paid"] != "unavailable" for c in cells.values()),
                                non_commercial_tier1=platform == "reddit")


def _row(platform: str, cells: dict, cov: PlatformTierCoverage) -> dict:
    return {
        "name": PLATFORM_DISPLAY_NAMES[platform],
        "products": cells,
        "native": list(cov.tier1_native), "limited": list(cov.tier1_limited),
        "free": list(cov.tier1_native + cov.tier1_limited),
        "official": list(cov.tier2_official),
        "paid_products": {k: c["paid"] for k, c in cells.items()},
        "paid": [a for a in ("post", "profile", "comments", "search") if a in PAID_PRODUCTS.values()],
    }


_CELLS = {p: _cells(p) for p in ALL_SOCIAL_PLATFORMS}
PLATFORM_TIER_COVERAGE = {p: _transport(p, cells) for p, cells in _CELLS.items()}
PLATFORM_FUNCTION_MATRIX: Dict[str, Dict[str, Any]] = {
    p: _row(p, cells, PLATFORM_TIER_COVERAGE[p]) for p, cells in _CELLS.items()
}


def paid_supported(platform: str, product_ids, *, matrix=None) -> bool:
    """Offline eligibility authorizes no purchase. Live checks require explicit availability."""
    rows = PLATFORM_FUNCTION_MATRIX if matrix is None else matrix
    cells = rows.get(normalize_platform(platform), {}).get("products", {})
    allowed = {"unknown", "available"} if matrix is None else {"available"}
    return bool(product_ids) and all(cells.get(k, {}).get("paid") in allowed for k in product_ids)


def _product_state(product, state, row, rate):
    """A missing subtype is unknown. An explicit null tariff means it is not offered."""
    if state != "available":
        return state
    if row is None:  # Legacy status-only readers know the four base actions.
        return "unknown" if product in SEARCH_TARIFFS else state
    field = tariff_field(product, row)
    if field in row and row[field] is None:
        return "unavailable"
    if field not in row or not rate:
        return "unknown"
    return state


def paid_availability(status: Dict[str, Any], pricing: Optional[dict] = None, *,
                      include_rates: bool = True) -> Dict[str, Dict[str, Any]]:
    """Check endpoint health and product offers separately, even when hiding rates."""
    rows = {normalize_platform(p["platform"]): p for p in status.get("platforms") or []
            if isinstance(p, dict) and isinstance(p.get("platform"), str)}
    if not rows:
        raise ValueError("The paid status response contained no platforms.")
    prices = pricing or {}
    rates = {normalize_platform(r["platform"]): r for r in prices.get("platforms") or []
             if isinstance(r, dict) and isinstance(r.get("platform"), str)}
    matrix = deepcopy(PLATFORM_FUNCTION_MATRIX)
    for platform, entry in matrix.items():
        data = rows.get(platform) or {}
        actions = data.get("actions")
        tariff = rates.get(platform, {})
        paused = data.get("paused_actions", [])
        price_paused = tariff.get("paused_actions", [])
        if not all(isinstance(v, list) for v in (actions, paused, price_paused)):
            entry.update(paid_available=None, paid_paused=None)
            continue
        paused = {x for x in paused + price_paused if isinstance(x, str)}
        if (data.get("available") is False or tariff.get("available") is False
                or any(r.get("status") in ("paused", "offline", "unavailable", "down") for r in (status, data))):
            paused.update(entry["paid"])
        elif (any(r.get("status", "operational") != "operational" for r in (status, data))
              or any(r.get("available", True) is not True for r in (data, tariff))):
            actions = []
        entry["paid_available"] = [a for a in entry["paid"] if a in actions and a not in paused]
        entry["paid_paused"] = sorted(paused)
        for k, route in PAID_PRODUCTS.items():
            if route is None:
                continue
            cell = entry["products"][k]
            if cell["paid"] in {"unavailable", "paused"}:
                entry["paid_products"][k] = cell["paid"]
                continue
            state = "paused" if route in paused else "available" if route in actions else "unknown"
            rate = rate_details(k, tariff, prices.get("stt_per_minute_credits")) if tariff else {}
            cell["paid"] = entry["paid_products"][k] = _product_state(
                k, state, tariff if pricing is not None else None, rate)
            if include_rates and rate and state == "available":
                cell["rate"] = rate
    return matrix


def to_sba_platform(raw: Optional[str]) -> str:
    """Map canonical platform slug to SocialBatchAPI server slug (`wechat` -> `wechat_mp`)."""
    norm = normalize_platform(raw)
    return "wechat_mp" if norm == "wechat" else norm


def normalize_platform(raw: Optional[str]) -> str:
    """Normalize platform names and aliases across the 16 canonical social platforms."""
    if not raw:
        return ""
    cleaned = raw.strip().lower().replace("-", "_").replace(" ", "_")
    if cleaned in PLATFORM_TIER_COVERAGE:
        return cleaned
    return PLATFORM_ALIASES.get(cleaned, cleaned)


_HOST_PLATFORM_RULES: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:^|\.)(?:bilibili\.com|b23\.tv)$"), "bilibili"),
    (re.compile(r"(?:^|\.)(?:weibo\.com|weibo\.cn|t\.cn)$"), "weibo"),
    (re.compile(r"(?:^|\.)mp\.weixin\.qq\.com$"), "wechat"),
    (re.compile(r"(?:^|\.)(?:channels\.weixin\.qq\.com)$"), "wechat_channels"),
    (re.compile(r"(?:^|\.)zhihu\.com$"), "zhihu"),
    (re.compile(r"(?:^|\.)(?:douyin\.com|iesdouyin\.com)$"), "douyin"),
    (re.compile(r"(?:^|\.)(?:xiaohongshu\.com|xhslink\.com|xhslink\.cn|rednote\.com)$"), "xiaohongshu"),
    (re.compile(r"(?:^|\.)(?:kuaishou\.com|chenzhongtech\.com|gifshow\.com)$"), "kuaishou"),
    (re.compile(r"(?:^|\.)(?:youtube\.com|youtu\.be)$"), "youtube"),
    (re.compile(r"(?:^|\.)(?:reddit\.com|redd\.it)$"), "reddit"),
    (re.compile(r"(?:^|\.)(?:x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com)$"), "x"),
    (re.compile(r"(?:^|\.)tiktok\.com$"), "tiktok"),
    (re.compile(r"(?:^|\.)linkedin\.com$"), "linkedin"),
    (re.compile(r"(?:^|\.)instagram\.com$"), "instagram"),
    (re.compile(r"(?:^|\.)(?:facebook\.com|fb\.watch|fb\.com)$"), "facebook"),
    (re.compile(r"(?:^|\.)(?:threads\.net|threads\.com)$"), "threads"),
)


def detect_platform_from_url(url: str) -> str:
    """Detect canonical platform slug from a public HTTP(S) URL."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if host == "weixin.qq.com" and parsed.path.startswith("/sph/"):
        return "wechat_channels"
    for pattern, platform in _HOST_PLATFORM_RULES:
        if pattern.search(host):
            return platform
    return ""


def parse_target_with_platform(target: str, default_platform: Optional[str] = None) -> Tuple[str, str]:
    """Parse inputs like ``'x:@gengdaJ'``, ``'xiaohongshu:uid123'``, or full URLs into ``(platform, value)``."""
    raw = (target or "").strip()
    def_plat = normalize_platform(default_platform)
    if not raw:
        return def_plat, ""
    if raw.startswith(("http://", "https://")):
        detected = detect_platform_from_url(raw)
        if not detected:
            return "", raw
        if def_plat and def_plat != detected:
            return "", raw
        return detected, raw
    if ":" in raw:
        prefix, rest = raw.split(":", 1)
        norm = normalize_platform(prefix)
        if norm in PLATFORM_TIER_COVERAGE:
            rest_clean = rest.strip()
            if rest_clean.startswith(("http://", "https://")):
                detected = detect_platform_from_url(rest_clean)
                if detected != norm:
                    return "", rest_clean
            return norm, rest_clean
    return def_plat, raw
