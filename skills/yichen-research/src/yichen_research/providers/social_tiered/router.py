"""Cost-saving tiered composite provider for the closed social media layer.

Routing ladder (``tier="auto"``, default):
1. Tier-1 Zero-Config Free (``social_free``): ALWAYS tried first whenever Tier-1 has
   native coverage for ``(platform, action)``, saving credits even when ``SOCIALBATCH_API_KEY`` is set.
2. Tier-2 Official Free BYOK (``social_official``): Tried next when Tier-1 cannot cover
   the request natively (or fails) AND an official free key/CLI is configured (subject to platform quotas and permissions).
3. Tier-3 Paid Batch Acceleration (``social_sba`` via ``SOCIALBATCH_API_KEY``): Used ONLY
   with a key and an approved positive budget on the built-in network path.
"""

from __future__ import annotations

import time

from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from ...core.attribution import record_fallback, report_products
from ...core.products import requested_products
from ...core.interface import (
    CHARGE_FIELDS,
    capture_inputs,
    delivery_trace,
    NormalizedItem,
    ProviderCapabilities,
    QuoteResult,
    ResearchEnvelope,
    ResearchProvider,
)
from ..social_free.adapter import SocialFreeProvider
from ..social_free.catalog import (
    ALL_SOCIAL_PLATFORMS,
    PLATFORM_FUNCTION_MATRIX, paid_supported,
    normalize_platform,
    parse_target_with_platform,
)
from ..social_free.http_utils import redact_secrets, sanitize_public_target
from ..social_local_ext.adapter import SocialLocalExtProvider
from ..social_official.adapter import SocialOfficialProvider
from ..social_sba.adapter import SocialBatchProvider
from ..social_sba.client import SocialBatchError
from .search_scope import LIST_ACTIONS, MODES, canonical_queries, filters_match, list_queries, query_options


# A narrower public query or an indeterminate response must never introduce a
# new paid retry. Configured official readers can still recover the same object.
_NO_AUTO_CHARGE = frozenset({
    "source_restricted",
    "empty_result", "public_comments_empty", "unsupported_filter", "public_search_limited", "public_search_unavailable",
    "public_quota_exhausted", "public_login_required", "public_identity_mismatch", "public_index_disabled", "public_timeout",
    "public_profile_not_found", "yt_dlp_missing",
    "public_parse_failed", "share_unavailable", "invalid_target", "public_access_required", "public_read_limited",
})


def _source(platform, product_ids, tier):
    cells = PLATFORM_FUNCTION_MATRIX.get(platform, {}).get("products", {})
    levels = [cells.get(k, {}).get(tier, "unsupported") for k in product_ids]
    if not levels or "unsupported" in levels:
        return "unsupported"
    return "limited" if "limited" in levels else levels[0]


class TieredSocialProvider(ResearchProvider):
    """Default ``domain='social'`` provider orchestrating Free, Official, and Paid tiers."""

    provider_id = "social_tiered"
    domain = "social"
    display_name = "Social Media Research (16 Platforms, Free-First)"

    def __init__(
        self,
        *,
        free_provider: Optional[SocialFreeProvider] = None,
        official_provider: Optional[SocialOfficialProvider] = None,
        local_provider: Optional[SocialLocalExtProvider] = None,
        sba_provider: Optional[SocialBatchProvider] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        receipt_dir: Optional[Path] = None,
    ) -> None:
        if sba_provider is not None and receipt_dir is not None:
            raise ValueError("Set receipt_dir on the supplied sba_provider.")
        self.free = free_provider or SocialFreeProvider()
        self.official = official_provider or SocialOfficialProvider()
        self.local = local_provider or SocialLocalExtProvider()
        self.sba = sba_provider or SocialBatchProvider(api_key=api_key, base_url=base_url, receipt_dir=receipt_dir)
        self.client = self.sba.client

    def capabilities(self, refresh: bool = False) -> ProviderCapabilities:
        sba_caps = self.sba.capabilities(refresh=refresh)
        merged_platforms = list(ALL_SOCIAL_PLATFORMS)
        for p in sba_caps.platforms:
            norm = normalize_platform(p)
            if norm and norm not in merged_platforms:
                merged_platforms.append(norm)
        return ProviderCapabilities(
            provider_id=self.provider_id,
            domain=self.domain,
            display_name=self.display_name,
            actions=["hot", "post", "preview", "profile", "comments", "search", "collection"],
            supports_quote=True,
            supports_batch=True,
            supports_zero_key_preview=True,
            requires_api_key=False,
            configured=True,
            platforms=merged_platforms,
            paused_actions=sba_caps.paused_actions,
            docs_url=sba_caps.docs_url,
            pricing_url=sba_caps.pricing_url,
        )

    def quote(self, action: str, targets: List[Any], **options: Any) -> QuoteResult:
        mode = LIST_ACTIONS.get(action) or (action == "search" and MODES.get(options.get("search_type")))
        if mode:
            if not filters_match(options):
                raise SocialBatchError("Cannot quote different filters.", code="unsupported_filter")
            inputs = (list_queries(action, targets, options) if action in LIST_ACTIONS
                      else canonical_queries(targets, mode, options.get("platform")))
            return self.sba.quote("search", inputs, **query_options(options, mode))
        return self.sba.quote(action, targets, **options)

    def fetch_batch(self, batch_id: str, action_hint: str = "batch", **options: Any) -> ResearchEnvelope:
        env = self.sba.fetch_batch(batch_id, action_hint=action_hint, **options)
        if delivery_trace.get() is None:
            report_products(env, env.action, (), options, batch=True)
        return env

    def search(self, queries: List[Any], **options: Any) -> ResearchEnvelope:
        mode = MODES.get(options.get("search_type"))
        if mode and (filters_match(options) or mode != "accounts" or options.get("tier") == "sba"):
            values = canonical_queries(queries, mode, options.get("platform"))
            return self._deliver("search", values, options, lambda: self._typed_search(values, mode, options))
        if mode == "accounts":
            options["search_type"] = "user"
        return self._deliver("search", queries, options, lambda: self._search(queries, **options))

    def fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
        act = action.strip().lower()
        if act in LIST_ACTIONS and (filters_match(options) or options.get("tier") == "sba"):
            try:
                values = list_queries(act, targets, options)
            except ValueError:
                # Other public collection forms include subreddits and author feeds.
                if options.get("tier") == "sba":
                    raise
            else:
                mode = LIST_ACTIONS[act]
                return self._deliver(act, targets, options, lambda: self._typed_search(values, mode, options, act))
        return self._deliver(act, targets, options, lambda: self._fetch(action, targets, **options))

    def _typed_search(self, values, mode, options, action="search"):
        """Retry only original, equivalent inputs. One receipt and one cap cover the whole subset."""
        if not filters_match(options):
            raise SocialBatchError("Cannot substitute an unfiltered list.", code="unsupported_filter")
        tier = str(options.get("tier", "auto")).strip().lower()
        paid = query_options(options, mode)
        if tier == "sba":
            return self.sba.search(values, **paid)
        products = requested_products("search", paid)
        ready = tier == "auto" and self.sba.client.has_api_key and self.sba.budget_allowed(paid)
        if ready:
            paid["_started"] = time.time()
            identity, pending = self.sba.auto_receipt("search", values, paid)
            if pending is not None:
                return self._merge_envelopes(action, [("paid", pending)])
            paid["_auto_receipt"] = identity

        envelopes, retry = [], []
        for value in values:
            platform, query = value.split(":", 1)
            env = self._public_list(platform, query, mode, tier, options, products)
            if env.errors:
                # A returned error is evidence of failure, never a source of new purchase targets.
                eligible = (ready and not env.items and env.status == "failed"
                            and paid_supported(platform, products) and all(
                                e.get("code") in {"public_route_unavailable", "search_unavailable",
                                                  "hot_fetch_failed", "hot_unsupported_in_tier1",
                                                  "unavailable", "fetch_failed"}
                                and e.get("code") not in _NO_AUTO_CHARGE
                                and normalize_platform(e.get("platform")) == platform
                                and e.get("query", query) == query
                                and e.get("target", value) in (value, query)
                                and ("target" in e or "query" in e or mode == "trending")
                                for e in env.errors))
                record_fallback(dict(platform=platform, query=query), paid=eligible)
                if eligible:
                    retry.append(value)
                    continue
            envelopes.append(("free", env))
        if retry:
            envelopes.append(("paid", self._safe_sba_call("search", retry, paid)))
        elif len(envelopes) == 1:
            return envelopes[0][1]
        return self._merge_envelopes(action, envelopes)

    def _public_list(self, platform, query, mode, tier, options, products):
        action = {"accounts": "search", "collection": "collection", "trending": "hot"}[mode]
        value = platform + ":" + query
        public = dict(options)
        for name in ("max_credits", "idempotency_key", "platform", "search_type"):
            public.pop(name, None)
        if action == "collection" and platform == "youtube" and not query.startswith(("PL", "OLAK")):
            # The public reader would resolve a bare name as /@handle. A
            # plausible playlist ID alone cannot authorize buying that interpretation.
            return ResearchEnvelope("social_free", "social", action, "failed", errors=[dict(
                platform=platform, query=query, code="invalid_target",
                message="Use a public playlist URL, @handle for a feed, or quote the exact playlist ID.")])
        if tier in ("official", "local"):
            if action == "search":
                return self._search([value], search_type="user", **public)
            return self._fetch(action, [platform if action == "hot" else value], **public)
        # TikWM only supplies a regional video feed. TikTok's collection reader
        # takes an author handle. Neither is the requested platform list.
        supported = _source(platform, products, "free") != "unsupported"
        if action == "search":
            supported = supported and self.free.can_handle_free(platform, "search_user")
        elif platform == "tiktok":
            supported = False
        if supported or (tier == "auto" and _source(platform, products, "official") != "unsupported"
                         and self.official.can_handle(platform, action)):
            if action == "search":
                return self._search([value], search_type="user", **public)
            return self._fetch(action, [platform if action == "hot" else value], **public)
        return ResearchEnvelope("social_free", "social", action, "failed", errors=[dict(
            platform=platform, query=query, code="public_route_unavailable",
            message="No equivalent public route for this request.")])

    @staticmethod
    def _deliver(action, targets, options, read):
        if delivery_trace.get() is not None:
            # The CLI reports after applying the incremental cursor.
            return read()
        with capture_inputs():
            env = read()
            options.setdefault("include_posts", True)
            report_products(env, action, targets, options)
            return env

    def _search(self, queries: List[Any], **options: Any) -> ResearchEnvelope:
        tier = str(options.get("tier", "auto")).strip().lower()
        if tier == "free":
            return self.free.search(queries, **options)
        if tier == "official":
            return self.official.search(queries, **options)
        if tier == "local":
            return self.local.search(queries, **options)
        if tier == "sba":
            return self.sba.search(queries, **options)

        default_platform = normalize_platform(options.get("platform"))
        search_type = str(options.get("search_type", "content")).lower()
        products = requested_products("search", options)

        def purchasable(platform):
            # LinkedIn defaults to jobs here. The paid keyword API sells posts.
            return (platform != "linkedin" and search_type == "content"
                    and paid_supported(platform, products))

        def public_route(platform):
            # A disabled adapter or unavailable native route can narrow the catalog.
            op = "search_user" if products == ("search_accounts",) else "search"
            level = _source(platform, products, "free")
            if not self.free.can_handle_free(platform, op):
                return "unsupported"
            if level == "native" and not self.free.can_handle_natively(platform, op):
                return "limited"
            return level

        def authorized(platform):
            return (_source(platform, products, "official") != "unsupported"
                    and self.official.can_handle(platform, "search", search_type=search_type))

        identity = None
        sba_ready = search_type == "content" and self.sba.client.has_api_key and self.sba.budget_allowed(options)
        if sba_ready:
            options["_started"] = time.time()
            identity, pending = self.sba.auto_receipt("search", queries, options)
            if pending is not None:
                return self._merge_envelopes("search", [("paid", pending)])

        local_qs: List[Any] = []
        free_qs: List[Any] = []
        off_qs: List[Any] = []
        sba_qs: List[Any] = []
        official_first = set()
        no_charge_queries = set()
        fallback_free_qs: List[Any] = []
        invalid_errs: List[Dict[str, Any]] = []

        for raw_q in queries:
            if isinstance(raw_q, dict):
                plat = normalize_platform(raw_q.get("platform") or default_platform)
                qtext = str(raw_q.get("query") or "").strip()
            else:
                plat, qtext = parse_target_with_platform(str(raw_q), default_platform=default_platform)
            if not plat or not qtext:
                invalid_errs.append(
                    {
                        "platform": plat,
                        "query": sanitize_public_target(qtext if plat else raw_q),
                        "code": "missing_platform" if not plat else "invalid_query",
                        "message": "Specify platform via 'platform:keyword' or --platform.",
                    }
                )
                continue
            public = public_route(plat)
            if (options.get("location") and (plat != "linkedin" or search_type != "content")) or (
                options.get("region") and search_type != "ads"
            ):
                invalid_errs.append({"platform": plat, "query": qtext, "code": "unsupported_filter",
                                     "message": "Location is for LinkedIn jobs. Region is for official ads."})
            elif search_type == "ads":
                if self.official.can_handle(plat, "search", search_type="ads"):
                    off_qs.append(raw_q)
                else:
                    invalid_errs.append({"platform": plat, "query": qtext, "code": "official_required",
                                         "message": "Ads require authorized Meta Ad Library access on Facebook or Instagram. See yichen-research setup meta --format markdown."})
            elif (search_type == "content" and _source(plat, products, "local") != "unsupported"
                  and self.local.can_handle(plat, "search", require_auto=True)):
                local_qs.append(raw_q)
            elif search_type == "content" and public == "limited" and authorized(plat):
                official_first.add((plat, qtext))
                off_qs.append(raw_q)
            elif public != "unsupported" or not products:
                free_qs.append(raw_q)
            elif authorized(plat):
                off_qs.append(raw_q)
            elif sba_ready and purchasable(plat):
                sba_qs.append(raw_q)
            else:
                fallback_free_qs.append(raw_q)

        envelopes: List[Tuple[str, ResearchEnvelope]] = []
        if invalid_errs:
            envelopes.append(
                (
                    "invalid",
                    ResearchEnvelope(
                        provider_id=self.provider_id,
                        domain=self.domain,
                        action="search",
                        status="failed",
                        errors=invalid_errs,
                    ),
                )
            )
        if local_qs:
            loc_env = self.local.search(local_qs, **options)
            if loc_env.errors:
                for err in loc_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    eq = str(err.get("query") or "")
                    if ep and eq:
                        if public_route(ep) != "unsupported":
                            free_qs.append({"platform": ep, "query": eq})
                        elif authorized(ep):
                            off_qs.append({"platform": ep, "query": eq})
                        elif sba_ready and purchasable(ep):
                            sba_qs.append({"platform": ep, "query": eq})
                        else:
                            fallback_free_qs.append({"platform": ep, "query": eq})
                loc_env.errors = []
            envelopes.append(("local", loc_env))

        if free_qs:
            f_env = self.free.search(free_qs, **options)
            if f_env.errors:
                rem_f_errs: List[Dict[str, Any]] = []
                for err in f_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    eq = str(err.get("query") or "")
                    if err.get("code") in _NO_AUTO_CHARGE or options.get("location"):
                        no_charge_queries.add((ep, eq))
                    if err.get("code") == "unsupported_filter":
                        record_fallback(err, paid=False)
                        rem_f_errs.append(err)
                    elif ep and eq and authorized(ep):
                        off_qs.append({"platform": ep, "query": eq})
                    elif (ep and eq and sba_ready and search_type == "content" and purchasable(ep)
                          and (ep, eq) not in no_charge_queries):
                        record_fallback(err, paid=True)
                        sba_qs.append({"platform": ep, "query": eq})
                    else:
                        record_fallback(err, paid=False)
                        rem_f_errs.append(err)
                f_env.errors = rem_f_errs
            envelopes.append(("free", f_env))

        if off_qs:
            o_env = self.official.search(off_qs, **options)
            if o_env.errors:
                rem_o_errs: List[Dict[str, Any]] = []
                for err in o_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    eq = str(err.get("query") or "")
                    if (ep, eq) in official_first:
                        fallback_free_qs.append({"platform": ep, "query": eq})
                    elif (ep and eq and sba_ready and search_type == "content" and (ep, eq) not in no_charge_queries
                            and err.get("code") not in {"empty_result", "unsupported_filter", "official_quota_unavailable"}
                            and purchasable(ep)):
                        record_fallback(err, paid=True)
                        sba_qs.append({"platform": ep, "query": eq})
                    else:
                        record_fallback(err, paid=False)
                        rem_o_errs.append(err)
                o_env.errors = rem_o_errs
            envelopes.append(("official", o_env))

        if sba_qs:
            envelopes.append(("paid", self._safe_sba_call("search", sba_qs, dict(options, _auto_receipt=identity))))

        if fallback_free_qs:
            envelopes.append(("free", self.free.search(fallback_free_qs, **options)))

        return self._merge_envelopes("search", envelopes)

    def _fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
        tier = str(options.get("tier", "auto")).strip().lower()
        act = action.strip().lower()
        if act == "preview" and tier == "auto":
            return self.free.fetch("preview", targets, **options)
        if tier == "free":
            return self.free.fetch(action, targets, **options)
        if tier == "official":
            return self.official.fetch(action, targets, **options)
        if tier == "local":
            return self.local.fetch(action, targets, **options)
        if tier == "sba":
            return self.sba.fetch(action, targets, **options)

        products = requested_products(act, dict(options, include_posts=options.get("include_posts", True)))

        def authorized(platform, *, parent_only=False):
            scope = products[:1] if parent_only else products
            return (_source(platform, scope, "official") != "unsupported"
                    and self.official.can_handle(platform, act))

        if act == "hot":
            plat = normalize_platform(targets[0]) if targets else ""
            if _source(plat, products, "free") == "native" and self.free.can_handle_natively(plat, act):
                f_hot = self.free.fetch("hot", targets, **options)
                if f_hot.status != "failed" or options.get("board", "all") != "all" or not authorized(plat):
                    return f_hot
                return self.official.fetch("hot", targets, **options)
            if authorized(plat):
                return self.official.fetch("hot", targets, **options)
            return self.free.fetch("hot", targets, **options)

        default_platform = normalize_platform(options.get("platform"))
        identity = None
        sba_ready = (act not in {"collection", "collections"} and self.sba.client.has_api_key
                     and self.sba.budget_allowed(options))
        if sba_ready:
            options["_started"] = time.time()
            identity, pending = self.sba.auto_receipt(act, targets, options)
            if pending is not None:
                return self._merge_envelopes(act, [("paid", pending)])

        local_t: List[str] = []
        free_t: List[str] = []
        off_t: List[str] = []
        sba_t: List[str] = []
        official_first = set()
        no_charge_targets = set()
        fallback_free_t: List[str] = []
        invalid_errs: List[Dict[str, Any]] = []

        for tgt in targets:
            plat, val = parse_target_with_platform(tgt, default_platform=default_platform)
            if not plat:
                invalid_errs.append(
                    {
                        "target": sanitize_public_target(tgt),
                        "code": "invalid_target",
                        "message": "Unsupported or mismatched platform target.",
                    }
                )
                continue
            # A missing add-on does not authorize a purchase. Retain the free parent
            # and report missing fields unless an authorized source can supply both.
            public = _source(plat, products, "free")
            partial = (self.free.can_handle_free(plat, act)
                       and _source(plat, products[:1], "free") != "unsupported")
            if public == "native" and not self.free.can_handle_natively(plat, act):
                public = "limited"

            use_local = False
            if ((_source(plat, products[:1], "local") != "unsupported" or act in ("collection", "collections"))
                    and self.local.can_handle(plat, act, require_auto=True)):
                if plat == "x" and act in {"profile", "profiles", "post", "posts"}:
                    use_local = True
                elif plat == "wechat_channels" and act in {"post", "posts"}:
                    use_local = True
                elif plat == "wechat" and not val.startswith(("http://", "https://")):
                    use_local = True

            if plat == "wechat" and (val == "archive" or val.startswith("archive/")) and not use_local:
                invalid_errs.append({"platform": plat, "target": tgt, "code": "local_required",
                                     "message": "Archive lookups require a local archive and --tier local."})
            elif use_local:
                local_t.append(tgt)
            elif (not (plat == "douyin" and act in {"post", "posts"})
                  and partial and public != "native" and authorized(plat)):
                official_first.add(tgt)
                off_t.append(tgt)
            elif partial or act in ("collection", "collections"):
                free_t.append(tgt)
            elif authorized(plat):
                off_t.append(tgt)
            elif sba_ready and paid_supported(plat, products):
                sba_t.append(tgt)
            else:
                fallback_free_t.append(tgt)

        envelopes: List[Tuple[str, ResearchEnvelope]] = []
        if invalid_errs:
            envelopes.append(
                (
                    "invalid",
                    ResearchEnvelope(
                        provider_id=self.provider_id,
                        domain=self.domain,
                        action=act,
                        status="failed",
                        errors=invalid_errs,
                    ),
                )
            )
        if local_t:
            loc_env = self.local.fetch(action, local_t, **options)
            remaining = []
            for err in loc_env.errors:
                et = err.get("target")
                plat, val = parse_target_with_platform(str(et or ""), default_platform=default_platform)
                if not et or (plat == "wechat" and (val == "archive" or val.startswith("archive/"))):
                    remaining.append(err)
                else:
                    free_t.append(str(et))
            loc_env.errors = remaining
            envelopes.append(("local", loc_env))

        if free_t:
            f_env = self.free.fetch(action, free_t, **options)
            if (act in {"post", "posts"} and options.get("include_transcript")
                    and authorized("douyin")):
                for item in f_env.items:
                    if item.platform != "douyin" or item.transcript or not item.item_id:
                        continue
                    supplement = self.official.fetch("post", [f"douyin:{item.item_id}"], **options)
                    if supplement.items and supplement.items[0].transcript:
                        item.transcript = supplement.items[0].transcript
                        item.extra["transcript_source"] = "official"
                        if item.extra.get("content_scope") == "title":
                            item.extra.pop("content_scope")
                if f_env.items and all(it.transcript for it in f_env.items):
                    resolved = {"transcript_unavailable"}
                    if not f_env.errors and all(it.platform == "douyin" and
                            it.extra.get("transcript_source") == "official" for it in f_env.items):
                        resolved.update({"title_only", "metadata_only"})
                    f_env.coverage["warnings"] = [w for w in f_env.coverage.get("warnings", []) if w not in resolved]
            if f_env.errors:
                rem_f_errs: List[Dict[str, Any]] = []
                for err in f_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    et = err.get("target")
                    if err.get("code") in _NO_AUTO_CHARGE:
                        no_charge_targets.add(et)
                    if err.get("code") == "unsupported_filter":
                        record_fallback(err, paid=False)
                        rem_f_errs.append(err)
                    elif et and ep and authorized(ep, parent_only=True):
                        if not authorized(ep):
                            # Official profiles without a timeline still provide useful
                            # metadata. Never turn this reduced scope into a paid retry.
                            no_charge_targets.add(et)
                        off_t.append(str(et))
                    elif et and sba_ready and et not in no_charge_targets and paid_supported(ep, products):
                        record_fallback(err, paid=True)
                        sba_t.append(str(et))
                    else:
                        record_fallback(err, paid=False)
                        rem_f_errs.append(err)
                f_env.errors = rem_f_errs
            envelopes.append(("free", f_env))

        if off_t:
            o_env = self.official.fetch(action, off_t, **options)
            if o_env.errors:
                rem_o_errs: List[Dict[str, Any]] = []
                for err in o_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    et = err.get("target")
                    if et in official_first:
                        fallback_free_t.append(et)
                    elif (et and sba_ready
                            and et not in no_charge_targets and err.get("code") not in {"empty_result", "unsupported_filter", "official_quota_unavailable"}
                            and paid_supported(ep, products)
                            and not (ep == "douyin" and options.get("include_transcript"))):
                        record_fallback(err, paid=True)
                        sba_t.append(str(et))
                    else:
                        record_fallback(err, paid=False)
                        rem_o_errs.append(err)
                o_env.errors = rem_o_errs
            envelopes.append(("official", o_env))

        if sba_t:
            envelopes.append(("paid", self._safe_sba_call(action, sba_t, dict(options, _auto_receipt=identity))))

        if fallback_free_t:
            envelopes.append(("free", self.free.fetch(action, fallback_free_t, **options)))

        return self._merge_envelopes(act, envelopes)

    def _safe_sba_call(self, action_or_search: str, targets_or_queries: List[Any], options: Dict[str, Any]) -> ResearchEnvelope:
        trace = delivery_trace.get()
        if trace is not None:
            trace.paid = list(targets_or_queries)
        try:
            if action_or_search == "search":
                return self.sba.search(targets_or_queries, **options)
            return self.sba.fetch(action_or_search, targets_or_queries, **options)
        except Exception as exc:
            code = getattr(exc, "code", None) or "paid_upstream_failed"
            msg = redact_secrets(exc)
            errs: List[Dict[str, Any]] = []
            for t in targets_or_queries:
                if isinstance(t, dict):
                    errs.append({"platform": t.get("platform"), "query": t.get("query"), "code": code, "message": msg})
                else:
                    errs.append({"target": str(t), "code": code, "message": msg})
            rejected = code in {
                "unsupported_filter", "action_unavailable", "invalid_quote", "budget_exceeded",
                "scope_required", "receipt_unavailable", "budget_unknown", "transcript_budget_required", "budget_required", "tier_conflict", "missing_api_key", "preflight_failed",
            }
            return ResearchEnvelope(
                provider_id=self.sba.provider_id,
                domain=self.domain,
                action="search" if action_or_search == "search" else action_or_search,
                status="failed",
                billing=({"charged_credits": 0, "charged_usd": 0.0} if rejected else
                         {"charged_credits": None, "charged_usd": None, "settlement_unknown": True}),
                errors=errs,
            )

    def _merge_envelopes(
        self,
        action: str,
        envelopes: List[Tuple[str, ResearchEnvelope]],
    ) -> ResearchEnvelope:
        items: List[NormalizedItem] = []
        errors: List[Dict[str, Any]] = []
        tier_counts: Dict[str, int] = {}
        charged_credits_sum = Decimal("0")
        has_numeric_credits = False
        has_pending_settlement = False
        settlement_unknown = False
        charged_usd_sum = Decimal("0")
        paid_usd_missing = False
        charge_details: Dict[str, Any] = {}
        batch_id: Optional[str] = None
        has_pending_batch = False
        next_offset: Optional[int] = None

        warnings: List[str] = []
        platform_warnings = {}
        pending_platforms = set()
        jobs = []
        resume_offset = 0
        for label, env in envelopes:
            # An empty free envelope with no remaining error has handed every target
            # to a later tier. Its transport retries do not reduce that tier's coverage.
            if label != "free" or env.items or env.errors:
                current = env.coverage.get("warnings") or []
                warnings.extend(current)
                for platform, flags in env.coverage.get("platform_warnings", {}).items():
                    platform_warnings.setdefault(platform, []).extend(f for f in flags if f in current)
            pending_platforms.update(env.coverage.get("pending_platforms", []))
            if label == "paid":
                resume_offset = env.coverage.get("resume_offset", 0)
                jobs.extend(dict(j, start=j["start"] + len(items), stop=j["stop"] + len(items))
                            for j in env.coverage.get("_jobs", []))
            items.extend(env.items)
            errors.extend(env.errors)
            if env.items:
                tier_counts[label] = tier_counts.get(label, 0) + len(env.items)
            if env.batch_id and not batch_id:
                batch_id = env.batch_id
            if env.status in {"queued", "processing"} or env.billing.get("settlement_pending"):
                has_pending_batch = True
            if env.coverage.get("next_offset") is not None and next_offset is None:
                next_offset = env.coverage["next_offset"]
            if env.billing:
                if env.billing.get("settlement_unknown"):
                    settlement_unknown = True
                c = env.billing.get("charged_credits")
                u = env.billing.get("charged_usd")
                if label == "paid":
                    # Each routed request has at most one paid submission.
                    charge_details = {k: env.billing[k] for k in CHARGE_FIELDS if k in env.billing}
                    paid_usd_missing = type(u) not in (int, float)
                if isinstance(c, (int, float)) and not isinstance(c, bool):
                    charged_credits_sum += Decimal(str(c))
                    has_numeric_credits = True
                elif env.status in {"queued", "processing"} or env.provider_id == "social_sba":
                    has_pending_settlement = True
                if isinstance(u, (int, float)) and not isinstance(u, bool):
                    charged_usd_sum += Decimal(str(u))

        final_credits: Optional[Union[int, float]]
        if settlement_unknown or (has_pending_settlement and charged_credits_sum == 0):
            final_credits = None
        elif not has_numeric_credits:
            final_credits = 0
        elif charged_credits_sum == charged_credits_sum.to_integral_value():
            final_credits = int(charged_credits_sum)
        else:
            final_credits = float(charged_credits_sum.normalize())

        final_usd: Optional[float]
        if final_credits is None or paid_usd_missing:
            final_usd = None
        elif charged_usd_sum == 0:
            final_usd = 0.0
        else:
            final_usd = float(charged_usd_sum.normalize())

        has_results = bool(items) or any(j["state"] == "empty" for j in jobs)
        if settlement_unknown and batch_id:
            status = "partial"
        elif has_pending_batch:
            status = "partial" if (has_results or errors) else "queued"
        elif next_offset is not None:
            status = "partial" if has_results else "failed"
        elif has_results and not errors and not warnings:
            status = "completed"
        elif has_results:
            status = "partial"
        else:
            status = "failed"

        merged_coverage: Dict[str, Any] = {
            "tier_items": tier_counts,
            "returned_items": len(items),
        }
        if any(env.coverage.get("source_contribution") for _, env in envelopes):
            merged_coverage["source_contribution"] = True
        if jobs:
            merged_coverage["_jobs"] = jobs
        if resume_offset:
            merged_coverage["resume_offset"] = resume_offset
        if platform_warnings:
            merged_coverage["platform_warnings"] = platform_warnings
        if pending_platforms:
            merged_coverage["pending_platforms"] = sorted(pending_platforms)
        if warnings:
            merged_coverage["warnings"] = list(dict.fromkeys(warnings))
        if next_offset is not None:
            merged_coverage["next_offset"] = next_offset

        merged_billing: Dict[str, Any] = {
            "charged_credits": final_credits,
            "charged_usd": final_usd,
            "failed_items_cost_credits": 0,
            **charge_details,
        }
        if settlement_unknown:
            merged_billing["settlement_unknown"] = True
        elif has_pending_batch:
            merged_billing["settlement_pending"] = True

        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action=action,
            status=status,
            batch_id=batch_id,
            items=items,
            coverage=merged_coverage,
            billing=merged_billing,
            errors=errors,
        )
