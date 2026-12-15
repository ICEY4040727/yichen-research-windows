"""Canonical catalog of all 16 closed social platforms, URL/target parsers, and F01-F12 capability matrix.

Key design invariants:
- Xiaohongshu (`xiaohongshu`) unifies both domestic `xiaohongshu.com` / `xhslink.com`
  and international `rednote.com` endpoints under one canonical platform slug.
- Every platform declares explicit coverage across F01-F12 for Tier-1 (zero-config free),
  Tier-2 (official free BYOK), and Tier-3 (SocialBatchAPI paid slot).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse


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

# Supported CLI actions mapped to function codes for automatic tier routing.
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
    tier3_sba_live: bool  # Whether SocialBatchAPI currently has live paid endpoints
    notes: str = ""
    non_commercial_tier1: bool = False  # True for Reddit Arctic Shift公益库


# Master 16-platform tier routing table (truth source for TieredSocialProvider).
PLATFORM_TIER_COVERAGE: Dict[str, PlatformTierCoverage] = {
    "bilibili": PlatformTierCoverage(
        platform="bilibili",
        tier1_native=("hot", "search", "search_user", "profile", "post", "preview", "comments"),
        tier1_limited=("collection",),
        tier2_official=(),
        tier3_sba_live=True,
    ),
    "weibo": PlatformTierCoverage(
        platform="weibo",
        tier1_native=("hot", "post", "preview", "comments"),
        tier1_limited=("search", "search_user", "profile", "collection"),
        tier2_official=(),
        tier3_sba_live=True,
    ),
    "wechat": PlatformTierCoverage(
        platform="wechat",
        tier1_native=("hot", "collection", "post", "preview"),
        tier1_limited=("search",),
        tier2_official=(),
        tier3_sba_live=True,
    ),
    "zhihu": PlatformTierCoverage(
        platform="zhihu",
        tier1_native=("hot", "profile", "collection"),
        tier1_limited=("post", "preview", "search", "comments"),
        tier2_official=("search",),
        tier3_sba_live=True,
    ),
    "douyin": PlatformTierCoverage(
        platform="douyin",
        tier1_native=("hot",),
        tier1_limited=("post", "preview", "search", "profile"),
        tier2_official=("post",),
        tier3_sba_live=True,
    ),
    "xiaohongshu": PlatformTierCoverage(
        platform="xiaohongshu",
        tier1_native=("hot", "profile", "collection", "post", "preview"),
        tier1_limited=("search",),
        tier2_official=(),
        tier3_sba_live=True,
    ),
    "wechat_channels": PlatformTierCoverage(
        platform="wechat_channels",
        tier1_native=("post", "preview"),
        tier1_limited=("search",),
        tier2_official=(),
        tier3_sba_live=True,
    ),
    "kuaishou": PlatformTierCoverage(
        platform="kuaishou",
        tier1_native=("hot", "collection", "post", "preview"),
        tier1_limited=("profile", "search"),
        tier2_official=(),
        tier3_sba_live=True,
    ),
    "youtube": PlatformTierCoverage(
        platform="youtube",
        tier1_native=("search", "profile", "post", "preview", "collection"),
        tier1_limited=("comments",),
        tier2_official=("hot", "profile", "comments", "search"),
        tier3_sba_live=True,
    ),
    "reddit": PlatformTierCoverage(
        platform="reddit",
        tier1_native=("post", "preview", "comments", "collection"),
        tier1_limited=("search", "profile", "search_user"),
        tier2_official=("search", "hot", "profile", "comments"),
        tier3_sba_live=True,
        non_commercial_tier1=True,
    ),
    "x": PlatformTierCoverage(
        platform="x",
        tier1_native=("hot", "profile", "post", "preview", "comments", "collection"),
        tier1_limited=("search",),
        tier2_official=(),
        tier3_sba_live=True,
    ),
    "tiktok": PlatformTierCoverage(
        platform="tiktok",
        tier1_native=("hot", "search_user", "post", "preview", "comments", "profile"),
        tier1_limited=("search", "collection"),
        tier2_official=(),
        tier3_sba_live=True,
    ),
    "linkedin": PlatformTierCoverage(
        platform="linkedin",
        tier1_native=("search", "post", "preview", "profile"),
        tier1_limited=("comments", "search_user"),
        tier2_official=(),
        tier3_sba_live=True,
    ),
    "instagram": PlatformTierCoverage(
        platform="instagram",
        tier1_native=("post", "preview", "profile"),
        tier1_limited=("comments", "search"),
        tier2_official=("profile", "search"),
        tier3_sba_live=True,
    ),
    "facebook": PlatformTierCoverage(
        platform="facebook",
        tier1_native=("post", "preview", "profile"),
        tier1_limited=("comments", "search"),
        tier2_official=("search",),
        tier3_sba_live=True,
    ),
    "threads": PlatformTierCoverage(
        platform="threads",
        tier1_native=("post", "preview", "profile", "collection"),
        tier1_limited=("comments", "search"),
        tier2_official=("search", "hot", "profile"),
        tier3_sba_live=True,
    ),
}

# Product availability is derived from transport actions, never from free sources.
PAID_PRODUCTS = {
    "trending": None, "search_posts": "search", "search_accounts": None,
    "profile": "profile", "account_posts": "profile", "post": "post", "comments": "comments",
    "collection": None, "transcript": "post",
}


def _product_states(actions, paused=()):
    return {
        key: ("unavailable" if not route else "unknown" if actions is None else
              "paused" if route in paused else "available" if route in actions else "unknown")
        for key, route in PAID_PRODUCTS.items()
    }


# Clean public capability matrix per platform for `yichen-research matrix` (zero internal notes).
PLATFORM_FUNCTION_MATRIX: Dict[str, Dict[str, Any]] = {
    plat: {
        "name": PLATFORM_DISPLAY_NAMES[plat],
        "native": list(cov.tier1_native),
        "limited": list(cov.tier1_limited),
        "free": list(dict.fromkeys(cov.tier1_native + cov.tier1_limited)),
        "official": list(cov.tier2_official),
        "paid_products": _product_states(PAID_PRODUCTS.values() if cov.tier3_sba_live else None),
        "paid": ["post", "profile", "comments", "search"] if cov.tier3_sba_live else [],
    }
    for plat, cov in PLATFORM_TIER_COVERAGE.items()
}


def paid_availability(status: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Overlay current paid routes on a fresh copy, preserving unknown vs. paused."""
    rows = {normalize_platform(p["platform"]): p for p in status.get("platforms") or [] if p.get("platform")}
    if not rows:
        raise ValueError("The paid status response contained no platforms.")
    matrix = {name: dict(entry) for name, entry in PLATFORM_FUNCTION_MATRIX.items()}
    for platform, entry in matrix.items():
        data = rows.get(platform)
        if not data or not isinstance(data.get("actions"), list):
            entry.update(paid_available=None, paid_paused=None, paid_products=_product_states(None))
            continue
        paused = set(data.get("paused_actions") or [])
        if data.get("available") is False or data.get("status") in {"paused", "offline", "unavailable", "down"}:
            paused.update(entry["paid"])
        entry["paid_available"] = [act for act in entry["paid"] if act in data["actions"] and act not in paused]
        entry["paid_paused"] = sorted(paused)
        entry["paid_products"] = _product_states(entry["paid_available"], paused)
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
