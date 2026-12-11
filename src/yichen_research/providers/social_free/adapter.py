"""Tier-1 Zero-Config Free ResearchProvider covering all 16 closed social platforms."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ...core.interface import (
    NormalizedItem,
    ProviderCapabilities,
    ResearchEnvelope,
    ResearchProvider,
)
from ...core.normalize import compute_hygiene_stats
from .catalog import (
    ALL_SOCIAL_PLATFORMS,
    PLATFORM_TIER_COVERAGE,
    SITE_QUERY_TEMPLATES,
    detect_platform_from_url,
    normalize_platform,
    parse_target_with_platform,
)
from .discovery import discover_platform_links
from .hot import HOT_SUPPORTED_PLATFORMS, fetch_hot
from .http_utils import CmdRunner, HttpTransport, default_cmd_runner, default_http_transport, redact_secrets
from .platforms_cn import (
    bilibili_comments,
    bilibili_post,
    bilibili_profile,
    bilibili_search,
    douyin_post,
    kuaishou_collection,
    kuaishou_live,
    kuaishou_post,
    wechat_channels_post,
    wechat_collection,
    wechat_post,
    weibo_comments,
    weibo_post,
    weibo_profile,
    weibo_search,
    xiaohongshu_collection,
    xiaohongshu_post,
    xiaohongshu_profile,
    zhihu_collection_or_post,
    zhihu_daily_comments,
    zhihu_profile,
    zhihu_suggest,
)
from .platforms_global import (
    facebook_ssr,
    instagram_ssr,
    linkedin_post_or_profile,
    linkedin_search_jobs,
    linkedin_typeahead_companies,
    reddit_comments,
    reddit_post,
    reddit_search_or_collection,
    threads_free,
    tiktok_comments,
    tiktok_post,
    tiktok_profile,
    tiktok_search_user_or_topic,
    x_comments,
    x_list_collection,
    x_post,
    x_profile,
    x_search_nitter_rss,
    youtube_post,
    youtube_profile_or_collection,
    youtube_search,
)


class SocialFreeProvider(ResearchProvider):
    """Tier-1 zero-login, zero-key free provider for 16 closed social platforms."""

    provider_id = "social_free"
    domain = "social"
    display_name = "Zero-Config Free Social Layer (16 Platforms, $0 / No Key)"

    def __init__(
        self,
        transport: HttpTransport = default_http_transport,
        cmd_runner: CmdRunner = default_cmd_runner,
    ) -> None:
        self.transport = transport
        self.cmd_runner = cmd_runner

    def capabilities(self, refresh: bool = False) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider_id=self.provider_id,
            domain=self.domain,
            display_name=self.display_name,
            actions=["hot", "post", "preview", "profile", "comments", "search", "collection"],
            supports_quote=False,
            supports_batch=True,
            supports_zero_key_preview=True,
            requires_api_key=False,
            configured=True,
            platforms=list(ALL_SOCIAL_PLATFORMS),
            paused_actions=[],
        )

    def can_handle_natively(self, platform: str, action: str) -> bool:
        """Return True if Tier-1 has verified native (non-fallback) coverage for (platform, action)."""
        plat = normalize_platform(platform)
        cov = PLATFORM_TIER_COVERAGE.get(plat)
        if cov is None:
            return False
        act = _canonical_action(action)
        return act in cov.tier1_native

    def can_handle_free(self, platform: str, action: str) -> bool:
        """Return True if Tier-1 supports (platform, action) either natively or via limited public channels."""
        plat = normalize_platform(platform)
        cov = PLATFORM_TIER_COVERAGE.get(plat)
        if cov is None:
            return False
        act = _canonical_action(action)
        return act in cov.tier1_native or act in cov.tier1_limited

    def search(self, queries: List[Any], **options: Any) -> ResearchEnvelope:
        default_platform = normalize_platform(options.get("platform"))
        limit = int(options.get("limit", 20))
        search_type = str(options.get("search_type", "content")).lower()
        escalate_empty = bool(options.get("_escalate_empty_limited", False))

        all_items: List[NormalizedItem] = []
        raw_blobs: List[Any] = []
        errors: List[Dict[str, Any]] = []

        for raw_q in queries:
            if isinstance(raw_q, dict):
                plat = normalize_platform(raw_q.get("platform") or default_platform)
                qtext = str(raw_q.get("query") or "").strip()
            else:
                plat, qtext = parse_target_with_platform(str(raw_q), default_platform=default_platform)

            if not plat:
                errors.append({"query": str(raw_q), "code": "missing_platform", "message": "Specify platform via 'platform:keyword' or --platform."})
                continue

            try:
                items, raw, _meta = self._search_one(plat, qtext, limit=limit, search_type=search_type, options=options)
                if not items and escalate_empty and not self.can_handle_natively(plat, "search"):
                    errors.append({"platform": plat, "query": qtext, "code": "empty_limited_result", "message": "No items returned in free tier."})
                    continue
                all_items.extend(items)
                raw_blobs.append(raw)
            except Exception as exc:
                errors.append(
                    {
                        "platform": plat,
                        "query": qtext,
                        "code": "search_unavailable",
                        "message": redact_secrets(exc),
                    }
                )

        status = "completed" if all_items and not errors else ("partial" if all_items else "failed")
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action="search",
            status=status,
            items=all_items,
            coverage={
                "total_queries": len(queries),
                "returned_items": len(all_items),
            },
            billing={"charged_credits": 0, "charged_usd": 0.0},
            hygiene=compute_hygiene_stats(raw_blobs, all_items),
            errors=errors,
        )

    def fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
        act = _canonical_action(action)
        if act == "hot":
            if not targets:
                raise ValueError(f"hot requires a platform (supported: {', '.join(HOT_SUPPORTED_PLATFORMS)})")
            plat = normalize_platform(targets[0])
            return fetch_hot(
                plat,
                limit=int(options.get("limit", 30)),
                board=str(options.get("board", "all")),
                region=str(options.get("region", "US")),
                transport=self.transport,
            )

        default_platform = normalize_platform(options.get("platform"))
        escalate_empty = bool(options.get("_escalate_empty_limited", False))
        all_items: List[NormalizedItem] = []
        raw_blobs: List[Any] = []
        errors: List[Dict[str, Any]] = []

        for target in targets:
            plat, val = parse_target_with_platform(target, default_platform=default_platform)
            if not plat:
                errors.append({"target": target, "code": "invalid_target", "message": "Unsupported or mismatched platform target."})
                continue
            try:
                items, raw, _meta = self._fetch_one(act, plat, val, options=options)
                if not items and escalate_empty and not self.can_handle_natively(plat, act):
                    errors.append({"platform": plat, "target": target, "code": "empty_limited_result", "message": "No items returned in free tier."})
                    continue
                all_items.extend(items)
                raw_blobs.append(raw)
            except Exception as exc:
                errors.append({"platform": plat, "target": target, "code": "fetch_failed", "message": redact_secrets(exc)})

        status = "preview" if action == "preview" and all_items and not errors else (
            "completed" if all_items and not errors else ("partial" if all_items else "failed")
        )
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action="preview" if action == "preview" else act,
            status=status,
            items=all_items,
            coverage={
                "total_targets": len(targets),
                "completed_targets": len(targets) - len(errors),
                "failed_targets": len(errors),
                "returned_items": len(all_items),
            },
            billing={"charged_credits": 0, "charged_usd": 0.0},
            hygiene=compute_hygiene_stats(raw_blobs, all_items),
            errors=errors,
        )

    def _search_one(
        self,
        platform: str,
        query: str,
        *,
        limit: int,
        search_type: str,
        options: Dict[str, Any],
    ) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        if platform == "bilibili":
            st = "bili_user" if search_type in {"user", "account"} else "video"
            return bilibili_search(query, search_type=st, limit=limit, transport=self.transport)
        if platform == "weibo":
            try:
                return weibo_search(query, limit=limit, transport=self.transport)
            except Exception:
                return discover_platform_links("weibo", query, search_type=search_type, limit=limit, transport=self.transport)
        if platform == "youtube":
            try:
                return youtube_search(query, limit=limit, cmd_runner=self.cmd_runner)
            except Exception:
                return discover_platform_links("youtube", query, search_type=search_type, limit=limit, transport=self.transport)
        if platform == "reddit":
            try:
                return reddit_search_or_collection(query, limit=limit, transport=self.transport)
            except Exception:
                return discover_platform_links("reddit", query, search_type=search_type, limit=limit, transport=self.transport)
        if platform == "x":
            try:
                return x_search_nitter_rss(query, limit=limit, transport=self.transport)
            except Exception:
                return discover_platform_links("x", query, search_type=search_type, limit=limit, transport=self.transport)
        if platform == "linkedin":
            if search_type == "company":
                try:
                    return linkedin_typeahead_companies(query, limit=limit, transport=self.transport)
                except Exception:
                    return discover_platform_links("linkedin", query, search_type="company", limit=limit, transport=self.transport)
            if search_type in {"user", "account", "profile", "posts", "article"}:
                return discover_platform_links("linkedin", query, search_type=search_type, limit=limit, transport=self.transport)
            try:
                return linkedin_search_jobs(query, location=str(options.get("location", "")), limit=limit, transport=self.transport)
            except Exception:
                return discover_platform_links("linkedin", query, search_type="jobs", limit=limit, transport=self.transport)
        if platform == "tiktok":
            if search_type in {"user", "account", "topic", "tag", "hashtag"}:
                mode = "topic" if search_type in {"topic", "tag", "hashtag"} else "user"
                return tiktok_search_user_or_topic(query, mode=mode, limit=limit, transport=self.transport)
            try:
                return discover_platform_links("tiktok", query, search_type=search_type, limit=limit, transport=self.transport)
            except Exception:
                return tiktok_search_user_or_topic(query, mode="user", limit=limit, transport=self.transport)
        if platform == "zhihu":
            if search_type in {"topic", "suggest"}:
                return zhihu_suggest(query, limit=limit, transport=self.transport)
            return discover_platform_links("zhihu", query, search_type=search_type, limit=limit, transport=self.transport)
        if platform in {"xiaohongshu", "wechat", "douyin", "kuaishou", "instagram", "facebook", "threads", "wechat_channels"}:
            return discover_platform_links(platform, query, search_type=search_type, limit=limit, transport=self.transport)
        raise RuntimeError(
            f"Platform '{platform}' is not supported for search in Tier-1."
        )

    def _fetch_one(
        self,
        action: str,
        platform: str,
        value: str,
        *,
        options: Dict[str, Any],
    ) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        limit = int(options.get("limit", 20))
        include_transcript = bool(options.get("include_transcript", False))
        include_media = bool(options.get("include_media", False))
        include_posts = bool(options.get("include_posts", True))
        sort = str(options.get("sort", "popular"))

        if action == "post":
            if platform == "bilibili":
                return bilibili_post(
                    value,
                    include_transcript=include_transcript,
                    include_media=include_media,
                    transport=self.transport,
                )
            if platform == "weibo":
                return weibo_post(value, transport=self.transport)
            if platform == "wechat":
                return wechat_post(value, transport=self.transport)
            if platform == "zhihu":
                return zhihu_collection_or_post(value, limit=limit, transport=self.transport)
            if platform == "douyin":
                return douyin_post(value, transport=self.transport, cmd_runner=self.cmd_runner)
            if platform == "xiaohongshu":
                return xiaohongshu_post(value, include_transcript=include_transcript, transport=self.transport)
            if platform == "wechat_channels":
                return wechat_channels_post(value, transport=self.transport)
            if platform == "kuaishou":
                return kuaishou_post(value, transport=self.transport)
            if platform == "youtube":
                return youtube_post(value, include_transcript=include_transcript, transport=self.transport, cmd_runner=self.cmd_runner)
            if platform == "reddit":
                return reddit_post(value, transport=self.transport)
            if platform == "x":
                return x_post(value, expand_thread=bool(options.get("expand_thread", False)), transport=self.transport)
            if platform == "tiktok":
                return tiktok_post(value, include_transcript=include_transcript, transport=self.transport)
            if platform == "linkedin":
                return linkedin_post_or_profile(value, action="post", transport=self.transport)
            if platform == "instagram":
                return instagram_ssr(
                    value,
                    action="post",
                    include_media=include_media,
                    transport=self.transport,
                    cmd_runner=self.cmd_runner,
                )
            if platform == "facebook":
                return facebook_ssr(
                    value,
                    action="post",
                    include_media=include_media,
                    transport=self.transport,
                    cmd_runner=self.cmd_runner,
                )
            if platform == "threads":
                return threads_free(value, action="post", transport=self.transport)

        if action == "profile":
            if platform == "bilibili":
                return bilibili_profile(value, include_posts=include_posts, limit=limit, transport=self.transport)
            if platform == "weibo":
                return weibo_profile(value, transport=self.transport)
            if platform == "zhihu":
                return zhihu_profile(value, include_posts=include_posts, limit=limit, transport=self.transport)
            if platform == "xiaohongshu":
                return xiaohongshu_profile(value, include_posts=include_posts, limit=limit, transport=self.transport)
            if platform == "kuaishou":
                return kuaishou_live(value, transport=self.transport)
            if platform == "youtube":
                return youtube_profile_or_collection(value, limit=limit if include_posts else 1, feed_kind=str(options.get("feed_kind", "all")), transport=self.transport)
            if platform == "reddit":
                return reddit_search_or_collection("", author=value.lstrip("u/").lstrip("@"), limit=limit if include_posts else 1, transport=self.transport)
            if platform == "x":
                return x_profile(value, include_posts=include_posts, limit=limit, transport=self.transport)
            if platform == "tiktok":
                return tiktok_profile(
                    value,
                    include_posts=include_posts,
                    limit=limit,
                    transport=self.transport,
                    cmd_runner=self.cmd_runner,
                )
            if platform == "linkedin":
                return linkedin_post_or_profile(value, action="profile", transport=self.transport)
            if platform == "instagram":
                return instagram_ssr(value, action="profile", transport=self.transport, cmd_runner=self.cmd_runner)
            if platform == "facebook":
                return facebook_ssr(value, action="profile", transport=self.transport, cmd_runner=self.cmd_runner)
            if platform == "threads":
                return threads_free(value, action="profile", include_posts=include_posts, limit=limit, transport=self.transport)

        if action == "comments":
            if platform == "bilibili":
                return bilibili_comments(value, limit=limit, sort=sort, transport=self.transport)
            if platform == "weibo":
                return weibo_comments(value, limit=limit, transport=self.transport)
            if platform == "zhihu":
                return zhihu_daily_comments(value, limit=limit, transport=self.transport)
            if platform == "reddit":
                return reddit_comments(value, limit=limit, transport=self.transport)
            if platform == "x":
                return x_comments(value, limit=limit, transport=self.transport)
            if platform == "tiktok":
                return tiktok_comments(value, limit=limit, transport=self.transport)
            if platform == "linkedin":
                return linkedin_post_or_profile(value, action="comments", transport=self.transport)
            if platform == "instagram":
                return instagram_ssr(value, action="comments", limit=limit, transport=self.transport, cmd_runner=self.cmd_runner)
            if platform == "facebook":
                return facebook_ssr(value, action="comments", limit=limit, transport=self.transport, cmd_runner=self.cmd_runner)
            if platform == "threads":
                return threads_free(value, action="comments", limit=limit, transport=self.transport)

        if action == "collection":
            if platform == "wechat":
                return wechat_collection(value, limit=limit, transport=self.transport)
            if platform == "zhihu":
                return zhihu_collection_or_post(value, limit=limit, transport=self.transport)
            if platform == "kuaishou":
                return kuaishou_collection(limit=limit, transport=self.transport)
            if platform == "youtube":
                return youtube_profile_or_collection(value, limit=limit, feed_kind=str(options.get("feed_kind", "all")), transport=self.transport)
            if platform == "reddit":
                return reddit_search_or_collection(value, limit=limit, transport=self.transport)
            if platform == "x":
                return x_list_collection(value, limit=limit, transport=self.transport)
            if platform == "xiaohongshu":
                return xiaohongshu_collection(value or "homefeed_recommend", limit=limit, transport=self.transport)
            if platform == "threads":
                return threads_free(value, action="collection", limit=limit, transport=self.transport)

        raise RuntimeError(
            f"Tier-1 zero-config free layer does not support action='{action}' on platform='{platform}'."
        )


def _canonical_action(action: str) -> str:
    act = (action or "").strip().lower()
    mapping = {
        "posts": "post",
        "preview": "post",
        "profiles": "profile",
        "comment": "comments",
        "collections": "collection",
    }
    return mapping.get(act, act)
