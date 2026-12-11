"""Canonical catalog of all 17 closed social platforms, URL/target parsers, and F01-F12 capability matrix.

Key design invariants:
- Domestic Xiaohongshu (`xiaohongshu`, xiaohongshu.com) and international RedNote
  (`rednote`, rednote.com) are strictly separate platforms (never aliased together).
- Every platform declares explicit coverage across F01-F12 for Tier-1 (zero-config free),
  Tier-2 (official free BYOK), and Tier-3 (SocialBatchAPI paid slot).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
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
    "rednote",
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
    "xiaohongshu": "Xiaohongshu Domestic (小红书国内版)",
    "wechat_channels": "WeChat Channels (微信视频号)",
    "kuaishou": "Kuaishou (快手)",
    "youtube": "YouTube",
    "reddit": "Reddit",
    "x": "X (Twitter)",
    "tiktok": "TikTok",
    "rednote": "RedNote International (国际版 rednote.com)",
    "linkedin": "LinkedIn (领英)",
    "instagram": "Instagram",
    "facebook": "Facebook",
    "threads": "Threads",
}

# Note: `rednote` is intentionally NOT aliased to `xiaohongshu`.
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
    "rednote.com": "rednote",
    "小红书国际版": "rednote",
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
    "xiaohongshu": {"default": "site:xiaohongshu.com/explore", "profile": "site:xiaohongshu.com/user/profile"},
    "wechat_channels": {"default": "site:channels.weixin.qq.com"},
    "kuaishou": {"default": "site:kuaishou.com/short-video"},
    "youtube": {"default": "site:youtube.com/watch", "profile": "site:youtube.com/@"},
    "reddit": {"default": "site:reddit.com/r/", "profile": "site:reddit.com/user/"},
    "x": {"default": "site:x.com", "profile": "site:x.com"},
    "tiktok": {"default": "site:tiktok.com/*/video", "profile": "site:tiktok.com/@"},
    "rednote": {
        "default": "site:rednote.com/discovery/item",
        "profile": "site:rednote.com/en/user/profile",
        "topic": "(site:rednote.com/beauty OR site:rednote.com/travel OR site:rednote.com/foodie OR site:rednote.com/kpop OR site:rednote.com/drama)",
    },
    "linkedin": {
        "default": "(site:linkedin.com/posts OR site:linkedin.com/pulse)",
        "profile": "site:linkedin.com/in/",
        "company": "site:linkedin.com/company/",
        "jobs": "site:linkedin.com/jobs/view/",
    },
    "instagram": {"default": "(site:instagram.com/p/ OR site:instagram.com/reel/)", "profile": "site:instagram.com"},
    "facebook": {"default": "site:facebook.com", "events": "site:facebook.com/events/"},
    "threads": {"default": "site:threads.com/@", "profile": "site:threads.com/@"},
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


# Master 17-platform tier routing table (truth source for TieredSocialProvider).
PLATFORM_TIER_COVERAGE: Dict[str, PlatformTierCoverage] = {
    "bilibili": PlatformTierCoverage(
        platform="bilibili",
        tier1_native=("hot", "search", "search_user", "profile", "post", "preview", "comments"),
        tier1_limited=("collection",),
        tier2_official=(),
        tier3_sba_live=True,
        notes="25+ open endpoints + anonymous buvid3/WBI search/type + w_webid profile/posts + non-WBI reply/main pagination",
    ),
    "weibo": PlatformTierCoverage(
        platform="weibo",
        tier1_native=("hot", "post", "preview", "comments"),
        tier1_limited=("search", "search_user", "profile", "collection"),
        tier2_official=(),
        tier3_sba_live=True,
        notes="Bare hot_band + s.weibo socialevent; visitor genvisitor2 gives first-page search/profile & buildComments 20+20",
    ),
    "wechat": PlatformTierCoverage(
        platform="wechat",
        tier1_native=("hot", "collection", "post", "preview"),
        tier1_limited=("search",),
        tier2_official=(),
        tier3_sba_live=False,  # Currently paused on SocialBatchAPI
        notes="mp/appmsgalbum JSON yields chksm URLs; DoH direct fetch reads full article/media; no reading counts/comments in T1",
    ),
    "zhihu": PlatformTierCoverage(
        platform="zhihu",
        tier1_native=("hot", "profile", "collection"),
        tier1_limited=("post", "preview", "search"),
        tier2_official=("search", "hot"),  # zhihu-cli 5k/day
        tier3_sba_live=False,  # Reserved slot
        notes="12 open endpoints: 30-item hot-list, v4/members, pins pagination, column latest 10 full HTML, Zhihu Daily",
    ),
    "douyin": PlatformTierCoverage(
        platform="douyin",
        tier1_native=("hot",),
        tier1_limited=("post", "preview", "search"),
        tier2_official=("post",),  # douyin-open-cli video text
        tier3_sba_live=True,
        notes="6 official hot sub-boards open 200 (with Referer + version_code=170400); single post needs Playwright/cookies",
    ),
    "xiaohongshu": PlatformTierCoverage(
        platform="xiaohongshu",
        tier1_native=("post", "preview"),
        tier1_limited=("profile", "search"),
        tier2_official=(),
        tier3_sba_live=True,
        notes="Mobile UA SSR reads full note/LivePhoto/SRT when fresh xsec_token is present; can cross-lookup profiles via RedNote",
    ),
    "wechat_channels": PlatformTierCoverage(
        platform="wechat_channels",
        tier1_native=("post", "preview"),
        tier1_limited=(),
        tier2_official=(),
        tier3_sba_live=True,
        notes="Official finder-preview get_feed_info returns full text & 4 engagement counts (no MP4 stream); never touches WeChat UI",
    ),
    "kuaishou": PlatformTierCoverage(
        platform="kuaishou",
        tier1_native=("hot", "collection", "post", "preview"),
        tier1_limited=("profile",),
        tier2_official=(),
        tier3_sba_live=False,  # Hidden/reserved on SocialBatchAPI
        notes="H5 ugH5App/photo/simple/info pure JSON + visionHotRank (50 items w/ photoIds) + brilliant stream + live 4-tier FLV",
    ),
    "youtube": PlatformTierCoverage(
        platform="youtube",
        tier1_native=("search", "profile", "post", "preview", "collection"),
        tier1_limited=("comments", "hot"),
        tier2_official=("hot", "profile", "comments", "search"),  # YouTube Data API v3
        tier3_sba_live=True,
        notes="InnerTube IOS+?key= transcripts, UULF/UUSH/UULV/UULP hidden RSS, RYD, yt-dlp search; Tier-2 API unlocks hot/comments",
    ),
    "reddit": PlatformTierCoverage(
        platform="reddit",
        tier1_native=("post", "preview", "comments", "profile", "collection", "search_user"),
        tier1_limited=("search", "hot"),
        tier2_official=("search", "hot", "profile", "comments"),  # Official OAuth 100 QPM
        tier3_sba_live=False,  # Reserved slot
        notes="Arctic Shift 20 endpoints (<=25k comment tree, RSS, rules/wiki, url lookup, non-commercial only) + Redlib live fallback",
        non_commercial_tier1=True,
    ),
    "x": PlatformTierCoverage(
        platform="x",
        tier1_native=("hot", "profile", "post", "preview", "comments", "collection"),
        tier1_limited=("search",),
        tier2_official=(),
        tier3_sba_live=True,
        notes="FxTwitter v2 (12 live endpoints incl. full X Article DraftJS, thread, conversation, statuses) + Syndication List 90 + Nitter RSS",
    ),
    "tiktok": PlatformTierCoverage(
        platform="tiktok",
        tier1_native=("hot", "search_user", "post", "preview", "comments", "profile"),
        tier1_limited=("search", "collection"),
        tier2_official=(),
        tier3_sba_live=True,
        notes="Unsigned official comment/reply & live room APIs + SSR WebVTT subtitles & imagePost + TikWM 10 endpoints + yt-dlp user/collection",
    ),
    "rednote": PlatformTierCoverage(
        platform="rednote",
        tier1_native=("hot", "profile", "collection", "post", "preview"),
        tier1_limited=("search", "search_user"),
        tier2_official=(),
        tier3_sba_live=False,  # Reserved slot (separate from xiaohongshu)
        notes="/en/trends (with searchUv/noteCount), /en 12 channels, /en/user/profile (32 notes w/ xsecToken), cross-site detail lookup",
    ),
    "linkedin": PlatformTierCoverage(
        platform="linkedin",
        tier1_native=("search", "post", "preview", "profile"),
        tier1_limited=("comments", "search_user"),
        tier2_official=(),
        tier3_sba_live=False,  # Deferred due to high legal risk
        notes="jobs-guest search/JD + typeaheadHits JSON + /company JSON-LD (employees+4 posts) + /posts & /embed JSON-LD + /pulse",
    ),
    "instagram": PlatformTierCoverage(
        platform="instagram",
        tier1_native=("post", "preview", "profile"),
        tier1_limited=("comments", "search"),
        tier2_official=("profile", "search", "collection"),  # Meta IG Graph Business Discovery & Hashtag
        tier3_sba_live=True,
        notes="HTML SSR data-sjs yields 39 post fields + top 12 comments + exact profile follower counts; yt-dlp cookie-free Reels",
    ),
    "facebook": PlatformTierCoverage(
        platform="facebook",
        tier1_native=("post", "preview", "profile"),
        tier1_limited=("comments", "search"),
        tier2_official=("search",),  # Meta Ad Library API
        tier3_sba_live=True,
        notes="Sec-Fetch SSR yields page followers, post + up to 112 top comments, public events; plugins/post.php; yt-dlp incl. facebook:ads",
    ),
    "threads": PlatformTierCoverage(
        platform="threads",
        tier1_native=("post", "preview", "profile", "collection"),
        tier1_limited=("comments", "search"),
        tier2_official=("search", "hot", "profile"),  # Official Threads API (2,200/day search + trending + >=100 followers profile)
        tier3_sba_live=False,  # Reserved slot
        notes="HTML SSR data-sjs (110+ fields incl. voice transcript) + Mastodon Fediverse API; Tier-2 unlocks official 2.2k/day keyword search",
    ),
}

# Human-readable F01-F12 capability summary per platform for `yichen-research matrix`.
PLATFORM_FUNCTION_MATRIX: Dict[str, Dict[str, str]] = {
    plat: {
        "display_name": PLATFORM_DISPLAY_NAMES[plat],
        "tier1_native_actions": ", ".join(cov.tier1_native) or "-",
        "tier1_limited_actions": ", ".join(cov.tier1_limited) or "-",
        "tier2_official_actions": ", ".join(cov.tier2_official) or "-",
        "tier3_sba_live": "live" if cov.tier3_sba_live else "reserved",
        "non_commercial_tier1": "yes" if cov.non_commercial_tier1 else "no",
        "notes": cov.notes,
    }
    for plat, cov in PLATFORM_TIER_COVERAGE.items()
}


def normalize_platform(raw: Optional[str]) -> str:
    """Normalize platform names and aliases while keeping rednote and xiaohongshu strictly separate."""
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
    (re.compile(r"(?:^|\.)(?:xiaohongshu\.com|xhslink\.com|xhslink\.cn)$"), "xiaohongshu"),
    (re.compile(r"(?:^|\.)rednote\.com$"), "rednote"),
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
    """Parse inputs like ``'x:@gengdaJ'``, ``'rednote:uid123'``, or full URLs into ``(platform, value)``."""
    raw = (target or "").strip()
    if not raw:
        return normalize_platform(default_platform), ""
    if raw.startswith(("http://", "https://")):
        return detect_platform_from_url(raw) or normalize_platform(default_platform), raw
    if ":" in raw:
        prefix, rest = raw.split(":", 1)
        norm = normalize_platform(prefix)
        if norm in PLATFORM_TIER_COVERAGE:
            return norm, rest.strip()
    return normalize_platform(default_platform), raw
