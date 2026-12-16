"""Explicit SocialBatchAPI planning, separate from the offline search planner."""
import re

TEXT = ("intent", "query", "platform", "goal", "choice", "sort", "title_contains")
NUMBERS = ("limit", "comment_limit", "budget_credits", "min_followers", "max_followers", "top_k")
FLAGS = ("fresh", "fit_budget")


FIELDS = TEXT + NUMBERS + FLAGS
QUOTE_EXTRA = tuple(k for k in FIELDS if k not in ("intent", "query", "platform", "limit"))


def add_options(cmd, fields=FIELDS):
    cmd.add_argument("--check-reuse", action="store_true",
                     help="Use --tier sba for an authenticated reuse quote. Keep this flag for a zero-cap run.")
    for field in fields:
        option = "--" + field.replace("_", "-")
        if field in FLAGS:
            cmd.add_argument(option, action="store_true", default=None)
        else:
            cmd.add_argument(option, type=int if field in NUMBERS else str)


def register(sub, shared):
    for name, help_text in (("plan", "Share a task for a free, keyless estimate"),
                            ("run-plan", "Execute a confirmed estimate with a spending cap")):
        cmd = sub.add_parser(name, parents=[shared], help=help_text, allow_abbrev=False)
        cmd.add_argument("--target", dest="targets", action="append")
        add_options(cmd)
        if name == "run-plan":
            cmd.add_argument("--plan-id", required=True)
            cmd.add_argument("--request-id", required=True)
            cmd.add_argument("--max-credits", type=int, required=True)
            cmd.add_argument("--confirm", required=True, action="store_true")
    status = sub.add_parser("plan-status", parents=[shared], help="Read a plan run by ID")
    status.add_argument("run_id")


def _stage_evidence(kind, product, result):
    """Only the flattened final result is visible here. Never promise intermediate fields."""
    from .core.delivery import confirmed_empty_comments, input_report, summarize_inputs
    from .providers.social_sba.adapter import SocialBatchProvider
    reports = []
    for row in result["results"]:
        items = []
        if isinstance(row, dict):
            action = kind if kind in ("comments", "profile") else "post"
            platform, payload = "", row
            if "delivered" in row or "failed" in row:
                platform, payload = "wechat", {"articles": [row]}
            try:
                items = SocialBatchProvider._normalize_result(action, platform, row.get("target"), payload)
            except (TypeError, KeyError, AttributeError, ValueError, OverflowError):
                pass
        status = "empty" if product == "comments" and confirmed_empty_comments(row) else None
        reports.append(dict(platform="stage", products=input_report((product,), items, action=kind, status=status)))
    if not reports:
        status = "pending" if result.get("status") in ("queued", "processing", "running") else None
        return input_report((product,), [], action=kind, status=status)
    evidence = summarize_inputs(reports)["stage"]
    if result.get("status") != "completed" and evidence[product]["state"] == "observed":
        evidence[product]["state"] = "limited"
    return evidence


def annotate_steps(result):
    """Label explicit server steps only. Never infer scope from prose or modify the signed request."""
    if not isinstance(result, dict):
        return result
    from .core.products import PRODUCTS
    kinds = {"search": "search_posts", "posts": "account_posts", "directory": "account_posts",
             "content": "post", "metrics": "post", "titles": "post"}
    stage = result.get("delivered_stage")
    product = kinds.get(stage, stage) if isinstance(stage, str) else None
    if product in PRODUCTS and isinstance(result.get("results"), list):
        result = dict(result, stage_delivery=_stage_evidence(stage, product, result))
    if not isinstance(result.get("steps"), list):
        return result
    ids = []
    for step in result["steps"]:
        kind = step.get("kind") if isinstance(step, dict) else None
        if isinstance(kind, str):
            key = kinds.get(kind, kind)
            if key in PRODUCTS and key not in ids:
                ids.append(key)
    return dict(result, step_products=ids) if ids else result


def execute(client, args):
    if args.command == "plan-status":
        if not re.fullmatch(r"plan_[A-Za-z0-9_-]+", args.run_id):
            raise ValueError("Invalid plan run ID.")
        return annotate_steps(client.plan_status(args.run_id))
    body = {k: vars(args)[k] for k in FIELDS + ("targets",) if vars(args).get(k) is not None}
    if args.command == "quote":
        if args.action == "search":
            if not args.platform or len(args.target) != 1:
                raise ValueError("Use plan --platform PLATFORM --query QUERY for search.")
            body["query"] = args.target[0]
        else:
            body["targets"] = args.target
    if args.check_reuse and args.tier != "sba":
        raise ValueError("--check-reuse requires --tier sba.")
    budget = body.get("budget_credits")
    if budget is not None and budget < 1:
        raise ValueError("--budget-credits must be positive.")
    if not (body.get("targets") or body.get("query")):
        raise ValueError("Supply --target or --query.")
    if args.command in ("plan", "quote"):
        if args.check_reuse:
            return annotate_steps(client.plan(body, check_reuse=True))
        return annotate_steps(client.plan(body))
    if args.tier != "sba" or not args.confirm or args.max_credits < 0 or (not args.max_credits and not args.check_reuse):
        raise ValueError("Execution requires --tier sba, --confirm and an approved --max-credits (zero only with --check-reuse).")
    if budget is not None and args.max_credits > budget:
        raise ValueError("--max-credits exceeds --budget-credits.")
    if not re.fullmatch(r"[a-f0-9]{64}", args.plan_id) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{8,90}", args.request_id):
        raise ValueError("Invalid --plan-id or --request-id.")
    return annotate_steps(client.run_plan(dict(body, plan_id=args.plan_id, request_id=args.request_id, max_credits=args.max_credits)))
