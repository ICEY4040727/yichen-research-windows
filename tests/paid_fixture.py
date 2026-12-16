"""Local HTTP responses for paid integration tests. The provider still performs each check."""
import tempfile
from pathlib import Path


def receipt_dir(case):
    """Keep each scenario's pending orders separate, including subtests using the same key."""
    directory = tempfile.TemporaryDirectory()
    case.addCleanup(directory.cleanup)
    return Path(directory.name)


def preflight(action, platforms, credits, *, transcript=False):
    """Return status and quote responses in wire order, with one item per target."""
    status = {"platforms": [{"platform": p, "actions": [action]} for p in dict.fromkeys(platforms)]}
    quote = {
        "action": action, "total_items": len(platforms), "valid_items": len(platforms), "invalid_items": 0,
        "estimated_total_credits": credits, "reserved_total_credits": credits,
        "items": [{"platform": p, "valid": True} for p in platforms],
    }
    if transcript:
        status["order_safety"] = {"version": 1, "lookup": True, "durable": True, "close_unsubmitted": True}
        quote["transcript_pricing"] = {
            "paid_tier_max_minutes_per_item": 60, "speech_to_text_per_minute_credits": 50,
        }
    return (200, status), (200, quote)
