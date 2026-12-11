"""SocialBatchAPI adapter implementing the pluggable ResearchProvider contract.

Dynamically reads supported platforms and paused actions from live ``/v1/pricing``
and ``/v1/status`` so expanding from 11 to 16+ platforms requires zero client edits.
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
from ...core.normalize import (
    clean_text,
    compute_hygiene_stats,
    extract_metrics,
    normalize_timestamp,
)
from ..social_free.catalog import normalize_platform, to_sba_platform
from ..social_free.http_utils import redact_secrets, sanitize_public_target
from .client import SocialBatchClient, SocialBatchError, TransportFn
from .free_preview import preview_single_url


class SocialBatchProvider(ResearchProvider):
    """Social-media research provider backed by SocialBatchAPI."""

    provider_id = "social_sba"
    domain = "social"
    display_name = "SocialBatchAPI (Multi-Platform Social Media)"

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        transport: Optional[TransportFn] = None,
    ) -> None:
        self.client = SocialBatchClient(api_key=api_key, base_url=base_url, transport=transport)
        self._cached_caps: Optional[ProviderCapabilities] = None

    def capabilities(self, refresh: bool = False) -> ProviderCapabilities:
        if self._cached_caps is not None and not refresh:
            return self._cached_caps

        platforms: List[str] = []
        paused_actions: List[str] = []
        if refresh:
            try:
                pricing = self.client.pricing()
                for entry in pricing.get("platforms") or []:
                    slug = normalize_platform(str(entry.get("platform") or "").strip())
                    if not slug:
                        continue
                    if entry.get("available", True) and slug not in platforms:
                        platforms.append(slug)
                    for act in entry.get("paused_actions") or []:
                        paused_actions.append(f"{slug}:{act}")
            except Exception:
                # Offline fallback when network is unavailable.
                platforms = []

        caps = ProviderCapabilities(
            provider_id=self.provider_id,
            domain=self.domain,
            display_name=self.display_name,
            actions=["post", "profile", "comments", "search", "preview"],
            supports_quote=True,
            supports_batch=True,
            supports_zero_key_preview=True,
            requires_api_key=True,
            configured=self.client.has_api_key,
            platforms=platforms,
            paused_actions=paused_actions,
            docs_url=f"{self.client.base_url}/docs",
            pricing_url=f"{self.client.base_url}/pricing",
        )
        if refresh or self._cached_caps is None:
            self._cached_caps = caps
        return caps

    def quote(self, action: str, targets: List[Any], **options: Any) -> QuoteResult:
        act = action.strip().lower()
        if act == "search":
            queries = _coerce_search_queries(targets, default_platform=options.get("platform"))
            raw = self.client.quote("search", queries=queries, limit=options.get("limit"))
        elif act in {"profile", "profiles"}:
            norm_targets = _coerce_sba_profile_targets(targets, default_platform=options.get("platform"))
            raw = self.client.quote(
                "profile",
                targets=norm_targets,
                include_posts=options.get("include_posts"),
                limit=options.get("limit"),
            )
        else:
            raw = self.client.quote(
                act,
                urls=[str(t) for t in targets],
                include_transcript=options.get("include_transcript"),
                limit=options.get("limit"),
            )
        return QuoteResult(
            provider_id=self.provider_id,
            action=str(raw.get("action") or act),
            total_items=int(raw.get("total_items") or len(targets)),
            valid_items=int(raw.get("valid_items") or 0),
            invalid_items=int(raw.get("invalid_items") or 0),
            estimated_credits=raw.get("estimated_total_credits"),
            estimated_usd=raw.get("estimated_total_usd"),
            reserved_credits=raw.get("reserved_total_credits"),
            covered_by_signup_bonus=raw.get("covered_by_signup_bonus"),
            items=list(raw.get("items") or []),
            raw=raw,
        )

    def _enforce_paid_allowed(self, options: Dict[str, Any]) -> None:
        tier = str(options.get("tier", "auto")).strip().lower()
        if tier in {"free", "official", "local"}:
            raise SocialBatchError(
                f"Paid SocialBatchAPI calls are blocked when --tier={tier!r}.",
                status_code=400,
                code="tier_conflict",
            )

    def search(self, queries: List[Dict[str, Any]], **options: Any) -> ResearchEnvelope:
        self._enforce_paid_allowed(options)
        normalized_queries = _coerce_search_queries(queries, default_platform=options.get("platform"))
        wait = bool(options.get("wait", True))
        status_code, payload = self.client.search(
            normalized_queries,
            limit=int(options.get("limit", 20)),
            sort=str(options.get("sort", "relevance")),
            fields=options.get("fields"),
            wait=wait,
            timeout=int(options.get("timeout", 55)),
            idempotency_key=options.get("idempotency_key"),
        )
        should_poll = bool(options.get("poll", wait))
        if status_code == 202:
            if should_poll:
                batch_id = _extract_batch_id(payload)
                if batch_id:
                    payload = self.client.wait_for_batch(batch_id, max_wait_sec=float(options.get("max_wait_sec", 120.0)))
                payload = self.client.get_all_batch_items(payload)
        else:
            payload = self.client.get_all_batch_items(payload)
        return self._to_envelope("search", payload, status_code=status_code)

    def fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
        act = action.strip().lower()
        if act == "preview":
            if not targets:
                raise ValueError("preview requires a URL.")
            return preview_single_url(targets[0])

        self._enforce_paid_allowed(options)
        wait = bool(options.get("wait", True))
        timeout = int(options.get("timeout", 55))
        fields = options.get("fields")
        idem = options.get("idempotency_key")

        if act in {"post", "posts"}:
            status_code, payload = self.client.posts(
                targets,
                include_transcript=bool(options.get("include_transcript", False)),
                fields=fields,
                wait=wait,
                timeout=timeout,
                idempotency_key=idem,
            )
            canonical_action = "post"
        elif act in {"profile", "profiles"}:
            norm_targets = _coerce_sba_profile_targets(targets, default_platform=options.get("platform"))
            status_code, payload = self.client.profiles(
                norm_targets,
                include_posts=bool(options.get("include_posts", True)),
                limit=int(options.get("limit", 20)),
                fields=fields,
                wait=wait,
                timeout=timeout,
                idempotency_key=idem,
            )
            canonical_action = "profile"
        elif act in {"comment", "comments"}:
            status_code, payload = self.client.comments(
                targets,
                limit=int(options.get("limit", 20)),
                sort=str(options.get("sort", "popular")),
                fields=fields,
                wait=wait,
                timeout=timeout,
                idempotency_key=idem,
            )
            canonical_action = "comments"
        else:
            raise ValueError(f"Unsupported social fetch action: {action!r}")

        should_poll = bool(options.get("poll", wait))
        if status_code == 202:
            if should_poll:
                batch_id = _extract_batch_id(payload)
                if batch_id:
                    payload = self.client.wait_for_batch(batch_id, max_wait_sec=float(options.get("max_wait_sec", 120.0)))
                payload = self.client.get_all_batch_items(payload)
        else:
            payload = self.client.get_all_batch_items(payload)
        return self._to_envelope(canonical_action, payload, status_code=status_code)

    def fetch_batch(self, batch_id: str, action_hint: str = "batch") -> ResearchEnvelope:
        payload = self.client.get_batch(batch_id)
        payload = self.client.get_all_batch_items(payload, batch_id=batch_id)
        batch = payload.get("batch") or {}
        action = str(batch.get("action") or action_hint)
        return self._to_envelope(action, payload, status_code=200)

    def _to_envelope(self, action: str, payload: Dict[str, Any], status_code: int) -> ResearchEnvelope:
        batch = payload.get("batch") or {}
        batch_id = _extract_batch_id(payload)
        raw_items = payload.get("items") or []
        if not raw_items and isinstance(payload.get("result"), dict):
            raw_items = [payload]

        normalized: List[NormalizedItem] = []
        errors: List[Dict[str, Any]] = []

        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            item_status = str(entry.get("status") or "completed").lower()
            platform = normalize_platform(str(entry.get("platform") or "unknown").lower()) or "unknown"
            target = entry.get("target") or entry.get("url")
            if item_status == "failed" or entry.get("error"):
                raw_err = entry.get("error")
                err_code = raw_err.get("code") if isinstance(raw_err, dict) else "upstream_failed"
                err_msg = raw_err.get("message") if isinstance(raw_err, dict) else str(raw_err or "failed")
                errors.append(
                    {
                        "job_id": entry.get("id"),
                        "platform": platform,
                        "target": sanitize_public_target(target) if target else None,
                        "code": err_code or "upstream_failed",
                        "message": redact_secrets(err_msg),
                    }
                )
                continue

            result = entry.get("result")
            if not isinstance(result, dict):
                continue

            normalized.extend(self._normalize_result(action, platform, target, result))

        batch_status = str(batch.get("status") or ("queued" if status_code == 202 else "completed")).lower()
        if payload.get("_pagination_interrupted_offset") is not None:
            batch_status = "partial"
            errors.append(
                {
                    "code": "pagination_interrupted",
                    "message": f"Batch read stopped at offset {payload['_pagination_interrupted_offset']}: {payload.get('_pagination_error')}",
                }
            )
        elif errors and normalized and batch_status == "completed":
            batch_status = "partial"
        elif errors and not normalized and batch_status not in {"queued", "processing"}:
            batch_status = "failed"

        coverage: Dict[str, Any] = {
            "total_targets": batch.get("total", len(raw_items)),
            "completed_targets": batch.get("completed", len(raw_items) - len(errors)),
            "failed_targets": batch.get("failed", len(errors)),
            "queued_targets": batch.get("queued", 0),
            "processing_targets": batch.get("processing", 0),
            "normalized_items": len(normalized),
        }
        if payload.get("_pagination_interrupted_offset") is not None:
            coverage["next_offset"] = payload["_pagination_interrupted_offset"]
        billing = {
            "charged_credits": batch.get("charged_credits"),
            "charged_usd": batch.get("charged_usd"),
            "failed_items_cost_credits": 0,
        }
        hygiene = compute_hygiene_stats(payload, normalized)

        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action=action,
            status=batch_status,
            batch_id=batch_id,
            items=normalized,
            coverage=coverage,
            billing=billing,
            hygiene=hygiene,
            errors=errors,
        )

    def _normalize_result(
        self,
        action: str,
        platform: str,
        target: Any,
        result: Dict[str, Any],
    ) -> List[NormalizedItem]:
        out: List[NormalizedItem] = []

        if action == "post":
            out.append(self._normalize_post_dict(platform, result, fallback_url=str(target or "")))
            return out

        if action == "profile":
            prof = result.get("profile") if isinstance(result.get("profile"), dict) else result
            stats = prof.get("stats") if isinstance(prof.get("stats"), dict) else prof
            metrics, approx, missing = extract_metrics(stats)
            out.append(
                NormalizedItem(
                    source_domain=self.domain,
                    provider_id=self.provider_id,
                    platform=normalize_platform(str(prof.get("platform") or platform).lower()) or platform,
                    item_type="profile",
                    canonical_url=clean_text(prof.get("url") or target),
                    item_id=str(prof.get("id")) if prof.get("id") is not None else None,
                    title=clean_text(prof.get("name") or prof.get("display_name")),
                    text=clean_text(prof.get("bio") or prof.get("description")),
                    author_name=clean_text(prof.get("name") or prof.get("display_name")),
                    author_handle=clean_text(prof.get("handle") or prof.get("username")),
                    author_id=str(prof.get("id")) if prof.get("id") is not None else None,
                    published_at=normalize_timestamp(prof.get("created_at")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"verified": prof.get("verified")} if "verified" in prof else {},
                )
            )
            recent = result.get("recent_posts") or result.get("posts") or []
            for post_obj in recent:
                if isinstance(post_obj, dict):
                    out.append(self._normalize_post_dict(platform, post_obj))
            return out

        if action == "comments":
            comment_list = result.get("items") or result.get("comments") or []
            for comm in comment_list:
                if not isinstance(comm, dict):
                    continue
                author = comm.get("author") if isinstance(comm.get("author"), dict) else {}
                stats = comm.get("stats") if isinstance(comm.get("stats"), dict) else comm
                metrics, approx, missing = extract_metrics(stats)
                out.append(
                    NormalizedItem(
                        source_domain=self.domain,
                        provider_id=self.provider_id,
                        platform=platform,
                        item_type="comment",
                        canonical_url=clean_text(comm.get("url") or target),
                        item_id=str(comm.get("id")) if comm.get("id") is not None else None,
                        text=clean_text(comm.get("text") or comm.get("content") or comm.get("body")),
                        author_name=clean_text(author.get("name") or comm.get("author_name")),
                        author_handle=clean_text(author.get("handle") or comm.get("author_handle")),
                        author_id=str(author.get("id")) if author.get("id") is not None else None,
                        published_at=normalize_timestamp(comm.get("published_at") or comm.get("created_at")),
                        metrics=metrics,
                        approx_metrics=approx,
                        missing_fields=missing,
                    )
                )
            return out

        if action == "search":
            hit_list = result.get("items") or result.get("results") or []
            for hit in hit_list:
                if isinstance(hit, dict):
                    item = self._normalize_post_dict(platform, hit)
                    item.item_type = "search_hit"
                    out.append(item)
            return out

        return out

    def _normalize_post_dict(
        self,
        platform: str,
        obj: Dict[str, Any],
        fallback_url: Optional[str] = None,
    ) -> NormalizedItem:
        author = obj.get("author") if isinstance(obj.get("author"), dict) else {}
        stats = obj.get("stats") if isinstance(obj.get("stats"), dict) else obj
        metrics, approx, missing = extract_metrics(stats)

        transcript_raw = obj.get("transcript")
        if isinstance(transcript_raw, dict):
            transcript_text = clean_text(transcript_raw.get("text"))
        else:
            transcript_text = clean_text(transcript_raw)

        return NormalizedItem(
            source_domain=self.domain,
            provider_id=self.provider_id,
            platform=normalize_platform(str(obj.get("platform") or platform).lower()) or platform,
            item_type="post",
            canonical_url=clean_text(obj.get("url") or obj.get("canonical_url") or fallback_url),
            item_id=str(obj.get("id")) if obj.get("id") is not None else None,
            title=clean_text(obj.get("title")),
            text=clean_text(obj.get("text") or obj.get("caption") or obj.get("description")),
            transcript=transcript_text,
            author_name=clean_text(author.get("name") or obj.get("author_name")),
            author_handle=clean_text(author.get("handle") or obj.get("author_handle")),
            author_id=str(author.get("id")) if author.get("id") is not None else None,
            published_at=normalize_timestamp(obj.get("published_at") or obj.get("created_at")),
            metrics=metrics,
            approx_metrics=approx,
            missing_fields=missing,
        )


def _extract_batch_id(payload: Dict[str, Any]) -> Optional[str]:
    if isinstance(payload.get("batch_id"), str):
        return payload["batch_id"]
    batch = payload.get("batch")
    if isinstance(batch, dict) and isinstance(batch.get("id"), str):
        return batch["id"]
    return None


def _coerce_sba_profile_targets(targets: List[Any], default_platform: Optional[str] = None) -> List[str]:
    """Normalize profile shorthand prefixes (`wechat:@sample` -> `wechat_mp:@sample`, `rednote:x` -> `xiaohongshu:x`)."""
    out: List[str] = []
    def_sba = to_sba_platform(default_platform) if default_platform else ""
    for raw in targets:
        text = str(raw).strip()
        if not text or text.lower().startswith(("http://", "https://")):
            out.append(text)
            continue
        if ":" in text:
            prefix, rest = text.split(":", 1)
            mapped = to_sba_platform(prefix)
            if mapped and rest.strip():
                out.append(f"{mapped}:{rest.strip()}")
                continue
        if def_sba:
            out.append(f"{def_sba}:{text}")
        else:
            out.append(text)
    return out


def _coerce_search_queries(
    queries: List[Any],
    default_platform: Optional[str] = None,
) -> List[Dict[str, str]]:
    """Accept ``{platform, query}`` dicts or ``'platform:keyword'`` shorthands (`wechat` -> `wechat_mp`)."""
    out: List[Dict[str, str]] = []
    for raw in queries:
        if isinstance(raw, dict):
            plat = to_sba_platform(str(raw.get("platform") or default_platform or ""))
            q = str(raw.get("query") or raw.get("keyword") or "").strip()
            if not plat or not q:
                raise ValueError(f"Search query requires platform and query: {raw!r}")
            out.append({"platform": plat, "query": q})
        elif isinstance(raw, str):
            text = raw.strip()
            if ":" in text and not default_platform:
                plat_raw, q = text.split(":", 1)
                plat, q = to_sba_platform(plat_raw), q.strip()
            elif default_platform:
                plat, q = to_sba_platform(default_platform), text
            else:
                raise ValueError(
                    f"Search query string must be 'platform:keyword' or supply --platform: {raw!r}"
                )
            if not plat or not q:
                raise ValueError(f"Invalid search query: {raw!r}")
            out.append({"platform": plat, "query": q})
        else:
            raise ValueError(f"Unsupported search query entry: {raw!r}")
    return out
