"""Unified CLI entrypoint for yichen-research-skill."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .core.interface import NormalizedItem, ResearchEnvelope
from .core.normalize import render_envelope_markdown
from .core.registry import PLANNED_DOMAINS, default_registry
from .core.state import IncrementalCursorStore, aggregate_for_agent
from .providers.social_sba.client import SocialBatchError


def _emit(payload: Any, as_markdown: bool = False) -> None:
    if as_markdown and isinstance(payload, ResearchEnvelope):
        sys.stdout.write(render_envelope_markdown(payload))
        return
    if hasattr(payload, "to_dict"):
        payload = payload.to_dict()
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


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
        description="Pluggable multi-source research CLI for AI Agents (Social layer active via SocialBatchAPI).",
    )
    parser.add_argument("--provider", default="social", help="Provider ID or domain (default: social)")
    parser.add_argument("--base-url", default=None, help="Override provider API base URL")
    parser.add_argument("--format", choices=["json", "markdown"], default="json", help="Output format")
    parser.add_argument("--state-file", default=None, help="Optional JSON cursor file for incremental dedup")
    parser.add_argument("--stream", default=None, help="Stream name when using --state-file")

    # Allow global flags to appear either before or after the subcommand without clobbering root values.
    shared_opts = argparse.ArgumentParser(add_help=False)
    shared_opts.add_argument("--provider", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--base-url", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--format", choices=["json", "markdown"], default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--state-file", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shared_opts.add_argument("--stream", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    sub = parser.add_subparsers(dest="command", required=True)

    p_prov = sub.add_parser("providers", parents=[shared_opts], help="List active and planned research providers")
    p_prov.add_argument("--offline", action="store_true", help="Skip live capability refresh")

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

    p_prev = sub.add_parser("preview", parents=[shared_opts], help="Zero-key single-URL public preview (X / YouTube)")
    p_prev.add_argument("url", help="Public X post or YouTube video URL")

    p_posts = sub.add_parser("posts", parents=[shared_opts], help="Batch fetch cleaned social posts/videos (1-1000 URLs)")
    p_posts.add_argument("urls", nargs="+")
    p_posts.add_argument("--include-transcript", action="store_true")
    p_posts.add_argument("--no-wait", action="store_true")

    p_prof = sub.add_parser("profiles", parents=[shared_opts], help="Batch fetch profiles + recent posts (1-100 targets)")
    p_prof.add_argument("targets", nargs="+")
    p_prof.add_argument("--limit", type=int, default=20)
    p_prof.add_argument("--no-posts", action="store_true")
    p_prof.add_argument("--no-wait", action="store_true")

    p_comm = sub.add_parser("comments", parents=[shared_opts], help="Batch fetch comments for 1-200 post URLs")
    p_comm.add_argument("urls", nargs="+")
    p_comm.add_argument("--limit", type=int, default=20)
    p_comm.add_argument("--sort", default="popular", choices=["popular", "latest"])
    p_comm.add_argument("--no-wait", action="store_true")

    p_srch = sub.add_parser("search", parents=[shared_opts], help="Batch cross-platform keyword search (1-50 queries)")
    p_srch.add_argument("--query", action="append", required=True, help="Format: platform:keyword (or pair with --platform)")
    p_srch.add_argument("--platform", default=None)
    p_srch.add_argument("--limit", type=int, default=20)
    p_srch.add_argument("--sort", default="relevance", choices=["relevance", "latest", "popular"])
    p_srch.add_argument("--no-wait", action="store_true")

    p_bat = sub.add_parser("batch", parents=[shared_opts], help="Retrieve an existing batch by batch_id")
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

    if args.command == "aggregate":
        raw = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
        items = [NormalizedItem(**it) for it in (raw.get("items") or [])]
        _emit(aggregate_for_agent(items, token_budget=args.token_budget, top_n=args.top_n))
        return 0

    reg = default_registry(base_url=args.base_url)

    try:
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
        if args.command == "preview":
            env = provider.fetch("preview", [args.url])
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0 if env.status != "failed" else 2
        if args.command == "posts":
            env = provider.fetch(
                "post",
                args.urls,
                include_transcript=args.include_transcript,
                wait=not args.no_wait,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0
        if args.command == "profiles":
            env = provider.fetch(
                "profile",
                args.targets,
                include_posts=not args.no_posts,
                limit=args.limit,
                wait=not args.no_wait,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0
        if args.command == "comments":
            env = provider.fetch(
                "comments",
                args.urls,
                limit=args.limit,
                sort=args.sort,
                wait=not args.no_wait,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0
        if args.command == "search":
            env = provider.search(
                args.query,
                platform=args.platform,
                limit=args.limit,
                sort=args.sort,
                wait=not args.no_wait,
            )
            _emit(_apply_cursor(env, args.state_file, args.stream), as_markdown=as_md)
            return 0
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
