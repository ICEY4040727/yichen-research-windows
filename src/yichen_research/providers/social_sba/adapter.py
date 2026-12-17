"""SocialBatchAPI adapter with live availability checks and resumable batches."""

from __future__ import annotations

import math
import os
import re
import time
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from ...core.interface import (
    TRANSCRIPT_BUDGET_HELP,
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
from ...core.products import requested_products
from ..social_free.catalog import (
    normalize_platform, parse_target_with_platform, to_sba_platform, paid_availability, paid_supported,
)
from ..social_free.http_utils import redact_secrets, sanitize_public_target
from .client import (SocialBatchClient, SocialBatchError, TransportFn, article_products,
                     order_sort, projected_fields, search_fields, search_mode, valid_cursor)
from . import search_contract
from .free_preview import preview_single_url
from .receipts import ReceiptStore, Unrecorded


def _audio_budget(action, options):
    amount = options.get("transcript_budget_credits")
    if amount is None:
        return {}
    if (action not in ("post", "posts") or options.get("include_transcript") is not True
            or type(amount) is not int or not 1 <= amount <= 10**10):
        raise SocialBatchError("Use a positive per-video budget with transcription only.", code="invalid_budget")
    return {"transcript_budget_credits": amount}


def _check_channels_targets(targets, rows):
    """Match the submitted share code, even when both quote echoes were truncated."""
    from ...gap_review import post_key
    for target, row in zip(targets, rows):
        if not isinstance(row, dict) or row.get("valid") is False:
            continue
        target = str(target)
        if not (target.startswith(("https://weixin.qq.com/sph/", "https://channels.weixin.qq.com/finder-preview/"))
                or (row.get("platform") == "wechat_channels" and row.get("unexpanded"))):
            continue
        identity = post_key("wechat_channels", target)
        if (not identity or row.get("platform") != "wechat_channels" or row.get("input") != target
                or post_key("wechat_channels", row.get("canonical")) != identity):
            raise SocialBatchError("The Channels share code changed in the quote.", code="invalid_quote")


def _equivalent_audio_params(q, params):
    """A purchase alias only. Keep the original quote, approval and POST hash intact."""
    if not params.get("include_transcript"):
        return None
    terms = q.raw.get("transcript_pricing") or {}
    if terms.get("paid_tier_max_minutes_per_item") is not None:
        return None
    rows = [r for r in q.items if "duplicate_of" not in r]
    caps = {r.get("max_credits_paid_tier") for r in rows}
    if len(caps) != 1:
        return None  # A mixed batch need not have a single equivalent per-video cap.
    cap = caps.pop()
    if type(cap) is not int or cap <= 0:
        return None
    if "transcript_budget_credits" not in params:
        return dict(params, transcript_budget_credits=cap)
    # Older journals contain just the omitted-budget identity. Check whether the
    # explicit allowance matches the server default on every distinct video.
    addons = terms.get("caption_addon_credits_by_platform")
    media = terms.get("stt_media_credits_by_platform")
    default = terms.get("default_transcription_credits")
    if (not isinstance(addons, dict) or not isinstance(media, dict)
            or type(default) is not int or params["transcript_budget_credits"] != cap):
        return None
    for row in rows:
        initial = row.get("estimated_credits")
        addon, fee = addons.get(row["platform"]), media.get(row["platform"])
        if (not all(type(v) is int and v >= 0 for v in (initial, addon, fee))
                or not fee <= addon <= initial or max(initial, initial - addon + fee + default) != cap):
            return None
    return {k: v for k, v in params.items() if k != "transcript_budget_credits"}


def _fixed_channels_post(q):
    # A Channels share code fixes the platform but cannot establish deduplication.
    # The full initial hold is payable. No cross-platform shortener qualifies.
    from ...gap_review import post_key
    rows = [i for i in q.items if i.get("unexpanded") is True]
    return (q.action == "post" and q.raw.get("estimate_is_minimum") is False
            and type(q.raw.get("unexpanded_links")) is int and len(rows) == q.raw["unexpanded_links"]
            and len(rows) > 0 and len(q.items) == q.valid_items
            and type(q.reserved_credits) is int and q.reserved_credits == q.estimated_credits > 0
            and all(i.get("platform") == "wechat_channels"
                    and post_key("wechat_channels", i.get("input"))
                    and post_key("wechat_channels", i["input"]) == post_key("wechat_channels", i.get("canonical"))
                    for i in rows))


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
        receipt_dir: Optional[Path] = None,
    ) -> None:
        self.client = SocialBatchClient(api_key=api_key, base_url=base_url, transport=transport)
        self._cached_caps: Optional[ProviderCapabilities] = None
        # Share the CLI journal by default, including across Python processes.
        if receipt_dir is None:
            receipt_dir = Path(os.environ.get("YICHEN_RESEARCH_STATE_DIR") or ".research-state")
        self.receipt_dir = Path(receipt_dir).absolute()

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
        self._check_filters(act, options)
        if act not in {"search", "post", "posts", "profile", "profiles", "comments"}:
            raise SocialBatchError("No paid quote for this product.", code="unsupported_filter")
        if act == "search":
            queries = _coerce_search_queries(targets, default_platform=options.get("platform"))
            mode = search_mode(options.get("search_type"))
            raw = self.client.quote("search", queries=queries, limit=options.get("limit"),
                                    **({"search_type": mode} if mode != "posts" else {}))
            search_contract.check_quote(raw, queries, mode, options.get("limit"))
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
                **_audio_budget(act, options),
                **({"products":options["products"]} if "products" in options else {}),
                limit=options.get("limit"),
            )
            if act in ("post", "posts"):
                _check_channels_targets(targets, raw.get("items") or [])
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
        _audio_budget(action, options)
        if action == "comments" and options.get("include_replies"):
            raise SocialBatchError("Paid comments have no reply-expansion option.", code="unsupported_filter")
        if action == "search":
            mode = search_mode(options.get("search_type"), options.get("sort"))
            if options.get("location") or options.get("region"):
                raise SocialBatchError("Paid search has no location or region filters.", status_code=400,
                                       code="unsupported_filter")
            if mode != "posts":
                if (options.get("board", "all") != "all" or options.get("within")
                        or options.get("feed_kind", "all") != "all"):
                    raise SocialBatchError("Paid search cannot honor these list filters.", code="unsupported_filter")
                limit = options.get("limit", 20)
                if type(limit) is not int or not 1 <= limit <= 50:
                    raise SocialBatchError("Choose an integer limit from 1 to 50.", code="invalid_limit")
        if action in {"profile", "profiles"} and options.get("feed_kind", "all") != "all":
            raise SocialBatchError("Paid profiles do not support feed filters.", code="unsupported_filter")
        if action in {"post", "posts"} and (options.get("expand_thread") or options.get("include_media")):
            raise SocialBatchError("Paid posts do not support direct media or thread expansion.", code="unsupported_filter")

    def checked_quote(self, action: str, targets: List[Any], params: Dict[str, Any]) -> QuoteResult:
        """Validate availability and a complete quote without submitting a job."""
        try:
            products = requested_products(action, params)
            typed = action == "search" and search_mode(params.get("search_type")) != "posts"
            live = paid_availability(self.client.status(), self.client.pricing() if typed else None)
            q = self.quote(action, targets, **params)
        except (SocialBatchError, KeyError, ValueError, TypeError, AttributeError) as exc:
            raise SocialBatchError("Preflight failed before submission. " + redact_secrets(exc),
                                   code="preflight_failed") from exc
        if (q.action != action or q.invalid_items or not q.valid_items or q.valid_items != len(targets)
                or q.total_items != len(targets) or len(q.items) != len(targets)
                or not all(isinstance(item, dict) and item.get("valid") is True for item in q.items)):
            raise SocialBatchError("Some targets could not be quoted. Check the quote before submitting.",
                                   code="invalid_quote", payload=q.to_public_dict())
        if action == "post" and q.raw.get("unexpanded_links"):
            if not self.client.guarded_orders or any(
                    row.get("unexpanded") and row.get("input") != target
                    for target, row in zip(targets, q.items)):
                raise SocialBatchError("Unable to bind the unexpanded link to this order.", code="budget_unknown")
        for item in q.items:
            if params.get("products") and (item.get("billing_unit") != "article"
                    or set(item.get("product_credits") or {}) != set(params["products"])):
                raise SocialBatchError("This server did not quote the requested WeChat products.", code="invalid_quote")
            # A WeChat article bundle prices comments/metrics on the actual post
            # or account endpoint. It does not call the standalone comment API.
            required = products
            if params.get("products"):
                if normalize_platform(item.get("platform")) != "wechat":
                    raise SocialBatchError("Article products require WeChat.", code="invalid_quote")
                required = ("account_posts",) if action == "profile" else ("post",)
            if not paid_supported(item.get("platform"), required, matrix=live):
                raise SocialBatchError(f"{item.get('platform')} {action} is unavailable.", code="action_unavailable")
            if typed:
                rate = live[normalize_platform(item["platform"])]["products"][required[0]]["rate"]
                search_contract.check_terms(item, rate, params.get("limit", 20))
        reserve = q.reserved_credits if q.reserved_credits is not None else 0
        if typed and not (sum(row["estimated_credits"] for row in q.items) == q.estimated_credits == reserve):
            raise SocialBatchError("The search quote totals differ from its rows.", code="invalid_quote")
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
            amount = _audio_budget("post", params).get("transcript_budget_credits")
            if terms.get("paid_billing_mode") == "metered":
                if amount is None and q.needs_transcript_budget():
                    raise SocialBatchError(TRANSCRIPT_BUDGET_HELP, code="transcript_budget_required")
                raise SocialBatchError("The server did not confirm capped billing.", code="budget_unknown")
            if minutes is None:
                # Current servers bind a monetary ceiling per item. An absent
                # legacy minute cap alone never authorizes an unlimited purchase.
                paid = q.raw.get("max_total_credits_paid_tier")
                per_item = [row.get("max_credits_paid_tier") for row in q.items
                            if "duplicate_of" not in row]
                if not (len(maxima) == 2 and type(rate) is int and rate > 0
                        and "paid_tier_max_minutes_per_item" in terms
                        and "transcript_budget_credits" in terms
                        and terms["transcript_budget_credits"] == amount
                        and type(terms["transcript_budget_credits"]) is type(amount)
                        and type(terms.get("default_transcription_credits")) is int
                        and terms["default_transcription_credits"] > 0
                        and all(type(v) is int and v >= ceiling for v in maxima)
                        and 0 < q.raw["max_total_credits_free_tier"] <= paid
                        and per_item and all(type(v) is int and v > 0 for v in per_item)
                        and sum(per_item) == paid
                        and (amount is None or max(per_item) <= amount)):
                    raise SocialBatchError("Cannot verify transcription spending limits.", code="budget_unknown")
                ceiling = paid
            else:
                if (amount is not None or not all(type(v) in (float, int) and v > 0 and math.isfinite(v)
                                                   for v in (minutes, rate))
                        or not all(type(v) in (float, int) and v >= 0 and math.isfinite(v) for v in maxima)):
                    raise SocialBatchError("Cannot bound speech-to-text cost.", code="budget_unknown")
                ceiling = max([ceiling + minutes * rate * q.valid_items] + maxima)
        elif q.raw.get("estimate_is_minimum") or (q.raw.get("unexpanded_links") and not _fixed_channels_post(q)):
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
            if ("include_posts" in options and type(options["include_posts"]) is not bool) or (
                "include_posts" not in options and options.get("history_only") is not True
                and not options.get("products") and not valid_cursor(options.get("cursor"))
            ):
                raise SocialBatchError("Choose include_posts=True or False before purchasing a profile.",
                                       code="scope_required")
            targets = _coerce_sba_profile_targets(targets, default_platform=options.get("platform"))
        return self._submit(act, targets, options)

    def _unconfirmed(self, action: str) -> ResearchEnvelope:
        return ResearchEnvelope(
            self.provider_id, self.domain, action, "failed",
            billing={"charged_credits": None, "charged_usd": None, "settlement_unknown": True},
            errors=[{"code": "submission_unconfirmed",
                     "message": "Submission unconfirmed. Check your account before retrying. "
                                "Use batch <id> for known work, or retry the exact request with --retry-unconfirmed after authorization."}],
        )

    def _receipts(self) -> Optional[ReceiptStore]:
        if self.receipt_dir is not None and self.client.has_api_key:
            return ReceiptStore(self.receipt_dir, self.client.api_key)
        return None

    @staticmethod
    def _submission_params(action: str, options: Dict[str, Any], *, legacy=False) -> Dict[str, Any]:
        # The pre-normalization representation is read-only, for finding old receipts.
        params: Dict[str, Any] = {
            "fields": options.get("fields") or None, "wait": bool(options.get("wait", True)),
            "timeout": int(options.get("timeout", 55)),
            "idempotency_key": options.get("idempotency_key"),
        }
        if options.get("products") is not None:
            if action not in ("post", "profile"):
                raise SocialBatchError("Article products require a post or profile.", code="unsupported_filter")
            params["products"] = options["products"] if legacy else article_products(options["products"])
        if not legacy:
            params["fields"] = projected_fields(options.get("fields"))
        if action == "post":
            params["include_transcript"] = bool(options.get("include_transcript"))
            params.update(_audio_budget(action, options))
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
                params["sort"] = (options.get("sort", "relevance" if action == "search" else "popular")
                                  if legacy else order_sort(action, options.get("sort")))
                if action == "search":
                    mode = search_mode(options.get("search_type"), params["sort"])
                    if mode != "posts":
                        params["search_type"] = mode
                        if not legacy:
                            params["fields"] = search_fields(params["fields"])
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
        # A different POST key must not bypass an unanswered mixed request.
        # The paid subset may change each time we try the free sources. Keep
        # reading receipts written with explicit caller keys by older releases.
        keyed = identity
        names = self.purchase_names(action, targets, options)
        identity = names[0]
        try:
            active = store.lookup(identity)
            if not active and keyed != identity:
                active = store.lookup(keyed)
        except (OSError, sqlite3.Error):
            raise SocialBatchError("Cannot check prior orders. Nothing sent.", code="receipt_unavailable") from None
        if not active or options.get("_identity_only"):
            return identity, None
        if not active[1]:
            if options.get("_retry"):
                return identity, None  # _submit must verify the exact body and key
            sent = store.dispatch(active[0], options.get("idempotency_key"))
            bid = (self.recover_dispatch(store, active[0], action, options.get("idempotency_key"))
                   if sent and sent["guarded"] else None)
            old_gap = options.get("_legacy_gap")
            if (not bid and old_gap and not sent and store.made(active[0], options.get("_approval"))):
                wire = _coerce_sba_profile_targets(targets) if action == "profile" else targets
                old_body = self.client.order_body(action, wire, dict(options, wait=False))
                bid = self.recover_dispatch(store, active[0], action, old_gap["key"], legacy_body=old_body, gap=old_gap)
            if not bid:
                return identity, self._unconfirmed(action)
            active = (active[0], bid)
        wait = bool(options.get("poll", options.get("wait", True)))
        env = self.fetch_batch(active[1], action_hint=action, wait=wait, match=options.get("_match_batch"),
                               **({"search_type": search_mode(options.get("search_type"))} if action == "search" else {}))
        if str(env.coverage.get("total_targets")) != str(len(targets)):
            env.coverage.setdefault("warnings", []).append("resumed_paid_batch")
            if env.status == "completed":
                env.status = "partial"
        return identity, env

    def recover_dispatch(self, store, operation, action, supplied=None, *, required_batch=None,
                         read_only=False, legacy_body=None, gap=None):
        """A lookup never submits work. Bind only proof from this exact key and request body."""
        sent = store.dispatch(operation, supplied)
        if not sent:
            # Pre-0.11 receipts can still be matched by the complete old REST
            # body, using their original key, never by naming an arbitrary batch.
            if not legacy_body or store.has_dispatch(operation):
                return None
            sent = dict(key=supplied or operation, body_hash=self.client.request_hash(action, legacy_body),
                        guarded=False, gap=gap)
        try:
            proof = self.client.lookup_order(sent["key"])
        except SocialBatchError:
            return None
        if proof is None:
            return None
        batch = proof.get("batch_id")
        if (not isinstance(batch, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", batch)
                or proof.get("action") != action or proof.get("request_hash") != sent["body_hash"]
                or (sent["guarded"] and proof.get("durable") is not True)
                or (required_batch and batch != required_batch)):
            raise SocialBatchError("The server receipt does not match this submission.", code="receipt_conflict")
        if not read_only:
            store.acknowledge(operation, batch, sent["gap"])
        return batch

    def _submit(self, action: str, targets: List[Any], options: Dict[str, Any]) -> ResearchEnvelope:
        started = options.get("_started", time.time())
        params = self._submission_params(action, options)
        prior = self._submission_params(action, options, legacy=True)
        poll = bool(options.get("poll", params["wait"]))
        if not self.client.has_api_key:
            raise SocialBatchError("Missing SocialBatchAPI key.", code="missing_api_key", status_code=401)
        store = self._receipts()
        if store is None:
            raise SocialBatchError("A persistent receipt directory is required.", code="receipt_unavailable")
        retry = options.get("_retry")
        close = options.get("_close")
        gap = options.get("_gap")
        limit = options["max_credits"]
        canonical = None

        def reserve(**kwargs):
            try:
                return store.reserve(action, targets, params, original=options.get("_auto_receipt"), gap=gap,
                                     prior=prior if prior != params else None,
                                     issued=options.get("_issued"), approval=options.get("_approval"),
                                     canonical=canonical, started=started, **kwargs)
            except Unrecorded as exc:
                raise SocialBatchError(str(exc), code=exc.code) from None
            except (OSError, sqlite3.Error):
                raise SocialBatchError("Cannot record the order locally. Nothing sent.",
                                       code="receipt_unavailable") from None

        def read(known):
            found = self.fetch_batch(known, action_hint=action, wait=poll, match=options.get("_match_batch"),
                                     **({"search_type": params.get("search_type", "posts")} if action == "search" else {}))
            if any(e.get("code") == "supplement_target_mismatch" for e in found.errors):
                try:
                    store.forget(known, store.names(action, targets, params, (gap or {}).get("expected")))
                except (OSError, sqlite3.Error):
                    pass
            return found

        sent = None
        # No hold during the quote. Recheck and reserve atomically *after* the last network call.
        operation, known, _ = reserve(inspect_only=True)
        if known:
            return read(known)
        if operation:
            sent = store.dispatch(operation, params.get("idempotency_key"))
            if close:
                if (not sent or not sent["guarded"]
                        or (gap and (not store.made(operation, options.get("_approval")) or sent["gap"] != gap))
                        or (not gap and sent["gap"])):
                    raise SocialBatchError("Cannot verify the original guarded submission.", code="reconcile_required")
                reply = self.client.close_unsubmitted(sent["key"], sent["body_hash"])
                if (reply.get("closed") is True and reply.get("request_hash") == sent["body_hash"]
                        and not reply.get("batch_id")):
                    store.resolve(operation=operation)
                    return ResearchEnvelope(self.provider_id, self.domain, action, "failed",
                                            errors=[{"code": "closed_unsubmitted",
                                                     "message": "Sealed without an order. Obtain a fresh approval."}],
                                            billing={"new_charged_credits": 0, "charged_credits": 0})
                if reply.get("closed") is not False:
                    return self._unconfirmed(action)
            if sent and sent["guarded"]:
                known = self.recover_dispatch(store, operation, action, params.get("idempotency_key"))
                if known:
                    return read(known)
            if not sent and not gap and not store.has_dispatch(operation):
                key = params.get("idempotency_key") or operation
                legacy = self.client.order_body(action, targets, params)
                known = self.recover_dispatch(store, operation, action, key, legacy_body=legacy)
                if known:
                    return read(known)
            if not retry or not sent:
                return self._unconfirmed(action)
        if close or (retry and not sent):
            raise SocialBatchError("No matching unanswered submission. Nothing sent.", code="retry_not_found")

        body = self.client.order_body(action, targets, params)
        q = self.checked_quote(action, targets, params)
        if not gap and q.items and all(isinstance(row.get("canonical"), str) and row["canonical"].strip()
                                       and row.get("platform") for row in q.items):
            from ...gap_review import digest as gap_digest
            canonical = gap_digest(sorted((normalize_platform(row["platform"]), row["canonical"]) for row in q.items))
        ceiling = self.quote_ceiling(q, params)
        if ceiling > limit:
            raise SocialBatchError(f"Conservative ceiling {ceiling} exceeds budget {limit}.",
                                   code="budget_exceeded")
        if options.get("_review_quote"):
            options["_review_quote"](q, ceiling)
        # Only explicitly versioned servers can enforce extra holds (speech, duplicate
        # promotion). The current fixed-price API atomically limits initial reservations.
        guarded = sent["guarded"] if sent else self.client.guarded_orders
        if options.get("_guarded") and not guarded:
            raise SocialBatchError("The server no longer supports this approval.", code="order_safety_required")
        if guarded:
            body.update(order_safety=1, max_credits=limit)
        else:
            if (body.get("include_transcript") or q.raw.get("unexpanded_links") or q.raw.get("duplicate_items")
                    or any("duplicate_of" in row for row in q.items)):
                raise SocialBatchError("This order requires server settlement limits. Nothing sent.",
                                       code="order_safety_required")
            body["max_new_hold_credits"] = limit

        digest = self.client.request_hash(action, body)
        binding = search_contract.binding(targets, params) if action == "search" else None
        key = params.get("idempotency_key")
        if sent:
            # An explicit retry may never promote an unrelated request or switch protocols.
            if (digest != sent["body_hash"] or (key and key != sent["key"])
                    or (gap and (not store.made(operation, options.get("_approval")) or sent["gap"] != gap))
                    or (not sent["guarded"] and not 0 <= time.time() - sent["created"] < 86400)):
                return self._unconfirmed(action)
            key = sent["key"]
        else:
            operation, known, created = reserve(
                dispatch={"body_hash": digest, "guarded": "order_safety" in body, "search": binding},
                equivalent=_equivalent_audio_params(q, params),
            )
            if known:
                return read(known)
            if not created:
                return self._unconfirmed(action)
            key = key or operation

        try:
            status_code, payload = self.client._submit_order(action, body, key)
        except SocialBatchError as exc:
            if not sent and exc.status_code and ((400 <= exc.status_code < 500 and exc.status_code not in {408, 409})
                                                  or (exc.status_code == 409 and exc.code in {"quote_changed","idempotency_closed"})):
                store.resolve(operation=operation)
                raise
            return self._unconfirmed(action)

        replayed = payload.pop("_idempotent_replayed", False)
        bid = _extract_batch_id(payload)
        if not (bid or "").strip():
            return self._unconfirmed(action)
        if status_code == 202 and payload.get("items") is None:
            payload["items"] = []
        saved = True
        try:
            store.acknowledge(operation, bid, options.get("_gap"))
        except (OSError, sqlite3.Error):
            saved = False
        if not isinstance(payload.get("batch", {}), dict) or not isinstance(payload.get("items", []), list):
            payload = {"batch_id": bid, "_poll_interrupted": "Invalid response after submission."}
        result = self._read_result(action, payload, status_code, poll, options, store if saved else None, operation,
                                   binding=binding)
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
        offset: int = 0, binding=None,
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
        if binding or action == "search":
            action = "search"
        else:
            action = str(batch.get("action") or action)
        action = {"posts": "post", "profiles": "profile", "comment": "comments"}.get(action, action)
        env = self._to_envelope(action, payload, status_code=status_code, binding=binding, offset=offset,
                                expected_mode=options.get("search_type"))
        match = options.get("_match_batch")
        if match:
            env.coverage.pop("history_pages", None)
            expected_scope = getattr(match, "scope", None)
            scope = batch.get("scope")
            wrong_scope = (expected_scope is not None and "scope" in batch and (
                not isinstance(scope, dict) or scope.keys() != expected_scope.keys()
                or any(type(scope[k]) is not type(v) or scope[k] != v for k, v in expected_scope.items())))
            if not wrong_scope and (env.billing.get("settlement_pending") or payload.get("_poll_interrupted")
                    or payload.get("_pagination_interrupted_offset") is not None):
                # Partial pages cannot establish the identity of every approved input, for or against.
                env.items = []
                env.coverage["normalized_items"] = 0
                return env
            if wrong_scope or not match(payload, bid):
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
                    offset: int = 0, wait: bool = False, match=None, search_type=None) -> ResearchEnvelope:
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
                        and _match_batch(action_hint, len(info["inputs"]), info["expected"], data, bid, scope=info.get("scope")))
            match.scope = getattr(original, "scope", None) or info.get("scope")
        if match and _extract_batch_id(payload) not in (None, "", batch_id):
            raise SocialBatchError("Batch ID mismatch.", code="supplement_target_mismatch")
        try:
            binding = store.search_binding(batch_id) if store else None
        except Unrecorded as exc:
            raise SocialBatchError(str(exc), code=exc.code) from None
        payload["batch_id"] = batch_id
        options = {"_match_batch": match, "search_type": search_type}
        result = self._read_result(action_hint, payload, 200, wait, options, store, offset=offset, binding=binding)
        if saved and not any(e.get("code") == "supplement_target_mismatch" for e in result.errors):
            result.coverage.update(supplement_plan=info["plan"], supplement_inputs=info["inputs"])
        result.billing.update(batch_lookup=True, new_charged_credits=0, new_charged_usd=0)
        return result

    def _to_envelope(self, action: str, payload: Dict[str, Any], status_code: int, *,
                     binding=None, offset=0, expected_mode=None) -> ResearchEnvelope:
        from ...core.delivery import confirmed_empty_comments
        from ...core.provenance import nested_limits

        batch = payload.get("batch") or {}
        envelope_limits = nested_limits([batch, {k: v for k, v in payload.items() if k not in ("batch", "items", "result")}])
        batch_id = _extract_batch_id(payload)
        raw_items = payload.get("items") or []
        if not raw_items and isinstance(payload.get("result"), dict):
            raw_items = [payload]

        normalized: List[NormalizedItem] = []
        errors: List[Dict[str, Any]] = []

        pages = []
        # Capture the job boundaries before flattening and preserve jobs with
        # no records. Positions refer to this response, never to a guessed URL.
        jobs = []
        scope = batch.get("scope")
        mode = None
        if action == "search":
            mode = search_contract.batch_mode(batch, raw_items, binding, offset)
            if (not mode or batch.get("action", "search") != "search" or batch.get("id", batch_id) != batch_id
                    or (expected_mode and mode != search_mode(expected_mode))):
                return ResearchEnvelope(
                    self.provider_id, self.domain, action, "failed", batch_id=batch_id,
                    billing={"settlement_unknown": True},
                    errors=[{"code": "search_scope_mismatch",
                             "message": "Search batch differs from its requested type, limit or targets. Check the original order."}],
                )
        pending_platforms = set()
        for position, entry in enumerate(raw_items, 1):
            if not isinstance(entry, dict):
                continue
            item_status = str(entry.get("status") or "completed").lower()
            platform = normalize_platform(str(entry.get("platform") or "unknown").lower()) or "unknown"
            target = entry.get("target") or entry.get("url")
            job = dict(platform=platform, start=len(normalized), stop=len(normalized), state="completed")
            original = target or entry.get("query") or entry.get("input")
            job["_target"] = original if isinstance(original, str) else ""
            if mode:
                job["search_type"] = mode
                if mode != "posts":
                    job.update(search_contract.terms(entry))
            jobs.append(job)
            if item_status in {"failed", "cancelled", "canceled"} or entry.get("error") or entry.get("error_code"):
                job["state"] = "failed"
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
                job["state"] = "pending"
                job["processing"] = item_status == "processing"
                pending_platforms.add(platform)
                continue
            if isinstance(result, dict):
                if (result.get("platform") and
                        normalize_platform(str(result["platform"])) != platform):
                    job["state"] = "failed"
                    errors.append({"platform": platform, "code": "result_platform_mismatch",
                                   "message": "The returned platform did not match the job."})
                    continue
                if action == "comments" and confirmed_empty_comments(result):
                    job["state"] = "empty"
                    continue
                if (mode and mode != "posts" and result.get("items") == [] and result.get("count") == 0
                        and result.get("billable_units") == 0 and entry.get("charged_credits") == 0):
                    job["state"] = "empty"
                    continue
                if platform == "wechat":
                    fields = (scope.get("products") if isinstance(scope, dict) else None) or result.get("products")
                    if isinstance(fields, list) and all(k in ("content", "metrics", "comments") for k in fields):
                        job["article_fields"] = fields
            try:
                if mode and isinstance(result, dict) and "search_type" not in result:
                    result = dict(result, search_type=mode)
                records = self._normalize_result(action, platform, target, result) if isinstance(result, dict) else []
                # A normalized list can lose the correspondence to individual wire rows.
                # Keep the strictest usage limit within the job, never across unrelated jobs.
                limits = {**envelope_limits, **nested_limits(entry)}
                for item in records:
                    item.extra.update(limits)
                records = [item for item in records if (
                    item.title or item.text or item.transcript or item.author_name or item.author_handle
                    or item.item_id or item.extra.get("article_products") or any(v is not None for v in item.metrics.values())
                )]
            except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
                records = []
            if any(i.platform != platform for i in records):
                job["state"] = "failed"
                errors.append({"platform": platform, "code": "result_platform_mismatch",
                               "message": "The returned platform did not match the job."})
                continue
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
                job["stop"] = len(normalized)
            else:
                if mode and mode != "posts":
                    job["state"] = "failed"
                errors.append({"platform": platform, "code": "empty_result",
                               "message": "Finished job returned no usable records."})

        has_results = bool(normalized) or any(j["state"] == "empty" for j in jobs)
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
        elif batch_status == "completed" and not has_results and not errors:
            batch_status = "failed"
            errors.append({"code": "empty_result", "message": "Batch finished without usable records in this range."})
        elif errors and has_results and batch_status == "completed":
            batch_status = "partial"
        elif errors and not has_results and batch_status not in {"queued", "processing"}:
            batch_status = "failed"

        coverage: Dict[str, Any] = {
            "total_targets": batch.get("total", len(raw_items)),
            "completed_targets": batch.get("completed", sum(j["state"] == "empty" or j["stop"] > j["start"] for j in jobs)),
            "failed_targets": batch.get("failed", sum(j["state"] == "failed" for j in jobs)),
            "queued_targets": batch.get("queued", sum(j.get("processing") is False for j in jobs)),
            "processing_targets": batch.get("processing", sum(j.get("processing") is True for j in jobs)),
            "normalized_items": len(normalized),
        }
        if jobs:
            coverage["_jobs"] = jobs
        if mode:
            coverage["_batch_products"] = requested_products("search", {"search_type": mode})
        elif isinstance(scope, dict):
            # Never echo a raw scope (including cursors or any future fields).
            keys = ("include_posts", "include_transcript", "history_only")
            fields = scope.get("products", [])
            if (all(type(scope[k]) is bool for k in keys if k in scope)
                    and isinstance(fields, list) and all(k in ("content", "comments", "metrics") for k in fields)
                    and (action != "post" or "include_transcript" in scope or fields)
                    and (action != "profile" or "include_posts" in scope or fields or scope.get("history_only"))):
                coverage["_batch_products"] = requested_products(action, scope)
        if pending_platforms:
            coverage["pending_platforms"] = sorted(pending_platforms)
        if pages:
            coverage["history_pages"] = pages
        if payload.get("_pagination_interrupted_offset") is not None:
            coverage["next_offset"] = payload["_pagination_interrupted_offset"]
        billing = {
            "charged_credits": batch.get("charged_credits"),
            "charged_usd": batch.get("charged_usd"),
            "failed_items_cost_credits": 0,
        }
        if mode and mode != "posts":
            billing["search_type"] = mode
            billing["search_receipts"] = [
                search_contract.receipt(entry, job, mode, index)
                for index, (entry, job) in enumerate(zip(raw_items, jobs), offset + 1)
            ]
        if payload.get("_poll_interrupted"):
            billing["settlement_unknown"] = True
        elif pending_platforms or batch_status in {"queued", "processing"} or batch.get("queued") or batch.get("processing"):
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

    @classmethod
    def _normalize_result(
        cls,
        action: str,
        platform: str,
        target: Any,
        result: Dict[str, Any],
    ) -> List[NormalizedItem]:
        out: List[NormalizedItem] = []

        if action == "search":
            mode = result.get("search_type", "posts")
            hits = result.get("items", result.get("results")) or []
            for hit in hits:
                if not isinstance(hit, dict):
                    continue
                if mode == "accounts":
                    if not search_contract.account_row(hit):
                        continue
                    item, = cls._normalize_result("profile", platform, None, {"profile": hit})
                    estimated = hit.get("stats_estimated")
                    if isinstance(estimated, list):
                        item.approx_metrics.update({k: True for k, v in item.metrics.items()
                                                    if v is not None and k in estimated})
                elif mode in ("trending", "collection"):
                    topic = mode == "trending" and platform in search_contract.TOPIC_BOARDS
                    item = cls._normalize_post_dict(platform, dict(hit, stats=hit.get("stats") or {}))
                    if not (item.title or item.text) or (not topic and not item.item_id):
                        continue
                    if topic:
                        item.item_type = "hot_topic"
                        item.author_id = item.author_handle = item.author_name = None
                    if type(hit.get("position")) is int and hit["position"] > 0:
                        item.extra["position"] = hit["position"]
                    if mode == "collection":
                        item.extra["_collection_member"] = True
                    else:
                        for key in ("rank", "hot_value", "volume", "video_count", "post_count"):
                            if type(hit.get(key)) is int and hit[key] >= 0:
                                item.extra["hot_rank" if key == "rank" else key] = hit[key]
                elif mode == "posts":
                    item = cls._normalize_post_dict(platform, hit)
                    item.item_type = "search_hit"
                else:
                    continue
                if mode != "posts":
                    item.extra["search_type"] = mode
                out.append(item)
            return out

        if platform == "wechat" and isinstance(result.get("articles"), list):
            for row in result["articles"]:
                article = row.get("content") or {}
                url = row["url"]
                # Directory metadata belongs to the account list even when
                # only metrics or comments were bought for each article.
                obj = dict(article, url=url, title=article.get("title") or row.get("title"),
                           author_name=article.get("author") or row.get("author"),
                           published_at=article.get("published_at") or row.get("published_at"))
                item = cls._normalize_post_dict(platform, obj)
                item.extra["article_products"] = {
                    "delivered": row.get("delivered", []), "failed": row.get("failed", []),
                    "charged_credits": row.get("charged_credits", 0),
                    "comment_count_returned": (len(row["comments"]) if isinstance(row.get("comments"), list)
                                               else None),
                }
                if article.get("images"):
                    item.extra["image_urls"] = article["images"]
                if row.get("metrics"):
                    item.metrics = {k:v for k,v in row["metrics"].items() if type(v) is int}
                    item.missing_fields = []
                out.append(item)
                if row.get("comments"):
                    out.extend(cls._normalize_result("comments", platform, url, row))
            return out
        if action == "post":
            out.append(cls._normalize_post_dict(platform, result, fallback_url=str(target or "")))
            return out

        if action == "profile":
            prof = result.get("profile") if isinstance(result.get("profile"), dict) else result
            stats = prof.get("stats") if isinstance(prof.get("stats"), dict) else prof
            metrics, approx, missing = extract_metrics(stats)
            out.append(
                NormalizedItem(
                    source_domain=cls.domain,
                    provider_id=cls.provider_id,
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
                    out.append(cls._normalize_post_dict(platform, post_obj))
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
                        source_domain=cls.domain,
                        provider_id=cls.provider_id,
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

        return out

    @classmethod
    def _normalize_post_dict(
        cls,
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
            source_domain=cls.domain,
            provider_id=cls.provider_id,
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
    default = to_sba_platform(default_platform)
    for raw in queries:
        if isinstance(raw, dict):
            if "search_type" in raw:
                raise ValueError("Use one top-level search_type for the whole request.")
            plat = to_sba_platform(str(raw.get("platform") or default_platform or ""))
            q = str(raw.get("query") or raw.get("keyword") or "").strip()
        elif isinstance(raw, str):
            text = raw.strip()
            if default:
                platform, q = parse_target_with_platform(text, default)
                plat = to_sba_platform(platform)
            elif ":" in text:
                plat_raw, q = text.split(":", 1)
                plat, q = to_sba_platform(plat_raw), q.strip()
            else:
                raise ValueError(
                    f"Search query string must be 'platform:keyword' or supply --platform: {raw!r}"
                )
        else:
            raise ValueError(f"Unsupported search query entry: {raw!r}")
        if not plat or not q or (default and plat != default):
            raise ValueError("Supply an unambiguous platform and query.")
        out.append({"platform": plat, "query": q})
    return out
