"""Offline combination only. Neither input document can initiate a request."""
from __future__ import annotations

import math
import re

from .gap_review import post_key


def _identity(item):
    kind = item.get("item_type")
    if kind == "search_hit":
        kind = "post"
    identifier = item.get("item_id")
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


def merge_gaps(free, supplement):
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
    if (not isinstance(plan, str) or not re.fullmatch(r"g1\.[1-9]\d*(?:-[1-9]\d*)*\.[0-9a-f]{32}", plan, re.ASCII)
            or supplement.get("supplement_plan") != plan or free.get("billing") or free.get("batch_id")
            or free.get("action") != supplement.get("action")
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
        for item in doc["items"]:
            key = _identity(item)
            if key is not None and key in seen:
                repeats += 1
                row = seen[key]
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
    sources = {k: {name: doc[name] for name in ("count", "status", "errors", "warnings") if name in doc}
               for k, doc in (("free", free), ("supplement", supplement))}
    if follow.get("shortfalls"):
        sources["free"]["shortfalls"] = follow["shortfalls"]
    return dict(status="merged", action=free["action"], items=combined, count=len(combined),
                duplicates=repeats, billing=bill, batch_id=supplement["batch_id"],
                supplement_inputs=supplement["supplement_inputs"], review_required=True,
                manual=follow.get("manual", []), sources=sources)
