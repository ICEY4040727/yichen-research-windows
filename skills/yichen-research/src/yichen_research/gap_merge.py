"""Offline combination only. Neither input document can initiate a request."""
from __future__ import annotations

from collections import Counter
import math
import re

from .core.provenance import enforce, inherit, restrictions
from .gap_review import post_key
from .core.products import SEARCH_PRODUCTS
from .providers.social_tiered.search_scope import LIST_ACTIONS


def _identity(item):
    kind = item.get("item_type")
    if kind == "search_hit":
        kind = "post"
    identifier = item.get("item_id")
    if kind == "hot_topic":
        # Public boards sometimes use the rank as an ID. Different topics may share it.
        return None
    if kind == "comment":
        parent = post_key(item["platform"], item.get("canonical_url"))
        if not parent or not isinstance(identifier, str) or not identifier.strip():
            return None
        return parent, kind, identifier
    if isinstance(identifier, str) and identifier.strip():
        return item["platform"], kind, "id", identifier
    # Many different comments share the same post URL. Never collapse missing IDs.
    url = item.get("canonical_url")
    if kind in {"post", "profile"} and isinstance(url, str) and url.startswith("https://"):
        return item["platform"], kind, "url", url
    return None


def _remaining_gaps(follow, supplement):
    """Never guess a batch's order after reuse with reordered inputs."""
    gaps = follow.get("product_gaps", [])
    jobs = supplement.get("input_delivery") or []
    selected = supplement["supplement_inputs"]
    if not isinstance(gaps, list) or not isinstance(follow.get("candidates", []), list):
        raise ValueError("Check the original gap diagnostics.")
    if any(not isinstance(g, dict) or type(g.get("input")) is not int or not isinstance(g.get("platform"), str)
            or any(not isinstance(g.get(name), list) or not all(isinstance(k, str) for k in g[name])
                   for name in ("missing", "limited")) for g in gaps):
        raise ValueError("Check the original product gaps.")
    candidates = {r["input"]: r["platform"] for r in follow.get("candidates", [])
                  if isinstance(r, dict) and type(r.get("input")) is int and isinstance(r.get("platform"), str)}
    if (not isinstance(jobs, list) or not set(selected) <= candidates.keys() or len(jobs) != len(selected)
            or any(not isinstance(row, dict) or row.get("batch_input") != n or not isinstance(row.get("platform"), str)
                   or not isinstance(row.get("products"), dict) for n, row in enumerate(jobs, 1))
            or Counter(row.get("platform") for row in jobs) != Counter(candidates[n] for n in selected)):
        return gaps
    # One or several selected inputs on a platform. Mark a product resolved
    # only if *every* possible matching job provided positive, usable evidence.
    resolved = {}
    for job in jobs:
        found = {k for k, v in job["products"].items()
                 if isinstance(v, dict) and v.get("state") == "observed"
                 and type(v.get("evidence_items")) is int and v["evidence_items"] > 0}
        resolved.setdefault(job["platform"], found).intersection_update(found)
    remaining = []
    for gap in gaps:
        found = (resolved.get(gap["platform"], ()) if gap["input"] in selected
                 and candidates[gap["input"]] == gap["platform"] else ())
        row = dict(gap)
        for name in ("missing", "limited"):
            row[name] = [k for k in gap[name] if k not in found]
        if row["missing"] or row["limited"]:
            remaining.append(row)
    return remaining


def merge_gaps(free, supplement, *, commercial=False):
    """Match a completed supplement to the selected public inputs, preserving the first evidence."""
    for doc in (free, supplement):
        if (not isinstance(doc, dict) or not isinstance(doc.get("items"), list)
                or doc.get("count") != len(doc["items"])
                or not all(isinstance(i, dict) and isinstance(i.get("platform"), str)
                           and isinstance(i.get("item_type"), str) for i in doc["items"])):
            raise ValueError("Supply the original JSON results, without aggregating or editing them.")
    follow = free.get("follow_up")
    plan = follow.get("plan") if isinstance(follow, dict) else None
    selected = supplement.get("supplement_inputs")
    mode = follow.get("search_type") if isinstance(follow, dict) else None
    action = free.get("action")
    if mode is not None:
        product = SEARCH_PRODUCTS.get(mode) if isinstance(mode, str) else None
        jobs = supplement.get("input_delivery")
        if (not product or mode == "posts" or action not in ("search", "collection", "hot")
                or LIST_ACTIONS.get(action, "accounts") != mode
                or not isinstance(jobs, list) or not jobs
                or any(not isinstance(job, dict) or not isinstance(job.get("products"), dict)
                       or set(job["products"]) != {product} for job in jobs)):
            raise ValueError("The supplement must deliver the reviewed search product.")
        action = "search"
    if (not isinstance(plan, str) or not re.fullmatch(r"g1\.[1-9]\d*(?:-[1-9]\d*)*\.[0-9a-f]{32}", plan, re.ASCII)
            or supplement.get("supplement_plan") != plan or free.get("billing") or free.get("batch_id")
            or action != supplement.get("action")
            or not isinstance(selected, list) or not selected or not all(type(n) is int for n in selected)
            or selected != sorted(set(selected))
            or not set(selected) <= set(map(int, plan.split(".")[1].split("-")))):
        raise ValueError("The supplement and the public review must refer to the same plan.")
    bill = supplement.get("billing")
    charged = bill.get("charged_credits") if isinstance(bill, dict) else None
    if (not supplement.get("batch_id") or supplement.get("next_offset") is not None
            or supplement.get("status") not in ("completed", "partial") or not supplement["items"]
            or type(charged) not in (int, float) or not 0 <= charged <= 2**53 or not math.isfinite(charged)
            or bill.get("settlement") in ("pending", "unknown")):
        raise ValueError("Keep the original free result. Check the batch and settlement before merging.")

    combined, seen = [], {}
    repeats = 0
    for source, doc in (("free", free), ("supplement", supplement)):
        parent = restrictions(doc)
        enforce(parent, commercial)
        for raw in doc["items"]:
            flags = dict(parent, **restrictions(raw, free=source == "free"))
            enforce(flags, commercial)
            item = dict(raw)
            if raw.get("extra") or flags:
                item["extra"] = dict(raw.get("extra") or {}, **flags)
            key = _identity(item)
            if key is not None and key in seen:
                repeats += 1
                row = seen[key]
                if item.get("extra"):
                    inherit(row.setdefault("extra", {}), item["extra"])
                if source not in row["evidence_sources"]:
                    row["evidence_sources"].append(source)
                # Attach only missing fields. Do not silently overwrite conflicting evidence.
                for name in ("title", "text", "transcript", "canonical_url", "author_handle",
                             "author_name", "published_at", "metrics"):
                    if item.get(name) and not row.get(name):
                        row[name] = item[name]
                        if source == "supplement":
                            row.setdefault("fields_from_supplement", []).append(name)
                continue
            row = dict(item, evidence_sources=[source])
            combined.append(row)
            if key is not None:
                seen[key] = row
    # A paid result is not proof of complete coverage. Keep both source reports available.
    sources = {k: {name: doc[name] for name in ("count", "status", "errors", "warnings", "product_delivery", "input_delivery") if name in doc}
               for k, doc in (("free", free), ("supplement", supplement))}
    if follow.get("product_gaps"):
        sources["free"]["product_gaps"] = follow["product_gaps"]
    if follow.get("shortfalls"):
        sources["free"]["shortfalls"] = follow["shortfalls"]
    return dict(status="merged", action=free["action"], items=combined, count=len(combined),
                duplicates=repeats, billing=bill, batch_id=supplement["batch_id"],
                supplement_inputs=supplement["supplement_inputs"], review_required=True,
                product_gaps=_remaining_gaps(follow, supplement),
                manual=follow.get("manual", []), sources=sources)
