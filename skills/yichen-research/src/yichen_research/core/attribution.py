"""Join per-occurrence delivery evidence without exposing input lookup keys."""
from __future__ import annotations

from collections import Counter, defaultdict, deque

from .delivery import input_report, receipt_products, summarize_inputs
from .interface import delivery_trace
from .products import SEARCH_PRODUCTS, requested_products
from ..providers.social_free.catalog import (
    PLATFORM_FUNCTION_MATRIX, normalize_platform, parse_target_with_platform,
)


def _key(raw, action, default):
    if isinstance(raw, dict):
        return (normalize_platform(raw.get("platform") or default),
                str(raw.get("query") or raw.get("keyword") or "").strip())
    if action == "hot":
        if raw == "hot" and default:
            return normalize_platform(default), "hot"
        if ":" not in raw:
            return normalize_platform(raw), "hot"
    return parse_target_with_platform(str(raw), default)


def record_fallback(error, *, paid):
    """Record the terminal routing decision of each unsuccessful occurrence."""
    trace = delivery_trace.get()
    if trace is None:
        return
    platform = normalize_platform(error.get("platform"))
    if "query" in error:
        key = (platform, str(error.get("query") or "").strip())
    else:
        key = parse_target_with_platform(str(error.get("target") or ""), platform)
    trace.fallbacks.setdefault(key, []).append(paid)


def _returned_key(value, platform, action, targets):
    # A structured keyword can itself look like a platform-prefixed argument.
    literal = (platform, value.strip())
    if action == "search" and literal in targets:
        return literal
    return _key(value, action, platform)


def _search_receipts(billing):
    """Use only unique, one-based positions in the paid batch, including its resume offset."""
    receipts = {}
    for receipt in billing.get("search_receipts") or ():
        position = receipt.get("input") if isinstance(receipt, dict) else None
        if type(position) is int and position > 0:
            receipts[position] = None if position in receipts else receipt
    return receipts


def _job_report(job, items, action, requested, receipt):
    if not requested and job.get("article_fields"):
        requested = requested_products(action, {"products": job["article_fields"]})
    if not requested and action == "search" and job.get("search_type"):
        requested = requested_products(action, job)
    report = input_report(requested or receipt_products(action, items), items, action=action,
                          status=job["state"], article_fields=job.get("article_fields", ()))
    row = dict(platform=job["platform"], products=report)
    # Only the receipt can distinguish a successful duplicate block from a
    # failed or skipped one. Never derive charge units from visible row count.
    terms = job
    if (receipt and receipt.get("platform") == job["platform"]
            and isinstance(receipt.get("search_type"), str)
            and SEARCH_PRODUCTS.get(receipt["search_type"]) in report
            and receipt.get("state", job["state"]) == job["state"]):
        terms = receipt
        charge = receipt.get("charged_credits")
        if job["state"] != "pending" and type(charge) in (int, float) and 0 <= charge < float("inf"):
            row["charged_credits"] = charge
    basis, units = terms.get("billing_basis"), terms.get("billable_units")
    if (basis in ("searched_units", "delivered_accounts", "nonempty_list")
            and type(units) is int and units >= 0):
        row.update(billing_basis=basis, billable_units=units)
    if not requested and action in ("profile", "post"):
        row["scope_unknown"] = True
    return row


def report_products(env, action, raw, options, *, original=None, batch=False):
    """Report only visible evidence. Original positions and batch offsets are independent."""
    if batch and action not in ("post", "profile", "comments", "search"):
        return
    if any(e.get("code") == "supplement_target_mismatch" for e in env.errors):
        return
    products = requested_products(action, options)
    if not products:
        return

    coverage = env.coverage
    jobs = coverage.get("_jobs", ())
    subset = coverage.get("supplement_inputs")
    source = env.items if original is None else original
    visible = {id(i) for i in env.items}
    trace = delivery_trace.get()
    tracked = {k: deque(v) for k, v in trace.inputs.items()} if trace else {}
    claimed = {id(i) for entries in tracked.values() for items, _, _ in entries for i in items}
    default = options.get("platform")
    targets, captured = {}, {}
    candidates = defaultdict(deque)
    for n, target in enumerate(raw, 1):
        if batch or (subset and (jobs or n not in subset)):
            continue
        key = _key(target, action, default)
        platform, _ = key
        if platform not in PLATFORM_FUNCTION_MATRIX:
            continue
        if (platform == "linkedin" and action == "search" and options.get("search_type", "content") == "content"
                and options.get("tier") != "sba"):
            continue
        targets[n] = key
        tracked_key = key
        if action == "hot" and isinstance(target, str) and tracked.get((platform, target)):
            tracked_key = (platform, target)
        if tracked.get(tracked_key):
            captured[n] = tracked[tracked_key].popleft()
        if n not in captured or not captured[n][0]:
            candidates[key].append(n)

    # Only the actual paid subset is eligible. A replay may have no route trace.
    # Never infer its original indices from the batch's order or platform alone.
    sent = None
    routed = {}
    if trace and trace.paid is not None:
        sent = Counter(_key(target, action, default) for target in trace.paid)
        for key, slots in candidates.items():
            choices = trace.fallbacks.get(key, ())
            if len(choices) == len(slots) and sum(choices) == sent[key]:
                routed.update(zip(slots, choices))
                candidates[key] = deque(n for n in slots if routed[n])
    offset = coverage.get("resume_offset", 0)
    receipts = {} if env.billing.get("settlement_unknown") else _search_receipts(env.billing)
    job_keys = [_returned_key(j.get("_target") or "", j["platform"], action, candidates) for j in jobs]
    counts = Counter(job_keys)
    # Decide before consuming occurrences. A truncated page cannot establish
    # which of several identical original positions produced the returned job.
    ambiguous = {key for key, slots in candidates.items()
                 if jobs and len(slots) > 1 and (offset or counts[key] != len(slots))}
    matched, unbound = {}, []
    for position, (job, key) in enumerate(zip(jobs, job_keys), 1 + offset):
        segment = source[job["start"]:job["stop"]]
        claimed.update(id(i) for i in segment)
        platform = job["platform"]
        if platform not in PLATFORM_FUNCTION_MATRIX:
            continue
        items = [i for i in segment if id(i) in visible]
        row = _job_report(job, items, action, coverage.get("_batch_products") if batch else products,
                          receipts.get(position))
        if batch or subset:
            row["batch_input" if subset else "input"] = position
            unbound.append(row)
            continue
        row["batch_input"] = position
        slots = candidates.get(key)
        if (key[0] == platform and key[1] and slots and key not in ambiguous
                and (sent is None or sent[key])):
            n = slots.popleft()
            matched[n] = dict(row, input=n)
            if sent is not None:
                sent[key] -= 1
        else:
            row["scope_unknown"] = True
            unbound.append(row)

    groups = defaultdict(list)
    for item in env.items:
        if id(item) not in claimed:
            groups[normalize_platform(item.platform)].append(item)
    failed, failed_platforms = set(), set()
    for error in env.errors:
        platform = normalize_platform(error.get("platform"))
        value = error.get("query", error.get("target"))
        if value is not None:
            failed.add(_returned_key(str(value), platform or default, action, candidates))
        elif platform and not jobs:
            # A failed job without an identity stays batch-only. It says
            # nothing about the other original inputs on this platform.
            failed_platforms.add(platform)
    pending = set(coverage.get("pending_platforms", ()))
    platforms = set(groups) | failed_platforms | pending | {p for p, _ in targets.values()} | {p for p, _ in failed}
    if batch and not jobs:
        # Legacy integrations can only establish platform-level scope.
        targets = {n: (p, "") for n, p in enumerate(sorted(platforms), 1)}
        failed_platforms.update(p for p, _ in failed)
    rows = []
    uncovered = False
    for n, key in targets.items():
        platform, _ = key
        if n in matched:
            rows.append(matched[n])
            continue
        if platform not in PLATFORM_FUNCTION_MATRIX:
            continue
        if n in captured:
            records, warnings, _ = captured[n]
            items = [i for i in records if id(i) in visible]
            if items and all(i.transcript for i in items):
                warnings = tuple(w for w in warnings if w != "transcript_unavailable")
        else:
            items = records = groups.pop(platform, [])
            warnings = (coverage.get("warnings") if len(platforms) == 1 else
                        coverage.get("platform_warnings", {}).get(platform))
        status = None
        if not records:
            if routed.get(n) is False or (key not in ambiguous and not (jobs and routed.get(n))
                                          and (key in failed or platform in failed_platforms)):
                status = "failed"
            elif (not jobs or (sent and sent[key])) and (
                    platform in pending or env.status in ("queued", "processing")
                    or env.billing.get("settlement_pending")):
                status = "pending"
            elif jobs:
                uncovered = True
        requested = (coverage.get("_batch_products") or receipt_products(action, items)) if batch else products
        report = input_report(requested, items, action=action, warnings=warnings or (), status=status)
        rows.append(dict(input=n, platform=platform, products=report))
    rows.extend(unbound)
    if rows:
        if not batch or jobs:
            coverage["input_delivery"] = rows
        coverage["product_delivery"] = summarize_inputs(rows)
        if not (batch or subset) and (unbound or uncovered):
            if env.status == "completed":
                env.status = "partial"
            for row in unbound:
                for entry in coverage["product_delivery"][row["platform"]].values():
                    if entry["state"] == "observed":
                        entry["state"] = "limited"
