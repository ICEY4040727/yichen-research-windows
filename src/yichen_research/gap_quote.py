"""Gap-only public quotes and explicitly budgeted supplements. No lookup during free review."""
from __future__ import annotations

from decimal import Decimal
import math
import re
import time

from .gap_review import PRICING, Review, digest, post_key
from .providers.social_free.catalog import normalize_platform
from .providers.social_sba.adapter import SocialBatchProvider, _coerce_sba_profile_targets, _coerce_search_queries
from .providers.social_sba.client import DEFAULT_BASE_URL, SocialBatchError

QUOTE_TTL = 900


def validate_flags(args):
    if not any(getattr(args, k, None) is not None for k in ("review_gaps", "quote_gaps", "fill_gaps")):
        return
    if args.state_file or args.stream or args.idempotency_key or args.base_url:
        raise ValueError("Gap checks require the standard endpoint, no custom replay key and no cursor.")
    if args.review_gaps:
        if args.tier not in ("free", "auto") or args.max_credits is not None:
            raise ValueError("Review only with free or unbudgeted auto. Never combine review and spending.")
        if getattr(args, "plan", False) or getattr(args, "candidates", None) is not None:
            raise ValueError("Review the original public request, not a plan or imported evidence.")
        return
    if args.tier not in ("auto", "sba") or args.provider not in ("social", "social_tiered", "social_sba"):
        raise ValueError("Request a separate SocialBatchAPI quote or supplement outside the free or private tier.")
    if args.command == "profiles":
        _account_scope(args, lookup=getattr(args, "recover_batch", None) is not None)
    else:
        _default_delivery(args)
    if args.quote_gaps is not None and args.max_credits is not None:
        raise ValueError("Use a separate, unbudgeted gap quote before an approved supplement.")
    if args.fill_gaps is not None and (args.max_credits is None or args.max_credits <= 0):
        raise SocialBatchError("An approved positive --max-credits is required.", code="budget_required")


def _account_scope(args, *, lookup: bool) -> None:
    """Checked by the command line and again by the quote and the purchase themselves."""
    # An empty value is still an option the caller asked for. Never drop one silently.
    if getattr(args, "history_only", False) or any(getattr(args, k, None) is not None for k in ("products", "cursor")):
        raise ValueError("A supplement covers account details with or without posts. "
                         "Plan article history or article products instead.")
    # A lookup of an earlier batch never buys anything, so it may keep its original flags.
    if not (getattr(args, "no_posts", False) or getattr(args, "with_posts", False)) and not lookup:
        raise ValueError("Choose --no-posts for account details only or --with-posts for details plus posts, "
                         "then review again. For titles only, plan the task.")


def _default_delivery(args) -> None:
    """A supplement buys what the reviewed command reads by default. Checked like the account scope."""
    # The review and its plan know nothing of an option that selects another paid product. Dropped
    # without a word, the default content would be quoted and bought in its place.
    if any(getattr(args, k, None) is not None for k in ("products", "cursor")) or getattr(args, "history_only", False):
        raise ValueError("A supplement covers the default content of each input. Plan article products instead.")


def _terms(review, positions, targets, quote, ceiling, *, guarded=False):
    """Bind the exact wire inputs, server-resolved identities, limits and price to one quote."""
    raw = quote.raw
    def require(condition):
        if not condition:
            raise SocialBatchError("Incomplete or mismatched quote. Check inputs and prices.", code="invalid_quote")

    def amount(value):
        require(type(value) in (int, float) and 0 <= value <= 2**53 and math.isfinite(value))
        return Decimal(str(value))

    require(raw.get("action") == review.action)
    if review.action == "search":
        require(raw.get("search_type", "posts") == review.params.get("search_type", "posts"))
    budget = review.params.get("transcript_budget_credits")
    if budget is not None:
        terms = raw.get("transcript_pricing")
        require(isinstance(terms, dict) and type(terms.get("transcript_budget_credits")) is int
                and terms["transcript_budget_credits"] == budget)
    for name, expected in (("total_items", len(positions)), ("valid_items", len(positions)),
                           ("invalid_items", 0), ("duplicate_items", 0)):
        require(type(raw.get(name)) is int and raw[name] == expected)
    estimate = amount(quote.estimated_credits)
    reserve = amount(quote.reserved_credits)
    require(amount(ceiling) >= reserve >= estimate)
    require(type(raw.get("estimate_is_minimum")) is bool)
    require(len(quote.items) == len(positions) == len(targets))
    unexpanded = 0
    channels_audio = False
    limit = review.params.get("limit") if review.params.get("include_posts", True) else None
    if limit is not None:
        require(type(raw.get("requested_limit")) is int and raw["requested_limit"] == limit)
    expected = _coerce_sba_profile_targets(targets) if review.action == "profile" else targets
    identities, subtotal = [], Decimal(0)
    for n, target, row in zip(positions, expected, quote.items):
        p = review.keys[n - 1][0]
        wire_input = review.keys[n - 1][1] if review.action == "search" else target
        require(isinstance(row.get("platform"), str) and normalize_platform(row["platform"]) == p)
        require(row.get("input") == wire_input and "duplicate_of" not in row and not row.get("unresolved"))
        channels = p == "wechat_channels" and review.action == "post"
        if row.get("unexpanded") is not None:
            require(type(row["unexpanded"]) is bool)
        if row.get("unexpanded"):
            require(channels)
            unexpanded += 1
        canonical = row.get("canonical", wire_input)
        require(isinstance(canonical, str) and canonical.strip())
        if channels:
            # The submitted URL must be echoed verbatim. Only the canonical URL may
            # change from finder-preview to the same-code sph link (checked below).
            require(guarded is True and row["platform"] == p and row.get("canonical")
                    and wire_input == review.wire_value(*review.keys[n - 1])
                    and row.get("valid") is True
                    and amount(raw.get("estimated_total_credits")) == estimate
                    and amount(raw.get("reserved_total_credits")) == reserve == estimate > 0)
            if review.params.get("include_transcript"):
                channels_audio = True
                require(amount(raw.get("max_total_credits_paid_tier")) == amount(ceiling)
                        and reserve <= amount(raw.get("max_total_credits_free_tier")) <= amount(ceiling))
            else:
                require(raw["estimate_is_minimum"] is False and amount(ceiling) == reserve)
        if review.action in {"comments", "post"}:
            original = post_key(p, wire_input)
            require(original and post_key(p, canonical) == original)
        elif review.action == "search":
            mode = review.params.get("search_type", "posts")
            require(canonical == wire_input and row.get("search_type", mode) == mode)
        identities.append((p, canonical))
        if limit is not None:
            effective = row.get("effective_limit")
            require(type(effective) is int and 0 < effective <= limit)
            if "effective_limit" in raw:
                require(type(raw["effective_limit"]) is int and raw["effective_limit"] == effective)
        subtotal += amount(row.get("estimated_credits"))
    require(type(raw.get("unexpanded_links")) is int and raw["unexpanded_links"] == unexpanded)
    if channels_audio or budget is not None:
        maxima = [amount(row.get("max_credits_paid_tier")) for row in quote.items]
        require(sum(maxima) == amount(ceiling) == amount(raw.get("max_total_credits_paid_tier"))
                and all(amount(row.get("estimated_credits")) <= cap for row, cap in zip(quote.items, maxima))
                and (budget is None or max(maxima) <= budget))
    require(subtotal == estimate and len(set(identities)) == len(positions))
    return digest([raw, ceiling]), digest(sorted(identities))


def _match_batch(action, count, expected, payload, batch_id, *, scope=None, require_scope=False):
    batch = payload.get("batch") or {}
    rows = payload.get("items") or []
    if scope is not None:
        actual = batch.get("scope")
        if "scope" in batch:
            # The server includes only normalized, relevant fields. Unknown extras
            # (article products, history, cursor, account search) change the purchase.
            if (not isinstance(actual, dict) or actual.keys() != scope.keys()
                    or any(type(actual[k]) is not type(v) or actual[k] != v for k, v in scope.items())):
                return False
        elif require_scope:
            return False
    if (batch.get("action") != action or batch.get("id", batch_id) != batch_id
            or payload.get("batch_id", batch_id) != batch_id
            or type(batch.get("total")) is not int or batch["total"] != count or len(rows) != count):
        return False
    identities = []
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("platform"), str)
                or not isinstance(row.get("target"), str)):
            return False
        platform, target = normalize_platform(row["platform"]), row["target"]
        result = row.get("result")
        if action == "search" and scope is not None:
            mode = scope.get("search_type", "posts")
            if row.get("search_type", mode) != mode or (isinstance(result, dict) and (
                    result.get("search_type", mode) != mode or result.get("query", target) != target)):
                return False
        if isinstance(result, dict) and action in {"post", "comments"}:
            entries = [result] if action == "post" else (result.get("items") or result.get("comments") or [])
            if not isinstance(entries, list):
                return False
            for entry in entries:
                if not isinstance(entry, dict):
                    return False
                url = entry.get("url") or entry.get("canonical_url")
                # A comment permalink can identify the reply itself on threaded networks.
                if url and (action == "post" or platform in {"tiktok", "douyin", "youtube", "bilibili"}):
                    if post_key(platform, url) != post_key(platform, target):
                        return False
        identities.append((platform, target))
    return digest(sorted(identities)) == expected


def _check_time(issued):
    if not 0 <= time.time() - issued <= QUOTE_TTL:
        raise SocialBatchError("The quote expired. Obtain a fresh quote before approval.", code="quote_expired")


def quote_gaps(args):
    review = Review(args)
    if review.action == "profile":
        _account_scope(args, lookup=False)
    else:
        _default_delivery(args)
    plan = args.quote_gaps
    if "~" in plan:
        raise ValueError("Use the original plan with --inputs.")
    if getattr(args, "inputs", None) is not None:
        if "-" in args.inputs:
            raise ValueError("Use comma-separated input numbers.")
        plan += "~" + args.inputs.replace(",", "-")
    plan = review.bind_quote(plan)
    positions, targets = review.selected(plan)
    # No ambient key, account lookup, .env or endpoint override even when a key exists.
    provider = SocialBatchProvider(api_key="", base_url=DEFAULT_BASE_URL)
    quote = provider.checked_quote(review.action, targets, review.params)
    if (review.params.get("include_transcript") and "transcript_budget_credits" not in review.params
            and quote.needs_transcript_budget()):
        # No confirmation, retry, order or artificial ceiling for an open-ended quote.
        info = quote.to_public_dict()
        return dict(status=info["status"], action=review.action, requested_products=review.products,
                    supplement_inputs=positions, quote=info, submitted=False, charged_credits=0,
                    required_field=info["required_field"], next_step=info["next_step"],
                    pricing=PRICING)
    ceiling = provider.quote_ceiling(quote, review.params)
    terms, expected = _terms(review, positions, targets, quote, ceiling, guarded=provider.client.guarded_orders)
    issued = int(time.time())
    binding = digest((["guarded"] if provider.client.guarded_orders else []) + [plan, issued, terms, expected])
    code = f"{plan}.{issued}.{terms}.{expected}.{binding}"
    bonus = quote.raw.get("signup_bonus_credits")
    out = dict(action=review.action, requested_products=review.products, supplement_inputs=positions, quote=quote.to_public_dict(),
               ceiling_credits=ceiling, submitted=False, charged_credits=0,
               confirmation=code, expires_at_unix=issued + QUOTE_TTL, pricing=PRICING,
               notice="本次仅询价，未扣积分。试用额度按符合条件的新账号计算，不能据此判断当前账户余额。"
                      "确认范围与最高积分后才可提交。按量补查不保证有结果。")
    if type(bonus) is int and bonus >= 0:
        out["signup_bonus_credits"] = bonus
        out["ceiling_within_signup_bonus"] = ceiling <= bonus
        if ceiling > bonus:
            out["notice"] += "本次保守上限超过新户试用积分。仅接受试用时请停在报价。"
    out["estimates"] = [dict(input=n, estimated_credits=row["estimated_credits"],
                             effective_limit=row.get("effective_limit")) for n, row in zip(positions, quote.items)]
    if review.action == "profile":
        out["scope"] = "account_and_posts" if review.params["include_posts"] else "account_only"
    return out


def fill_gaps(args, provider):
    review = Review(args)
    parts = args.fill_gaps.rsplit(".", 4)
    if len(parts) != 5 or not re.fullmatch(r"[0-9]{10}", parts[1]):
        raise ValueError("Supply the confirmation from the reviewed quote.")
    plan, stamp, terms, expected, binding = parts
    issued = int(stamp)
    guarded = digest(["guarded", plan, issued, terms, expected]) == binding
    if (not all(re.fullmatch("[0-9a-f]{32}", x) for x in (terms, expected))
            or (not guarded and digest([plan, issued, terms, expected]) != binding)):
        raise ValueError("Invalid quote confirmation.")
    recovery = getattr(args, "recover_batch", None)
    if review.action == "profile":
        _account_scope(args, lookup=recovery is not None)
    else:
        _default_delivery(args)
    positions, targets = review.selected(plan, lookup=recovery is not None)
    if not guarded and review.action == "post" and any(review.keys[n - 1][0] == "wechat_channels" for n in positions):
        raise ValueError("Channels shares require a guarded quote.")
    if not provider.client.has_api_key:
        raise SocialBatchError("Configure the authorized SocialBatchAPI account to submit.",
                               code="missing_api_key")
    if provider.client.base_url != DEFAULT_BASE_URL:
        raise SocialBatchError("Use the official SocialBatchAPI endpoint.", code="untrusted_base_url")

    def check(quote, ceiling):
        _check_time(issued)
        if _terms(review, positions, targets, quote, ceiling,
                  guarded=guarded and provider.client.guarded_orders) != (terms, expected):
            raise SocialBatchError("The estimate or terms changed. Request a new quote and confirmation.",
                                   code="quote_changed")

    # Tie replays to this approval. Also retain the ordinary unkeyed fingerprint while pending,
    # so a re-quote of the same missing subset cannot create a second unresolved batch.
    action = review.action
    scope = dict(review.params)
    # Scope echoes normalized content options. The per-video authorization stays
    # in the selector, quote, receipt fingerprint and dispatched body instead.
    scope.pop("transcript_budget_credits", None)
    if action == "search":
        scope.setdefault("sort", "relevance")
    if action == "profile" and not scope["include_posts"]:
        scope.pop("limit", None)

    def match(payload, batch_id):
        trusted = store and names and store.recorded(batch_id, names)
        return _match_batch(action, len(targets), expected, payload, batch_id, scope=scope,
                            require_scope=not trusted)

    match.scope = scope
    base = plan.split("~")[0].split("!")[0]
    # The key of the order, and what ties this plan to its batch for good. It comes from the confirmation
    # alone, never from local records: the same confirmation sends the same order from any directory.
    replay = ("yr2-gap-" + binding) if guarded else "yr-gap-" + digest([base, positions, action])
    info = dict(key=replay, plan=base, inputs=positions, action=action, expected=expected, scope=scope)
    store = provider._receipts()
    saved = store.gap(replay=replay) if store else None
    identity = provider.request_identity(action, targets, review.params)
    names = provider.purchase_names(action, targets, review.params, expected)
    approval = digest([args.fill_gaps])
    if recovery is not None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", recovery) or (saved and recovery != saved[0]):
            raise ValueError("Check the original batch ID.")
        active = store.lookup(identity) if store and identity else None
        if active and active[1] not in (None, recovery):
            raise ValueError("Conflicting pending batch.")
        independent_read = False
        verified = bool(saved or (store and names and store.recorded(recovery, names)))
        if active and active[1] is None:
            # Only a matching authenticated receipt may settle an unanswered POST.
            # Never associate an arbitrary batch merely because both have the same targets.
            if store.bought_elsewhere(recovery, active[0]):
                if store.made(active[0], approval):
                    raise ValueError("Conflicting pending batch.")
                active = None
            else:
                independent_read = not store.may_settle(active[0], approval, "")
                wire = _coerce_sba_profile_targets(targets) if action == "profile" else targets
                if action == "search":
                    wire = _coerce_search_queries(targets)
                old_body = provider.client.order_body(action, wire, dict(review.params, wait=False))
                if not provider.recover_dispatch(store, active[0], action, replay, required_batch=recovery,
                                                 read_only=independent_read, legacy_body=old_body, gap=info):
                    return provider._unconfirmed(action)
                verified = True
        # The batch scope does not include a per-video authorization. A manually
        # supplied ID alone cannot establish that it belongs to this approval.
        if "transcript_budget_credits" in review.params and not verified:
            raise ValueError("No receipt for this transcription budget. Read the batch separately.")
        if store and names and not independent_read:
            store.name(recovery, names)  # on record before it is read: whoever comes meanwhile reads it too
        result = provider.fetch_batch(recovery, action_hint=action, wait=not args.no_wait, match=match)
        jobs = result.coverage.get("_jobs") or []
        empty = jobs and all(job.get("state") == "empty" for job in jobs)
        if (not independent_read and (result.items or empty) and result.status in ("completed", "partial") and store
                and not result.billing.get("settlement_unknown") and not result.billing.get("settlement_pending")):
            store.acknowledge(active[0] if active else "", recovery, info)
            store.on_delivery(batch_id=recovery)
        elif not independent_read and store and names and any(
                e.get("code") in ("supplement_target_mismatch", "batch_unavailable") for e in result.errors):
            store.forget(recovery, names)  # it is not this request's batch after all
    elif saved:
        result = provider.fetch_batch(saved[0], action_hint=action, wait=not args.no_wait, match=match)
    else:
        result = None
    retry = getattr(args, "retry_unconfirmed", False)
    close = getattr(args, "close_unsubmitted", False)
    pending, known = (None, result) if result is not None else provider.auto_receipt(
        action, targets, {**review.params, "wait": not args.no_wait, "_retry": retry or close,
                          "_match_batch": match, "_legacy_gap": info, "_approval": approval})
    if known is not None:
        result = known
    else:
        # An expired quote buys nothing. It may still read the purchase that served it: nothing is ordered for that.
        if not close and not (store and names and store.serving(names, issued)):
            _check_time(issued)
        # The service keeps one order per key and answers the same key with it only when the body is the same.
        # So the body must not depend on how the caller waits: the wait is done here by polling.
        options = dict(review.params, wait=False, poll=not args.no_wait, preflight=True, tier="sba",
                       max_credits=args.max_credits, idempotency_key=replay, _retry=retry, _close=close,
                       _guarded=guarded, _gap=info, _issued=issued, _approval=approval,
                       _auto_receipt=pending, _review_quote=check, _match_batch=match)
        if action == "search":
            result = provider.search(targets, **options)
        else:
            result = provider.fetch(action, targets, **options)
    for error in result.errors:
        if error.get("code") == "submission_unconfirmed":
            error["message"] = ("Check the account first. With the verified original ID, add --recover-batch ID "
                                "for lookup only. Never switch keys. With approval retry the identical request via --retry-unconfirmed.")
    if result.batch_id and not any(e.get("code") == "supplement_target_mismatch" for e in result.errors):
        result.coverage["supplement_inputs"] = positions
        result.coverage["supplement_plan"] = base
    return result
