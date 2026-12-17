"""Unified CLI entrypoint for yichen-research-skill."""

from __future__ import annotations

import argparse
import json
import re
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__, comment_evidence
from . import gap_quote
from .gap_review import Review
from .core.access import render_setup, setup_guide
from .core.doctor import render_doctor_markdown, run_doctor
from .core.interface import CHARGE_FIELDS, NormalizedItem, ResearchEnvelope, capture_inputs
from .core.normalize import render_envelope_markdown
from .core.registry import default_registry
from .core.state import IncrementalCursorStore, aggregate_for_agent
from .core.products import PRODUCTS, requested_products
from .core.provenance import enforce, nested_limits, restrictions
from .core.matrix import matrix_view, render_matrix
from .core.attribution import report_products
from .providers.social_free.catalog import (PLATFORM_FUNCTION_MATRIX, paid_availability,
                                             normalize_platform, parse_target_with_platform)
from .providers.social_free.http_utils import redact_secrets as _redact_secrets
from .providers.social_free.handoff import load_candidates, plan
from .providers.social_free.routes import SOURCES
from .providers.social_free import source_policy
from .providers.social_sba.client import ARTICLE_PRODUCTS, SocialBatchError
from .providers.social_sba.receipts import cli_delivery, confirm_delivery
from .providers.social_tiered.search_scope import (LIST_ACTIONS, canonical_queries,
                                                  filters_match, list_queries, query_options)


def _autoload_dotenv(dotenv_path: Optional[Path] = None) -> Dict[str, str]:
    """Load missing settings. Keep a disk-sourced paid key local to this registry."""
    # Ambient working directories may contain untrusted CLI, proxy or credential settings.
    if dotenv_path is None:
        return {}
    target = dotenv_path
    if not target.is_file():
        return {}
    provider_options: Dict[str, str] = {}
    try:
        for raw_line in target.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
                val = val[1:-1]
            if key and val and key not in os.environ:
                if key == "SOCIALBATCH_API_KEY":
                    provider_options.setdefault("api_key", val)
                else:
                    os.environ[key] = val
    except OSError:
        pass
    return provider_options


def _emit(payload: Any, as_markdown: bool = False, *, full_markdown: bool = False) -> None:
    if as_markdown and isinstance(payload, ResearchEnvelope):
        sys.stdout.write(render_envelope_markdown(payload, max_items=None if full_markdown else 50))
        return
    if hasattr(payload, "to_public_dict"):
        payload = payload.to_public_dict()
    elif hasattr(payload, "to_dict"):
        payload = payload.to_dict()
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        # Tried strictly first: a lenient stream would replace or drop characters and leave broken JSON behind.
        text.encode(getattr(sys.stdout, "encoding", None) or "utf-8")
    except (UnicodeError, LookupError):  # a stream that cannot show the text still gets the same JSON, escaped
        text = json.dumps(payload, ensure_ascii=True, indent=2) + "\n"
    sys.stdout.write(text)


def _report_products(env, args, *, original=None):
    batch = args.command == "batch"
    action = env.action if batch else args.command
    options = vars(args).copy()
    if action == "profiles":
        options["include_posts"] = not args.no_posts
    name = {"search": "query", "profiles": "targets", "posts": "urls", "comments": "urls",
            "preview": "url", "collection": "target", "hot": "platform"}.get(args.command)
    raw = options.get(name, [])
    if args.command in LIST_ACTIONS and (env.action == "search" or env.coverage.get("_jobs")):
        raw = list_queries(args.command, [raw], options)
        options = query_options(options, LIST_ACTIONS[args.command])
        action = "search"
    report_products(env, action, [raw] if isinstance(raw, str) else raw, options,
                    original=original, batch=batch)


def _acknowledge_output() -> None:
    if not confirm_delivery():
        print("The receipt could not be cleared. Check the original batch before retrying.", file=sys.stderr)


def _deliver(envelope: ResearchEnvelope, args: argparse.Namespace) -> int:
    """Do not mark unseen rows as read or release a batch on interrupted output."""
    if getattr(args, "commercial", False):
        for item in envelope.items:
            enforce(item.extra, True)
            if item.provider_id == "social_free" and item.platform == "reddit":
                raise ValueError("Free Reddit results are non-commercial.")
    original = envelope.items
    delivered = False

    def write(items, skipped):
        nonlocal delivered
        if args.state_file:
            envelope.items = items
            envelope.coverage.update(incremental_stream=args.stream, incremental_skipped_seen=skipped,
                                     incremental_new_items=len(items))
        _report_products(envelope, args, original=original)
        if getattr(args, "_gap_review", None) is not None and not envelope.billing.get("monid_alert"):
            args._gap_review.finish(envelope)
        _emit(envelope, as_markdown=args.format == "markdown", full_markdown=bool(args.state_file or envelope.coverage.get("history_pages")))
        sys.stdout.flush()
        delivered = True

    if args.state_file:
        store = IncrementalCursorStore(Path(args.state_file))
        try:
            store.filter_new(args.stream, envelope.items, before_commit=write)
        except OSError:
            if not delivered:
                raise
            # stdout already contains a complete JSON/Markdown result. Keep it
            # parseable, keep the receipt and report cursor failure separately.
            print("Cursor save failed. Preserve the output. Retry only with the same account and state directory.",
                  file=sys.stderr)
            return 2
    else:
        write(envelope.items, 0)
    _acknowledge_output()
    return 0 if envelope.status != "failed" else 2


def _saved_profile(item: NormalizedItem) -> bool:
    key = item.item_id
    if not (item.provider_id == "saved_public" and item.extra.get("public_source") == "ego"
            and item.item_type == "profile" and isinstance(key, str)
            and isinstance(item.title, str) and item.title and item.author_name == item.title
            and all(k in {"followers", "following", "likes"} and type(v) is int and v >= 0
                    for k, v in item.metrics.items())):
        return False
    if item.platform == "zhihu":
        return bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", key) and item.author_handle == key
                    and item.canonical_url == "https://www.zhihu.com/people/"+key)
    return bool(item.platform == "douyin" and re.fullmatch(r"MS4[\w-]{16,196}", key, re.ASCII)
                and item.author_id in (None, key) and item.canonical_url == "https://www.douyin.com/user/"+key
                and "followers" in item.metrics and "following" in item.metrics)


def _item_from_dict(raw: Dict[str, Any]) -> NormalizedItem:
    # Saved output is never a live provider. Check only the exported fields on import.
    public = (raw.get("provider_id") in (None, "social_free") and raw.get("source_domain") in (None, "social")
              and (raw.get("provider_id") == "social_free" or raw.get("source_tier") not in ("official", "sba")))
    item = NormalizedItem(
        source_domain=str(raw.get("source_domain") or "social"),
        provider_id="saved_public" if public else "saved_other",
        platform=str(raw.get("platform") or "unknown"),
        item_type=str(raw.get("item_type") or "post"),
        canonical_url=raw.get("canonical_url") or raw.get("url"),
        item_id=raw.get("item_id") or raw.get("id"),
        title=raw.get("title"),
        text=raw.get("text"),
        transcript=raw.get("transcript"),
        author_name=raw.get("author_name"),
        author_handle=raw.get("author_handle") or raw.get("author"),
        author_id=raw.get("author_id"),
        published_at=raw.get("published_at"),
        metrics=dict(raw.get("metrics") or {}),
        approx_metrics=dict(raw.get("approx_metrics") or {}),
        missing_fields=list(raw.get("missing_fields") or []),
        extra=dict(raw["extra"]) if isinstance(raw.get("extra"), dict) else {},
    )
    item.extra.update(restrictions(raw, free=public))
    proof = item.public_evidence()
    scope = item.extra.get("content_scope")
    if ((scope == "visible_profile" and not _saved_profile(item))
            or (scope == "post_author" and "corroborating_posts" not in proof)):
        item.metrics, item.approx_metrics = {}, {}
        item.extra["content_scope"] = "unverified"
    if (scope == "video_local_asr" or item.extra.get("transcript_source") == "local_whisper"):
        if "speech" not in proof:
            item.text, item.transcript = None, None
            item.extra.pop("transcript_source", None)
            item.extra["content_scope"] = "video_metadata" if proof.get("frame_loaded") else "unverified"
    if item.platform == "douyin" and scope in ("video_metadata", "video_frame_text"):
        item.text, item.transcript = None, None
    if scope == "video_frame_text" and "frame_text" not in proof:
        item.extra["content_scope"] = "video_metadata" if proof.get("frame_loaded") else "unverified"
    if ((scope == "video_metadata" and not proof.get("frame_loaded"))
            or (item.platform == "linkedin" and scope == "verified_profile" and not proof.get("profile_identity"))
            or (item.platform == "douyin" and scope == "extracted_text" and not proof.get("work_type"))):
        item.extra["content_scope"] = "unverified"
        if scope == "extracted_text":
            item.text = None
    if item.extra.get("content_scope") == "unverified":
        item.extra.pop("match_fields", None)
        item.extra.pop("query_match", None)
    return item


class _Once(argparse.Action):
    """Two values for one option are ambiguous. Refuse them instead of keeping the last."""
    def __call__(self, parser, namespace, values, option_string=None):
        mark = "_once_" + self.dest
        if getattr(namespace, mark, False):
            parser.error(f"{option_string} was given more than once.")
        setattr(namespace, mark, True)
        setattr(namespace, self.dest, values)


class _Tier(argparse.Action):
    """The tier may be written before or after the command, even twice. Only two different values are ambiguous."""
    def __call__(self, parser, namespace, values, option_string=None):
        place = "_tier_after" if self.default is argparse.SUPPRESS else "_tier_before"
        if getattr(namespace, place, values) != values:
            parser.error("--tier was given twice with different values.")
        setattr(namespace, place, values)
        setattr(namespace, self.dest, values)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yichen-research",
        description="Multi-platform social media research CLI for AI Agents (16 platforms, free-first).",
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    parser.add_argument("--provider", default="social", help="Provider ID or domain (default: social)")
    parser.add_argument("--tier", choices=["auto", "free", "official", "local", "sba"], default="auto", action=_Tier,
                        help="Routing tier (default: auto)")
    parser.add_argument("--base-url", default=None, help="Override API base URL")
    parser.add_argument("--format", choices=["json", "markdown"], default="json", help="Output format")
    parser.add_argument("--state-file", default=None, help="JSON cursor file for incremental dedup")
    parser.add_argument("--stream", default=None, help="Stream name when using --state-file")

    shared_opts = argparse.ArgumentParser(add_help=False)
    shared_opts.add_argument("--provider", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--tier", choices=["auto", "free", "official", "local", "sba"], default=argparse.SUPPRESS,
                             action=_Tier, help=argparse.SUPPRESS)
    shared_opts.add_argument("--base-url", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--format", choices=["json", "markdown"], default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--state-file", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--stream", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    for group in (parser, shared_opts):
        group.add_argument("--commercial", action="store_true", default=argparse.SUPPRESS,
                           help="Exclude restricted evidence and auxiliary free services. Verify underlying rights separately.")
        group.add_argument("--platform-only", action="store_true", default=argparse.SUPPRESS,
                           help="Free tier only. Block auxiliary hosts and external programs.")
        group.add_argument("--allow-source", action="append", choices=source_policy.OPT_IN, default=argparse.SUPPRESS,
                           help="Allow one additional recipient. Repeat for more. See sources.")
        group.add_argument("--no-index", "--no-public-index", action="store_true", default=argparse.SUPPRESS,
                           help="Free tier only. Disable all built-in public indexes")
        group.add_argument("--no-primary-index", action="store_true", default=argparse.SUPPRESS,
                           help=argparse.SUPPRESS)
        group.add_argument("--browser-read", action="store_true", default=argparse.SUPPRESS,
                           help="Opt into ego-flow for visible text on supported public posts and Zhihu or Douyin profiles in the free tier")
        group.add_argument("--allow-monid", action="store_true", default=argparse.SUPPRESS,
                           help="Allow Monid SFT to supplement short free searches on Reddit, YouTube or TikTok")
        group.add_argument("--free-source", choices=SOURCES, default=argparse.SUPPRESS,
                           help="Free tier only. Run one supplemental source without automatic failover")
        group.add_argument("--explain", action="store_true", default=argparse.SUPPRESS,
                           help="Free tier only. Show attempted routes, results and rate limits")

    sub = parser.add_subparsers(dest="command", required=True)
    p_proof = sub.add_parser("analyze-comments",
                             help="Offline. Deduplicate and cite detailed comment exports from any platform")
    p_proof.add_argument("--commercial", action="store_true", default=argparse.SUPPRESS,
                         help="Reject restricted evidence before writing output")
    p_proof.add_argument("files", nargs="+",
                         help="Detailed comment CSV files (csv_items), a saved plan-status JSON, or - for stdin")
    p_proof.add_argument("--evidence-csv", metavar="NEW_FILE", help="Save formula-safe evidence without overwriting")

    p_setup = sub.add_parser("setup", parents=[shared_opts], help="Show offline public sources, limits and official prerequisites")
    p_setup.add_argument("platform", nargs="?", default="all", help="Platform name, meta, or all (default)")
    sub.add_parser("sources", parents=[shared_opts], help="List auxiliary recipients, activation and usage restrictions offline")
    p_doc = sub.add_parser("doctor", parents=[shared_opts], help="Check readiness across Free, Official, and Paid tiers")
    p_doc.add_argument("--live", action="store_true", help="Read-only checks for the selected tier. Official probes may consume quota")

    p_prov = sub.add_parser("providers", parents=[shared_opts], help="List active research providers")
    p_prov.add_argument("--offline", action="store_true", help="Skip live capability refresh")

    p_matrix = sub.add_parser("matrix", parents=[shared_opts], help="Show 16 platforms × 9 products")
    from .core.verification import add_arguments as add_ledger_arguments
    add_ledger_arguments(p_matrix)
    p_matrix.add_argument("--platform", help="Filter by canonical platform or alias")
    p_matrix.add_argument("--product", choices=tuple(PRODUCTS), help="Show one product")
    p_matrix.add_argument("--rates", action="store_true", help="With --live, add public rates and per-target limits")
    p_matrix.add_argument("--live", action="store_true", help="Overlay current paid availability from public status")
    sub.add_parser("pricing", parents=[shared_opts], help="Fetch public credit pricing table (no key required)")
    sub.add_parser("status", parents=[shared_opts], help="Fetch platform availability status (no key required)")
    sub.add_parser("balance", parents=[shared_opts], help="Check credit balance and rate limits")

    from . import task_plan
    task_plan.register(sub, shared_opts)
    p_quote = sub.add_parser("quote", parents=[shared_opts], help="Zero-cost preflight validation and credit estimate")
    p_quote.add_argument("--action", required=True, choices=["post", "profile", "comments", "search"])
    p_quote.add_argument("--target", action="append", required=True, help="URL, profile target, or platform:query")
    p_quote.add_argument("--platform", default=None, help="Default platform for search queries")
    p_quote.add_argument("--search-type", choices=("posts", "accounts", "collection", "trending"), action=_Once)
    p_quote.add_argument("--limit", type=int)
    p_quote.add_argument("--intent", help="Send this public task to the free planner instead of pricing a raw action")
    task_plan.add_options(p_quote, task_plan.QUOTE_EXTRA)
    p_quote.add_argument("--include-transcript", action="store_true")
    p_quote.add_argument("--no-posts", action="store_true", help="Profiles: omit recent posts feed")

    p_hot = sub.add_parser("hot", parents=[shared_opts], help="Fetch live trending / hot lists")
    p_hot.add_argument("platform", help="Platform slug (douyin, bilibili, weibo, zhihu, kuaishou, xiaohongshu, tiktok, x, wechat, threads, youtube, reddit)")
    p_hot.add_argument("--board", default="all", action=_Once, help="Optional public sub-board")
    p_hot.add_argument("--region", action=_Once, help="Public regional chart only (e.g. US, JP, GB)")
    p_hot.add_argument("--limit", type=int, default=30)

    p_coll = sub.add_parser("collection", parents=[shared_opts], help="Fetch public collection, subreddit, list, channel, or daily feed")
    p_coll.add_argument("target", help="Target URL or platform:identifier (e.g. reddit:r/MachineLearning, zhihu:daily)")
    p_coll.add_argument("--platform", default=None)
    p_coll.add_argument("--feed-kind", default="all", choices=["all", "long", "shorts", "live", "popular", "posts"], help="YouTube feed filter")
    p_coll.add_argument("--limit", type=int, default=20)

    p_prev = sub.add_parser("preview", parents=[shared_opts], help="Zero-key single-URL public preview")
    p_prev.add_argument("url", help="Public post/video/article URL")
    p_prev.add_argument("--include-transcript", action="store_true")
    p_prev.add_argument("--include-media", action="store_true", help="Include direct media/audio URLs where available")
    p_prev.add_argument("--expand-thread", action="store_true", help="Expand full X thread")

    p_posts = sub.add_parser("posts", parents=[shared_opts], help="Fetch cleaned social posts or videos")
    p_posts.add_argument("urls", nargs="+")
    p_posts.add_argument("--platform", default=None)
    p_posts.add_argument("--include-transcript", action="store_true")
    for reader in (p_posts, p_quote):
        reader.add_argument("--transcript-budget-credits", type=int, action=_Once,
                            help="Total credits per video including the post, with --include-transcript only")
    p_posts.add_argument("--include-media", action="store_true", help="Include direct media/audio URLs where available")
    p_posts.add_argument("--expand-thread", action="store_true", help="Expand full X thread")
    p_posts.add_argument("--no-wait", action="store_true", help="Return batch_id immediately if queued")
    p_posts.add_argument("--idempotency-key", default=None, help="Optional idempotency key for safe retries")

    p_prof = sub.add_parser("profiles", parents=[shared_opts], help="Fetch creator/company profiles and recent posts")
    p_prof.add_argument("targets", nargs="+")
    p_prof.add_argument("--platform", default=None)
    p_prof.add_argument("--limit", type=int, default=20)
    p_prof.add_argument("--feed-kind", default="all", choices=["all", "long", "shorts", "live", "popular", "posts"])
    profile_scope = p_prof.add_mutually_exclusive_group()
    profile_scope.add_argument("--no-posts", action="store_true")
    profile_scope.add_argument("--with-posts", action="store_true", help="Explicitly buy account details plus posts")
    p_prof.add_argument("--no-wait", action="store_true")
    p_prof.add_argument("--idempotency-key", default=None)
    for reader in (p_prof, p_quote, p_posts):
        reader.add_argument("--products", help="WeChat articles: comma-separated content,metrics,comments (paid selection)")
    for reader in (p_prof, p_quote):
        reader.add_argument("--history-only", action="store_true",
                            help="List WeChat Official Account articles using wechat_mp:gh_... without a bio lookup")
        reader.add_argument("--cursor", help="Previous next_cursor for one WeChat profile with the same mode and limit")

    p_comm = sub.add_parser("comments", parents=[shared_opts], help="Fetch comments and replies")
    p_comm.add_argument("urls", nargs="+")
    p_comm.add_argument("--platform", default=None)
    p_comm.add_argument("--limit", type=int, default=20)
    p_comm.add_argument("--sort", default="popular", choices=["popular", "latest"])
    p_comm.add_argument("--include-replies", action="store_true", help="Expand Bilibili, YouTube or TikTok replies within the same item limit")
    p_comm.add_argument("--no-wait", action="store_true")
    p_comm.add_argument("--idempotency-key", default=None)

    p_srch = sub.add_parser("search", parents=[shared_opts], help="Cross-platform keyword, creator, company, job, or ad search")
    p_srch.add_argument("--query", action="append", required=True, help="Format: platform:keyword (or pair with --platform)")
    p_srch.add_argument("--platform", default=None)
    p_srch.add_argument("--search-type", default="content", action=_Once,
                        choices=["content", "user", "accounts", "topic", "company", "ads", "posts"],
                        help="LinkedIn defaults to jobs. Use posts for free public posts and articles.")
    p_srch.add_argument("--read-limit", type=int, default=2, help="Optional public body reads per query, 0 to 10")
    p_srch.add_argument("--recheck-cache", action="store_true",
                        help="On search outages, re-read supported public links stored with --cache-hours")
    p_srch.add_argument("--within", action="append", metavar="TYPE:TARGET",
                        help="Filter 1–3 post:, profile: or collection: sources. Use article: for embedded Channels leads")
    p_srch.add_argument("--location", default="", help="Optional location filter (e.g. LinkedIn jobs)")
    p_srch.add_argument("--region", default=None, help="Country for official ad searches")
    p_srch.add_argument("--limit", type=int, default=20)
    p_srch.add_argument("--sort", default="relevance", choices=["relevance", "latest", "popular"])
    p_srch.add_argument("--no-wait", action="store_true")
    p_srch.add_argument("--idempotency-key", default=None)

    for command in (p_srch, p_coll):
        command.add_argument("--plan", action="store_true", help="Offline site query and import schema for one free search")
        command.add_argument("--candidates", metavar="FILE", help="Use supplied public search JSON instead of indexes (- for stdin)")
        command.add_argument("--cache-hours", type=int, default=0, help="Opt in to historical public links on failure, 1–168 hours")

    for command in (p_hot, p_coll):
        command.add_argument("--no-wait", action="store_true")
        command.add_argument("--idempotency-key", action=_Once)

    for command in (p_posts, p_prof, p_comm, p_srch, p_hot, p_coll):
        command.add_argument("--max-credits", type=int, action=_Once,
                             help="Approve a paid fallback up to this many credits (default off)")
        follow = command.add_mutually_exclusive_group()
        follow.add_argument("--review-gaps", action="store_true", default=None,
                            help="Group public evidence gaps locally, without quoting or spending")
        command.add_argument("--inputs", action=_Once, help="Eligible input numbers, e.g. 1,3 (quote only)")
        recover = command.add_mutually_exclusive_group()
        recover.add_argument("--close-unsubmitted", action="store_true",
                             help="Seal an unanswered guarded request only if never accepted. Never cancel or submit.")
        recover.add_argument("--retry-unconfirmed", action="store_true",
                             help="Retry only a pending request with its original key, body and approved budget")
        command.add_argument("--recover-batch", action=_Once,
                             help="Look up an existing supplement with --fill-gaps, never submit")
        follow.add_argument("--quote-gaps", metavar="PLAN", action=_Once,
                            help="Share only the selected public inputs for a keyless quote. No job or charge")
        follow.add_argument("--fill-gaps", metavar="CONFIRMATION", action=_Once,
                            help="After approval, fetch the quoted subset only. Requires --max-credits")

    p_bat = sub.add_parser("batch", parents=[shared_opts], help="Retrieve a queued/completed batch by batch_id")
    p_bat.add_argument("batch_id")
    p_bat.add_argument("--offset", type=int, default=0, help="Resume at next_offset instead of reading earlier pages")
    p_bat.add_argument("--wait", action="store_true", help="Wait for an accepted job to finish")

    p_agg = sub.add_parser("aggregate", parents=[shared_opts], help="Compress saved results JSON within an Agent token budget")
    p_agg.add_argument("input_json", help="Path to a saved JSON file")
    p_agg.add_argument("--token-budget", type=int, default=8000)
    p_agg.add_argument("--top-n", type=int, default=15)

    merge = sub.add_parser("merge-gaps", help="Combine a saved public review and its settled supplement offline")
    merge.add_argument("--commercial", action="store_true", default=argparse.SUPPRESS,
                       help="Reject restricted evidence in both the review and supplement.")
    merge.add_argument("--original-supplement", help="Original saved response for legacy batches")
    merge.add_argument("free_json")
    merge.add_argument("supplement_json")

    return parser


def _require_client(provider: Any, command_name: str) -> Any:
    client = getattr(provider, "client", None)
    if client is None:
        raise ValueError(f"Provider '{getattr(provider, 'provider_id', 'unknown')}' does not support '{command_name}'.")
    return client


def main(argv: Optional[List[str]] = None) -> int:
    with cli_delivery(), capture_inputs():
        return _run(argv)


def _run(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if len({getattr(args, name) for name in ("_tier_before", "_tier_after") if hasattr(args, name)}) > 1:
        parser.error("--tier was given twice with different values.")
    as_md = args.format == "markdown"
    has_cursor = bool(args.state_file and args.stream)
    provider_options: Dict[str, str] = {}

    try:
        args.provider = args.provider.strip().lower()
        explicit_tiers = {"social_free": "free", "social_official": "official",
                          "social_local": "local", "social_sba": "sba"}
        forced = explicit_tiers.get(args.provider)
        if forced:
            if args.tier not in {"auto", forced}:
                raise SocialBatchError(f"Conflicting options: --provider {args.provider} and --tier {args.tier}.",
                                       status_code=400, code="tier_conflict")
            args.tier = forced
        args.commercial = getattr(args, "commercial", False)
        platform_only = getattr(args, "platform_only", False)
        sharing = getattr(args, "allow_source", [])
        if args.command == "sources":
            _emit(source_policy.catalog())
            return 0
        if (sharing or platform_only) and (args.tier != "free" or args.command not in
                {"search", "collection", "posts", "profiles", "comments", "preview", "hot", "doctor"}):
            raise ValueError("Use sharing options only on --tier free reads.")
        if args.commercial and (args.tier == "local" or (args.tier == "auto" and getattr(args, "max_credits", None))):
            raise ValueError("Choose an explicit authorised tier for commercial work. No automatic purchases.")
        if (platform_only or args.commercial) and (sharing or any(getattr(args, flag, None) for flag in
                ("browser_read", "allow_monid", "free_source", "cache_hours", "candidates", "within"))):
            raise ValueError("Do not combine platform-only or commercial reads with external helpers or cached links.")
        if args.command == "quote" and args.intent is None:
            from . import task_plan
            if args.check_reuse or any(vars(args)[k] is not None for k in task_plan.QUOTE_EXTRA):
                raise ValueError("Planner options require quote --intent or plan.")
            if args.limit is None:
                args.limit = 20
        if args.command == "profiles":
            if args.with_posts and (args.history_only or args.products):
                raise ValueError("Select a single profile scope.")
            if ((args.tier == "sba" or (args.tier == "auto" and args.max_credits))
                    and not (args.no_posts or args.with_posts or args.history_only or args.products or args.cursor)
                    and not (args.fill_gaps or args.recover_batch)):
                raise ValueError("Plan the task first. For exact paid profiles specify --no-posts, --with-posts, --history-only or --products.")
        page_options = {}
        budget = getattr(args, "transcript_budget_credits", None)
        if budget is not None:
            if (not args.include_transcript or getattr(args, "action", "post") != "post"
                    or not 1 <= budget <= 10**10):
                raise ValueError("Use --transcript-budget-credits 1..10000000000 with --include-transcript on posts.")
            page_options["transcript_budget_credits"] = budget
        if args.command == "quote" and args.search_type is not None:
            if args.action != "search" or args.intent is not None:
                raise ValueError("--search-type requires a raw search quote.")
            mode = "content" if args.search_type == "posts" else args.search_type
            args.target = canonical_queries(args.target, mode, args.platform)
            args.platform = None
            page_options["search_type"] = mode
        if args.command == "search" and args.search_type == "accounts":
            args.search_type = "user"  # public providers and offline discovery use this spelling
        if args.command == "quote" and args.intent is not None:
            if not args.intent.strip() or any((args.no_posts, args.products, args.include_transcript, args.history_only, args.cursor)):
                raise ValueError("Use plan with the complete intent instead of mixing raw options.")
        if getattr(args, "products", None) is not None:
            products = [p.strip() for p in args.products.split(",")]
            allowed = ARTICLE_PRODUCTS
            if any(p not in allowed for p in products):
                raise ValueError("Choose content, metrics and/or comments for --products.")
            if args.command == "quote":
                if args.action not in ("profile", "post"):
                    raise ValueError("Use quote --action post or profile with --products.")
            elif args.tier != "sba":
                raise ValueError("Use --tier sba after approving the quote and --max-credits.")
            if getattr(args, "include_transcript", False) or getattr(args, "no_posts", False):
                raise ValueError("Article products require posts without transcription.")
            if (args.command == "profiles" or getattr(args,"action",None) == "profile") and not 4 <= args.limit <= 100:
                raise ValueError("Account products require 4–100 articles.")
            page_options["products"] = [p for p in allowed if p in products]
        if getattr(args, "history_only", False) or getattr(args, "cursor", None) is not None:
            if args.command == "quote" and (args.action != "profile" or args.include_transcript):
                raise ValueError("Article history requires quote --action profile without --include-transcript.")
            if args.command == "profiles" and args.tier != "sba":
                raise ValueError("Use --tier sba profiles for WeChat history, after approving the quote and --max-credits.")
            if args.no_posts or not 1 <= args.limit <= (100 if "products" in page_options else 50) or getattr(args, "feed_kind", "all") != "all":
                raise ValueError("WeChat history requires posts, default filters and --limit from 1 to 50.")
            if args.history_only and args.limit > 30:
                raise ValueError("Use at most 30 directory entries, then continue with --cursor.")
            if args.history_only:
                page_options["history_only"] = True
            if args.cursor is not None:
                page_options["cursor"] = args.cursor
        gap_quote.validate_flags(args)
        cache_hours = getattr(args, "cache_hours", 0)
        within = getattr(args, "within", None)
        supplied = getattr(args, "candidates", None)
        offline_plan = getattr(args, "plan", False)
        no_index = getattr(args, "no_index", False)
        no_primary_index = getattr(args, "no_primary_index", False)
        if no_primary_index:
            no_index = True
            print("--no-primary-index now disables all built-in indexes. Use --no-index.", file=sys.stderr)
        if "anysearch" in sharing and no_index:
            raise ValueError("Cannot allow AnySearch with --no-index.")
        explain = getattr(args, "explain", False)
        source = getattr(args, "free_source", "")
        browser_read = getattr(args, "browser_read", False)
        allow_monid = getattr(args, "allow_monid", False)
        if getattr(args, "inputs", None) is not None and not getattr(args, "quote_gaps", None):
            raise ValueError("--inputs requires --quote-gaps.")
        if getattr(args, "recover_batch", None) is not None and not getattr(args, "fill_gaps", None):
            raise ValueError("--recover-batch requires --fill-gaps.")
        if (getattr(args, "retry_unconfirmed", False) or getattr(args, "close_unsubmitted", False)) and (
                args.review_gaps or args.quote_gaps or args.recover_batch is not None
                or not args.max_credits or (not args.fill_gaps and args.tier != "sba")):
            raise ValueError("Retry requires the original budget and either --tier sba or --fill-gaps.")
        if getattr(args, "quote_gaps", None) or getattr(args, "fill_gaps", None):
            allow_monid = args.allow_monid = False
            if source == "monid":
                source = args.free_source = ""
        if allow_monid or source == "monid":
            if (args.tier != "free" or args.command not in {"search", "posts", "profiles", "comments", "collection"}
                    or allow_monid and (source or args.command != "search") or no_index
                    or browser_read or supplied is not None or within or cache_hours or has_cursor or offline_plan
                    or getattr(args, "sort", "relevance") != ("popular" if args.command == "comments" else "relevance")
                    or getattr(args, "search_type", "content") != "content"
                    or getattr(args, "include_media", False) or getattr(args, "include_replies", False)):
                raise ValueError("Use Monid only for public free reads with default filters and no history or imports.")
        if browser_read and (source or args.tier != "free" or args.command not in {"posts", "profiles", "preview", "search"}
                             or offline_plan or within or has_cursor or cache_hours):
            raise ValueError("Use --browser-read with --tier free posts, profiles, preview or search without history or cursors.")
        if source and (args.tier != "free" or args.command not in {
                "search", "collection", "posts", "profiles", "comments", "preview", "hot"}
                or offline_plan or supplied is not None or within or cache_hours or has_cursor):
            raise ValueError("--free-source requires one free read mode without plans, imports, history or cursors.")
        if (cache_hours or supplied is not None or offline_plan or no_index or no_primary_index or explain or within) and (
                args.tier != "free" or args.command not in
                {"search", "collection", "doctor", "posts", "profiles", "comments", "preview", "hot"}):
            raise ValueError("Recovery options require --tier free on a read or doctor command.")
        if args.command == "search" and args.search_type == "posts" and args.tier != "free":
            raise ValueError("LinkedIn public post discovery requires --tier free.")
        if within and (offline_plan or supplied is not None or cache_hours or args.state_file or len(args.query) != 1
                       or args.sort != "relevance" or args.search_type != "content" or args.location or args.region):
            raise ValueError("Use --within with one public content query and no location, plan, import, history or cursor.")
        if not 0 <= cache_hours <= 168:
            raise ValueError("cache-hours must be between 0 and 168.")
        recheck = getattr(args, "recheck_cache", False)
        if recheck:
            from .providers.social_free.handoff import bare_link_supported
            if (args.tier != "free" or not cache_hours or args.read_limit <= 0
                    or not all(bare_link_supported(parse_target_with_platform(q, args.platform)[0], args.search_type)
                               for q in args.query)):
                raise ValueError("--recheck-cache needs free content (X, Instagram, Facebook or Threads) or user "
                                 "(Weibo or LinkedIn) searches, positive --cache-hours and positive --read-limit.")
        if cache_hours and (getattr(args, "location", "") or getattr(args, "region", None)
                            or getattr(args, "sort", "relevance") != "relevance"
                            or getattr(args, "feed_kind", "all") != "all" or args.state_file):
            raise ValueError("History requires default filters and cannot advance an incremental cursor.")
        if offline_plan or supplied is not None:
            if ((offline_plan and supplied is not None) or cache_hours or args.state_file
                    or getattr(args, "sort", "relevance") != "relevance"):
                raise ValueError("Use one recovery mode with default sort order and no history or cursor.")
            schema = plan(args)
            if offline_plan:
                schema["requested_products"] = requested_products(args.command, vars(args))
                if (schema["input"]["platform"] == "linkedin" and schema["input"]["mode"] == "content"):
                    schema["requested_products"] = ()
                _emit(schema)
                return 0
            candidates = load_candidates(supplied, schema["input"])
        if not 0 <= getattr(args, "read_limit", 0) <= 10:
            raise ValueError("read-limit must be between 0 and 10.")
        limit = getattr(args, "limit", None)
        if (limit is not None and limit < 1) or getattr(args, "offset", 0) < 0:
            raise ValueError("Limit must be positive and offset non-negative.")
        if getattr(args, "max_credits", None) is not None and args.max_credits < 0:
            raise ValueError("Credit ceiling must be non-negative.")
        if args.command == "analyze-comments":
            code, result = comment_evidence.run(args)
            _emit(result)
            return code
        if getattr(args, "quote_gaps", None) is not None:
            _emit(gap_quote.quote_gaps(args))
            return 0
        if (args.tier == "sba" and hasattr(args, "max_credits") and not args.max_credits
                and not (args.command == "run-plan" and args.check_reuse)):
            raise SocialBatchError("Paid requests require an approved positive --max-credits budget.",
                                   code="budget_required")
        if bool(args.state_file) != bool(args.stream):
            raise ValueError("Use --state-file and --stream together.")
        if has_cursor and args.command in {"search", "collection", "posts", "profiles", "comments", "preview", "hot", "batch"}:
            IncrementalCursorStore(Path(args.state_file)).validate()
        if args.command == "setup":
            guide = setup_guide(args.platform)
            if as_md:
                sys.stdout.write(render_setup(guide))
            else:
                _emit(guide)
            return 0
        if args.command == "merge-gaps":
            from .gap_merge import merge_gaps
            free, paid = (json.loads(Path(name).read_text(encoding="utf-8"))
                          for name in (args.free_json, args.supplement_json))
            if args.original_supplement:
                original = json.loads(Path(args.original_supplement).read_text(encoding="utf-8"))
                if (not isinstance(original, dict) or not isinstance(paid, dict)
                        or not original.get("batch_id") or not paid.get("billing", {}).get("batch_lookup")
                        or any(original.get(k) != paid.get(k) for k in ("action", "batch_id"))
                        or original.get("items") and original["items"] != paid.get("items")
                        or any(k in paid and paid[k] != original.get(k)
                               for k in ("supplement_inputs", "supplement_plan"))):
                    raise ValueError("Check the original receipt, batch ID and results.")
                for field in ("supplement_inputs", "supplement_plan"):
                    paid[field] = original.get(field)
                paid.update(nested_limits(original))
            _emit(merge_gaps(free, paid, commercial=args.commercial))
            return 0
        if args.tier != "free" and args.command != "aggregate" and (args.command != "matrix" or args.live):
            provider_options = _autoload_dotenv()
        if args.command == "matrix":
            if args.rates and not args.live:
                raise ValueError("--rates needs --live to read public prices.")
            platform = normalize_platform(args.platform)
            if args.platform is not None and platform not in PLATFORM_FUNCTION_MATRIX:
                raise ValueError("Unknown platform. Run matrix without --platform to list platforms.")
            matrix = PLATFORM_FUNCTION_MATRIX
            if args.live:
                if args.tier in {"free", "official", "local"}:
                    raise ValueError("matrix --live reads the paid service's public status. Omit --live for offline use.")
                client = default_registry(base_url=args.base_url, include_local=False).get("social_sba").client
                matrix = paid_availability(client.status(), client.pricing() if args.rates else None)
            from .core.verification import apply_ledger
            view = apply_ledger(matrix_view(matrix, platform, args.product), args, matrix, _item_from_dict)
            if as_md:
                sys.stdout.write(render_matrix(view, live=args.live))
            else:
                _emit(view)
            return 0

        if args.command == "aggregate":
            raw = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
                raise ValueError("Input JSON must be an object containing an 'items' list.")
            items = [_item_from_dict(it) for it in raw["items"] if isinstance(it, dict)]
            parent = restrictions(raw)
            enforce(parent, args.commercial)
            for item in items:
                item.extra.update(parent)
                enforce(item.extra, args.commercial)
            summary = aggregate_for_agent(items, token_budget=args.token_budget, top_n=args.top_n)
            # Keep evidence gaps and recovery information when shortening a public result.
            source = {key: raw[key] for key in ("status", "batch_id", "next_offset", "warnings", "follow_up",
                                               "supplement_inputs", "review_required", "history_status", "product_delivery",
                                               "input_delivery", "product_gaps",
                                               "next_cursor", "has_more", "history_pages", "article_count")
                      if key in raw}
            if isinstance(raw.get("billing"), dict):
                billing = raw["billing"]
                source["billing"] = {k: billing[k] for k in ("charged_credits", "charged_usd", "settlement")
                                     if k in billing}
                source["billing"].update({k: billing[k] for k in CHARGE_FIELDS
                                          if type(billing.get(k)) in (bool, int, float)})
            if isinstance(raw.get("errors"), list) and raw["errors"]:
                source["error_count"] = len(raw["errors"])
            if source:
                summary["source"] = source
            _emit(summary)
            return 0

        # Public discovery never exposes optional private local bridge IDs.
        reg = default_registry(base_url=args.base_url, include_local=False, **provider_options)

        if sharing or platform_only or args.commercial:
            free = reg.get("social_free")
            free.allow_sources = tuple(sharing)
            free.commercial = args.commercial
            free.platform_only = platform_only
            if args.commercial and args.tier == "auto" and reg.get("social").local.auto_enabled:
                raise ValueError("Select an explicit tier without local bridges for commercial work.")
        reg.get("social_sba").receipt_dir = Path(os.environ.get("YICHEN_RESEARCH_STATE_DIR") or ".research-state").absolute()
        if getattr(args, "fill_gaps", None) is not None:
            return _deliver(gap_quote.fill_gaps(args, reg.get("social_sba")), args)
        if getattr(args, "review_gaps", False):
            if args.tier == "auto" and reg.get("social").local.auto_enabled:
                raise ValueError("Keep private bridges separate. Use --tier free for an explicitly public review.")
            args._gap_review = Review(args)
            reg.get("social_free").gap_review = args._gap_review

        if args.tier == "free" and (allow_monid or browser_read or source or explain or no_index or no_primary_index or cache_hours or supplied is not None or within):
            free = reg.get("social_free")
            free.within = within or []
            free.no_index = bool(no_index or within)
            free.no_primary_index = no_primary_index
            free.explain = explain
            free.free_source = source
            free.allow_monid = allow_monid
            free.browser_read = browser_read
            free.cache_hours = cache_hours
            free.recheck_cache = recheck
            if supplied is not None:
                free.candidates = candidates

        if args.command == "doctor":
            rep = run_doctor(reg, live=bool(args.live), tier=args.tier)
            if as_md:
                sys.stdout.write(render_doctor_markdown(rep))
            else:
                _emit(rep)
            return 0 if rep.get("ok", True) else 2

        if args.command == "providers":
            caps = [
                {
                    "provider_id": c.provider_id,
                    "domain": c.domain,
                    "actions": c.actions,
                    "products": c.products,
                    "configured": c.configured,
                    "requires_api_key": c.requires_api_key,
                    "platforms": c.platforms,
                    "paused_actions": c.paused_actions,
                }
                for c in reg.list_capabilities(refresh=not args.offline and args.tier in {"auto", "sba"})
            ]
            _emit({"active_providers": caps})
            return 0

        provider = reg.get("social_tiered" if args.provider == "social_local" else args.provider)
        eff_tier = args.tier
        if args.command in {"pricing", "status", "balance", "quote", "batch", "plan", "run-plan", "plan-status"} and eff_tier in {"free", "official", "local"}:
            raise SocialBatchError(
                f"Conflicting options: '{args.command}' queries paid batch service and cannot be used with --tier {eff_tier}.",
                status_code=400,
                code="tier_conflict",
            )

        if args.command in {"plan", "run-plan", "plan-status"}:
            from . import task_plan
            _emit(task_plan.execute(_require_client(provider, args.command), args))
            return 0
        if args.command == "pricing":
            data = _require_client(provider, "pricing").pricing()
            slim = {
                k: data[k]
                for k in ("currency", "credit_usd", "credits_per_usd", "page_size", "signup_bonus_credits",
                          "paging_note", "stt_per_minute_credits", "stt_note", "platforms")
                if k in data
            }
            _emit(slim or data)
            return 0
        if args.command == "status":
            _emit(_require_client(provider, "status").status())
            return 0
        if args.command == "balance":
            acct = _require_client(provider, "balance").account()
            # Never emit personal email or user_id PII into Agent stdout.
            safe_acct = {
                k: acct[k]
                for k in (
                    "balance_credits",
                    "reserved_credits",
                    "available_credits",
                    "balance_usd",
                    "available_usd",
                    "rate_limit",
                    "rate_limit_per_min",
                    "plan",
                )
                if k in acct
            }
            _emit(safe_acct)
            return 0
        if args.command == "quote":
            if args.intent is not None:
                from . import task_plan
                _emit(task_plan.execute(_require_client(provider, "plan"), args))
                return 0
            q = provider.quote(
                args.action,
                args.target,
                platform=args.platform,
                limit=args.limit,
                include_transcript=True if args.include_transcript else None,
                include_posts=(not args.no_posts) if args.action == "profile" else None,
                **page_options,
            )
            terms = q.to_public_dict()
            terms["requested_products"] = requested_products(args.action, dict(page_options,
                include_transcript=args.include_transcript, include_posts=not args.no_posts))
            _emit(terms)
            return 0
        if args.command == "preview":
            env = provider.fetch(
                "preview",
                [args.url],
                include_transcript=args.include_transcript,
                include_media=args.include_media,
                expand_thread=args.expand_thread,
                tier=eff_tier,
            )
            return _deliver(env, args)
        execution = {"preflight": True, "max_credits": getattr(args, "max_credits", None)}
        if getattr(args, "retry_unconfirmed", False):
            execution["_retry"] = True
        if getattr(args, "close_unsubmitted", False):
            execution["_close"] = True
        if args.command in LIST_ACTIONS or (args.command == "search" and args.search_type == "user"):
            mode = LIST_ACTIONS.get(args.command, "accounts")
            if args.provider == "social_free":
                provider = reg.get("social_tiered")  # same public provider, with list identity checks
            execution.update(limit=args.limit, tier=eff_tier, wait=not args.no_wait,
                             idempotency_key=args.idempotency_key)
            if eff_tier == "sba":
                if not filters_match(vars(args)):
                    raise ValueError("This paid search cannot apply the requested filters.")
                if args.command == "search":
                    targets = canonical_queries(args.query, mode, args.platform)
                else:
                    targets = list_queries(args.command, [args.platform if args.command == "hot" else args.target], vars(args))
                return _deliver(provider.search(targets, search_type=mode, **execution), args)
            if args.command in LIST_ACTIONS:
                if args.command == "hot":
                    targets = [args.platform]
                    execution.update(board=args.board)
                    if args.region is not None:
                        execution["region"] = args.region
                else:
                    targets = [args.target]
                    execution.update(platform=args.platform, feed_kind=args.feed_kind)
                return _deliver(provider.fetch(args.command, targets, **execution), args)
            return _deliver(provider.search(args.query, platform=args.platform, search_type=args.search_type,
                                            read_limit=args.read_limit, location=args.location, region=args.region,
                                            sort=args.sort, **execution), args)
        if args.command == "posts":
            env = provider.fetch(
                "post",
                args.urls,
                **execution,
                **page_options,
                platform=args.platform,
                include_transcript=args.include_transcript,
                include_media=args.include_media,
                expand_thread=args.expand_thread,
                wait=not args.no_wait,
                idempotency_key=args.idempotency_key,
                tier=eff_tier,
            )
            return _deliver(env, args)
        if args.command == "profiles":
            env = provider.fetch(
                "profile",
                args.targets,
                **execution,
                platform=args.platform,
                include_posts=not args.no_posts,
                **page_options,
                feed_kind=args.feed_kind,
                limit=args.limit,
                wait=not args.no_wait,
                idempotency_key=args.idempotency_key,
                tier=eff_tier,
            )
            return _deliver(env, args)
        if args.command == "comments":
            env = provider.fetch(
                "comments",
                args.urls,
                **execution,
                platform=args.platform,
                limit=args.limit,
                sort=args.sort,
                include_replies=args.include_replies,
                wait=not args.no_wait,
                idempotency_key=args.idempotency_key,
                tier=eff_tier,
            )
            return _deliver(env, args)
        if args.command == "search":
            env = provider.search(
                args.query,
                platform=args.platform,
                search_type=args.search_type,
                read_limit=args.read_limit,
                location=args.location,
                region=args.region,
                limit=args.limit,
                sort=args.sort,
                wait=not args.no_wait,
                idempotency_key=args.idempotency_key,
                tier=eff_tier,
                **execution,
            )
            return _deliver(env, args)
        if args.command == "batch":
            if not hasattr(provider, "fetch_batch"):
                raise ValueError(f"Provider '{getattr(provider, 'provider_id', 'unknown')}' does not support 'batch'.")
            if args.offset and args.wait:
                raise ValueError("Use --offset only on a finished batch.")
            env = provider.fetch_batch(args.batch_id, offset=args.offset, wait=args.wait)
            return _deliver(env, args)

    except (SocialBatchError, KeyError, ValueError, OSError, sqlite3.Error, NotImplementedError) as exc:
        err: Dict[str, Any] = {"ok": False, "error": _redact_secrets(exc)}
        if isinstance(exc, SocialBatchError):
            if exc.status_code is not None:
                err["status_code"] = exc.status_code
            if exc.code:
                err["code"] = exc.code
            if exc.code == "invalid_quote" and exc.payload.get("invalid_details"):
                err["invalid_details"] = exc.payload["invalid_details"]
        _emit(err)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
