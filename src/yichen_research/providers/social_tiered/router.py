"""Cost-saving tiered composite provider for the closed social media layer.

Routing ladder (``tier="auto"``, default):
1. Tier-1 Zero-Config Free (``social_free``): ALWAYS tried first whenever Tier-1 has
   native coverage for ``(platform, action)``, saving credits even when ``SOCIALBATCH_API_KEY`` is set.
2. Tier-2 Official Free BYOK (``social_official``): Tried next when Tier-1 cannot cover
   the request natively (or fails) AND an official free key/CLI is configured ($0, 0 ban risk).
3. Tier-3 Paid Batch Acceleration (``social_sba`` via ``SOCIALBATCH_API_KEY``): Used ONLY
   for remaining unresolved targets when ``SOCIALBATCH_API_KEY`` is configured (or when
   ``--tier sba`` is explicitly requested for direct bulk acceleration).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple, Union

from ...core.interface import (
    NormalizedItem,
    ProviderCapabilities,
    QuoteResult,
    ResearchEnvelope,
    ResearchProvider,
)
from ..social_free.adapter import SocialFreeProvider
from ..social_free.catalog import (
    ALL_SOCIAL_PLATFORMS,
    PLATFORM_TIER_COVERAGE,
    normalize_platform,
    parse_target_with_platform,
)
from ..social_free.http_utils import redact_secrets, sanitize_public_target
from ..social_local_ext.adapter import SocialLocalExtProvider
from ..social_official.adapter import SocialOfficialProvider
from ..social_sba.adapter import SocialBatchProvider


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
    ) -> None:
        self.free = free_provider or SocialFreeProvider()
        self.official = official_provider or SocialOfficialProvider()
        self.local = local_provider or SocialLocalExtProvider()
        self.sba = sba_provider or SocialBatchProvider(api_key=api_key, base_url=base_url)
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
        return self.sba.quote(action, targets, **options)

    def fetch_batch(self, batch_id: str, action_hint: str = "batch") -> ResearchEnvelope:
        return self.sba.fetch_batch(batch_id, action_hint=action_hint)

    def search(self, queries: List[Any], **options: Any) -> ResearchEnvelope:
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
        sba_ready = self.sba.client.has_api_key

        local_qs: List[Any] = []
        free_qs: List[Any] = []
        off_qs: List[Any] = []
        sba_qs: List[Any] = []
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
                        "query": sanitize_public_target(raw_q),
                        "code": "missing_platform" if not plat else "invalid_query",
                        "message": "Specify platform via 'platform:keyword' or --platform.",
                    }
                )
                continue
            cov = PLATFORM_TIER_COVERAGE.get(plat)
            if self.local.can_handle(plat, "search", require_auto=True):
                local_qs.append(raw_q)
            elif self.free.can_handle_free(plat, "search"):
                free_qs.append(raw_q)
            elif self.official.can_handle(plat, "search", search_type=search_type):
                off_qs.append(raw_q)
            elif sba_ready and (cov is None or cov.tier3_sba_live):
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
                        if self.free.can_handle_free(ep, "search"):
                            free_qs.append({"platform": ep, "query": eq})
                        elif self.official.can_handle(ep, "search", search_type=search_type):
                            off_qs.append({"platform": ep, "query": eq})
                        elif sba_ready:
                            sba_qs.append({"platform": ep, "query": eq})
                        else:
                            fallback_free_qs.append({"platform": ep, "query": eq})
                loc_env.errors = []
            envelopes.append(("local", loc_env))

        if free_qs:
            free_opts = dict(options)
            free_opts["_escalate_empty_limited"] = True
            f_env = self.free.search(free_qs, **free_opts)
            if f_env.errors:
                rem_f_errs: List[Dict[str, Any]] = []
                for err in f_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    eq = str(err.get("query") or "")
                    cov = PLATFORM_TIER_COVERAGE.get(ep)
                    if ep and eq and self.official.can_handle(ep, "search", search_type=search_type):
                        off_qs.append({"platform": ep, "query": eq})
                    elif ep and eq and sba_ready and (cov is None or cov.tier3_sba_live):
                        sba_qs.append({"platform": ep, "query": eq})
                    elif err.get("code") != "empty_limited_result":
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
                    cov = PLATFORM_TIER_COVERAGE.get(ep)
                    if ep and eq and sba_ready and (cov is None or cov.tier3_sba_live):
                        sba_qs.append({"platform": ep, "query": eq})
                    elif ep and eq:
                        fallback_free_qs.append({"platform": ep, "query": eq})
                    else:
                        rem_o_errs.append(err)
                o_env.errors = rem_o_errs
            envelopes.append(("official", o_env))

        if sba_qs:
            envelopes.append(("paid", self._safe_sba_call("search", sba_qs, options)))

        if fallback_free_qs:
            envelopes.append(("free", self.free.search(fallback_free_qs, **options)))

        return self._merge_envelopes("search", envelopes)

    def fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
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

        if act == "hot":
            plat = normalize_platform(targets[0]) if targets else ""
            if self.free.can_handle_natively(plat, "hot"):
                f_hot = self.free.fetch("hot", targets, **options)
                if f_hot.status != "failed" or not self.official.can_handle(plat, "hot"):
                    return f_hot
                return self.official.fetch("hot", targets, **options)
            if self.official.can_handle(plat, "hot"):
                return self.official.fetch("hot", targets, **options)
            return self.free.fetch("hot", targets, **options)

        default_platform = normalize_platform(options.get("platform"))
        sba_ready = self.sba.client.has_api_key

        local_t: List[str] = []
        free_t: List[str] = []
        off_t: List[str] = []
        sba_t: List[str] = []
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
            cov = PLATFORM_TIER_COVERAGE.get(plat)

            use_local = False
            if self.local.can_handle(plat, act, require_auto=True):
                if plat == "wechat_channels" and act in {"post", "posts"}:
                    use_local = True
                elif plat == "wechat" and not val.startswith(("http://", "https://")):
                    use_local = True

            if use_local:
                local_t.append(tgt)
            elif act in {"post", "posts"} and plat == "douyin" and options.get("include_transcript") and self.official.can_handle("douyin", "post"):
                off_t.append(tgt)
            elif self.free.can_handle_free(plat, act):
                free_t.append(tgt)
            elif self.official.can_handle(plat, act):
                off_t.append(tgt)
            elif sba_ready and act not in {"collection", "collections"} and (cov is None or cov.tier3_sba_live):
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
            if loc_env.errors:
                for err in loc_env.errors:
                    et = err.get("target")
                    if et:
                        free_t.append(str(et))
                loc_env.errors = []
            envelopes.append(("local", loc_env))

        if free_t:
            free_opts = dict(options)
            free_opts["_escalate_empty_limited"] = True
            f_env = self.free.fetch(action, free_t, **free_opts)
            if f_env.errors:
                rem_f_errs: List[Dict[str, Any]] = []
                for err in f_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    cov = PLATFORM_TIER_COVERAGE.get(ep)
                    et = err.get("target")
                    if et and ep and self.official.can_handle(ep, act):
                        off_t.append(str(et))
                    elif et and sba_ready and act not in {"collection", "collections"} and (cov is None or cov.tier3_sba_live):
                        sba_t.append(str(et))
                    elif err.get("code") != "empty_limited_result":
                        rem_f_errs.append(err)
                f_env.errors = rem_f_errs
            envelopes.append(("free", f_env))

        if off_t:
            o_env = self.official.fetch(action, off_t, **options)
            if o_env.errors:
                rem_o_errs: List[Dict[str, Any]] = []
                for err in o_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    cov = PLATFORM_TIER_COVERAGE.get(ep)
                    et = err.get("target")
                    if et and sba_ready and act not in {"collection", "collections"} and (cov is None or cov.tier3_sba_live):
                        sba_t.append(str(et))
                    elif et:
                        fallback_free_t.append(str(et))
                    else:
                        rem_o_errs.append(err)
                o_env.errors = rem_o_errs
            envelopes.append(("official", o_env))

        if sba_t:
            envelopes.append(("paid", self._safe_sba_call(action, sba_t, options)))

        if fallback_free_t:
            envelopes.append(("free", self.free.fetch(action, fallback_free_t, **options)))

        return self._merge_envelopes(act, envelopes)

    def _safe_sba_call(self, action_or_search: str, targets_or_queries: List[Any], options: Dict[str, Any]) -> ResearchEnvelope:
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
            return ResearchEnvelope(
                provider_id=self.sba.provider_id,
                domain=self.domain,
                action="search" if action_or_search == "search" else action_or_search,
                status="failed",
                billing={"charged_credits": None, "charged_usd": None, "settlement_unknown": True},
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
        batch_id: Optional[str] = None
        has_pending_batch = False
        next_offset: Optional[int] = None

        for label, env in envelopes:
            items.extend(env.items)
            errors.extend(env.errors)
            if env.items:
                tier_counts[label] = tier_counts.get(label, 0) + len(env.items)
            if env.batch_id and not batch_id:
                batch_id = env.batch_id
            if env.status in {"queued", "processing"}:
                has_pending_batch = True
            if env.coverage.get("next_offset") is not None and next_offset is None:
                next_offset = env.coverage["next_offset"]
            if env.billing:
                if env.billing.get("settlement_unknown"):
                    settlement_unknown = True
                c = env.billing.get("charged_credits")
                u = env.billing.get("charged_usd")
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
        if final_credits is None:
            final_usd = None
        elif charged_usd_sum == 0:
            final_usd = 0.0
        else:
            final_usd = float(charged_usd_sum.normalize())

        if has_pending_batch:
            status = "partial" if (items or errors) else "queued"
        elif next_offset is not None:
            status = "partial" if items else "failed"
        elif items and not errors:
            status = "completed"
        elif items:
            status = "partial"
        else:
            status = "failed"

        merged_coverage: Dict[str, Any] = {
            "tier_items": tier_counts,
            "returned_items": len(items),
        }
        if next_offset is not None:
            merged_coverage["next_offset"] = next_offset

        merged_billing: Dict[str, Any] = {
            "charged_credits": final_credits,
            "charged_usd": final_usd,
            "failed_items_cost_credits": 0,
        }
        if settlement_unknown:
            merged_billing["settlement_unknown"] = True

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
