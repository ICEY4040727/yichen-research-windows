"""SocialBatchAPI adapter with live availability checks and resumable batches."""

from __future__ import annotations

import math
from pathlib import Path
import sqlite3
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
from .client import SocialBatchClient, SocialBatchError, TransportFn, _default_transport, valid_cursor
from .free_preview import preview_single_url
from .receipts import ReceiptStore, Unrecorded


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
        # A standalone protocol integration owns its policy only when it supplies
        # both the transport and the credential. Never inherit this from the environment.
        self._external_client = bool(api_key and transport and transport is not _default_transport)
        self._cached_caps: Optional[ProviderCapabilities] = None
        self.receipt_dir: Optional[Path] = None

    def capabilities(self, refresh: bool = False) -> ProviderCapabilities:
        if self._cached_caps is not None and not refresh:
            return self._cached_caps

        platforms: List[str] = []
        paused_actions: List[str] = []
        if refresh:
            try:
                status = self.client.status()
                for entry in status.get("platforms") or []:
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
                **{k: options[k] for k in ("history_only", "cursor", "products") if k in options},
                limit=options.get("limit"),
            )
        else:
            raw = self.client.quote(
                act,
                urls=[str(t) for t in targets],
                include_transcript=options.get("include_transcript"),
                **({"products":options["products"]} if "products" in options else {}),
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

    def budget_allowed(self, options: Dict[str, Any]) -> bool:
        if self._external_client and "max_credits" not in options:
            return True
        limit = options.get("max_credits")
        return type(limit) is int and limit > 0

    def _enforce_paid_allowed(self, options: Dict[str, Any]) -> None:
        tier = str(options.get("tier", "auto")).strip().lower()
        if tier in {"free", "official", "local"}:
            raise SocialBatchError(
                f"Paid SocialBatchAPI calls are blocked when --tier={tier!r}.",
                status_code=400,
                code="tier_conflict",
            )
        if not self.budget_allowed(options):
            raise SocialBatchError("Paid requests require an approved positive credit budget.",
                                   code="budget_required")

    @staticmethod
    def _check_filters(action: str, options: Dict[str, Any]) -> None:
        if action == "comments" and options.get("include_replies"):
            raise SocialBatchError("Paid comments have no reply-expansion option.", code="unsupported_filter")
        if action == "search" and (options.get("search_type", "content") != "content"
                                   or options.get("location") or options.get("region")):
            raise SocialBatchError(
                "Paid search accepts content keywords only, without location or region filters.",
                status_code=400, code="unsupported_filter",
            )
        if action in {"profile", "profiles"} and options.get("feed_kind", "all") != "all":
            raise SocialBatchError("Paid profiles do not support feed filters.", code="unsupported_filter")
        if action in {"post", "posts"} and (options.get("expand_thread") or options.get("include_media")):
            raise SocialBatchError("Paid posts do not support direct media or thread expansion.", code="unsupported_filter")

    def checked_quote(self, action: str, targets: List[Any], params: Dict[str, Any]) -> QuoteResult:
        """Validate availability and a complete quote without submitting a job."""
        try:
            live = {normalize_platform(r["platform"]): r for r in self.client.status().get("platforms", [])}
            q = self.quote(action, targets, **params)
        except (SocialBatchError, KeyError, ValueError, TypeError, AttributeError) as exc:
            raise SocialBatchError("Preflight failed before submission. " + redact_secrets(exc),
                                   code="preflight_failed") from exc
        if (q.action != action or q.invalid_items or not q.valid_items or q.valid_items != len(targets)
                or q.total_items != len(targets) or len(q.items) != len(targets)
                or not all(isinstance(item, dict) and item.get("valid") is True for item in q.items)):
            raise SocialBatchError("Some targets could not be quoted. Check the quote before submitting.",
                                   code="invalid_quote", payload=q.to_public_dict())
        for item in q.items:
            if params.get("products") and (item.get("billing_unit") != "article"
                    or set(item.get("product_credits") or {}) != set(params["products"])):
                raise SocialBatchError("This server did not quote the requested WeChat products.", code="invalid_quote")
            row = live.get(normalize_platform(item.get("platform")))
            if (not row or row.get("available") is False or action not in (row.get("actions") or [])
                    or action in (row.get("paused_actions") or [])
                    or row.get("status") in {"paused", "offline", "unavailable", "down"}):
                raise SocialBatchError(f"{item.get('platform')} {action} is unavailable.", code="action_unavailable")
        reserve = q.reserved_credits if q.reserved_credits is not None else 0
        if not all(type(value) in (float, int) and math.isfinite(value) and value >= 0
                   for value in (q.estimated_credits, reserve)):
            raise SocialBatchError("No upper bound available.", code="budget_unknown")
        return q

    @staticmethod
    def quote_ceiling(q: QuoteResult, params: Dict[str, Any]) -> float:
        """Use the same conservative speech and reservation ceiling at review and submission."""
        ceiling = max(q.estimated_credits, q.reserved_credits or 0)
        if params.get("include_transcript"):
            # A free-account ceiling does not bound a paid account's STT bill.
            terms = q.raw.get("transcript_pricing") or {}
            minutes = terms.get("paid_tier_max_minutes_per_item")
            rate = terms.get("speech_to_text_per_minute_credits")
            maxima = [q.raw[k] for k in ("max_total_credits_paid_tier", "max_total_credits_free_tier")
                      if q.raw.get(k) is not None]
            if (not all(type(v) in (float, int) and v > 0 and math.isfinite(v) for v in (minutes, rate))
                    or not all(type(v) in (float, int) and v >= 0 and math.isfinite(v) for v in maxima)):
                raise SocialBatchError("Cannot bound speech-to-text cost.", code="budget_unknown")
            ceiling = max([ceiling + minutes * rate * q.valid_items] + maxima)
        elif q.raw.get("estimate_is_minimum") or q.raw.get("unexpanded_links"):
            raise SocialBatchError("Only a minimum estimate is available.", code="budget_unknown")
        if not math.isfinite(ceiling):
            raise SocialBatchError("No finite upper bound.", code="budget_unknown")
        return ceiling

    def search(self, queries: List[Any], **options: Any) -> ResearchEnvelope:
        self._enforce_paid_allowed(options)
        self._check_filters("search", options)
        targets = _coerce_search_queries(queries, default_platform=options.get("platform"))
        return self._submit("search", targets, options)

    def fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
        act = action.strip().lower()
        if act == "preview":
            if not targets:
                raise ValueError("preview requires a URL.")
            return preview_single_url(targets[0])
        self._enforce_paid_allowed(options)
        act = {"posts": "post", "profiles": "profile", "comment": "comments"}.get(act, act)
        if act not in {"post", "profile", "comments"}:
            raise ValueError(f"Unsupported social fetch action: {action!r}")
        self._check_filters(act, options)
        if act == "profile":
            targets = _coerce_sba_profile_targets(targets, default_platform=options.get("platform"))
        return self._submit(act, targets, options)

    def _unconfirmed(self, action: str) -> ResearchEnvelope:
        return ResearchEnvelope(
            self.provider_id, self.domain, action, "failed",
            billing={"charged_credits": None, "charged_usd": None, "settlement_unknown": True},
            errors=[{"code": "submission_unconfirmed",
                     "message": "Submission unconfirmed. Check your account before retrying. "
                                "Use batch <id> for known work, or a new explicit idempotency key only after reconciliation."}],
        )

    def _receipts(self) -> Optional[ReceiptStore]:
        if self.receipt_dir is not None and self.client.has_api_key:
            return ReceiptStore(self.receipt_dir, self.client.api_key)
        return None

    @staticmethod
    def _submission_params(action: str, options: Dict[str, Any]) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "fields": options.get("fields"), "wait": bool(options.get("wait", True)),
            "timeout": int(options.get("timeout", 55)),
            "idempotency_key": options.get("idempotency_key"),
        }
        if "products" in options:
            params["products"] = options["products"]
        if action == "post":
            params["include_transcript"] = bool(options.get("include_transcript"))
        else:
            params["limit"] = int(options.get("limit", 20))
            if action == "profile":
                params["include_posts"] = bool(options.get("include_posts", True))
                # These keys also distinguish receipts for different pages. Preserve
                # fingerprints for requests made before history was supported.
                if options.get("history_only"):
                    params["history_only"] = True
                if options.get("cursor") is not None:
                    params["cursor"] = options["cursor"]
            else:
                params["sort"] = options.get("sort", "relevance" if action == "search" else "popular")
        return params

    def request_identity(self, action: str, targets: List[Any], options: Dict[str, Any]) -> Optional[str]:
        """The request as the journal names it: the action, the inputs as they are sent and the options that are billed."""
        action = {"posts": "post", "profiles": "profile", "comment": "comments"}.get(action, action)
        if action not in {"post", "profile", "comments", "search"}:
            return None
        try:
            self._check_filters(action, options)
        except SocialBatchError:
            return None  # Unsupported paid filters stay on the original public route.
        original = targets
        if action == "profile":
            original = _coerce_sba_profile_targets(targets, default_platform=options.get("platform"))
        elif action == "search":
            try:
                original = _coerce_search_queries(targets, default_platform=options.get("platform"))
            except ValueError:
                # A mixed input can contain invalid entries, handled separately by the router.
                original = [options.get("platform"), targets]
        return ReceiptStore.fingerprint(action, original, self._submission_params(action, options))

    def purchase_names(self, action: str, targets: List[Any], options: Dict[str, Any], expected: Optional[str] = None) -> List[str]:
        """Every name the journal knows this purchase by. Empty when the paid service cannot take the request."""
        action = {"posts": "post", "profiles": "profile", "comment": "comments"}.get(action, action)
        if not self.request_identity(action, targets, options):
            return []
        sent = targets
        if action == "profile":
            sent = _coerce_sba_profile_targets(targets, default_platform=options.get("platform"))
        elif action == "search":
            try:
                sent = _coerce_search_queries(targets, default_platform=options.get("platform"))
            except ValueError:
                sent = [options.get("platform"), targets]
        return ReceiptStore.names(action, sent, self._submission_params(action, options), expected)

    def auto_receipt(
        self, action: str, targets: List[Any], options: Dict[str, Any],
    ) -> Tuple[Optional[str], Optional[ResearchEnvelope]]:
        """Look up the complete request before the set of free failures can change."""
        store = self._receipts()
        action = {"posts": "post", "profiles": "profile", "comment": "comments"}.get(action, action)
        identity = self.request_identity(action, targets, options) if store else None
        if not identity:
            return None, None
        active = store.lookup(identity)
        if not active or options.get("_identity_only"):
            return identity, None
        if not active[1]:
            return identity, self._unconfirmed(action)
        wait = bool(options.get("poll", options.get("wait", True)))
        env = self.fetch_batch(active[1], action_hint=action, wait=wait, match=options.get("_match_batch"))
        if str(env.coverage.get("total_targets")) != str(len(targets)):
            env.coverage.setdefault("warnings", []).append("resumed_paid_batch")
            if env.status == "completed":
                env.status = "partial"
        return identity, env

    def _submit(self, action: str, targets: List[Any], options: Dict[str, Any]) -> ResearchEnvelope:
        params = self._submission_params(action, options)
        poll = bool(options.get("poll", params["wait"]))
        submit = {"post": self.client.posts, "profile": self.client.profiles,
                  "comments": self.client.comments, "search": self.client.search}[action]

        store = self._receipts()
        operation = None
        if store:
            try:
                operation, known, created = store.reserve(
                    action, targets, params, original=options.get("_auto_receipt"), gap=options.get("_gap"),
                    issued=options.get("_issued"), approval=options.get("_approval"))
            except Unrecorded as exc:
                raise SocialBatchError(str(exc), code=exc.code) from None
            if known:
                found = self.fetch_batch(known, action_hint=action, wait=poll, match=options.get("_match_batch"))
                if any(e.get("code") == "supplement_target_mismatch" for e in found.errors):
                    try:  # a batch someone only named for this request, and its rows say otherwise
                        store.forget(known, store.names(action, targets, params, (options.get("_gap") or {}).get("expected")))
                    except (OSError, sqlite3.Error):
                        pass
                return found
            if not created:
                return self._unconfirmed(action)
            if not params["idempotency_key"]:
                params["idempotency_key"] = operation

        if options.get("preflight") or options.get("max_credits") is not None:
            try:
                if not self.client.has_api_key:
                    raise SocialBatchError("Missing SocialBatchAPI key.", code="missing_api_key", status_code=401)
                q = self.checked_quote(action, targets, params)
                limit = options.get("max_credits")
                if limit is not None:
                    ceiling = self.quote_ceiling(q, params)
                    if ceiling > limit:
                        raise SocialBatchError(f"Conservative ceiling {ceiling} exceeds budget {limit}.",
                                               code="budget_exceeded")
                    if options.get("_review_quote"):
                        options["_review_quote"](q, ceiling)
            except BaseException:  # an interrupt too: nothing was sent, so the reservation must not outlive it
                if store:
                    store.resolve(operation=operation)
                raise

        try:
            status_code, payload = submit(targets, **params)
        except SocialBatchError as exc:
            if exc.status_code and 400 <= exc.status_code < 500 and exc.status_code not in {408, 409}:
                if store:
                    store.resolve(operation=operation)
                raise
            return self._unconfirmed(action)

        replayed = payload.pop("_idempotent_replayed", False)
        bid = _extract_batch_id(payload)
        if not (bid or "").strip() and (store is not None or options.get("_match_batch")
                                        or status_code == 202 or not payload.get("items") and not payload.get("result")):
            return self._unconfirmed(action)
        if status_code == 202 and bid and payload.get("items") is None:
            payload["items"] = []
        saved = True
        if store and bid:
            try:
                store.acknowledge(operation, bid, options.get("_gap"))
            except (OSError, sqlite3.Error):
                saved = False
        if not isinstance(payload.get("batch", {}), dict) or not isinstance(payload.get("items", []), list):
            payload = {"batch_id": bid, "_poll_interrupted": "Invalid response after submission."}
        result = self._read_result(action, payload, status_code, poll, options, store if saved else None, operation)
        # Keep the server's batch totals intact. Only a settled fresh POST can add charges.
        billing = result.billing
        if replayed:
            billing.update(idempotent_replayed=True, new_charged_credits=0, new_charged_usd=0)
        elif not billing.get("settlement_unknown") and not billing.get("settlement_pending"):
            billing["idempotent_replayed"] = False
            for field in ("charged_credits", "charged_usd"):
                if type(billing.get(field)) in (int, float):
                    billing["new_" + field] = billing[field]
        if not saved:
            result.coverage.setdefault("warnings", []).append("receipt_write_failed")
        return result

    def _read_result(
        self, action: str, payload: Dict[str, Any], status_code: int, poll: bool,
        options: Dict[str, Any], store: Optional[ReceiptStore], operation: Optional[str] = None,
        offset: int = 0,
    ) -> ResearchEnvelope:
        bid = _extract_batch_id(payload)
        state = (payload.get("batch") or {}).get("status")
        pending = status_code == 202 or str(state).lower() in {"queued", "processing"} or bool(
            (payload.get("batch") or {}).get("queued") or (payload.get("batch") or {}).get("processing"))
        if bid and poll and pending and not payload.get("_poll_interrupted"):
            payload = self.client.wait_for_batch(
                bid, initial=payload, max_wait_sec=float(options.get("max_wait_sec", 120.0)),
            )
        if not payload.get("_poll_interrupted") and (not pending or poll):
            try:
                payload = self.client.get_all_batch_items(payload, batch_id=bid, start_offset=offset)
            except (ValueError, TypeError, OverflowError):
                payload = dict(payload, _poll_interrupted="Invalid batch page metadata.")
        batch = payload.get("batch") or {}
        action = str(batch.get("action") or action)
        action = {"posts": "post", "profiles": "profile", "comment": "comments"}.get(action, action)
        env = self._to_envelope(action, payload, status_code=status_code)
        match = options.get("_match_batch")
        if match:
            env.coverage.pop("history_pages", None)
            if (env.billing.get("settlement_pending") or payload.get("_poll_interrupted")
                    or payload.get("_pagination_interrupted_offset") is not None):
                # Partial pages cannot establish the identity of every approved input, for or against.
                env.items = []
                env.coverage["normalized_items"] = 0
                return env
            if not match(payload, bid):
                env.items = []
                env.coverage["normalized_items"] = 0
                env.status = "failed"
                env.errors = [{"code": "supplement_target_mismatch",
                               "message": "Check the original batch. Its rows do not match the approved supplement."}]
                return env  # keep the receipt until the original batch can be reconciled
            if env.billing.get("settlement_unknown"):
                env.status = "partial" if env.items else "failed"
                env.coverage.setdefault("warnings", []).append("settlement_unknown")
        if action == "post" and options.get("include_transcript") and any(not it.transcript for it in env.items):
            env.coverage.setdefault("warnings", []).append("transcript_unavailable")
            if env.status == "completed":
                env.status = "partial"
        if offset:
            env.coverage["resume_offset"] = offset
        if (store and env.status not in {"queued", "processing"} and not env.billing.get("settlement_unknown")
                and env.coverage.get("next_offset") is None and not env.billing.get("settlement_pending")):
            try:
                store.on_delivery(operation=operation, batch_id=bid)
            except (OSError, sqlite3.Error):
                env.coverage.setdefault("warnings", []).append("receipt_cleanup_failed")
        return env

    def fetch_batch(self, batch_id: str, action_hint: str = "batch", *,
                    offset: int = 0, wait: bool = False, match=None) -> ResearchEnvelope:
        try:
            payload = self.client.get_batch(batch_id, offset=offset)
        except SocialBatchError as exc:
            if exc.code == "missing_api_key":
                raise
            if exc.status_code in {400, 401, 403, 404, 410}:
                return ResearchEnvelope(
                    self.provider_id, self.domain, action_hint, "failed", batch_id=batch_id,
                    billing={"settlement_unknown": True},
                    errors=[{"code": "batch_unavailable", "message": "Cannot read this batch. Check its ID and account."}],
                )
            payload = {"_poll_interrupted": redact_secrets(exc)}
        store = self._receipts()
        saved = store.gap(batch=batch_id) if store else None
        if saved:
            from ...gap_quote import _match_batch
            info = saved[1]
            action_hint = info["action"]
            original = match

            def match(data, bid):
                return (not offset and (not original or original(data, bid))
                        and _match_batch(action_hint, len(info["inputs"]), info["expected"], data, bid))
        if match and _extract_batch_id(payload) not in (None, "", batch_id):
            raise SocialBatchError("Batch ID mismatch.", code="supplement_target_mismatch")
        payload["batch_id"] = batch_id
        result = self._read_result(action_hint, payload, 200, wait, {"_match_batch": match},
                                   self._receipts(), offset=offset)
        if saved and not any(e.get("code") == "supplement_target_mismatch" for e in result.errors):
            result.coverage.update(supplement_plan=info["plan"], supplement_inputs=info["inputs"])
        result.billing.update(batch_lookup=True, new_charged_credits=0, new_charged_usd=0)
        return result

    def _to_envelope(self, action: str, payload: Dict[str, Any], status_code: int) -> ResearchEnvelope:
        batch = payload.get("batch") or {}
        batch_id = _extract_batch_id(payload)
        raw_items = payload.get("items") or []
        if not raw_items and isinstance(payload.get("result"), dict):
            raw_items = [payload]

        normalized: List[NormalizedItem] = []
        errors: List[Dict[str, Any]] = []

        pages = []
        for position, entry in enumerate(raw_items, 1):
            if not isinstance(entry, dict):
                continue
            item_status = str(entry.get("status") or "completed").lower()
            platform = normalize_platform(str(entry.get("platform") or "unknown").lower()) or "unknown"
            target = entry.get("target") or entry.get("url")
            if item_status == "failed" or entry.get("error"):
                raw_err = entry.get("error")
                err_code = raw_err.get("code") if isinstance(raw_err, dict) else entry.get("error_code") or "upstream_failed"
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
            if item_status in {"queued", "processing"}:
                continue
            try:
                records = self._normalize_result(action, platform, target, result) if isinstance(result, dict) else []
                records = [item for item in records if (
                    item.title or item.text or item.transcript or item.author_name or item.author_handle
                    or item.item_id or item.extra.get("article_products") or any(v is not None for v in item.metrics.values())
                )]
            except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
                records = []
            if records:
                if any(item.extra.get("article_products", {}).get("failed") for item in records):
                    errors.append({"code": "partial_products", "message": "Some article products failed. Check the per-article delivery breakdown."})
                if action == "profile" and platform == "wechat" and "history_status" in result:
                    status = result["history_status"]
                    token = result.get("next_cursor")
                    if status not in ("more", "end", "unknown", "stalled") or (status == "more" and not valid_cursor(token)):
                        status = "unknown"
                    page = {"input": position, "history_status": status,
                            "has_more": {"more": True, "end": False}.get(status),
                            "articles": sum(r.item_type == "post" for r in records)}
                    if status == "more":
                        page["next_cursor"] = token
                    pages.append(page)
                normalized.extend(records)
            else:
                errors.append({"platform": platform, "code": "empty_result",
                               "message": "Finished job returned no usable records."})

        batch_status = str(batch.get("status") or ("queued" if status_code == 202 else "completed")).lower()
        if payload.get("_poll_interrupted"):
            batch_status = "partial"
            errors.append({"code": "poll_interrupted", "message": "Use batch <id> to continue. " + str(payload["_poll_interrupted"])})
        elif payload.get("_pagination_interrupted_offset") is not None:
            batch_status = "partial"
            errors.append(
                {
                    "code": "pagination_interrupted",
                    "message": f"Batch read stopped at offset {payload['_pagination_interrupted_offset']}: {payload.get('_pagination_error')}",
                }
            )
        elif batch_status == "completed" and not normalized and not errors:
            batch_status = "failed"
            errors.append({"code": "empty_result", "message": "Batch finished without usable records in this range."})
        elif errors and normalized and batch_status == "completed":
            batch_status = "partial"
        elif errors and not normalized and batch_status not in {"queued", "processing"}:
            batch_status = "failed"

        coverage: Dict[str, Any] = {
            "total_targets": batch.get("total", len(raw_items)),
            "completed_targets": batch.get("completed", max(0, len(raw_items) - len(errors))),
            "failed_targets": batch.get("failed", len(errors)),
            "queued_targets": batch.get("queued", 0),
            "processing_targets": batch.get("processing", 0),
            "normalized_items": len(normalized),
        }
        if pages:
            coverage["history_pages"] = pages
        if payload.get("_pagination_interrupted_offset") is not None:
            coverage["next_offset"] = payload["_pagination_interrupted_offset"]
        billing = {
            "charged_credits": batch.get("charged_credits"),
            "charged_usd": batch.get("charged_usd"),
            "failed_items_cost_credits": 0,
        }
        if payload.get("_poll_interrupted"):
            billing["settlement_unknown"] = True
        elif batch_status in {"queued", "processing"} or batch.get("queued") or batch.get("processing"):
            billing["settlement_pending"] = True
        elif batch_id and (type(billing["charged_credits"]) not in (int, float)
                           or not math.isfinite(billing["charged_credits"]) or billing["charged_credits"] < 0):
            billing.update(settlement_unknown=True, charged_credits=None, charged_usd=None)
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

        if platform == "wechat" and isinstance(result.get("articles"), list):
            for row in result["articles"]:
                article = row.get("content") or {}
                url = row["url"]
                obj = dict(article, url=url, author_name=article.get("author"))
                item = self._normalize_post_dict(platform, obj)
                item.extra["article_products"] = {
                    "delivered": row.get("delivered", []), "failed": row.get("failed", []),
                    "charged_credits": row.get("charged_credits", 0),
                    "comment_count_returned": len(row.get("comments") or []),
                }
                if article.get("images"):
                    item.extra["image_urls"] = article["images"]
                if row.get("metrics"):
                    item.metrics = {k:v for k,v in row["metrics"].items() if type(v) is int}
                    item.missing_fields = []
                out.append(item)
                if row.get("comments"):
                    out.extend(self._normalize_result("comments", platform, url, row))
            return out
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
                stats = {**comm, **comm["stats"]} if isinstance(comm.get("stats"), dict) else comm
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
