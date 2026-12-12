"""Tier-1 Zero-Config Free ResearchProvider covering all 16 closed social platforms."""

from __future__ import annotations

import re
import urllib.parse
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
    detect_platform_from_url,
    normalize_platform,
    parse_target_with_platform,
)
from .discovery import (
    GLOBAL_MIRROR_POOL, MirrorHealthPool, PublicSourceError, discover_platform_links, label_query_match, query_term,
)
from .enrichment import OPTIONAL_ERRORS, native_caption
from .hot import HOT_SUPPORTED_PLATFORMS, fetch_hot
from .http_utils import CmdRunner, HttpTransport, default_cmd_runner, default_http_transport, redact_secrets
from .platforms_cn import (
    bilibili_collection,
    bilibili_comments,
    bilibili_post,
    bilibili_profile,
    bilibili_search,
    douyin_post,
    kuaishou_collection,
    kuaishou_profile,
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
    reddit_users,
    reddit_search_or_collection,
    threads_free,
    tiktok_collection,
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
    youtube_profile,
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
        self.discovery_pool = GLOBAL_MIRROR_POOL if transport is default_http_transport else MirrorHealthPool()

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

        all_items: List[NormalizedItem] = []
        raw_blobs: List[Any] = []
        errors: List[Dict[str, Any]] = []

        warnings: List[str] = []
        for raw_q in queries:
            if isinstance(raw_q, dict):
                plat = normalize_platform(raw_q.get("platform") or default_platform)
                qtext = str(raw_q.get("query") or "").strip()
            else:
                plat, qtext = parse_target_with_platform(str(raw_q), default_platform=default_platform)

            if not plat:
                errors.append({"query": str(raw_q), "code": "missing_platform", "message": "Specify platform via 'platform:keyword' or --platform."})
                continue

            if not qtext:
                errors.append({"platform": plat, "query": qtext, "code": "invalid_query", "message": "Provide a nonempty search query."})
                continue
            if search_type == "ads" and plat in {"facebook", "instagram"}:
                errors.append({"platform": plat, "query": qtext, "code": "unsupported_filter",
                               "message": "免费层不检索广告。可访问 https://www.facebook.com/ads/library/ 或运行 yichen-research setup meta --format markdown。"})
                continue
            if options.get("region") or (options.get("location") and
                    (plat != "linkedin" or search_type not in {"content", "jobs"})):
                errors.append({"platform": plat, "query": qtext, "code": "unsupported_filter",
                               "message": "Location is for LinkedIn jobs. Region is for official ads."})
                continue
            if search_type == "ads" or (search_type == "company" and plat != "linkedin") or (
                search_type in {"user", "profile", "account"} and not self.can_handle_free(plat, "search_user")
            ) or (search_type == "topic" and plat not in {"tiktok", "zhihu", "xiaohongshu"}):
                errors.append({"platform": plat, "query": qtext, "code": "unsupported_filter",
                               "message": f"No public {search_type} search for {plat}. See yichen-research setup {plat} --format markdown."})
                continue
            try:
                items, raw, _meta = self._search_one(plat, qtext, limit=limit, search_type=search_type, options=options)
                if not items:
                    errors.append({"platform": plat, "query": qtext, "code": "empty_result", "message": "No public search results."})
                    continue
                warnings.extend(_meta.get("warnings", []))
                if plat == "reddit":
                    for item in items:
                        item.extra["non_commercial_only"] = True
                if search_type in {"content", "article", "posts", "jobs"}:
                    warnings.extend(self._read_public_bodies(plat, items, int(options.get("read_limit", 2))))
                if _meta.get("backend") == "public_discovery":
                    term = query_term(plat, qtext, search_type)
                    if term:
                        for item in items:
                            label_query_match(item, term)
                        items.sort(key=lambda it: it.extra.get("query_match") == "unverified")
                        if all(it.extra.get("query_match") == "unverified" for it in items):
                            warnings.append("query_match_unconfirmed")
                all_items.extend(items)
                raw_blobs.append(raw)
            except Exception as exc:
                errors.append(
                    {
                        "platform": plat,
                        "query": qtext,
                        "code": exc.code if isinstance(exc, PublicSourceError) else "search_unavailable",
                        "message": redact_secrets(exc),
                    }
                )

        incomplete = any(w in {"public_read_limited", "body_unavailable", "fresh_share_required",
                               "exact_user_only", "query_match_unconfirmed"}
                         for w in warnings)
        status = "completed" if all_items and not errors and not incomplete else ("partial" if all_items else "failed")
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action="search",
            status=status,
            items=all_items,
            coverage={
                "total_queries": len(queries),
                "warnings": list(dict.fromkeys(warnings)),
                "returned_items": len(all_items),
            },
            billing={"charged_credits": 0, "charged_usd": 0.0},
            hygiene=compute_hygiene_stats(raw_blobs, all_items),
            errors=errors,
        )

    def _read_public_bodies(self, plat: str, items: List[NormalizedItem], read_limit: int) -> List[str]:
        if plat not in {"wechat", "wechat_channels", "zhihu", "xiaohongshu", "linkedin"}:
            return []
        warnings = []
        candidates = [i for i in items[:max(0, min(10, read_limit))]
                      if i.item_type == "search_hit" and detect_platform_from_url(i.canonical_url or "") == plat]
        for hit in candidates:
            hit.extra.setdefault("content_scope", "snippet")
        if candidates and plat == "linkedin" and self.discovery_pool.limited("linkedin_public"):
            return ["public_read_limited"]
        for hit in candidates:
            url = hit.canonical_url or ""
            if plat == "xiaohongshu" and "xsec_token" not in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query):
                warnings.append("fresh_share_required")
                continue
            try:
                body, _, _ = self._fetch_one("post", plat, url, options={"limit": 1})
                if (not body or body[0].item_type != "post" or not body[0].text
                        or body[0].extra.get("content_scope") == "snippet"):
                    warnings.append("body_unavailable")
                    continue
                item = body[0]
                hit.text = item.text
                hit.title = item.title or hit.title
                hit.author_name = item.author_name or hit.author_name
                hit.published_at = item.published_at or hit.published_at
                hit.extra["content_scope"] = item.extra.get("content_scope") or "body"
                hit.metrics.update({key: val for key, val in item.metrics.items() if val is not None})
                hit.approx_metrics.update(item.approx_metrics)
            except OPTIONAL_ERRORS as exc:
                if isinstance(exc, PublicSourceError) and exc.code == "public_read_limited":
                    if plat == "linkedin":
                        self.discovery_pool.mark_limited("linkedin_public")
                    warnings.append(exc.code)
                    break
                warnings.append("body_unavailable")
        return warnings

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
        warnings: List[str] = []
        all_items: List[NormalizedItem] = []
        raw_blobs: List[Any] = []
        errors: List[Dict[str, Any]] = []

        for target in targets:
            plat, val = parse_target_with_platform(target, default_platform=default_platform)
            if not plat:
                errors.append({"target": target, "code": "invalid_target", "message": "Unsupported or mismatched platform target."})
                continue
            if (options.get("expand_thread") and plat != "x") or (options.get("include_replies") and plat != "tiktok") or (
                options.get("feed_kind", "all") != "all" and plat != "youtube"
            ):
                errors.append({"platform": plat, "target": target, "code": "unsupported_filter",
                               "message": "Thread expansion is X-only. Reply expansion is TikTok-only. Feed filters are YouTube-only."})
                continue
            try:
                if plat == "kuaishou" and act == "collection" and not re.fullmatch(
                    r"(?:brilliant|https?://(?:www\.)?kuaishou\.com/brilliant/?)", val, re.I
                ):
                    raise PublicSourceError("unsupported_filter", "Only collection kuaishou:brilliant is available. Author collections are unavailable.")
                items, raw, meta = self._fetch_one(act, plat, val, options=options)
                limit = max(1, int(options.get("limit", 20)))
                if act == "comments":
                    items = [it for it in items if it.item_type == "comment" and (it.text or it.title or it.extra.get("image_urls"))][:limit]
                elif act == "collection":
                    items = [it for it in items if it.item_type != "profile"][:limit]
                if items and act == "profile":
                    profile = next((it for it in items if it.item_type == "profile" and (
                        it.title or it.author_name or it.text or any(v is not None for v in it.metrics.values()))), None)
                    if profile is None:
                        raise RuntimeError("Required creator metadata is unavailable.")
                    posts = [it for it in items if it.item_type == "post"][:limit] if options.get("include_posts", True) else []
                    if options.get("include_posts", True) and not posts and profile.metrics.get("posts") != 0:
                        warnings.append("recent_posts_unavailable")
                    items = [profile] + posts
                if not items:
                    errors.append({"platform": plat, "target": target, "code": "empty_result", "message": f"No public {act} records returned."})
                    continue
                if act == "post" and options.get("include_transcript") and plat in {"weibo", "linkedin", "facebook"}:
                    if not items[0].transcript:
                        items[0].transcript = native_caption(val, transport=self.transport, cmd_runner=self.cmd_runner)
                        if items[0].transcript:
                            items[0].extra["transcript_source"] = "platform_caption"
                warnings.extend(meta.get("warnings", []))
                if options.get("expand_thread") and meta.get("backend") != "fxtwitter_v2_thread":
                    warnings.append("thread_unavailable")
                if act == "post" and options.get("include_transcript") and not any(it.transcript for it in items):
                    warnings.append("transcript_unavailable")
                if act == "post" and options.get("include_media") and not any(
                    it.extra.get(key) for it in items for key in
                    ("video_url", "audio_url", "audio_urls", "image_urls", "live_photo_urls", "live_streams")
                ):
                    warnings.append("media_unavailable")
                all_items.extend(items)
                raw_blobs.append(raw)
            except Exception as exc:
                code = exc.code if isinstance(exc, PublicSourceError) else "fetch_failed"
                errors.append({"platform": plat, "target": target, "code": code, "message": redact_secrets(exc)})

        status = "partial" if all_items else "failed"
        if all_items and not errors and not warnings:
            status = "preview" if action == "preview" else "completed"
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action="preview" if action == "preview" else act,
            status=status,
            items=all_items,
            coverage={
                "total_targets": len(targets),
                "warnings": list(dict.fromkeys(warnings)),
                "completed_targets": len(targets) - len(errors),
                "failed_targets": len(errors),
                "returned_items": len(all_items),
            },
            billing={"charged_credits": 0, "charged_usd": 0.0},
            hygiene=compute_hygiene_stats(raw_blobs, all_items),
            errors=errors,
        )

    def _discover(self, platform: str, query: str, *, search_type: str, limit: int
                  ) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        return discover_platform_links(platform, query, search_type=search_type, limit=limit,
                                       transport=self.transport, mirror_pool=self.discovery_pool)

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
            st = "bili_user" if search_type in {"user", "account", "profile"} else "video"
            return bilibili_search(query, search_type=st, limit=limit, transport=self.transport)
        if platform == "weibo":
            if search_type in {"user", "account", "profile"}:
                return self._discover("weibo", query, search_type="user", limit=limit)
            try:
                return weibo_search(query, limit=limit, transport=self.transport)
            except Exception:
                return self._discover("weibo", query, search_type=search_type, limit=limit)
        if platform == "youtube":
            try:
                return youtube_search(query, limit=limit, cmd_runner=self.cmd_runner)
            except Exception:
                return self._discover("youtube", query, search_type=search_type, limit=limit)
        if platform == "reddit":
            if search_type in {"user", "account", "profile"}:
                return reddit_users(query, exact=False, limit=limit, transport=self.transport)
            try:
                return reddit_search_or_collection(query, limit=limit, transport=self.transport)
            except Exception:
                return self._discover("reddit", query, search_type=search_type, limit=limit)
        if platform == "x":
            try:
                return x_search_nitter_rss(query, limit=limit, transport=self.transport, mirror_pool=self.discovery_pool)
            except PublicSourceError as exc:
                if exc.code != "public_search_limited":
                    raise
                try:
                    hits, raw, meta = self._discover("x", query, search_type=search_type, limit=limit)
                except PublicSourceError:
                    raise exc from None
                if not hits:
                    raise
                meta.setdefault("warnings", []).append(exc.code)
                return hits, raw, meta
            except OPTIONAL_ERRORS:
                return self._discover("x", query, search_type=search_type, limit=limit)
        if platform == "linkedin":
            if search_type in {"user", "account", "profile", "posts", "article"}:
                return self._discover("linkedin", query, search_type=search_type, limit=limit)
            location = str(options.get("location") or "")
            if not self.discovery_pool.limited("linkedin_public"):
                try:
                    if search_type == "company":
                        return linkedin_typeahead_companies(query, limit=limit, transport=self.transport)
                    return linkedin_search_jobs(query, location=location, limit=limit, transport=self.transport)
                except PublicSourceError as exc:
                    if exc.code != "public_read_limited":
                        raise
                    self.discovery_pool.mark_limited("linkedin_public")
                except OPTIONAL_ERRORS:
                    if location:
                        raise
            if location:
                # An index search cannot preserve the requested job location.
                raise PublicSourceError("public_read_limited", "LinkedIn limited job search. Wait before retrying.")
            mode = "company" if search_type == "company" else "jobs"
            hits, raw, meta = self._discover("linkedin", query, search_type=mode, limit=limit)
            if self.discovery_pool.limited("linkedin_public"):
                meta.setdefault("warnings", []).append("public_read_limited")
            return hits, raw, meta
        if platform == "tiktok":
            if search_type in {"user", "account", "profile", "topic", "tag", "hashtag"}:
                mode = "topic" if search_type in {"topic", "tag", "hashtag"} else "user"
                return tiktok_search_user_or_topic(query, mode=mode, limit=limit, transport=self.transport)
            return self._discover("tiktok", query, search_type=search_type, limit=limit)
        if platform == "zhihu":
            if search_type in {"topic", "suggest"}:
                return zhihu_suggest(query, limit=limit, transport=self.transport)
            return self._discover("zhihu", query, search_type=search_type, limit=limit)
        if platform == "xiaohongshu" and search_type == "topic":
            trends = fetch_hot(platform, limit=100, transport=self.transport)
            matches = [it for it in trends.items if query.casefold() in (it.title or "").casefold()][:limit]
            if matches:
                for item in matches:
                    item.extra["content_scope"] = "trend_match"
                return matches, {"examined": len(trends.items)}, {"backend": "rednote_trend_match"}
        if platform in {"xiaohongshu", "wechat", "douyin", "kuaishou", "instagram", "facebook", "threads", "wechat_channels"}:
            return self._discover(platform, query, search_type=search_type, limit=limit)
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
                return kuaishou_profile(value, transport=self.transport)
            if platform == "youtube":
                return youtube_profile(value, include_posts=include_posts, limit=limit,
                                       feed_kind=str(options.get("feed_kind", "all")), transport=self.transport)
            if platform == "reddit":
                return reddit_users(value, include_posts=include_posts, limit=limit, transport=self.transport)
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
                return linkedin_post_or_profile(value, action="profile", limit=limit, transport=self.transport)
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
                return tiktok_comments(value, limit=limit, include_replies=bool(options.get("include_replies")),
                                       transport=self.transport)
            if platform == "linkedin":
                return linkedin_post_or_profile(value, action="comments", limit=limit, transport=self.transport)
            if platform == "instagram":
                return instagram_ssr(value, action="comments", limit=limit, transport=self.transport, cmd_runner=self.cmd_runner)
            if platform == "facebook":
                return facebook_ssr(value, action="comments", limit=limit, transport=self.transport, cmd_runner=self.cmd_runner)
            if platform == "threads":
                return threads_free(value, action="comments", limit=limit, transport=self.transport)

        if action == "collection":
            if platform == "bilibili":
                return bilibili_collection(value, limit=limit, transport=self.transport)
            if platform == "tiktok":
                return tiktok_collection(value, limit=limit, cmd_runner=self.cmd_runner)
            if platform == "weibo":
                match = re.fullmatch(r"(?:https?://(?:www\.)?weibo\.com/(?:u/)?)?(\d{3,})/?", value)
                if not match:
                    raise ValueError("Weibo collection requires a numeric author ID or profile URL.")
                uid = match.group(1)
                hits, raw, meta = self._discover("weibo", uid, search_type="collection", limit=limit)
                posts = []
                for hit in hits:
                    path = urllib.parse.urlparse(hit.canonical_url or "").path
                    if re.fullmatch(rf"/{uid}/(?!profile/?$|home/?$)[A-Za-z0-9]{{7,14}}/?", path):
                        hit.extra["content_scope"] = "indexed_links"
                        posts.append(hit)
                return posts[:limit], raw, meta
            if platform == "wechat":
                return wechat_collection(value, limit=limit, transport=self.transport)
            if platform == "zhihu":
                return zhihu_collection_or_post(value, limit=limit, transport=self.transport)
            if platform == "kuaishou":
                return kuaishou_collection(limit=limit, transport=self.transport)
            if platform == "youtube":
                return youtube_profile_or_collection(value, limit=limit, feed_kind=str(options.get("feed_kind", "all")), transport=self.transport)
            if platform == "reddit":
                try:
                    return reddit_search_or_collection(value, limit=limit, transport=self.transport)
                except OPTIONAL_ERRORS:
                    match = re.fullmatch(r"(?:https?://(?:www\.)?reddit\.com/)?r/([A-Za-z0-9_]+)/?", value, flags=re.I)
                    if not match:
                        raise
                    slug = "r/" + match.group(1)
                    links, raw, meta = self._discover("reddit", slug, search_type="collection",
                                                               limit=limit)
                    links = [it for it in links if urllib.parse.urlparse(it.canonical_url or "").path.lower().startswith(
                        f"/{slug.lower()}/comments/")]
                    if not links:
                        raise
                    for item in links:
                        item.extra.update(content_scope="indexed_links", non_commercial_only=True)
                    return links, raw, {**meta, "warnings": ["indexed_links_only"]}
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
