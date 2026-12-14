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
    speech_digest,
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
    GLOBAL_MIRROR_POOL, MirrorHealthPool, PublicSourceError, classify, discover_platform_links,
    is_deep_platform_content_url, label_query_match, linkedin_name_hint, public_transport, query_term, record,
)
from .enrichment import OPTIONAL_ERRORS, native_caption
from .http_utils import PRIVATE_TEXT
from .quality import linkedin_profile_url
from .recovery import Result, reddit_feed, reddit_user_feed, scoped_posts, subreddit_query, tiktok_tag_posts
from .hot import HOT_SUPPORTED_PLATFORMS, fetch_hot
from .routes import Route, archive_author, routes
from . import monid, bili_lists, discussion, meta_posts, page_extract, references, x_sources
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
    weibo_photo_posts,
    weibo_post,
    weibo_nickname,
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


_FX_STOP = frozenset({"public_read_limited", "public_search_limited", "public_access_required",
                      "public_login_required", "public_identity_mismatch", "cooldown", "browser_gate"})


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
        self.transport = public_transport if transport is default_http_transport else transport
        self.cmd_runner = cmd_runner
        self.discovery_pool = GLOBAL_MIRROR_POOL if transport is default_http_transport else MirrorHealthPool()
        self.gap_review = None  # opt-in, per CLI invocation, never a network callback
        self.no_index = False
        self.no_primary_index = False
        self.explain = False
        self.free_source = ""
        self.allow_monid = False
        self.allow_aihot = False
        self.browser_read = False
        self.cache_hours = 0
        self.recheck_cache = False
        self.candidates: Optional[List[dict]] = None
        self.within: List[str] = []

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
        options["_monid"] = {}
        default_platform = normalize_platform(options.get("platform"))
        limit = int(options.get("limit", 20))
        search_type = str(options.get("search_type", "content")).lower()

        all_items: List[NormalizedItem] = []
        raw_blobs: List[Any] = []
        errors: List[Dict[str, Any]] = []

        warnings: List[str] = []
        traces: List[dict] = []
        leads: List[NormalizedItem] = []
        options["_browser_stops"] = {}
        for index, raw_q in enumerate(queries):
            attempts: List[dict] = []
            options.update(_attempts=attempts, _leads=leads, _attempted_x_posts=set())
            if isinstance(raw_q, dict):
                plat = normalize_platform(raw_q.get("platform") or default_platform)
                qtext = str(raw_q.get("query") or "").strip()
            else:
                plat, qtext = parse_target_with_platform(str(raw_q), default_platform=default_platform)

            source = options.get("free_source") or self.free_source
            enabled = options.get("allow_aihot", self.allow_aihot)
            if source == "aihot" or enabled:
                if (plat != "x" or search_type != "content" or len(queries) != 1 or not references.aihot_query(qtext)
                        or enabled and source or self.no_index or options.get("no_index") or self.candidates is not None
                        or self.within or options.get("within") or self.browser_read or options.get("browser_read")
                        or self.cache_hours or options.get("cache_hours") or not 1 <= int(options.get("read_limit", 2)) <= 10):
                    errors.append({"platform": plat, "code": "unsupported_filter",
                                   "message": "AIHOT accepts a single free, public X keyword query."})
                    continue
            if PRIVATE_TEXT.search(urllib.parse.unquote(qtext)):
                errors.append({"platform": plat, "code": "invalid_query",
                               "message": "Remove sensitive parameters before public search."})
                continue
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
            if search_type == "ads" or (search_type in {"company", "posts"} and plat != "linkedin") or (
                search_type in {"user", "profile", "account"} and not self.can_handle_free(plat, "search_user")
            ) or (search_type == "topic" and plat not in {"tiktok", "zhihu", "xiaohongshu"}):
                errors.append({"platform": plat, "query": qtext, "code": "unsupported_filter",
                               "message": f"No public {search_type} search for {plat}. See yichen-research setup {plat} --format markdown."})
                continue
            first_item, first_error, first_warning = len(all_items), len(errors), len(warnings)
            try:
                items, raw, _meta = self._with_history(
                    plat, qtext, search_type, options,
                    lambda: self._search_one(plat, qtext, limit=limit, search_type=search_type, options=options))
                if not items:
                    errors.append({"platform": plat, "query": qtext, "code": "empty_result", "message": "No public search results."})
                    continue
                warnings.extend(_meta.get("warnings", []))
                if plat == "reddit":
                    for item in items:
                        item.extra["non_commercial_only"] = True
                if _meta.get("backend") == "history":
                    all_items.extend(items)
                    continue
                native_readers = {"wechat", "wechat_channels", "zhihu", "xiaohongshu", "linkedin"}
                # Keep non-CLI callers' legacy read budget unless explicitly requested.
                index_read = _meta.get("backend") == "public_discovery" and (
                    plat in {"weibo", "reddit"} or self.candidates is not None or "read_limit" in options)
                users = search_type in {"user", "profile", "account"} and plat in {"weibo", "linkedin"}
                if users and (index_read or _meta.get("backend") == "wikidata"):
                    budget = max(0, min(10, int(options.get("read_limit", 2))))
                    if plat == "weibo":
                        budget -= sum(a["route"] in {"screen_name", "profile"} for a in attempts)
                        if options.get("_weibo_stopped"):
                            budget = 0
                    warnings.extend(self._read_profiles(plat, qtext, items, budget, attempts))
                    if plat == "weibo":
                        # Several indexed domains and /u/<uid> can resolve to one person.
                        seen = set()
                        unique = []
                        for item in items:
                            if item.item_type == "profile":
                                if item.item_id in seen:
                                    continue
                                seen.add(item.item_id)
                            unique.append(item)
                        items = unique
                        if any(i.item_type == "search_hit" and not i.extra.get("_pending_read") for i in items):
                            warnings.append("identity_candidates_only")
                if (search_type in {"content", "article", "posts", "jobs"} and _meta.get("backend") != "within"
                        and (plat in native_readers or index_read or _meta.get("backend") == "reddit_feed")):
                    budget = max(0, min(10, int(options.get("read_limit", 2))))
                    if plat == "x":
                        budget = min(budget, self._x_remaining(options))
                    options["_bare_term"] = query_term(plat, qtext, search_type)
                    public = (_meta.get("backend") == "public_discovery" and self.candidates is None
                              and not (self.no_index or options.get("no_index") or self.no_primary_index
                                       or options.get("no_primary_index") or self.within or options.get("within")
                                       or self.free_source or options.get("free_source")))
                    if public and plat == "douyin" and budget > 1 and search_type == "content":
                        notes = self._read_douyin(items, qtext, limit, budget, attempts, options)
                    else:
                        notes = self._read_public_bodies(plat, items, budget, attempts, options)
                        if (public and plat in {"zhihu", "xiaohongshu"}
                                and not any(w in notes for w in ("browser_gate", "public_read_limited"))):
                            notes.extend(self._read_indexed_pages(plat, items, budget, attempts))
                    warnings.extend(notes)
                    if (plat == "x" and enabled and _meta.get("backend") == "public_discovery"
                            and not any(step["route"] == "aihot" for step in attempts)
                            and not any(i.extra.get("content_scope") == "body" and x_sources.literal_body(i, qtext)
                                        for i in items)):
                        # Discovery titles can match while the originals do not.
                        try:
                            extra, _, detail = self._aihot(qtext, limit, options)
                            if extra:
                                items = extra
                                warnings.extend(detail["warnings"])
                        except PublicSourceError as exc:
                            warnings.append(exc.code)
                if self.candidates is not None:
                    items = [i for i in items if not i.extra.get("_pending_read")][:limit]
                    if not items:
                        raise PublicSourceError("empty_result", "No supplied URL yielded matching public evidence.")
                if (_meta.get("backend") in {"public_discovery", "reddit_feed", "scoped_feed", "tag_posts"}
                        or (_meta.get("backend") == "x_nitter_search_rss" and search_type == "content")):
                    term = query_term(plat, qtext, search_type)
                    if term:
                        for item in items:
                            if not users:
                                label_query_match(item, term)
                        items.sort(key=lambda it: it.extra.get("query_match") == "unverified")
                        if all(it.extra.get("query_match") == "unverified" for it in items):
                            warnings.append("query_match_unconfirmed")
                self._remember(plat, qtext, search_type, items, options)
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

            finally:
                if self.allow_monid:
                    monid.supplement(self.cmd_runner, plat, qtext, limit, options,
                                     all_items, errors, warnings, first_item, first_error)
                if self.gap_review is not None:
                    self.gap_review.observe(plat, qtext, all_items[first_item:], errors[first_error:],
                                            warnings[first_warning:], attempts)
                if plat == "weibo" and any(
                        a["route"] in {"screen_name", "profile"} and a["outcome"] in
                        {"public_login_required", "public_access_required", "public_read_limited", "cooldown"}
                        for a in attempts):
                    options["_weibo_stopped"] = True
                self._report(traces, attempts, options, index, plat, warnings)

        incomplete = any(w in {"public_read_limited", "body_unavailable", "profile_unavailable", "fresh_share_required",
                               "exact_user_only", "query_match_unconfirmed", "feed_only", "exact_topic_only",
                               "scoped_feed_only", "cited_posts_only", "within_only", "historical_links_only",
                               "supplied_links_only", "rechecked_public_links",
                               "original_post_only", "title_only", "third_party_text", "identity_candidates_only",
                               "public_feed_sample", "federated_sample", "metadata_only", "topic_only",
                               "browser_context", "browser_gate", "browser_unavailable", "suggestions_only"}
                         for w in warnings)
        status = "completed" if all_items and not errors and not incomplete else ("partial" if all_items else "failed")
        billing = monid.settlement(options, errors)
        if billing.get("monid_alert"):
            status = "failed"
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action="search",
            status=status,
            items=all_items,
            coverage={
                "total_queries": len(queries),
                "attempts": traces, "leads": [item.to_public_dict() for item in leads[:20]],
                "warnings": list(dict.fromkeys(warnings)),
                "returned_items": len(all_items),
            },
            billing=billing,
            hygiene=compute_hygiene_stats(raw_blobs, all_items),
            errors=errors,
        )

    def _read_profiles(self, platform: str, query: str, items: List[NormalizedItem],
                       read_limit: int, attempts: List[dict]) -> List[str]:
        warnings = []
        expected = query_term(platform, query, "user")
        term = expected.casefold()
        spent = 0
        for i, hit in enumerate(items):
            if spent >= max(0, min(10, read_limit)):
                break
            url = hit.canonical_url or ""
            mapped = hit.extra.get("public_source") == "wikidata"
            if (hit.item_type != "search_hit" or not is_deep_platform_content_url(url, platform, "user")
                    or (hit.extra.get("query_match") == "unverified" and not mapped
                        and not hit.extra.get("_pending_read")
                        and not (platform == "linkedin" and linkedin_name_hint(hit, term)))):
                continue
            path = urllib.parse.urlsplit(url)
            if path.scheme != "https" or path.query or path.fragment:
                continue
            if platform == "linkedin":
                url = linkedin_profile_url(url)
                if not url:
                    continue
                path = urllib.parse.urlsplit(url)
            spent += 1
            try:
                if platform == "weibo":
                    profiles, _, _ = self._try_source("weibo_web", "profile", lambda: weibo_profile(
                        url, include_posts=False, transport=self.transport), attempts)
                else:
                    profiles, _, _ = self._try_source("linkedin_pages", "profile", lambda: linkedin_post_or_profile(
                        url, action="profile", limit=1, transport=self.transport), attempts)
                profile = next((p for p in profiles if p.item_type == "profile"), None)
                actual = (profile.author_name or profile.title or "").strip() if profile else ""
                if (not profile or actual.casefold() != term
                        or (platform == "weibo" and actual != expected)):
                    hit.extra["query_match"] = "unverified"
                    hit.extra.pop("match_fields", None)
                    warnings.append("profile_unavailable")
                    continue
                destination = urllib.parse.urlsplit(profile.canonical_url or "")
                same = (destination.path.rstrip("/") == path.path.rstrip("/") and destination.scheme == "https"
                        and destination.hostname == path.hostname)
                if platform == "linkedin":
                    same = same and profile.extra.get("type") == "Person" and profile.extra.get("profile_url_present")
                else:
                    same = bool(profile.item_id and (same or (
                        profile.author_handle and profile.author_handle.casefold() == path.path.strip("/").casefold())))
                if not same:
                    hit.extra["query_match"] = "unverified"
                    hit.extra.pop("match_fields", None)
                    warnings.append("profile_unavailable")
                    continue
                profile.extra["content_scope"] = "verified_profile"
                label_query_match(profile, term)
                if mapped:
                    profile.extra["public_source"] = "wikidata"
                items[i] = profile
            except PublicSourceError as exc:
                warnings.append("profile_unavailable")
                if exc.code in {"public_read_limited", "public_search_limited", "public_login_required"}:
                    break
        return warnings

    @staticmethod
    def _video_matches(platform: str, url: str, payload: Any) -> bool:
        """Verify the response's ID, not an item ID inferred from the requested URL."""
        if not isinstance(payload, dict):
            return False
        path = urllib.parse.urlsplit(url).path.rstrip("/")
        if platform == "bilibili":
            data = payload.get("data")
            view = data.get("View") if isinstance(data, dict) else None
            if not isinstance(view, dict):
                return False
            expected = path.rsplit("/", 1)[-1]
            if re.fullmatch(r"BV[0-9A-Za-z]{10}", expected):
                return view.get("bvid") == expected
            return bool(re.fullmatch(r"av[0-9]+", expected, re.I)
                        and str(view.get("aid")) == expected[2:])
        from .discovery import _content_identity
        expected = _content_identity(url, "youtube")[1]
        return bool(re.fullmatch(r"[A-Za-z0-9_-]{11}", expected)
                    and (payload.get("videoId") or payload.get("id")) == expected)

    def _read_douyin(self, items: List[NormalizedItem], query: str, limit: int,
                     budget: int, attempts: List[dict], options: dict) -> List[str]:
        """Try the first original video. Spend remaining reads on a matching note before more titles."""
        warnings = self._read_public_bodies("douyin", items, 1, attempts, options)
        if any(w in warnings for w in ("browser_gate", "public_read_limited")):
            return warnings
        first = items[0]
        term = query_term("douyin", query, "content")
        spent = 1
        recovered = []
        if first.extra.get("content_scope") in {"title", "snippet", "video_metadata", "video_frame_text"}:
            try:
                candidates, _, _ = self._try_source("exa_free_mcp", "note_index", lambda: page_extract.notes(
                    term, limit, self.transport), attempts)
                for hit in candidates:
                    if spent >= budget or len(recovered) >= limit:
                        break
                    spent += 1
                    try:
                        result, _, detail = self._try_source("exa_free_mcp", "index_a_page",
                            lambda: page_extract.read(hit, self.transport, term), attempts)
                    except PublicSourceError as exc:
                        if exc.code in {"public_read_limited", "public_search_limited"}:
                            warnings.append(exc.code)
                            break
                        continue
                    recovered.extend(result)
                    warnings.extend(detail["warnings"])
            except PublicSourceError as exc:
                if exc.code in {"public_read_limited", "public_search_limited"}:
                    warnings.append(exc.code)
        if spent < budget:
            warnings.extend(self._read_public_bodies("douyin", items[1:], budget - spent, attempts, options))
        if recovered:
            ids = {it.item_id for it in recovered}
            for it in items:
                work = re.fullmatch(r"/(?:share/)?(?:video|note)/([0-9]+)/?",
                                    urllib.parse.urlsplit(it.canonical_url or "").path)
                identity = it.item_id or (work[1] if work else None)
                if identity not in ids:
                    recovered.append(it)
                    if identity:
                        ids.add(identity)
            items[:] = recovered[:limit]
            if not any(it.extra.get("content_scope") == "title" for it in items):
                warnings = [w for w in warnings if w not in {"title_only", "fallback_douyin-player"}]
        return warnings

    def _read_indexed_pages(self, platform: str, items: List[NormalizedItem],
                            budget: int, attempts: List[dict]) -> List[str]:
        """Only enrich links from a normal public search, inside the same candidate budget."""
        warnings = []
        for hit in items[:max(0, min(10, budget))]:
            if (hit.item_type != "search_hit" or hit.extra.get("content_scope") != "snippet"
                    or not page_extract.page_url(platform, hit.canonical_url or "")):
                continue
            try:
                results, _, detail = self._try_source("exa_free_mcp", "index_a_page",
                                                      lambda: page_extract.read(hit, self.transport), attempts)
            except PublicSourceError as exc:
                if exc.code in {"public_search_limited", "public_read_limited"}:
                    warnings.append(exc.code)
                    break
                continue
            page = results[0]
            hit.canonical_url, hit.item_id = page.canonical_url, page.item_id
            hit.title, hit.text = page.title, page.text
            hit.author_name, hit.author_handle, hit.author_id = page.author_name, page.author_handle, page.author_id
            hit.published_at = page.published_at
            hit.extra.update(page.extra)
            warnings.extend(detail["warnings"])
        return warnings

    def _read_public_bodies(self, plat: str, items: List[NormalizedItem], read_limit: int,
                            attempts: Optional[List[dict]] = None, options: Optional[dict] = None) -> List[str]:
        opts = options or {}
        use_browser = bool(self.browser_read or opts.get("browser_read"))
        stops = opts.setdefault("_browser_stops", {})
        video = plat in {"bilibili", "youtube"}
        if not video and plat not in {"wechat", "wechat_channels", "zhihu", "xiaohongshu", "linkedin",
                        "weibo", "reddit", "tiktok", "douyin", "kuaishou", "threads", "instagram", "facebook", "x"}:
            return []
        warnings = []
        candidates = [(idx, i) for idx, i in enumerate(items[:max(0, min(10, read_limit))])
                      if i.item_type == "search_hit" and detect_platform_from_url(i.canonical_url or "") == plat]
        if plat == "x":
            # Index pages may repeat a link already read through another route or host.
            candidates = []
            seen = opts.setdefault("_attempted_x_posts", set())
            chosen = set()
            for idx, item in enumerate(items):
                if len(candidates) >= max(0, min(10, read_limit)):
                    break
                link = item.canonical_url or ""
                key = re.search(r"/status/([1-9][0-9]{0,23})(?:/|$)", urllib.parse.urlsplit(link).path)
                if (item.item_type != "search_hit" or not key or detect_platform_from_url(link) != "x"
                        or key[1] in seen or key[1] in chosen):
                    continue
                chosen.add(key[1])
                candidates.append((idx, item))
        for _, hit in candidates:
            hit.extra.setdefault("content_scope", "snippet")
        jobs = plat == "linkedin" and any(is_deep_platform_content_url(
            hit.canonical_url or "", "linkedin", "jobs") for _, hit in candidates)
        if jobs and self.discovery_pool.limited("linkedin_public"):
            record(attempts, "body", "cooldown", wait=self.discovery_pool.remaining("linkedin_public"))
            return ["public_read_limited"]
        for idx, hit in candidates:
            url = hit.canonical_url or ""
            if (plat == "xiaohongshu" and (not use_browser or plat in stops) and
                    "xsec_token" not in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)):
                warnings.append("fresh_share_required")
                record(attempts, "body", "fresh_share_required")
                continue
            try:
                if plat == "x":
                    opts["_attempted_x_posts"].add(urllib.parse.urlsplit(url).path.split("/status/")[1].split("/")[0])
                if hit.extra.get("_pending_read"):
                    key = "fx" if plat == "x" else plat + "_public"
                    route = "history_post" if opts.get("_from_history") else "supplied_post"
                    rows, _, _ = self._try_source(key, route, lambda: meta_posts.supplied_post(
                        plat, url, opts.get("_bare_term", ""), self.transport), attempts)
                    if rows:
                        items[idx] = rows[0]
                    continue
                if plat == "x":
                    body, payload, detail = self._try_source("fx", "fx",
                        lambda: x_post(url, transport=self.transport, single_read=True), attempts)
                    body[0].extra.setdefault("content_scope", "body")
                    body[0].extra["public_source"] = "fx"
                else:
                    body, payload, detail = self._fetch_one(
                        "post", plat, url, options={"limit": 1, "_attempts": attempts if attempts is not None else [],
                                                   "browser_read": use_browser, "_browser_stops": stops})
                if (body and body[0].platform == plat and body[0].extra.get("content_scope") in {
                        "title", "video_metadata", "video_frame_text"}
                        and body[0].title and body[0].item_id and (not hit.item_id or hit.item_id == body[0].item_id)):
                    hit.title, hit.text, hit.item_id = body[0].title, None, body[0].item_id
                    hit.author_name, hit.author_handle, hit.author_id = body[0].author_name, body[0].author_handle, body[0].author_id
                    hit.extra.update(body[0].extra)
                    hit.published_at = body[0].published_at
                    hit.metrics.update({k: v for k, v in body[0].metrics.items() if v is not None})
                    hit.approx_metrics.update(body[0].approx_metrics)
                    hit.missing_fields = list(body[0].missing_fields)
                    warnings.extend(detail.get("warnings", []))
                    scope = body[0].extra["content_scope"]
                    if scope == "title":
                        warnings.append("title_only")
                    record(attempts, scope, "ok", 1)
                    continue
                if (not body or body[0].item_type != "post" or not body[0].text
                        or body[0].extra.get("content_scope") == "snippet"):
                    warnings.append("body_unavailable")
                    record(attempts, "body", "body_unavailable")
                    continue
                item = body[0]
                if (item.platform != plat or (hit.item_id and item.item_id and hit.item_id != item.item_id
                        and not (plat == "x" and item.extra.get("content_scope") == "repost_original"))
                        or (video and not self._video_matches(plat, url, payload))):
                    warnings.append("body_unavailable")
                    record(attempts, "body", "public_identity_mismatch")
                    continue
                record(attempts, "body", "ok", 1)
                if plat == "x" and item.extra.get("content_scope") == "repost_original":
                    # Do not combine original-post metrics with a repost URL or the index title.
                    warnings.append("original_post_only")
                    hit.canonical_url = item.canonical_url
                    hit.extra["source_post_url"] = item.extra["source_post_url"]
                    hit.title, hit.author_name, hit.published_at = None, None, None
                hit.item_id = item.item_id or hit.item_id
                # A successful body read replaces discovery text. Index-only claims
                # must not make an unrelated page appear to contain the query.
                hit.author_handle = item.author_handle
                hit.author_id = item.author_id
                if item.extra.get("public_source"):
                    hit.extra["public_source"] = item.extra["public_source"]
                    warnings.extend(detail.get("warnings", []))
                hit.text = item.text
                hit.title = item.title
                hit.author_name = item.author_name
                hit.published_at = item.published_at
                hit.extra["content_scope"] = ("video_description" if video
                                              else item.extra.get("content_scope") or "body")
                hit.metrics.update({key: val for key, val in item.metrics.items() if val is not None})
                hit.approx_metrics.update(item.approx_metrics)
                hit.missing_fields = [k for k in hit.missing_fields if hit.metrics.get(k.removeprefix("metrics.")) is None]
            except OPTIONAL_ERRORS as exc:
                failure = classify(exc)
                record(attempts, "body", failure.code, wait=failure.delay or 0)
                if plat == "x" and failure.code in _FX_STOP:
                    warnings.extend(["body_unavailable", failure.code])
                    break
                if isinstance(exc, PublicSourceError) and exc.code == "public_read_limited":
                    if jobs:
                        self.discovery_pool.mark_limited("linkedin_public", exc.delay)
                    warnings.append(exc.code)
                    break
                if (failure.code in {"browser_gate", "browser_unavailable"}
                        or (hit.extra.get("_pending_read") and failure.code in {
                            "public_access_required", "public_login_required", "public_search_limited"})):
                    warnings.append(failure.code)
                    break
                warnings.append("body_unavailable")
        return warnings

    def fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
        options["_monid"] = {}
        act = _canonical_action(action)
        if act == "hot":
            if not targets:
                raise ValueError(f"hot requires a platform (supported: {', '.join(HOT_SUPPORTED_PLATFORMS)})")
            plat = normalize_platform(targets[0])
            steps: List[dict] = []
            result = fetch_hot(
                plat,
                limit=int(options.get("limit", 30)),
                board=str(options.get("board", "all")),
                region=str(options.get("region", "US")),
                transport=self.transport, attempts=steps, free_source=options.get("free_source") or self.free_source,
            )
            if self.explain or options.get("explain"):
                if not steps:
                    record(steps, "hot", result.errors[0]["code"] if result.errors else result.status, len(result.items))
                result.coverage["attempts"] = [dict(step, input=0, platform=plat) for step in steps]
            return result

        default_platform = normalize_platform(options.get("platform"))
        warnings: List[str] = []
        all_items: List[NormalizedItem] = []
        raw_blobs: List[Any] = []
        errors: List[Dict[str, Any]] = []

        traces: List[dict] = []
        options["_browser_stops"] = {}
        for index, target in enumerate(targets):
            attempts: List[dict] = []
            first_item, first_error, first_warning = len(all_items), len(errors), len(warnings)
            options.update(_attempts=attempts)
            plat, val = parse_target_with_platform(target, default_platform=default_platform)
            if not plat:
                errors.append({"target": target, "code": "invalid_target", "message": "Unsupported or mismatched platform target."})
                continue
            if (options.get("expand_thread") and plat != "x") or (options.get("include_replies") and (act != "comments" or plat not in {"tiktok", "bilibili", "youtube"})) or (
                options.get("feed_kind", "all") != "all" and plat != "youtube"
            ):
                errors.append({"platform": plat, "target": target, "code": "unsupported_filter",
                               "message": "Thread expansion is X-only. Replies are supported for TikTok, Bilibili and YouTube comments. Feed filters are YouTube-only."})
                continue
            try:
                if plat == "kuaishou" and act == "collection" and not re.fullmatch(
                    r"(?:brilliant|discover|https?://(?:www\.)?kuaishou\.com/brilliant/?)", val, re.I
                ):
                    raise PublicSourceError("unsupported_filter", "Use collection kuaishou:brilliant or kuaishou:discover. No author collections.")
                if act == "collection":
                    items, raw, meta = self._with_history(
                        plat, val, act, options, lambda: self._fetch_one(act, plat, val, options=options))
                    if items and meta.get("backend") != "history":
                        self._remember(plat, val, act, items, options)
                else:
                    items, raw, meta = self._fetch_one(act, plat, val, options=options)
                if meta.get("backend") == "youtube_video_tab":
                    record(attempts, "youtube-atom", meta["warnings"][0])
                    record(attempts, "youtube-videos", "ok", len(items))
                if not items and act == "comments" and meta.get("public_comment_total"):
                    total = meta["public_comment_total"]
                    record(attempts, "direct", "public_comment_count_only")
                    attempts[-1]["reported_total"] = total
                    errors.append({"platform": plat, "target": target, "code": "empty_result",
                                   "message": f"The public response reports a comment total of {total}, "
                                              "but exposes no comment bodies for this post."})
                    continue
                if not items and act == "comments" and meta.get("public_comments_empty"):
                    record(attempts, "direct", "public_comments_empty")
                    raise PublicSourceError("public_comments_empty",
                                            "The matched public response contains an empty comment list. "
                                            "This does not establish the total visible to other audiences.")
                if not attempts:
                    record(attempts, "direct", "ok" if items else "empty_result", len(items))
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
                if (act == "post" and options.get("include_transcript") and plat in {"weibo", "linkedin", "facebook"}
                        and not (self.free_source or options.get("free_source"))):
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
                if not attempts:
                    record(attempts, "direct", code, wait=getattr(exc, "delay", None) or 0)
                errors.append({"platform": plat, "target": target, "code": code, "message": redact_secrets(exc)})
            finally:
                if self.gap_review is not None:
                    self.gap_review.observe(plat, val, all_items[first_item:], errors[first_error:],
                                            warnings[first_warning:], attempts)
                self._report(traces, attempts, options, index, plat, warnings)

        status = "partial" if all_items else "failed"
        if all_items and not errors and not warnings:
            status = "preview" if action == "preview" else "completed"
        billing = monid.settlement(options, errors)
        if billing.get("monid_alert"):
            status = "failed"
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action="preview" if action == "preview" else act,
            status=status,
            items=all_items,
            coverage={
                "total_targets": len(targets), "attempts": traces,
                "warnings": list(dict.fromkeys(warnings)),
                "completed_targets": len(targets) - len(errors),
                "failed_targets": len(errors),
                "returned_items": len(all_items),
            },
            billing=billing,
            hygiene=compute_hygiene_stats(raw_blobs, all_items),
            errors=errors,
        )

    def _report(self, traces: List[dict], steps: List[dict], options: dict, index: int,
                platform: str, warnings: List[str]) -> None:
        if self.explain or options.get("explain"):
            traces.extend(dict(step, input=index, platform=platform) for step in steps)
        for step in steps:
            code = step.get("outcome", "")
            if code.startswith("public_") and code != "public_index_disabled" and code not in warnings:
                warnings.append(code)
        if self.discovery_pool.state and self.discovery_pool.state.degraded:
            warnings.append("state_unavailable")

    def _history_hours(self, options: dict) -> int:
        if (self.candidates is not None or self.within or options.get("within") or options.get("location") or options.get("region")
                or options.get("feed_kind", "all") != "all" or options.get("sort", "relevance") != "relevance"):
            return 0
        return int(options.get("cache_hours", self.cache_hours))

    def _remember(self, platform: str, query: str, mode: str, items: List[NormalizedItem], options: dict) -> None:
        state = self.discovery_pool.state
        hours = self._history_hours(options)
        if state and hours:
            state.remember(platform, query, mode, items, hours)

    def _with_spare(self, options: dict, fetch: Any) -> Result:
        options.pop("_spare", None)
        primary = None
        try:
            result = fetch()
            if result[0] and any(it.extra.get("query_match") != "unverified" for it in result[0]):
                return result
        except PublicSourceError as exc:
            primary = exc
            result = ([], {}, {})
        if options.get("_spare"):
            platform, query, mode, limit = options["_spare"]
            try:
                items, raw, meta = discover_platform_links(
                    platform, query, search_type=mode, limit=limit, transport=self.transport,
                    mirror_pool=self.discovery_pool, attempts=options["_attempts"], spare=True)
                if items and (not result[0] or any(it.extra.get("query_match") != "unverified" for it in items)):
                    if mode == "collection":
                        for item in items:
                            item.extra["content_scope"] = "indexed_links"
                            if platform == "reddit":
                                item.extra["non_commercial_only"] = True
                        meta.setdefault("warnings", []).append("indexed_links_only")
                    if primary:
                        meta.setdefault("warnings", []).append(primary.code)
                    if any(it.extra.get("query_match") != "unverified" for it in items):
                        return items, raw, meta
                    result, primary = (items, raw, meta), None
                if primary and primary.code == "public_index_disabled":
                    primary = None
            except PublicSourceError as exc:
                if primary and primary.code == "public_index_disabled":
                    primary = exc
                elif result[0]:
                    result[2].setdefault("warnings", []).append(exc.code)
            # Only verified platform bodies can be returned from a cited URL.
            reads = min(10, int(options.get("read_limit", 0)))
            if (platform == "threads" and mode == "content" and reads > 0
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{1,63}", query)):
                found = self._cited_threads(query, limit, reads, options["_attempts"])
                if found:
                    notes = ["cited_posts_only"] + ([primary.code] if primary else [])
                    return found, {}, {"backend": "scoped_feed", "warnings": notes}
            if platform == "x" and mode == "content" and options.get("allow_aihot", self.allow_aihot):
                try:
                    fallback = self._aihot(query, limit, options)
                    if fallback[0]:
                        if primary:
                            fallback[2]["warnings"].append(primary.code)
                        return fallback
                except PublicSourceError as exc:
                    if result[0]:
                        result[2].setdefault("warnings", []).append(exc.code)
                    else:
                        primary = exc
            # This is reached only after all enabled indexes lacked a match.
            # _discover never schedules the spare for imports or --no-index.
            if (platform in {"linkedin", "weibo"} and mode == "user"
                    and re.fullmatch(r"[\w .'-]{2,90}", query)):
                try:
                    return self._route(Route("wikidata", lambda: references.wikidata(
                        query, platform, limit, self.transport)), options["_attempts"])
                except PublicSourceError as exc:
                    if result[0]:
                        result[2].setdefault("warnings", []).append(exc.code)
        if primary:
            raise primary
        return result

    def _with_history(self, platform: str, query: str, mode: str, options: dict, fetch: Any) -> Result:
        try:
            return self._with_spare(options, fetch)
        except OPTIONAL_ERRORS as exc:
            primary = classify(exc)
            hours = self._history_hours(options)
            state = self.discovery_pool.state
            if not state or not hours or primary.code not in {
                    "public_timeout", "public_search_limited", "public_read_limited", "public_quota_exhausted",
                    "public_parse_failed", "public_search_unavailable", "public_index_disabled"}:
                raise
            limit = int(options.get("limit", 20))
            recheck = (self.recheck_cache or options.get("recheck_cache")) and primary.code != "public_read_limited"
            window = max(limit, min(10, int(options.get("read_limit", 2)))) if recheck and limit > 0 else limit
            links = state.recover(platform, query, mode, window, hours)
            record(options["_attempts"], "history", "stale" if links else "empty_result", len(links))
            if not links:
                raise
            if recheck:
                fresh, notes = self._recheck_history(platform, query, mode, links, options)
                if fresh:
                    return fresh[:limit], {}, {"backend": "history",
                                       "warnings": [primary.code, "rechecked_public_links", *notes]}
            return links[:limit], {}, {"backend": "history", "warnings": [primary.code, "historical_links_only"]}

    def _recheck_history(self, platform: str, query: str, mode: str, links: List[NormalizedItem],
                         options: dict) -> Tuple[List[NormalizedItem], List[str]]:
        """An old URL is only a pointer. Never renew its lifetime or attach an old excerpt."""
        from .handoff import bare_link_supported
        if not bare_link_supported(platform, mode) or self.free_source or options.get("free_source"):
            return [], []
        steps = options["_attempts"]
        reads = {"fx-media", "fx", "instagram-profile", "threads-post", "profile", "screen_name", "body", "supplied_post"}
        if platform == "weibo" and options.get("_weibo_stopped"):
            return [], []
        if platform == "x" and any(s["route"] in {"fx", "fx-media"} and s["outcome"] in _FX_STOP for s in steps):
            return [], []
        stop = {"public_login_required", "public_access_required", "browser_gate", "public_read_limited"}
        if any(s["outcome"] in stop or (s["route"] in reads and s["outcome"] in {"cooldown", "public_search_limited"})
               for s in steps):
            return [], []
        budget = min(10, int(options.get("read_limit", 2))) - sum(s["route"] in reads for s in steps)
        if budget <= 0:
            return [], []
        pending = [NormalizedItem("social", "social_free", platform, "search_hit", it.canonical_url,
                                  extra={"_pending_read": True}) for it in links[:budget]]
        term = query_term(platform, query, mode)
        if mode == "user":
            notes = self._read_profiles(platform, query, pending, budget, steps)
        else:
            notes = self._read_public_bodies(platform, pending, budget, steps,
                                             {"_bare_term": term, "_from_history": True,
                                              "_attempted_x_posts": options.get("_attempted_x_posts", set())})
        fresh = []
        for link, row in zip(links, pending):
            if row.extra.get("_pending_read") or row.extra.get("content_scope") not in {"body", "verified_profile"}:
                continue
            label_query_match(row, term)
            if row.extra.get("query_match") == "literal":
                row.extra["cached_at"] = link.extra.get("cached_at")
                fresh.append(row)
        record(steps, "history_recheck", "ok" if fresh else "unverified", len(fresh))
        return fresh, notes

    def _try_source(self, key: str, route: str, call: Any, steps: List[dict]) -> Result:
        wait = self.discovery_pool.remaining(key)
        if wait:
            record(steps, route, "cooldown", wait=wait)
            code = "public_read_limited" if key == "linkedin_public" else "public_search_limited"
            raise PublicSourceError(code, "Previous rate limit has not expired.", delay=wait)
        try:
            result = call()
        except OPTIONAL_ERRORS as exc:
            failure = classify(exc)
            if key != "x_search" and failure.code in {"public_search_limited", "public_read_limited"}:
                self.discovery_pool.mark_limited(key, failure.delay)
            record(steps, route, failure.code, wait=self.discovery_pool.remaining(key))
            raise failure from None
        count = len(result[0])
        record(steps, route, "ok" if count else "empty_result", count)
        return result

    def _discover(self, platform: str, query: str, *, search_type: str, limit: int,
                  options: dict) -> Result:
        disabled = self.no_index or options.get("no_index", False)
        if not disabled and self.candidates is None:
            options["_spare"] = (platform, query, search_type, limit)
        items, raw, meta = discover_platform_links(
            platform, query, search_type=search_type,
            limit=(max(limit, min(10, int(options.get("read_limit", 2))))
                   if self.candidates and any(set(row) == {"url"} for row in self.candidates) else limit),
            transport=self.transport, mirror_pool=self.discovery_pool, attempts=options["_attempts"],
            candidates=self.candidates, disabled=disabled or self.no_primary_index or options.get("no_primary_index", False))
        if self.candidates is not None:
            meta.setdefault("warnings", []).append("supplied_links_only")
        return items, raw, meta

    def _reddit_user(self, query: str, limit: int, options: dict, *, exact: bool) -> Result:
        steps = options["_attempts"]
        try:
            return self._try_source("reddit_archive", "archive", lambda: reddit_users(
                query, exact=exact, include_posts=exact and options.get("include_posts", True),
                limit=limit, transport=self.transport), steps)
        except PublicSourceError as exc:
            # Rate-limited account lookups stop immediately. A timeout can still
            # be answered partially by an independently validated public username feed.
            if exc.code != "public_timeout":
                raise
            for name in ("arctic-id", "pullpush-id"):
                try:
                    return self._route(archive_author(name, query, self.transport), steps)
                except PublicSourceError as failure:
                    if failure.code not in {"public_timeout", "empty_result", "public_search_unavailable"}:
                        break
            try:
                result = self._try_source("reddit_feed", "rss_identity", lambda: reddit_user_feed(
                    query, transport=self.transport), steps)
            except PublicSourceError:
                raise exc from None
            result[2]["warnings"].append(exc.code)
            return result

    def _reddit(self, query: str, limit: int, options: dict, *, collection: bool) -> Result:
        sub, term = subreddit_query(query)
        if collection and not sub:
            raise PublicSourceError("invalid_target", "Use collection reddit:r/Community.")
        steps = options["_attempts"]
        failures: List[PublicSourceError] = []
        scoped = (f"r/{sub} " + term).strip() if sub else query
        mode = "collection" if collection else "content"
        if self.candidates is None:
            sources = []
            if sub or query.startswith(("https://", "http://")):
                sources.append(("reddit_archive", "archive", lambda: reddit_search_or_collection(
                    scoped, limit=limit, transport=self.transport)))
            if not term.startswith(("https://", "http://")):
                sources.append(("reddit_feed", "rss", lambda: reddit_feed(
                    scoped, limit=limit, transport=self.transport, collection=collection)))
            if collection and sub and not term:
                sources.append(("pullpush", "pullpush", lambda: discussion.reddit_submissions(
                    "r/" + sub, limit, self.transport)))
            for key, role, call in sources:
                try:
                    result = self._try_source(key, role, call, steps)
                    if result[0]:
                        if failures:
                            result[2].setdefault("warnings", []).extend(e.code for e in failures)
                        return result
                except PublicSourceError as exc:
                    failures.append(exc)
        try:
            items, raw, meta = self._discover("reddit", scoped, search_type=mode, limit=limit, options=options)
        except PublicSourceError as exc:
            if failures and exc.code == "public_index_disabled":
                raise failures[0] from None
            raise
        if sub:
            items = [it for it in items if urllib.parse.urlparse(it.canonical_url or "").path.lower().startswith(
                f"/r/{sub.lower()}/comments/")]
        if collection:
            for item in items:
                item.extra.update(content_scope="indexed_links", non_commercial_only=True)
            meta.setdefault("warnings", []).append("indexed_links_only")
        meta.setdefault("warnings", []).extend(e.code for e in failures)
        return items, raw, meta

    def _within(self, platform: str, query: str, limit: int, options: dict) -> Result:
        """Filter only items returned from explicit sources. Never send the term to a search service."""
        from .discovery import _content_identity, _term_position

        anchors = options.get("within") or self.within
        if not isinstance(anchors, list) or not 1 <= len(anchors) <= 3:
            raise PublicSourceError("unsupported_filter", "Provide one to three scoped sources.")
        validated = []
        for anchor in anchors:
            action, _, target = anchor.partition(":")
            plat, value = parse_target_with_platform(
                target, default_platform="wechat" if action == "article" else platform)
            if (action == "article" and platform == "wechat_channels" and plat == "wechat"
                    and value.startswith(("https://mp.weixin.qq.com/", "http://mp.weixin.qq.com/"))
                    and is_deep_platform_content_url(value, "wechat")):
                value = "https:" + value.split(":", 1)[1]
                if (action, value) not in validated:
                    validated.append((action, value))
                continue
            if (action not in {"post", "profile", "collection"} or not value or platform != plat
                    or not self.can_handle_free(platform, action)):
                raise PublicSourceError("unsupported_filter", "Use a same-platform public post, profile or native collection.")
            if (action, target) not in validated:
                validated.append((action, target))
        steps = options["_attempts"]
        hits: List[NormalizedItem] = []
        seen = set()
        warnings = ["within_only"]
        term = query_term(platform, query, "content")
        failures = []
        for act, target in validated:
            if act == "article":
                before = len(options["_leads"])
                article = self.fetch("post", [target], platform="wechat", no_index=True, cache_hours=0)
                if article.errors:
                    failures.extend(e["code"] for e in article.errors)
                for parent in article.items:
                    for card in parent.extra.get("embedded_channels_cards", []):
                        if len(options["_leads"]) - before >= limit:
                            break
                        text, author = card.get("description"), card.get("author")
                        if not any(_term_position(s or "", term) >= 0 for s in (text, author)):
                            continue
                        url = urllib.parse.urlsplit(target)
                        public_params = [(k, v) for k, v in urllib.parse.parse_qsl(url.query)
                                         if k in {"__biz", "mid", "idx", "sn"}]
                        ref = urllib.parse.urlunsplit(("https", "mp.weixin.qq.com", url.path,
                                                       urllib.parse.urlencode(public_params), ""))
                        options["_leads"].append(NormalizedItem(
                            "social", "social_free", platform, "embedded_card", ref,
                            title=author, text=text, author_name=author,
                            extra={"content_scope": "embedded_card", "query_match": "literal", "search_scope": "article"}))
                count = len(options["_leads"]) - before
                outcome = article.errors[0]["code"] if article.errors else "matched" if count else "empty_result"
                record(steps, "within_article", outcome, count)
                continue
            source = self.fetch(act, [target], platform=platform, no_index=True, cache_hours=0,
                                limit=30, include_posts=True, explain=True)
            if source.errors:
                failures.extend(e.get("code", "fetch_failed") for e in source.errors)
            before = len(hits)
            for row in source.items:
                if (row.item_type != "post" or row.platform != platform
                        or detect_platform_from_url(row.canonical_url or "") != platform
                        or not any(_term_position(s or "", term) >= 0 for s in (row.title, row.text))):
                    continue
                key = _content_identity(row.canonical_url or "", platform)
                if key in seen:
                    continue
                seen.add(key)
                row.extra.update(search_scope=act, query_match="literal")
                hits.append(row)
                if len(hits) == limit:
                    break
            outcome = "ok" if len(hits) > before else "empty_result"
            record(steps, "within_" + act, source.errors[0]["code"] if source.errors else outcome,
                   len(hits) - before)
            if len(hits) >= limit:
                break
        if failures and not hits:
            raise PublicSourceError(failures[0], "Could not read all requested public sources.")
        return hits, {"sources": len(validated)}, {"backend": "within", "warnings": warnings + failures}

    def _x_remaining(self, options: dict) -> int:
        # A failed read also consumes its slot. Switching indexes never resets the limit.
        used = [s for s in options["_attempts"] if s["route"] in {"fx", "fx-media"}]
        if any(s["outcome"] in _FX_STOP for s in used) or self.discovery_pool.limited("fx"):
            return 0
        return max(0, min(10, int(options.get("read_limit", 2))) - len(used))

    def _aihot(self, term: str, limit: int, options: dict) -> Result:
        steps = options["_attempts"]
        remaining = self._x_remaining(options)
        if remaining <= 0:
            return [], {}, {}
        links, _, _ = self._try_source("aihot", "aihot",
            lambda: references.aihot_references(term, self.transport), steps)
        hits, notes = [], ["cited_posts_only", "aihot_usage_restricted"]
        attempted = options["_attempted_x_posts"]
        for url in links:
            key = url.rsplit("/", 1)[-1]
            if key in attempted:
                continue
            if remaining <= 0:
                break
            attempted.add(key)
            remaining -= 1
            try:
                rows, _, _ = self._try_source("fx", "fx",
                    lambda: meta_posts.supplied_post("x", url, term, self.transport), steps)
            except PublicSourceError as exc:
                notes.append(exc.code)
                if exc.code in _FX_STOP:
                    break
                continue
            for row in rows:
                row.extra.update(reference_source="aihot", reference_home="https://aihot.news/",
                                 usage_restricted=True)
                hits.append(row)
            if len(hits) >= limit:
                break
        if not hits and len(notes) > 2:
            raise PublicSourceError(notes[-1], "No matching public X post was verified.")
        return hits[:limit], {}, {"backend": "scoped_feed", "warnings": notes}

    def _cited_threads(self, query: str, limit: int, reads: int, steps: list) -> List[NormalizedItem]:
        hits: List[NormalizedItem] = []
        try:
            links, _, _ = self._try_source("hn_stories", "hn-stories",
                lambda: meta_posts.threads_references(query, self.transport), steps)
            for url in links[:reads]:
                rows, _, _ = self._try_source("threads_public", "threads-post",
                    lambda: meta_posts.threads_post(url, query, self.transport), steps)
                hits.extend(rows)
                if len(hits) >= limit:
                    break
        except PublicSourceError:
            # Stop on a mismatch, access boundary or rate limit. Preserve earlier verified rows.
            pass
        return hits

    def _x_scoped(self, name: str, limit: int, options: dict) -> Result:
        steps = options["_attempts"]
        budget = min(10, int(options.get("read_limit", 2)))
        failure = None
        try:
            hits, _, _ = self._try_source("fx", "fx-media",
                lambda: x_sources.search_media(name, limit, self.transport), steps)
        except PublicSourceError as exc:
            if exc.code in _FX_STOP:
                raise
            failure, hits = exc, []
        warnings = ["scoped_feed_only", "author_media_only"] if hits else ["scoped_feed_only"]
        if (budget > 1 and len(hits) < limit and self.candidates is None
                and not (self.no_index or self.no_primary_index or options.get("no_index")
                         or options.get("no_primary_index"))):
            try:
                refs, _, _ = self._try_source("exa_free_mcp", "status_refs",
                    lambda: x_sources.status_references(name, self.transport), steps)
                seen = options["_attempted_x_posts"]
                seen.update(hit.item_id for hit in hits)
                spent = 1
                for url in refs:
                    if spent >= budget or len(hits) >= limit:
                        break
                    key = url.rsplit("/", 1)[1]
                    if key in seen:
                        continue
                    seen.add(key)
                    spent += 1
                    try:
                        items, _, _ = self._try_source("fx", "fx",
                            lambda: x_sources.read(url, "post", self.transport), steps)
                    except PublicSourceError as exc:
                        if exc.code in _FX_STOP:
                            raise
                        continue
                    item = items[0]
                    if x_sources.literal_body(item, name):
                        item.extra.update(public_source="fx", content_scope="body", search_scope="matching_author")
                        hits.append(item)
            except PublicSourceError as exc:
                failure = exc
        if failure and not hits:
            raise failure
        return hits, {}, {"backend": "scoped_feed", "warnings": warnings}

    def _search_one(self, platform: str, query: str, *, limit: int, search_type: str,
                    options: Dict[str, Any]) -> Result:
        user = search_type in {"user", "account", "profile"}
        mode = "user" if user else search_type
        steps = options["_attempts"]
        source = options.get("free_source") or self.free_source
        if source == "monid":
            return monid.read(self.cmd_runner, platform, "search", query, limit, options)
        def supplemental(name: str) -> Result:
            if name == "aihot" and platform == "x" and mode == "content":
                return self._aihot(query, limit, options)
            if name == "bili-suggest" and platform == "bilibili" and mode == "content":
                return self._route(Route(name, lambda: bili_lists.suggest(query, limit, self.transport)), steps)
            if name in {"arctic-id", "pullpush-id"} and platform == "reddit" and user:
                return self._route(archive_author(name, query, self.transport), steps)
            if name == "tikwm-topic" and platform == "tiktok" and mode == "topic":
                return self._route(Route(name, lambda: references.tiktok_topic(query, self.transport), "tikwm"), steps)
            if name == "wikidata" and platform in {"linkedin", "weibo"} and user:
                if self.no_index or options.get("no_index"):
                    raise PublicSourceError("public_index_disabled", "Wikidata is an external index.")
                return self._route(Route(name, lambda: references.wikidata(
                    query, platform, limit, self.transport)), steps)
            raise PublicSourceError("unsupported_filter", "Unsupported source for this search mode.")

        if source:
            return supplemental(source)
        if platform == "linkedin" and mode == "content":
            mode = "jobs"
        if options.get("within") or self.within:
            if search_type != "content" or options.get("location") or self.candidates is not None:
                raise PublicSourceError("unsupported_filter", "Scoped search only matches public post text.")
            return self._within(platform, query, limit, options)
        if self.candidates is not None:
            return self._discover(platform, query, search_type=mode, limit=limit, options=options)

        def attempt(key: str, route: str, fn: Any, *args: Any, **kwargs: Any) -> Result:
            return self._try_source(key, route, lambda: fn(*args, **kwargs), steps)

        primary = None
        try:
            result = None
            if platform == "bilibili":
                result = attempt("bilibili", "native", bilibili_search, query,
                                 search_type="bili_user" if user else "video", limit=limit, transport=self.transport)
            elif platform == "weibo" and user and options.get("_weibo_stopped"):
                raise PublicSourceError("public_access_required", "Weibo profile reads stopped for this batch.")
            elif platform == "weibo" and user and (query.startswith("@") or query.isdigit()):
                result = attempt("weibo_web", "profile", weibo_profile, query, transport=self.transport)
                result[2]["warnings"] = ["exact_user_only"]
            elif platform == "weibo" and user and weibo_nickname(query) and int(options.get("read_limit", 2)) > 0:
                result = attempt("weibo_web", "screen_name", weibo_profile, query, by_name=True,
                                 transport=self.transport)
                result[0][0].extra["content_scope"] = "verified_profile"
                label_query_match(result[0][0], query)
                result[2]["warnings"] = ["exact_user_only"]
            elif platform == "weibo" and not user:
                result = attempt("weibo_h5", "native", weibo_search, query, limit=limit, transport=self.transport)
            elif platform == "youtube":
                result = attempt("youtube", "native", youtube_search, query, limit=limit, cmd_runner=self.cmd_runner)
            elif platform == "reddit":
                if user:
                    return self._reddit_user(query, limit, options, exact=False)
                return self._reddit(query, limit, options, collection=False)
            elif platform == "x":
                result = attempt("x_search", "rss", x_search_nitter_rss, query, limit=limit,
                                 transport=self.transport, mirror_pool=self.discovery_pool)
            elif platform == "linkedin" and mode in {"company", "jobs"}:
                if mode == "company":
                    result = attempt("linkedin_public", "company", linkedin_typeahead_companies, query,
                                     limit=limit, transport=self.transport)
                else:
                    result = attempt("linkedin_public", "jobs", linkedin_search_jobs, query,
                                     location=str(options.get("location") or ""), limit=limit, transport=self.transport)
            elif platform == "tiktok" and mode in {"user", "topic", "tag", "hashtag"}:
                exact_tag = mode == "topic" and re.fullmatch(r"#?[\w]{1,70}", query)
                try:
                    result = attempt("tikwm", mode, tiktok_search_user_or_topic, query,
                                     mode="user" if user else "topic", limit=limit, transport=self.transport)
                except PublicSourceError as exc:
                    if exact_tag and exc.code in {"public_parse_failed", "public_timeout"}:
                        return supplemental("tikwm-topic")
                    raise
                if exact_tag and not result[0]:
                    return supplemental("tikwm-topic")
                return result
            elif platform == "zhihu" and mode in {"topic", "suggest"}:
                return attempt("zhihu_suggest", "suggest", zhihu_suggest, query, limit=limit, transport=self.transport)
            elif platform == "xiaohongshu" and mode == "topic":
                trends = fetch_hot(platform, limit=100, transport=self.transport)
                matches = [it for it in trends.items if query.casefold() in (it.title or "").casefold()][:limit]
                record(steps, "hot", "ok" if matches else "empty_result", len(matches))
                if matches:
                    for item in matches:
                        item.extra["content_scope"] = "trend_match"
                    return matches, {"examined": len(trends.items)}, {"backend": "rednote_trend_match"}
            if result is not None and (result[0] or options.get("location")):
                return result
        except PublicSourceError as exc:
            if (options.get("location") or platform == "reddit" or (platform == "tiktok" and mode != "content")
                    or (platform == "zhihu" and mode != "content")):
                raise
            primary = exc
            if platform == "weibo" and user and exc.code in {
                    "public_login_required", "public_access_required", "public_read_limited", "public_search_limited"}:
                options["_weibo_stopped"] = True

        try:
            indexed = self._discover(platform, query, search_type=mode, limit=limit, options=options)
            if primary:
                indexed[2].setdefault("warnings", []).append(primary.code)
            if indexed[0] and any(i.extra.get("query_match") != "unverified" for i in indexed[0]):
                return indexed
        except PublicSourceError as exc:
            indexed = None
            if primary is None:
                primary = exc
        if mode == "content":
            try:
                if platform == "x" and int(options.get("read_limit", 2)) > 0 and re.fullmatch(
                        r"@?[A-Za-z0-9_]{1,15}", query):
                    result = self._x_scoped(query.lstrip("@"), limit, options)
                elif (platform == "instagram" and int(options.get("read_limit", 0)) > 0
                      and meta_posts.username(query)):
                    result = attempt("instagram_public", "instagram-profile", meta_posts.instagram,
                                     meta_posts.username(query), limit=limit, transport=self.transport)
                elif platform == "tiktok":
                    result = attempt("tikwm", "topic_posts", tiktok_tag_posts, query,
                                     limit=limit, transport=self.transport)
                else:
                    posts = scoped_posts(platform, query, limit=limit, read_limit=int(options.get("read_limit", 2)),
                                         transport=self.transport, attempts=steps, leads=options["_leads"])
                    result = posts, {}, {"backend": "scoped_feed", "warnings": ["scoped_feed_only"]}
                if result[0]:
                    if primary:
                        result[2]["warnings"].append(primary.code)
                    return result
            except OPTIONAL_ERRORS as exc:
                if not isinstance(exc, PublicSourceError):
                    record(steps, "scoped_feed", classify(exc).code)
                if primary is None or primary.code == "public_index_disabled":
                    primary = classify(exc)
        if indexed and indexed[0]:
            return indexed
        if primary:
            raise primary
        return indexed or ([], {}, {})

    def _route(self, route: Route, steps: list) -> Result:
        if route.name == "pullpush-id":
            wait = self.discovery_pool.remaining("reddit_archive")
            if wait:
                record(steps, route.name, "cooldown", wait=wait)
                raise PublicSourceError("public_read_limited", "Archive is cooling down.", delay=wait)
        try:
            return self._try_source(route.key or route.name, route.name, route.call, steps)
        except PublicSourceError as exc:
            if route.name == "pullpush-id" and exc.code == "public_read_limited":
                # Both services are required for this identity proof.
                self.discovery_pool.mark_limited("reddit_archive", exc.delay)
            raise

    def _fetch_one(self, action: str, platform: str, value: str, *, options: dict) -> Result:
        source = options.get("free_source") or self.free_source
        steps = options.setdefault("_attempts", [])
        stops = options.setdefault("_browser_stops", {})
        if source == "ego" and platform in stops:
            raise PublicSourceError(stops[platform], "Browser reads stopped for this batch.")
        if platform == "x" and action in {"post", "comments"} and self.discovery_pool.limited("fx"):
            delay = self.discovery_pool.remaining("fx")
            record(steps, "fx", "cooldown", wait=delay)
            raise PublicSourceError("public_read_limited", "Previous X read limit has not expired.", delay=delay)
        options = dict(options, browser_read=bool(self.browser_read or options.get("browser_read")) and platform not in stops)
        try:
            if source == "monid":
                return monid.read(self.cmd_runner, platform, action, value, int(options.get("limit", 20)), options)
            result = self._recover_fetch(action, platform, value, options, source, steps)
        except PublicSourceError as exc:
            if platform == "x" and action in {"post", "comments"} and exc.code == "public_read_limited":
                self.discovery_pool.mark_limited("fx", exc.delay)
            if exc.code in {"browser_gate", "browser_unavailable", "public_read_limited", "public_login_required"}:
                stops[platform] = exc.code
            raise
        for warning in result[2].get("warnings", []):
            if warning in {"browser_gate", "browser_unavailable", "public_read_limited", "public_login_required"}:
                stops[platform] = warning
        return result

    def _recover_fetch(self, action: str, platform: str, value: str, options: dict, source: str, steps: list) -> Result:
        alternatives = routes(platform, action, value, options, self.transport, self.cmd_runner, source)
        direct = {"zhihu-list", "fx-media", "arctic-community", "bili-room", "bili-series", "bili-video-list", "bili-favorites"}
        if not source and alternatives and (platform, action) == ("x", "profile"):
            primary = Route("direct", lambda: self._primary_fetch(action, platform, value, options=options), "fx")
            missing = 0
            for route in (primary, *alternatives):
                try:
                    result = self._route(route, steps)
                except PublicSourceError as exc:
                    if exc.code == "public_profile_not_found":
                        missing += 1
                    elif exc.code not in {"public_timeout", "public_search_unavailable", "public_parse_failed"}:
                        raise
                    # All three representations use one host. Only two explicit
                    # misses justify a third read, never a limit or an access gate.
                    if route.name == "fx-media" or (route.name == "fx" and missing != 2):
                        raise
                    continue
                if "public_read_limited" in result[2].get("warnings", []):
                    self.discovery_pool.mark_limited("fx", result[2].get("retry_after"))
                if route is not primary:
                    result[2].setdefault("warnings", []).append("fallback_" + route.name)
                return result
        if not source and alternatives and alternatives[0].name == "arctic-community" and value.endswith("/about"):
            try:
                return self._route(alternatives[0], steps)
            except PublicSourceError as exc:
                if exc.code not in {"public_timeout", "empty_result", "public_search_unavailable"}:
                    raise
                return self._route(Route("pullpush-id", lambda: discussion.community(
                    value, int(options.get("limit", 20)), self.transport, via_posts=True), "pullpush"), steps)
        if (not source and (platform, action) == ("douyin", "profile")
                and [r.name for r in alternatives] == ["apizero", "ego"]):
            try:
                return self._route(alternatives[0], steps)
            except PublicSourceError as primary:
                if primary.code not in {"public_read_limited", "public_search_limited", "public_quota_exhausted",
                                        "empty_result", "public_search_unavailable", "public_timeout", "public_parse_failed"}:
                    raise
                # An authorized page read is independent of the third party's cooldown.
                try:
                    visible = self._route(alternatives[1], steps)
                    visible[2].setdefault("warnings", []).append("fallback_ego")
                    return visible
                except PublicSourceError as browser_error:
                    if browser_error.code in {"browser_gate", "browser_unavailable", "public_identity_mismatch"}:
                        raise
                    raise primary from None
        if source or (alternatives and (alternatives[0].name in direct or
                (platform, action) in {("youtube", "comments"), ("douyin", "profile")})):
            return self._route(alternatives[0], steps)
        if not alternatives:
            return self._primary_fetch(action, platform, value, options=options)

        original = None
        primary_error = None
        try:
            original = self._primary_fetch(action, platform, value, options=options)
            if original[0]:
                first = original[0][0]
                title_only = first.extra.get("content_scope") == "title"
                needs_voice = (options.get("include_transcript") and options.get("browser_read")
                               and original[2].get("backend") == "douyin_ytdlp"
                               and first.title and first.text and not first.transcript)
                if not (platform == "douyin" and action == "post" and (title_only or needs_voice)
                        and any(r.name == "ego" for r in alternatives)):
                    return original
                # Retain an independently verified description even if the additional read fails.
                alternatives = [r for r in alternatives if r.name == "ego"]
                failure = PublicSourceError("title_only" if title_only else "description_only",
                                            "No transcript accompanied the video metadata.")
            else:
                failure = PublicSourceError("empty_result", "No verified public records.")
        except OPTIONAL_ERRORS as exc:
            primary_error = exc
            failure = classify(exc)
            if platform == "x" and failure.code in _FX_STOP:
                raise
            if failure.code in {"invalid_target", "unsupported_filter", "public_identity_mismatch",
                                "public_login_required", "public_quota_exhausted"}:
                raise
        record(steps, "direct", failure.code, wait=failure.delay or 0)
        card = original if original and original[0] else None
        for route in alternatives:
            # Never immediately return to a site that just limited the request.
            if (failure.code in {"public_read_limited", "public_search_limited"}
                    and route.name in {"bili-basic", "linkedin-embed", "ytdlp", "douyin-player", "ego", "fx"}):
                continue
            try:
                result = self._route(route, steps)
                if result[0]:
                    result[2].setdefault("warnings", []).append("fallback_" + route.name)
                    if route.name == "douyin-player" and any(r.name == "ego" for r in alternatives):
                        card = result
                        continue
                    if card and route.name == "ego":
                        known, page = card[0][0], result[0][0]
                        if (known.item_id != page.item_id or " ".join((known.title or "").split())
                                != " ".join((page.title or "").split())):
                            card[2]["warnings"].append("public_identity_mismatch")
                            break
                        if page.extra.get("content_scope") not in {"video_metadata", "video_frame_text", "video_local_asr"}:
                            break
                        page.extra.update({k: v for k, v in known.extra.items() if k.startswith("player_")})
                        if card[2].get("backend") == "douyin_ytdlp":
                            if known.text:
                                if not page.transcript or "speech" not in page.public_evidence():
                                    card[2]["warnings"].extend(result[2].get("warnings", []))
                                    break
                                page.text = known.text
                                page.extra["description_source"] = "douyin_ytdlp"
                                proof = page.extra["speech"]
                                proof["digest"] = speech_digest(page.item_id, page.title, page.extra["duration"],
                                                                page.transcript, proof, page.text)
                            page.author_name, page.author_id = known.author_name, known.author_id
                            page.published_at = known.published_at
                            page.metrics, page.approx_metrics = known.metrics, known.approx_metrics
                            page.missing_fields = known.missing_fields
                    return result
            except PublicSourceError as exc:
                if card:
                    card[2]["warnings"].append(exc.code)
                    break
                if (exc.code in {"public_identity_mismatch", "browser_gate", "browser_unavailable"}
                        or (route.name == "douyin-player" and exc.code in
                            {"public_read_limited", "public_search_limited", "public_login_required"})):
                    raise
        if card:
            return card
        if original is not None:
            return original
        # Preserve the primary error contract for tiered callers.
        raise primary_error or failure

    def _primary_fetch(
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
                return weibo_profile(value, transport=self.transport, include_posts=include_posts, limit=limit)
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
                return self._reddit_user(value, limit, options, exact=True)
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
                return bilibili_comments(value, limit=limit, sort=sort, include_replies=bool(options.get("include_replies")),
                                          transport=self.transport)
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
                failure = None
                if self.candidates is None:
                    try:
                        result = self._try_source("weibo_web", "photo_posts", lambda: weibo_photo_posts(
                            uid, limit=limit, transport=self.transport), options["_attempts"])
                        if result[0]:
                            return result
                    except PublicSourceError as exc:
                        failure = exc
                try:
                    hits, raw, meta = self._discover("weibo", uid, search_type="collection", limit=limit, options=options)
                except PublicSourceError:
                    if failure:
                        raise failure from None
                    raise
                if failure:
                    meta.setdefault("warnings", []).append(failure.code)
                posts = []
                for hit in hits:
                    path = urllib.parse.urlparse(hit.canonical_url or "").path
                    if re.fullmatch(rf"/{uid}/(?!profile/?$|home/?$)[A-Za-z0-9]{{7,14}}/?", path):
                        hit.extra["content_scope"] = "indexed_links"
                        posts.append(hit)
                meta.setdefault("warnings", []).append("indexed_links_only")
                return posts[:limit], raw, meta
            if platform == "wechat":
                return wechat_collection(value, limit=limit, transport=self.transport)
            if platform == "zhihu":
                return zhihu_collection_or_post(value, limit=limit, transport=self.transport)
            if platform == "kuaishou":
                steps = options.get("_attempts", [])
                def feed(discover: bool) -> Result:
                    return self._try_source("kuaishou", "discovery_feed" if discover else "featured_feed",
                                            lambda: kuaishou_collection(discovery=discover, limit=limit,
                                                                         transport=self.transport), steps)
                if value.lower() == "discover":
                    return feed(True)
                try:
                    result = feed(False)
                    if result[0]:
                        return result
                except PublicSourceError as exc:
                    if exc.code in {"public_read_limited", "public_search_limited", "public_login_required"}:
                        raise
                result = feed(True)
                result[2]["warnings"] = ["discovery_feed_only"]
                return result
            if platform == "youtube":
                return youtube_profile_or_collection(value, limit=limit, feed_kind=str(options.get("feed_kind", "all")), transport=self.transport)
            if platform == "reddit":
                return self._reddit(value, limit, options, collection=True)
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
