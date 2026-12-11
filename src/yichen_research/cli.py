"""Unified CLI entrypoint for yichen-research-skill."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .core.doctor import render_doctor_markdown, run_doctor
from .core.interface import NormalizedItem, ResearchEnvelope
from .core.normalize import render_envelope_markdown
from .core.registry import PLANNED_DOMAINS, default_registry
from .core.state import IncrementalCursorStore, aggregate_for_agent
from .providers.social_free.catalog import FUNCTION_CODES, PLATFORM_FUNCTION_MATRIX
from .providers.social_sba.client import SocialBatchError


def _emit(payload: Any, as_markdown: bool = False) -> None:
    if as_markdown and isinstance(payload, ResearchEnvelope):
        sys.stdout.write(render_envelope_markdown(payload))
        return
    if hasattr(payload, "to_dict"):
        payload = payload.to_dict()
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _render_matrix_markdown() -> str:
    lines = [
        "# 16 Closed Social Media Platforms — Tiered Capability Matrix",
        "",
        "| Platform | Tier-1 Native Free ($0, No Key) | Tier-1 Limited | Tier-2 Official Free BYOK | Tier-3 SBA |",
        "|---|---|---|---|---|",
    ]
    for slug, row in PLATFORM_FUNCTION_MATRIX.items():
        lines.append(
            f"| `{slug}` ({row['display_name']}) | {row['tier1_native_actions']} | "
            f"{row['tier1_limited_actions']} | {row['tier2_official_actions']} | {row['tier3_sba_live']} |"
        )
    lines.append("")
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yichen-research",
        description="Pluggable multi-source research CLI for AI Agents (16-platform free-first social layer + SocialBatchAPI).",
    )
    parser.add_argument("--provider", default="social", help="Provider ID or domain (default: social)")
    parser.add_argument("--tier", choices=["auto", "free", "official", "local", "sba"], default="auto", help="Routing tier (default: auto, free-first)")
    parser.add_argument("--base-url", default=None, help="Override provider API base URL")
    parser.add_argument("--format", choices=["json", "markdown"], default="json", help="Output format")
    parser.add_argument("--state-file", default=None, help="Optional JSON cursor file for incremental dedup")
    parser.add_argument("--stream", default=None, help="Stream name when using --state-file")

    # Allow global flags to appear either before or after the subcommand without clobbering root values.
    shared_opts = argparse.ArgumentParser(add_help=False)
    shared_opts.add_argument("--provider", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--tier", choices=["auto", "free", "official", "local", "sba"], default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--base-url", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--format", choices=["json", "markdown"], default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--state-file", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--stream", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    sub = parser.add_subparsers(dest="command", required=True)

    p_prov = sub.add_parser("providers", parents=[shared_opts], help="List active and planned research providers")
    p_prov.add_argument("--offline", action="store_true", help="Skip live capability refresh")

    p_doc = sub.add_parser("doctor", parents=[shared_opts], help="Plain-language health & capability check across Free / Official / Local / Paid tiers")
    p_doc.add_argument("--live", action="store_true", help="Run zero-cost read-only live network probes")

    sub.add_parser("matrix", parents=[shared_opts], help="Show 16-platform F01-F12 capability matrix across Tier-1/2/3")
    sub.add_parser("pricing", parents=[shared_opts], help="Fetch live public credit pricing table (no key required)")
    sub.add_parser("status", parents=[shared_opts], help="Fetch live platform health lights (no key required)")
    sub.add_parser("balance", parents=[shared_opts], help="Check authenticated credit balance and rate limits")

    p_quote = sub.add_parser("quote", parents=[shared_opts], help="Zero-cost validation and credit estimate before calling")
    p_quote.add_argument("--action", required=True, choices=["post", "profile", "comments", "search"])
    p_quote.add_argument("--target", action="append", required=True, help="URL, profile target, or platform:query")
    p_quote.add_argument("--platform", default=None, help="Default platform for search queries")
    p_quote.add_argument("--limit", type=int, default=20)
    p_quote.add_argument("--include-transcript", action="store_true")
    p_quote.add_argument("--no-posts", action="store_true", help="Profiles: omit recent posts feed")

    p_hot = sub.add_parser("hot", parents=[shared_opts], help="Zero-login live trending / hot lists (9 platforms)")
    p_hot.add_argument("platform", help="Platform slug (douyin, bilibili, weibo, zhihu, kuaishou, xiaohongshu, tiktok, x, wechat, threads, youtube)")
    p_hot.add_argument("--board", default="all", help="Sub-board (e.g. douyin: all/ent/social/challenge/seeding/city; bilibili: popular/ranking/hotword)")
    p_hot.add_argument("--region", default="US", help="Region code (e.g. US, JP, GB for TikTok/YouTube)")
    p_hot.add_argument("--limit", type=int, default=30)

    p_coll = sub.add_parser("collection", parents=[shared_opts], help="Fetch public collection / subreddit / X list / WeChat album / Xiaohongshu channel / Zhihu Daily")
    p_coll.add_argument("target", help="Target URL or platform:identifier (e.g. reddit:r/MachineLearning, x:list_id, xiaohongshu:homefeed_recommend, zhihu:daily)")
    p_coll.add_argument("--platform", default=None)
    p_coll.add_argument("--feed-kind", default="all", choices=["all", "long", "shorts", "live", "popular", "posts"], help="YouTube feed filter (incl. Community Posts via 'posts')")
    p_coll.add_argument("--limit", type=int, default=20)

    p_prev = sub.add_parser("preview", parents=[shared_opts], help="Zero-key single-URL public preview (16 platforms)")
    p_prev.add_argument("url", help="Public post/video/article URL from any supported platform")
    p_prev.add_argument("--include-transcript", action="store_true")
    p_prev.add_argument("--include-media", action="store_true", help="Resolve direct media/audio stream URLs where available")
    p_prev.add_argument("--expand-thread", action="store_true", help="X: expand full thread via FxTwitter /2/thread")

    p_posts = sub.add_parser("posts", parents=[shared_opts], help="Fetch cleaned social posts/videos (free-first, scales to 1-1000 via SBA)")
    p_posts.add_argument("urls", nargs="+")
    p_posts.add_argument("--platform", default=None)
    p_posts.add_argument("--include-transcript", action="store_true")
    p_posts.add_argument("--include-media", action="store_true", help="Resolve direct media/audio stream URLs where available")
    p_posts.add_argument("--expand-thread", action="store_true")
    p_posts.add_argument("--no-wait", action="store_true")

    p_prof = sub.add_parser("profiles", parents=[shared_opts], help="Fetch creator/company profiles + recent posts (free-first, batch via SBA)")
    p_prof.add_argument("targets", nargs="+")
    p_prof.add_argument("--platform", default=None)
    p_prof.add_argument("--limit", type=int, default=20)
    p_prof.add_argument("--feed-kind", default="all", choices=["all", "long", "shorts", "live", "popular", "posts"])
    p_prof.add_argument("--no-posts", action="store_true")
    p_prof.add_argument("--no-wait", action="store_true")

    p_comm = sub.add_parser("comments", parents=[shared_opts], help="Fetch comments & nested replies (free-first, batch via SBA)")
    p_comm.add_argument("urls", nargs="+")
    p_comm.add_argument("--platform", default=None)
    p_comm.add_argument("--limit", type=int, default=20)
    p_comm.add_argument("--sort", default="popular", choices=["popular", "latest"])
    p_comm.add_argument("--no-wait", action="store_true")

    p_srch = sub.add_parser("search", parents=[shared_opts], help="Cross-platform keyword / user / company / job search (free-first, batch via SBA)")
    p_srch.add_argument("--query", action="append", required=True, help="Format: platform:keyword (or pair with --platform)")
    p_srch.add_argument("--platform", default=None)
    p_srch.add_argument("--search-type", default="content", choices=["content", "user", "topic", "company", "ads"])
    p_srch.add_argument("--location", default="", help="Optional location filter (e.g. LinkedIn jobs)")
    p_srch.add_argument("--region", default="US")
    p_srch.add_argument("--limit", type=int, default=20)
    p_srch.add_argument("--sort", default="relevance", choices=["relevance", "latest", "popular"])
    p_srch.add_argument("--no-wait", action="store_true")

    p_bat = sub.add_parser("batch", parents=[shared_opts], help="Retrieve an existing SocialBatchAPI batch by batch_id")
    p_bat.add_argument("batch_id")

    p_agg = sub.add_parser("aggregate", parents=[shared_opts], help="Locally aggregate saved ResearchEnvelope JSON within an Agent token budget")
    p_agg.add_argument("input_json", help="Path to a ResearchEnvelope JSON file")
    p_agg.add_argument("--token-budget", type=int, default=8000)
    p_agg.add_argument("--top-n", type=int, default=15)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_md = args.format == "markdown"

    if args.command == "matrix":
        if as_md:
            sys.stdout.write(_render_matrix_markdown())
        else:
            _emit({"function_codes": FUNCTION_CODES, "platforms": PLATFORM_FUNCTION_MATRIX})
        return 0

    if args.command == "aggregate":
        raw = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
        items = [NormalizedItem(**it) for it in (raw.get("items") or [])]
        _emit(aggregate_for_agent(items, token_budget=args.token_budget, top_n=args.top_n))
        return 0

    reg = default_registry(base_url=args.base_url)

    try:
        if args.command == "doctor":
            rep = run_doctor(reg, live=bool(args.live))
            if as_md:
                sys.stdout.write(render_doctor_markdown(rep))
            else:
                _emit(rep)
            return 0

        if args.command == "providers":
            caps = [c.to_dict() for c in reg.list_capabilities(refresh=not args.offline)]
            _emit({"active_providers": caps, "planned_domains": PLANNED_DOMAINS})
            return 0

        provider = reg.get(args.provider)

        if args.command == "pricing":
            _emit(provider.client.pricing())  # type: ignore[attr-defined]
            return 0
        if args.command == "status":
            _emit(provider.client.status())  # type: ignore[attr-defined]
            return 0
        if args.command == "balance":
            _emit(provider.client.account())  # type: ignore[attr-defined]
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
                tier=args.tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0 if env.status != "failed" else 2
        if args.command == "collection":
            env = provider.fetch(
                "collection",
                [args.target],
                platform=args.platform,
                feed_kind=args.feed_kind,
                limit=args.limit,
                tier=args.tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0 if env.status != "failed" else 2
        if args.command == "preview":
            env = provider.fetch(
                "preview",
                [args.url],
                include_transcript=args.include_transcript,
                include_media=args.include_media,
                expand_thread=args.expand_thread,
                tier=args.tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0 if env.status != "failed" else 2
        if args.command == "posts":
            env = provider.fetch(
                "post",
                args.urls,
                platform=args.platform,
                include_transcript=args.include_transcript,
                include_media=args.include_media,
                expand_thread=args.expand_thread,
                wait=not args.no_wait,
                tier=args.tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0 if env.status != "failed" else 2
        if args.command == "profiles":
            env = provider.fetch(
                "profile",
                args.targets,
                platform=args.platform,
                include_posts=not args.no_posts,
                feed_kind=args.feed_kind,
                limit=args.limit,
                wait=not args.no_wait,
                tier=args.tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0 if env.status != "failed" else 2
        if args.command == "comments":
            env = provider.fetch(
                "comments",
                args.urls,
                platform=args.platform,
                limit=args.limit,
                sort=args.sort,
                wait=not args.no_wait,
                tier=args.tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0 if env.status != "failed" else 2
        if args.command == "search":
            env = provider.search(
                args.query,
                platform=args.platform,
                search_type=args.search_type,
                location=args.location,
                region=args.region,
                limit=args.limit,
                sort=args.sort,
                wait=not args.no_wait,
                tier=args.tier,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0 if env.status != "failed" else 2
        if args.command == "batch":
            env = provider.fetch_batch(args.batch_id)  # type: ignore[attr-defined]
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0

    except (SocialBatchError, KeyError, ValueError) as exc:
        err: Dict[str, Any] = {"ok": False, "error": str(exc)}
        if isinstance(exc, SocialBatchError):
            err["status_code"] = exc.status_code
            err["code"] = exc.code
        _emit(err)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
