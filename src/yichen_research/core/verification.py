"""Offline, explicitly supplied delivery samples. Never persist input, order or supplier data."""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

from .. import __version__
from .delivery import delivery_report, limitation_reasons
from .products import PRODUCTS, SEARCH_PRODUCTS

_ROUTES = ("free", "official", "local", "sba", "auto")
_OUTCOMES = ("observed", "limited", "missing", "pending", "failed", "empty")
_FIELDS = {"title", "text", "canonical_url", "item_id", "published_at", "author_name",
           "author_handle", "author_id", "transcript", "metrics"}
_EXTRA = {"image_urls", "video_url", "audio_url", "audio_urls", "duration", "length_seconds", "hot_rank", "position"}
_KINDS = {"search_accounts": ("profile", "search_hit"), "profile": ("profile",),
          "search_posts": ("post", "search_hit"), "comments": ("comment",),
          "trending": ("post", "topic", "hot_topic", "search_hit"), "collection": ("post", "search_hit")}
_ACTIONS = {"post": ("post", "transcript", "comments"), "preview": ("post",), "comments": ("comments",),
            "profile": ("profile", "account_posts", "post", "comments"), "hot": ("trending",),
            "collection": ("collection",), "search": tuple(SEARCH_PRODUCTS.values())}
_KEYS = {"platform", "product", "route", "captured_at", "source_version", "state", "receipt_sha256",
         "returned_items", "evidence_items", "fields", "pagination", "full_text", "latest_publication_day"}
_UTC = timezone.utc


def add_arguments(parser):
    parser.add_argument("--ledger", action="store_true", help="Include sample verification for each cell")
    parser.add_argument("--history", action="append", default=[], metavar="LEDGER.json",
                        help="Merge a previous matrix ledger, repeatable")
    parser.add_argument("--record", metavar="RESULT.json", help="Import a saved CLI delivery result locally")
    parser.add_argument("--captured-at", help="Actual sample timestamp with timezone, e.g. 2026-12-15T08:30:00Z")
    parser.add_argument("--source-version", help="Skill version that made the sample")
    parser.add_argument("--route", choices=_ROUTES, help="Requested tier of the sample, not a new request")
    parser.add_argument("--fresh-days", type=int, help="Mark older samples stale after 1–365 days (default 7)")


def _check(ok):
    if not ok:
        raise ValueError("Invalid verification data. Check the CLI result, history, timestamp, version and route.")


def _instant(value):
    _check(isinstance(value, str))
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    _check(dt.tzinfo is not None)
    return dt.astimezone(_UTC)


def _digest(records):
    return sha256(json.dumps(records, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _read(path):
    file = Path(path)
    _check(file.is_file() and file.stat().st_size < 64 * 1024 * 1024)
    raw = file.read_bytes()
    _check(len(raw) < 64 * 1024 * 1024)
    obj = json.loads(raw)
    _check(isinstance(obj, dict))
    return obj, sha256(raw).hexdigest()


def _validate(row, platforms, now):
    # Revalidate imported history against a closed vocabulary, even if its checksum matches.
    _check(isinstance(row, dict) and set(row) in (_KEYS, _KEYS | {"reasons"}))
    reasons = row.get("reasons", [])
    _check(isinstance(reasons, list) and limitation_reasons(row["product"], reasons) == reasons)
    _check(not reasons or row["state"] != "observed")
    _check(row["platform"] in platforms and row["product"] in PRODUCTS and row["route"] in _ROUTES)
    _check(re.fullmatch(r"[0-9a-f]{64}", row["receipt_sha256"]))
    _check(re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", row["source_version"]))
    dt = _instant(row["captured_at"])
    _check(dt <= now and dt.isoformat() == row["captured_at"])
    _check(row["state"] in _OUTCOMES and row["pagination"] in ("more", "end", "unknown"))
    _check(row["full_text"] in ("body_marked", "partial", "unknown", "not_applicable"))
    if row["latest_publication_day"] is not None:
        day = date.fromisoformat(row["latest_publication_day"])
        _check(day <= dt.date() and day.isoformat() == row["latest_publication_day"])
    fields = row["fields"]
    _check(isinstance(fields, list) and fields == sorted(set(fields)) and set(fields) <= _FIELDS | _EXTRA)
    count, total = row["evidence_items"], row["returned_items"]
    _check(type(count) is int and type(total) is int and 0 <= count <= total)
    _check(row["state"] != "observed" or (count and fields))
    _check(row["state"] in ("limited", "observed") or not count)


def _publication_day(rows, captured):
    days = []
    for row in rows:
        try:
            dt = _instant(row.get("published_at"))
        except (ValueError, OverflowError):
            continue
        if dt <= captured:
            days.append(dt.date().isoformat())
    return max(days, default=None)


def _details(rows, key):
    fields = set()
    for row in rows:
        fields.update(k for k in _FIELDS if row.get(k))
        fields.update(k for k in _EXTRA if row.get("extra", {}).get(k))
    if key == "transcript":
        fields &= {"transcript"}
    else:
        fields.discard("transcript")
    full = "not_applicable"
    if key in ("post", "comments", "account_posts", "collection", "search_posts"):
        scopes = [r.get("extra", {}).get("content_scope") for r in rows]
        if rows and all(scope == "body" and r.get("text") for r, scope in zip(rows, scopes)):
            full = "body_marked"
        elif any(s in ("title", "video_description", "snippet", "rss_excerpt", "share_metadata") for s in scopes):
            full = "partial"
        else:
            full = "unknown"
    return sorted(fields), full


def sample_records(path, captured_at, version, route, item_loader):
    """Convert a result into fixed-shape observations, using the CLI's saved-item validator."""
    data, digest = _read(path)
    items, delivery, action = data.get("items"), data.get("product_delivery"), data.get("action")
    _check(isinstance(items, list) and type(data.get("count")) is int and data["count"] == len(items))
    _check(isinstance(delivery, dict) and delivery and action in _ACTIONS)
    status = data.get("status")
    _check(status in ("completed", "partial", "failed", "queued", "processing", "preview"))
    groups = defaultdict(list)
    for item in items:
        _check(isinstance(item, dict) and item.get("platform") in delivery and "item_type" in item)
        groups[item["platform"]].append(item)
    captured = _instant(captured_at)
    records = []
    for platform, products in delivery.items():
        _check(isinstance(products, dict) and products)
        for key, evidence in products.items():
            _check(key in _ACTIONS[action] and isinstance(evidence, dict))
            state, count = evidence.get("state"), evidence.get("evidence_items")
            _check(state in _OUTCOMES and type(count) is int)
            rows = [r for r in groups[platform] if r["item_type"] in _KINDS.get(key, ("post",))
                    and (key != "transcript" or r.get("transcript"))]
            _check(0 <= count <= len(rows))
            fields, full = _details(rows, key)
            warnings = (data.get("warnings") or []) if len(delivery) == 1 else (
                data.get("platform_warnings") or {}).get(platform, [])
            reasons = limitation_reasons(key, warnings)
            if state == "observed":
                _check(count and fields and status != "failed")
                inputs = [r for r in data.get("input_delivery", [])
                          if r.get("platform") == platform and key in r.get("products", {})]
                checks = [r["products"][key]["state"] for r in inputs]
                # Legacy mixed receipts sometimes retained only the paid job,
                # dropping a failed original input on the same platform.
                unresolved = any(r.get("batch_input") and not r.get("input") for r in inputs) and any(
                    e.get("platform") in (None, platform) for e in data.get("errors", []))
                checked = [item_loader(r) for r in rows]
                for item in checked:
                    # A feed cannot establish membership. Older public exports lack this proof.
                    item.extra.pop("_collection_member", None)
                    if key == "collection" and item.extra.get("collection_member") is True:
                        item.extra["_collection_member"] = True
                confirm = delivery_report([key], checked, action=action, warnings=reasons)[key]
                if (confirm["state"] != "observed" or confirm["evidence_items"] < count or
                        unresolved or any(s not in ("observed", "empty") for s in checks) or
                        (status in ("partial", "queued", "processing") and not checks)):
                    state = "limited"
                    count = min(count, confirm["evidence_items"])
            paging = "unknown"
            if len(delivery) == 1 and key == "account_posts":
                if data.get("has_more") is False:
                    paging = "end"
                elif data.get("has_more") is True or data.get("next_cursor"):
                    paging = "more"
            records.append(dict(platform=platform, product=key, route=route,
                                captured_at=captured.isoformat(), source_version=version,
                                latest_publication_day=_publication_day(rows, captured),
                                state=state, reasons=reasons, receipt_sha256=digest, returned_items=len(rows),
                                evidence_items=count, fields=fields, pagination=paging, full_text=full))
    return records


def ledger_view(view, records, platforms, fresh_days=7):
    """Index the latest sample per route and retain every normalized receipt for future imports."""
    _check(type(fresh_days) is int and 1 <= fresh_days <= 365)
    now = datetime.now(_UTC)
    out = deepcopy(view)
    accepted = {}
    for r in records:
        _validate(r, platforms, now)
        p, k = r["platform"], r["product"]
        if p not in out["platforms"] or k not in out["products"]:
            continue
        ident = (r["captured_at"], r["receipt_sha256"], p, k, r["route"], r["source_version"])
        _check(accepted.setdefault(ident, r) == r)
    records = [accepted[i] for i in sorted(accepted)]
    grouped = defaultdict(list)
    for r in records:
        grouped[r["platform"], r["product"]].append(r)
    summary = Counter()
    for p, row in out["platforms"].items():
        for k, cell in row["products"].items():
            routes = [r for r in ("free", "official", "local") if cell[r] != "unsupported"]
            if cell["paid"] in ("available", "unknown"):
                routes.append("sba")
            samples = grouped[p, k]
            last = samples[-1] if samples else None
            state = "unverified" if routes else "no_route"
            age = content_age = None
            if last:
                if last["latest_publication_day"]:
                    content_age = (now.date() - date.fromisoformat(last["latest_publication_day"])).days
                age = (now - _instant(last["captured_at"])).days
                if routes:
                    if last["source_version"] != __version__:
                        state = "historical"
                    elif _instant(last["captured_at"]) < now - timedelta(days=fresh_days):
                        state = "stale"
                    elif last["route"] not in routes + ["auto"]:
                        state = "route_changed"
                    else:
                        state = last["state"]
            summary[state] += 1
            cell["verification"] = dict(state=state, age_days=age, content_age_days=content_age,
                                        last=last, candidate_routes=routes,
                                        latest_by_route={r["route"]: r for r in samples})
    out["ledger"] = dict(schema=1, as_of=now.isoformat(), skill_version=__version__, fresh_days=fresh_days,
                         summary=dict(summary), records=records, records_sha256=_digest(records))
    return out


def apply_ledger(view, args, matrix, item_loader):
    metadata = (args.captured_at, args.source_version, args.route)
    if not (args.ledger or args.history or args.record or any(metadata) or args.fresh_days is not None):
        return view
    if (args.record and not all(metadata)) or (not args.record and any(metadata)):
        raise ValueError("Use --record with --captured-at, --source-version and --route together.")
    try:
        records = []
        for file in args.history:
            history = _read(file)[0]["ledger"]
            _check(history["schema"] == 1 and isinstance(history["records"], list))
            _check(_digest(history["records"]) == history["records_sha256"])
            records.extend(history["records"])
        if args.record:
            new = sample_records(args.record, *metadata, item_loader)
            _check(any(r["platform"] in view["platforms"] and r["product"] in view["products"] for r in new))
            records.extend(new)
        return ledger_view(view, records, matrix, 7 if args.fresh_days is None else args.fresh_days)
    except (AttributeError, TypeError, KeyError, ValueError, OverflowError, RecursionError, OSError):
        # Input filenames, malformed dates, private content and parser fragments must not reach stderr.
        raise ValueError("Check the verification receipt, version, timestamp, filters and history.") from None
