"""Cost-saving tiered composite provider for the closed social media layer.

Routing ladder (``tier="auto"``, default):
1. Tier-1 Zero-Config Free (``social_free``): ALWAYS preferred first whenever Tier-1 has
   verified native coverage for ``(platform, action)`` and batch size is small (<= 5).
   Even if ``SOCIALBATCH_API_KEY`` is configured, free native paths save user credits!
2. Tier-2 Official Free BYOK (``social_official``): Used next when Tier-1 cannot cover
   the request natively AND the user configured an official free key/CLI ($0, 0 ban risk).
3. Tier-3 Paid Batch Acceleration (``social_sba`` via ``SOCIALBATCH_API_KEY``): Used when
   free layers hit physical limits (heavy anti-bot search, large batches, deep comments)
   and the user has configured ``SOCIALBATCH_API_KEY``.
   - Never recommends third-party paid competitors.
   - Reserved/unlaunched paid slots stay cleanly empty until enabled on SocialBatchAPI.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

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
    detect_platform_from_url,
    normalize_platform,
    parse_target_with_platform,
)
from ..social_local_ext.adapter import SocialLocalExtProvider
from ..social_official.adapter import SocialOfficialProvider
from ..social_sba.adapter import SocialBatchProvider


FREE_AUTO_BATCH_THRESHOLD = 5


class TieredSocialProvider(ResearchProvider):
    """Default ``domain='social'`` provider orchestrating Tier-1, Tier-2, and Tier-3."""

    provider_id = "social_tiered"
    domain = "social"
    display_name = "Tiered Social Media Layer (Free Tier-1 -> Official BYOK Tier-2 -> SocialBatchAPI Tier-3)"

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
        # Expose underlying SBA client so CLI pricing/status/balance commands stay 100% compatible.
        self.client = self.sba.client

    def capabilities(self, refresh: bool = False) -> ProviderCapabilities:
        sba_caps = self.sba.capabilities(refresh=refresh)
        off_caps = self.official.capabilities(refresh=False)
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
            requires_api_key=False,  # Works immediately at $0 via Tier-1!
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
        sba_ready = self.sba.client.has_api_key
        prefer_batch_sba = sba_ready and len(queries) > FREE_AUTO_BATCH_THRESHOLD

        local_qs: List[Any] = []
        free_qs: List[Any] = []
        off_qs: List[Any] = []
        sba_qs: List[Any] = []
        fallback_free_qs: List[Any] = []

        for raw_q in queries:
            plat = (
                normalize_platform(raw_q.get("platform") or default_platform)
                if isinstance(raw_q, dict)
                else parse_target_with_platform(str(raw_q), default_platform=default_platform)[0]
            )
            cov = PLATFORM_TIER_COVERAGE.get(plat)
            if not prefer_batch_sba and self.local.can_handle(plat, "search", require_auto=True):
                local_qs.append(raw_q)
            elif not prefer_batch_sba and self.free.can_handle_natively(plat, "search"):
                free_qs.append(raw_q)
            elif self.official.can_handle(plat, "search"):
                off_qs.append(raw_q)
            elif sba_ready and (cov is None or cov.tier3_sba_live):
                sba_qs.append(raw_q)
            else:
                fallback_free_qs.append(raw_q)

        envelopes: List[Tuple[str, ResearchEnvelope]] = []
        if local_qs:
            loc_env = self.local.search(local_qs, **options)
            if loc_env.errors:
                for err in loc_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    eq = str(err.get("query") or "")
                    if ep and eq:
                        if self.free.can_handle_natively(ep, "search"):
                            free_qs.append({"platform": ep, "query": eq})
                        elif self.official.can_handle(ep, "search"):
                            off_qs.append({"platform": ep, "query": eq})
                        else:
                            fallback_free_qs.append({"platform": ep, "query": eq})
                loc_env.errors = []
            envelopes.append(("tier2_5_local", loc_env))
        if free_qs:
            f_env = self.free.search(free_qs, **options)
            # Seamless escalation: if a free search query failed, escalate to Tier-2 official or Tier-3 SBA.
            if f_env.errors:
                remaining_errors: List[Dict[str, Any]] = []
                for err in f_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    eq = str(err.get("query") or "")
                    cov = PLATFORM_TIER_COVERAGE.get(ep)
                    if ep and eq and self.official.can_handle(ep, "search"):
                        off_qs.append({"platform": ep, "query": eq})
                    elif ep and eq and sba_ready and (cov is None or cov.tier3_sba_live):
                        sba_qs.append({"platform": ep, "query": eq})
                    else:
                        remaining_errors.append(err)
                f_env.errors = remaining_errors
            envelopes.append(("tier1_free", f_env))
        if off_qs:
            envelopes.append(("tier2_official", self.official.search(off_qs, **options)))
        if sba_qs:
            envelopes.append(("tier3_sba", self.sba.search(sba_qs, **options)))
        if fallback_free_qs:
            envelopes.append(("tier1_free_fallback", self.free.search(fallback_free_qs, **options)))

        return self._merge_envelopes("search", envelopes, saved_targets=len(local_qs) + len(free_qs) + len(off_qs))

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
                return self.free.fetch("hot", targets, **options)
            if self.official.can_handle(plat, "hot"):
                return self.official.fetch("hot", targets, **options)
            return self.free.fetch("hot", targets, **options)

        default_platform = normalize_platform(options.get("platform"))
        sba_ready = self.sba.client.has_api_key
        prefer_batch_sba = sba_ready and len(targets) > FREE_AUTO_BATCH_THRESHOLD and act in {"post", "posts", "profile", "profiles", "comments", "comment"}

        local_t: List[str] = []
        free_t: List[str] = []
        off_t: List[str] = []
        sba_t: List[str] = []
        fallback_free_t: List[str] = []

        for tgt in targets:
            plat, val = parse_target_with_platform(tgt, default_platform=default_platform)
            if not plat and val.startswith(("http://", "https://")):
                plat = detect_platform_from_url(val)
            cov = PLATFORM_TIER_COVERAGE.get(plat)

            # Local private extensions when explicitly opted-in via YICHEN_ENABLE_LOCAL_EXT=1:
            # - WeChat Channels 1080p MP4 web extractor
            # - WeWe-RSS feed IDs (non-URL feed targets like wechat:all)
            use_local = False
            if not prefer_batch_sba and self.local.can_handle(plat, act, require_auto=True):
                if plat == "wechat_channels" and act in {"post", "posts"}:
                    use_local = True
                elif plat == "wechat" and not val.startswith(("http://", "https://")):
                    use_local = True

            if use_local:
                local_t.append(tgt)
            # Special-case: Douyin transcript via official Tier-2 CLI when available
            elif act in {"post", "posts"} and plat == "douyin" and options.get("include_transcript") and self.official.can_handle("douyin", "post"):
                off_t.append(tgt)
            elif not prefer_batch_sba and self.free.can_handle_natively(plat, act):
                free_t.append(tgt)
            elif self.official.can_handle(plat, act):
                off_t.append(tgt)
            elif sba_ready and act not in {"collection", "collections"} and (cov is None or cov.tier3_sba_live):
                sba_t.append(tgt)
            else:
                fallback_free_t.append(tgt)

        envelopes: List[Tuple[str, ResearchEnvelope]] = []
        if local_t:
            loc_env = self.local.fetch(action, local_t, **options)
            if loc_env.errors:
                for err in loc_env.errors:
                    et = err.get("target")
                    if et:
                        free_t.append(str(et))
                loc_env.errors = []
            envelopes.append(("tier2_5_local", loc_env))
        if free_t:
            f_env = self.free.fetch(action, free_t, **options)
            # Seamless escalation: if a free target failed AND user configured SBA, escalate only the failed targets!
            if f_env.errors and sba_ready and act not in {"collection", "collections"}:
                escalate_targets: List[str] = []
                remaining_errors: List[Dict[str, Any]] = []
                for err in f_env.errors:
                    ep = normalize_platform(err.get("platform"))
                    cov = PLATFORM_TIER_COVERAGE.get(ep)
                    et = err.get("target")
                    if et and (cov is None or cov.tier3_sba_live):
                        escalate_targets.append(str(et))
                    else:
                        remaining_errors.append(err)
                f_env.errors = remaining_errors
                if escalate_targets:
                    sba_t.extend(escalate_targets)
            envelopes.append(("tier1_free", f_env))
        if off_t:
            envelopes.append(("tier2_official", self.official.fetch(action, off_t, **options)))
        if sba_t:
            envelopes.append(("tier3_sba", self.sba.fetch(action, sba_t, **options)))
        if fallback_free_t:
            envelopes.append(("tier1_free_fallback", self.free.fetch(action, fallback_free_t, **options)))

        return self._merge_envelopes(act, envelopes, saved_targets=len(local_t) + len(free_t) + len(off_t))

    def _merge_envelopes(
        self,
        action: str,
        envelopes: List[Tuple[str, ResearchEnvelope]],
        *,
        saved_targets: int,
    ) -> ResearchEnvelope:
        items: List[NormalizedItem] = []
        errors: List[Dict[str, Any]] = []
        tier_counts: Dict[str, int] = {}
        charged_credits = 0
        charged_usd = 0.0
        batch_id: Optional[str] = None

        for label, env in envelopes:
            items.extend(env.items)
            errors.extend(env.errors)
            tier_counts[label] = tier_counts.get(label, 0) + len(env.items)
            if env.batch_id and not batch_id:
                batch_id = env.batch_id
            if env.billing:
                c = env.billing.get("charged_credits")
                u = env.billing.get("charged_usd")
                if isinstance(c, (int, float)):
                    charged_credits += int(c)
                if isinstance(u, (int, float)):
                    charged_usd += float(u)

        # Attach helpful zero-competitor onboarding hint if free failed and SBA key is unset
        if errors and not self.sba.client.has_api_key:
            for err in errors:
                err.setdefault(
                    "upgrade_hint",
                    "Set SOCIALBATCH_API_KEY (https://socialbatchapi.com/pricing, 400 free signup credits) "
                    "for full-depth search, bulk batches, and anti-bot protected platforms.",
                )

        status = "completed" if items and not errors else ("partial" if items else "failed")
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action=action,
            status=status,
            batch_id=batch_id,
            items=items,
            coverage={
                "tier_mode": "auto",
                "tier_items": tier_counts,
                "saved_via_free_tier_targets": saved_targets,
                "returned_items": len(items),
            },
            billing={
                "charged_credits": charged_credits,
                "charged_usd": round(charged_usd, 6),
                "failed_items_cost_credits": 0,
            },
            errors=errors,
        )
