"""Unified CLI entrypoint for yichen-research-skill."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .core.access import render_setup, setup_guide
from .core.doctor import render_doctor_markdown, run_doctor
from .core.interface import NormalizedItem, ResearchEnvelope
from .core.normalize import render_envelope_markdown
from .core.registry import default_registry
from .core.state import IncrementalCursorStore, aggregate_for_agent
from .providers.social_free.catalog import PLATFORM_FUNCTION_MATRIX, paid_availability
from .providers.social_free.http_utils import redact_secrets as _redact_secrets
from .providers.social_free.handoff import load_candidates, plan
from .providers.social_free.routes import SOURCES
from .providers.social_sba.client import SocialBatchError


def _autoload_dotenv(dotenv_path: Optional[Path] = None) -> None:
    """Load simple KEY=VALUE lines from `./.env` if present without overriding existing env vars."""
    target = dotenv_path or (Path.cwd() / ".env")
    if not target.is_file():
        return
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
                os.environ[key] = val
    except OSError:
        pass


def _emit(payload: Any, as_markdown: bool = False, *, full_markdown: bool = False) -> None:
    if as_markdown and isinstance(payload, ResearchEnvelope):
        sys.stdout.write(render_envelope_markdown(payload, max_items=None if full_markdown else 50))
        return
    if hasattr(payload, "to_public_dict"):
        payload = payload.to_public_dict()
    elif hasattr(payload, "to_dict"):
        payload = payload.to_dict()
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _render_matrix_markdown(matrix: Dict[str, Any]) -> str:
    lines = [
        "# 16 Social Platforms — Capability Matrix",
        "",
        "| Platform | Public | Limited | Official (authorization) | Paid | Paused |",
        "|---|---|---|---|---|---|",
    ]
    for slug, row in matrix.items():
        def cell(key: str) -> str:
            return "unknown" if row.get(key) is None else ", ".join(row[key]) or "-"
        paid = "paid_available" if "paid_available" in row else "paid"
        paused = cell("paid_paused") if "paid_paused" in row else "unchecked"
        lines.append(f"| `{slug}` ({row['name']}) | {cell('native')} | {cell('limited')} | {cell('official')} | {cell(paid)} | {paused} |")
    lines.extend(["", "Limited results can be excerpts, indexed links or previews. "
                  "Meta ad search requires explicit ads mode and authorized access. "
                  "Use doctor --live for per-platform samples.", ""])
    return "\n".join(lines)


def _apply_cursor(envelope: ResearchEnvelope, state_file: Optional[str], stream: Optional[str]) -> ResearchEnvelope:
    if not state_file or not stream:
        return envelope
    store = IncrementalCursorStore(Path(state_file))
    new_items, skipped = store.filter_new(stream, envelope.items, commit=True)
    envelope.items = new_items
    envelope.coverage["incremental_stream"] = stream
    envelope.coverage["incremental_skipped_seen"] = skipped
    envelope.coverage["incremental_new_items"] = len(new_items)
    return envelope


def _item_from_dict(raw: Dict[str, Any]) -> NormalizedItem:
    return NormalizedItem(
        source_domain=str(raw.get("source_domain") or "social"),
        provider_id=str(raw.get("provider_id") or "social"),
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
        extra=dict(raw.get("extra") or {}),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yichen-research",
        description="Multi-platform social media research CLI for AI Agents (16 platforms, free-first).",
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    parser.add_argument("--provider", default="social", help="Provider ID or domain (default: social)")
    parser.add_argument("--tier", choices=["auto", "free", "official", "local", "sba"], default="auto", help="Routing tier (default: auto)")
    parser.add_argument("--base-url", default=None, help="Override API base URL")
    parser.add_argument("--format", choices=["json", "markdown"], default="json", help="Output format")
    parser.add_argument("--state-file", default=None, help="JSON cursor file for incremental dedup")
    parser.add_argument("--stream", default=None, help="Stream name when using --state-file")

    shared_opts = argparse.ArgumentParser(add_help=False)
    shared_opts.add_argument("--provider", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--tier", choices=["auto", "free", "official", "local", "sba"], default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--base-url", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--format", choices=["json", "markdown"], default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--state-file", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--stream", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    for group in (parser, shared_opts):
        group.add_argument("--no-index", "--no-public-index", action="store_true", default=argparse.SUPPRESS,
                           help="Free tier only. Disable all built-in public indexes")
        group.add_argument("--no-primary-index", action="store_true", default=argparse.SUPPRESS,
                           help="Free tier only. Disable the two primary indexes, keeping the anonymous fallback")
        group.add_argument("--browser-read", action="store_true", default=argparse.SUPPRESS,
                           help="Opt into ego-flow for visible text on supported public posts and Zhihu profiles in the free tier")
        group.add_argument("--free-source", choices=SOURCES, default=argparse.SUPPRESS,
                           help="Free tier only. Run one supplemental source without automatic failover")
        group.add_argument("--explain", action="store_true", default=argparse.SUPPRESS,
                           help="Free tier only. Show attempted routes, results and rate limits")

    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", parents=[shared_opts], help="Show offline public sources, limits and official prerequisites")
    p_setup.add_argument("platform", nargs="?", default="all", help="Platform name, meta, or all (default)")
    p_doc = sub.add_parser("doctor", parents=[shared_opts], help="Check readiness across Free, Official, and Paid tiers")
    p_doc.add_argument("--live", action="store_true", help="Read-only checks for the selected tier. Official probes may consume quota")

    p_prov = sub.add_parser("providers", parents=[shared_opts], help="List active research providers")
    p_prov.add_argument("--offline", action="store_true", help="Skip live capability refresh")

    p_matrix = sub.add_parser("matrix", parents=[shared_opts], help="Show 16-platform capability matrix")
    p_matrix.add_argument("--live", action="store_true", help="Overlay current paid availability from public status")
    sub.add_parser("pricing", parents=[shared_opts], help="Fetch public credit pricing table (no key required)")
    sub.add_parser("status", parents=[shared_opts], help="Fetch platform availability status (no key required)")
    sub.add_parser("balance", parents=[shared_opts], help="Check credit balance and rate limits")

    p_quote = sub.add_parser("quote", parents=[shared_opts], help="Zero-cost preflight validation and credit estimate")
    p_quote.add_argument("--action", required=True, choices=["post", "profile", "comments", "search"])
    p_quote.add_argument("--target", action="append", required=True, help="URL, profile target, or platform:query")
    p_quote.add_argument("--platform", default=None, help="Default platform for search queries")
    p_quote.add_argument("--limit", type=int, default=20)
    p_quote.add_argument("--include-transcript", action="store_true")
    p_quote.add_argument("--no-posts", action="store_true", help="Profiles: omit recent posts feed")

    p_hot = sub.add_parser("hot", parents=[shared_opts], help="Fetch live trending / hot lists")
    p_hot.add_argument("platform", help="Platform slug (douyin, bilibili, weibo, zhihu, kuaishou, xiaohongshu, tiktok, x, wechat, threads, youtube, reddit)")
    p_hot.add_argument("--board", default="all", help="Optional sub-board")
    p_hot.add_argument("--region", default="US", help="Region code (e.g. US, JP, GB)")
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
    p_posts.add_argument("--include-media", action="store_true", help="Include direct media/audio URLs where available")
    p_posts.add_argument("--expand-thread", action="store_true", help="Expand full X thread")
    p_posts.add_argument("--no-wait", action="store_true", help="Return batch_id immediately if queued")
    p_posts.add_argument("--idempotency-key", default=None, help="Optional idempotency key for safe retries")

    p_prof = sub.add_parser("profiles", parents=[shared_opts], help="Fetch creator/company profiles and recent posts")
    p_prof.add_argument("targets", nargs="+")
    p_prof.add_argument("--platform", default=None)
    p_prof.add_argument("--limit", type=int, default=20)
    p_prof.add_argument("--feed-kind", default="all", choices=["all", "long", "shorts", "live", "popular", "posts"])
    p_prof.add_argument("--no-posts", action="store_true")
    p_prof.add_argument("--no-wait", action="store_true")
    p_prof.add_argument("--idempotency-key", default=None)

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
    p_srch.add_argument("--search-type", default="content", choices=["content", "user", "topic", "company", "ads", "posts"],
                        help="LinkedIn defaults to jobs. Use posts for free public posts and articles.")
    p_srch.add_argument("--read-limit", type=int, default=2, help="Optional public body reads per query, 0 to 10")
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

    for command in (p_posts, p_prof, p_comm, p_srch):
        command.add_argument("--max-credits", type=int, help="Reject paid work above this credit ceiling")

    p_bat = sub.add_parser("batch", parents=[shared_opts], help="Retrieve a queued/completed batch by batch_id")
    p_bat.add_argument("batch_id")
    p_bat.add_argument("--offset", type=int, default=0, help="Resume at next_offset instead of reading earlier pages")
    p_bat.add_argument("--wait", action="store_true", help="Wait for an accepted job to finish")

    p_agg = sub.add_parser("aggregate", parents=[shared_opts], help="Compress saved results JSON within an Agent token budget")
    p_agg.add_argument("input_json", help="Path to a saved JSON file")
    p_agg.add_argument("--token-budget", type=int, default=8000)
    p_agg.add_argument("--top-n", type=int, default=15)

    return parser


def _require_client(provider: Any, command_name: str) -> Any:
    client = getattr(provider, "client", None)
    if client is None:
        raise ValueError(f"Provider '{getattr(provider, 'provider_id', 'unknown')}' does not support '{command_name}'.")
    return client


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_md = args.format == "markdown"
    has_cursor = bool(args.state_file and args.stream)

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
        cache_hours = getattr(args, "cache_hours", 0)
        within = getattr(args, "within", None)
        supplied = getattr(args, "candidates", None)
        offline_plan = getattr(args, "plan", False)
        no_index = getattr(args, "no_index", False)
        no_primary_index = getattr(args, "no_primary_index", False)
        explain = getattr(args, "explain", False)
        source = getattr(args, "free_source", "")
        browser_read = getattr(args, "browser_read", False)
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
        if getattr(args, "search_type", None) == "posts" and args.tier != "free":
            raise ValueError("LinkedIn public post discovery requires --tier free.")
        if within and (offline_plan or supplied is not None or cache_hours or args.state_file or len(args.query) != 1
                       or args.sort != "relevance" or args.search_type != "content" or args.location or args.region):
            raise ValueError("Use --within with one public content query and no location, plan, import, history or cursor.")
        if not 0 <= cache_hours <= 168:
            raise ValueError("cache-hours must be between 0 and 168.")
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
                _emit(schema)
                return 0
            candidates = load_candidates(supplied, schema["input"])
        if not 0 <= getattr(args, "read_limit", 0) <= 10:
            raise ValueError("read-limit must be between 0 and 10.")
        if getattr(args, "limit", 1) < 1 or getattr(args, "offset", 0) < 0:
            raise ValueError("Limit must be positive and offset non-negative.")
        if getattr(args, "max_credits", None) is not None and args.max_credits < 0:
            raise ValueError("Credit ceiling must be non-negative.")
        if bool(args.state_file) != bool(args.stream):
            raise ValueError("Use --state-file and --stream together.")
        if args.command == "setup":
            guide = setup_guide(args.platform)
            if as_md:
                sys.stdout.write(render_setup(guide))
            else:
                _emit(guide)
            return 0
        if args.tier != "free" or args.command not in {
                "search", "collection", "posts", "profiles", "comments", "preview", "hot", "doctor"}:
            _autoload_dotenv()
        if args.command == "matrix":
            matrix = PLATFORM_FUNCTION_MATRIX
            if args.live:
                if args.tier in {"free", "official", "local"}:
                    raise ValueError("matrix --live reads the paid service's public status. Omit --live for offline use.")
                client = default_registry(base_url=args.base_url, include_local=False).get("social_sba").client
                matrix = paid_availability(client.status())
            if as_md:
                sys.stdout.write(_render_matrix_markdown(matrix))
            else:
                _emit({"platforms": matrix})
            return 0

        if args.command == "aggregate":
            raw = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
                raise ValueError("Input JSON must be an object containing an 'items' list.")
            items = [_item_from_dict(it) for it in raw["items"] if isinstance(it, dict)]
            summary = aggregate_for_agent(items, token_budget=args.token_budget, top_n=args.top_n)
            # Keep evidence gaps and recovery information when shortening a public result.
            source = {key: raw[key] for key in ("status", "batch_id", "next_offset", "warnings")
                      if key in raw}
            if isinstance(raw.get("billing"), dict):
                source["billing"] = {k: raw["billing"][k] for k in ("charged_credits", "charged_usd", "settlement")
                                     if k in raw["billing"]}
            if isinstance(raw.get("errors"), list) and raw["errors"]:
                source["error_count"] = len(raw["errors"])
            if source:
                summary["source"] = source
            _emit(summary)
            return 0

        # Public discovery never exposes optional private local bridge IDs.
        reg = default_registry(base_url=args.base_url, include_local=False)

        reg.get("social_sba").receipt_dir = Path(os.environ.get("YICHEN_RESEARCH_STATE_DIR") or ".research-state")

        if args.tier == "free" and (browser_read or source or explain or no_index or no_primary_index or cache_hours or supplied is not None or within):
            free = reg.get("social_free")
            free.within = within or []
            free.no_index = bool(no_index or within)
            free.no_primary_index = no_primary_index
            free.explain = explain
            free.free_source = source
            free.browser_read = browser_read
            free.cache_hours = cache_hours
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
        if args.command in {"pricing", "status", "balance", "quote", "batch"} and eff_tier in {"free", "official", "local"}:
            raise SocialBatchError(
                f"Conflicting options: '{args.command}' queries paid batch service and cannot be used with --tier {eff_tier}.",
                status_code=400,
                code="tier_conflict",
            )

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
            q = provider.quote(
                args.action,
                args.target,
                platform=args.platform,
                limit=args.limit,
                include_transcript=True if args.include_transcript else None,
                include_posts=(not args.no_posts) if args.action == "profile" else None,
            )
            _emit(q)
            return 0
        if args.command == "hot":
            env = provider.fetch(
                "hot",
                [args.platform],
                board=args.board,
                region=args.region,
                limit=args.limit,
                tier=eff_tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md, full_markdown=has_cursor)
            return 0 if env.status != "failed" else 2
        if args.command == "collection":
            env = provider.fetch(
                "collection",
                [args.target],
                platform=args.platform,
                feed_kind=args.feed_kind,
                limit=args.limit,
                tier=eff_tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md, full_markdown=has_cursor)
            return 0 if env.status != "failed" else 2
        if args.command == "preview":
            env = provider.fetch(
                "preview",
                [args.url],
                include_transcript=args.include_transcript,
                include_media=args.include_media,
                expand_thread=args.expand_thread,
                tier=eff_tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md, full_markdown=has_cursor)
            return 0 if env.status != "failed" else 2
        execution = {"preflight": True, "max_credits": getattr(args, "max_credits", None)}
        if args.command == "posts":
            env = provider.fetch(
                "post",
                args.urls,
                **execution,
                platform=args.platform,
                include_transcript=args.include_transcript,
                include_media=args.include_media,
                expand_thread=args.expand_thread,
                wait=not args.no_wait,
                idempotency_key=args.idempotency_key,
                tier=eff_tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md, full_markdown=has_cursor)
            return 0 if env.status != "failed" else 2
        if args.command == "profiles":
            env = provider.fetch(
                "profile",
                args.targets,
                **execution,
                platform=args.platform,
                include_posts=not args.no_posts,
                feed_kind=args.feed_kind,
                limit=args.limit,
                wait=not args.no_wait,
                idempotency_key=args.idempotency_key,
                tier=eff_tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md, full_markdown=has_cursor)
            return 0 if env.status != "failed" else 2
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
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md, full_markdown=has_cursor)
            return 0 if env.status != "failed" else 2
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
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md, full_markdown=has_cursor)
            return 0 if env.status != "failed" else 2
        if args.command == "batch":
            if not hasattr(provider, "fetch_batch"):
                raise ValueError(f"Provider '{getattr(provider, 'provider_id', 'unknown')}' does not support 'batch'.")
            if args.offset and args.wait:
                raise ValueError("Use --offset only on a finished batch.")
            env = provider.fetch_batch(args.batch_id, offset=args.offset, wait=args.wait)
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md, full_markdown=has_cursor)
            return 0 if env.status != "failed" else 2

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
