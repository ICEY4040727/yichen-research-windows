"""TikTok comment recipe. Nothing contacts a service until the user selects a network step."""
from __future__ import annotations

import csv
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

from .comment_evidence import Evidence, analyze_csv, public_video, read_input
from .core.interface import CHARGE_FIELDS
from .providers.social_free.adapter import SocialFreeProvider
from .providers.social_sba.adapter import SocialBatchProvider
from .providers.social_sba.client import DEFAULT_BASE_URL, SocialBatchError
from .providers.social_sba.mcp_quote import (
    approval, checked_cost, estimate, quote_call, quote_summary, structured_quote, verify_scope,
)


def add_command(sub) -> None:
    command = sub.add_parser("tiktok-comments", help="Plan a three-video trial, check costs or analyze detailed CSV files")
    steps = command.add_subparsers(dest="step", required=True)
    plan = steps.add_parser("plan", help="Offline. Deduplicate links and preview both groups")
    trial = steps.add_parser("trial", allow_abbrev=False, help="Opt in to a free public sample on at most three videos")
    trial.add_argument("--confirm-public", action="store_true", help="Allow public TikTok and TikWM reads")
    quote = steps.add_parser("quote", allow_abbrev=False, help="Estimate via keyless REST or use authorized batch_quote")
    mode = quote.add_mutually_exclusive_group()
    mode.add_argument("--mcp-result", metavar="FILE", help="Check a native batch_quote result offline (- for stdin)")
    mode.add_argument("--rest", action="store_true", help="Use only keyless POST /v1/quote (default)")
    mode.add_argument("--mcp", action="store_true", help="Authorize MCP estimates with the runtime SOCIALBATCH_API_KEY")
    fetch = steps.add_parser("fetch", allow_abbrev=False, help="Paid REST only after separate approval and a credit limit")
    fetch.add_argument("--confirm", metavar="CODE", help="Approval code from the exact group quote")
    fetch.add_argument("--max-credits", type=int, help="Approved positive per-call ceiling in credits")
    analyze = steps.add_parser("analyze", help="Offline. Analyze detailed comment exports without executing any cells")
    analyze.add_argument("files", nargs="+", help="Local csv_items files, or - for stdin")
    for parser in (plan, trial, quote, fetch):
        parser.add_argument("urls", nargs="*", help="Full public TikTok video URLs, in order")
        parser.add_argument("--links", metavar="FILE", help="One link per line (- for stdin)")
        parser.add_argument("--limit", type=int, default=20, help="Comments per video, 1 to 50 (default 20)")
    for parser in (quote, fetch):
        parser.add_argument("--part", choices=("trial", "remaining"), required=True)
    for parser in (trial, analyze):
        parser.add_argument("--evidence-csv", metavar="NEW_FILE", help="Save formula-safe evidence without overwriting")


def _groups(args) -> tuple[dict, int]:
    if not 1 <= args.limit <= 50:
        raise ValueError("Choose a per-video limit from 1 to 50.")
    if bool(args.urls) == bool(args.links):
        raise ValueError("Pass public TikTok video URLs or one --links file.")
    values = args.urls or read_input(args.links, 1024 * 1024).decode("utf-8-sig").splitlines()
    links = {}
    duplicates = 0
    for index, value in enumerate(values, 1):
        if not value.strip():
            continue
        try:
            video_id, link = public_video(value)
        except ValueError:
            raise ValueError(f"Invalid link at line {index}. Use a full public TikTok HTTPS video URL.") from None
        if video_id in links:
            duplicates += 1
        else:
            links[video_id] = link
    if not 1 <= len(links) <= 200:
        raise ValueError("Supply 1 to 200 distinct videos.")
    unique = list(links.values())
    return {"trial": unique[:3], "remaining": unique[3:]}, duplicates


def _plan(groups: dict, duplicates: int, limit: int) -> dict:
    result = {"network_requests": 0, "submitted": False, "duplicate_links": duplicates,
              "unique_videos": sum(map(len, groups.values())), "limit": limit}
    for part, urls in groups.items():
        result[part] = {"videos": len(urls), "max_comments": len(urls) * limit,
                        "urls": urls, "mcp_quote": quote_call(urls, limit) if urls else None}
    return result


class _ApprovedComments(SocialBatchProvider):
    """Apply the approval to the final provider preflight, never to a cached total."""
    def __init__(self, part: str, confirm: str):
        super().__init__(base_url=DEFAULT_BASE_URL)
        self.part = part
        self.confirm = confirm
        self.receipt_dir = Path(os.environ.get("YICHEN_RESEARCH_STATE_DIR") or ".research-state")

    def quote(self, action, targets, **options):
        result = super().quote(action, targets, **options)
        limit = options["limit"]
        cost = checked_cost(result.raw, targets, limit)
        issued = int(self.confirm.split("-")[0])
        if (not 0 <= time.time() - issued <= 900
                or approval(targets, self.part, limit, cost, issued) != self.confirm):
            raise ValueError("Approval expired or quote changed. Quote again and request fresh approval.")
        return result


def _fetch(args, urls):
    verify_scope(args.confirm, urls, args.part, args.limit, args.max_credits)
    provider = _ApprovedComments(args.part, args.confirm)
    # A refreshed quote, timeout or budget change must not rotate the key.
    identity = json.dumps(["comments", urls, args.limit, "popular"]).encode()
    return provider.fetch("comments", urls, tier="sba", limit=args.limit, sort="popular",
                          wait=False, poll=True, preflight=True, max_credits=args.max_credits,
                          idempotency_key="yr-comments-" + hashlib.sha256(identity).hexdigest())


def _report(env, urls: list[str], part: str, *, paid: bool, output=None) -> tuple[int, dict]:
    evidence = Evidence()
    for link in urls:
        evidence.source(link)
    rejected = 0
    for index, item in enumerate(env.items, 1):
        try:
            vid, _ = public_video(item.canonical_url or "")
        except ValueError:
            rejected += 1
            continue
        if item.platform != "tiktok" or item.item_type != "comment" or vid not in evidence.sources:
            rejected += 1
            continue
        evidence.add({"post_url": evidence.sources[vid]["post_url"], "status": "completed",
                      "comment_id": item.item_id or "", "text": item.text,
                      "author_handle": item.author_handle, "author_name": item.author_name,
                      "published_at": item.published_at or "", "likes": str(item.metrics.get("likes")),
                      "replies_count": str(item.metrics.get("comments"))}, f"R{index}")
    report = evidence.report(output)
    billing = env.billing
    amount = billing.get("charged_credits")
    unknown = billing.get("settlement_unknown") or type(amount) not in (int, float)
    pending = env.status in {"queued", "processing"} or billing.get("settlement_pending")
    complete = (env.status == "completed" and not rejected and not pending and not unknown
                and report["videos_with_comments"] == len(urls))
    report.update(part=part, source="REST" if paid else "public", requested_videos=len(urls),
                  rejected_items=rejected, status=env.status if env.status in {
                      "completed", "partial", "failed", "queued", "processing"} else "unknown",
                  settlement="pending" if pending else "unknown" if unknown else "reported",
                  charged_credits=None if unknown or pending else amount)
    if paid:
        report.update({k: billing[k] for k in CHARGE_FIELDS if k in billing})
    if paid and not complete:
        report["recovery"] = ("Check the original batch in the console. Never resubmit an uncertain job. "
                              "Keep the original state directory and account.")
    return (0 if complete else 2), report


def run(args) -> tuple[int, dict]:
    """Reject unrelated tier/config flags. Do not load dotenv, print errors or expose job IDs."""
    if (args.provider != "social" or args.base_url or args.state_file or args.stream or args.format != "json"
            or args.tier not in {"auto", "free", "local"}
            or (args.tier == "free" and args.step in {"quote", "fetch"})
            or (args.tier == "local" and args.step not in {"plan", "analyze"})):
        raise ValueError("Use this recipe with its own options. Use plan or analyze for local work.")
    try:
        if args.step == "analyze":
            if args.files.count("-") > 1:
                raise ValueError("Standard input can be read only once.")
            report = analyze_csv(args.files, args.evidence_csv)
            return (0 if report["unique_comments"] else 2), report
        groups, duplicates = _groups(args)
        if args.step == "plan":
            return 0, _plan(groups, duplicates, args.limit)
        if args.step == "trial":
            if not args.confirm_public:
                raise ValueError("Inspect plan first. Public reads require --confirm-public.")
            env = SocialFreeProvider().fetch("comments", groups["trial"], limit=args.limit, tier="free")
            return _report(env, groups["trial"], "trial", paid=False, output=args.evidence_csv)
        urls = groups[args.part]
        if not urls:
            raise ValueError("No remaining videos. Nothing sent.")
        if args.step == "quote":
            if args.mcp_result is not None:
                if args.mcp_result == args.links == "-":
                    raise ValueError("Standard input can be read only once.")
                raw = structured_quote(json.loads(read_input(args.mcp_result, 2 * 1024 * 1024).decode("utf-8-sig")))
                source = "batch_quote (import)"
            else:
                source, raw = estimate(urls, args.limit, use_mcp=args.mcp)
            return 0, quote_summary(source, raw, urls, args.part, args.limit)
        return _report(_fetch(args, urls), urls, args.part, paid=True)
    except SocialBatchError as exc:
        safe = {"budget_exceeded", "budget_unknown", "missing_api_key", "action_unavailable",
                "invalid_quote", "preflight_failed", "mcp_unavailable"}
        code = exc.code if isinstance(exc.code, str) and exc.code in safe else "service_unavailable"
        return 2, {"code": code, "error": "Check the quote, access and original batch before retrying."}
    except (csv.Error, UnicodeError, OSError, sqlite3.Error, json.JSONDecodeError, RecursionError):
        return 2, {"error": "Check input format, size and local file permissions. Output must be a new file."}
