"""Explicit SocialBatchAPI planning, separate from the offline search planner."""
import re

TEXT = ("intent", "query", "platform", "goal", "choice", "sort", "title_contains")
NUMBERS = ("limit", "comment_limit", "budget_credits", "min_followers", "max_followers", "top_k")
FLAGS = ("fresh", "fit_budget")


def register(sub, shared):
    for name, help_text in (("plan", "Share a task for a free, keyless estimate"),
                            ("run-plan", "Execute a confirmed estimate with a spending cap")):
        cmd = sub.add_parser(name, parents=[shared], help=help_text, allow_abbrev=False)
        cmd.add_argument("--target", dest="targets", action="append")
        for field in TEXT + NUMBERS + FLAGS:
            option = "--" + field.replace("_", "-")
            if field in FLAGS:
                cmd.add_argument(option, action="store_true", default=None)
            else:
                cmd.add_argument(option, type=int if field in NUMBERS else str)
        if name == "run-plan":
            cmd.add_argument("--plan-id", required=True)
            cmd.add_argument("--request-id", required=True)
            cmd.add_argument("--max-credits", type=int, required=True)
            cmd.add_argument("--confirm", required=True, action="store_true")
    status = sub.add_parser("plan-status", parents=[shared], help="Read a plan run by ID")
    status.add_argument("run_id")


def execute(client, args):
    if args.command == "plan-status":
        if not re.fullmatch(r"plan_[A-Za-z0-9_-]+", args.run_id):
            raise ValueError("Invalid plan run ID.")
        return client.plan_status(args.run_id)
    body = {k: vars(args)[k] for k in TEXT + NUMBERS + FLAGS + ("targets",) if vars(args)[k] is not None}
    if not (body.get("targets") or body.get("query")):
        raise ValueError("Supply --target or --query.")
    if args.command == "plan":
        return client.plan(body)
    if args.tier != "sba" or not args.confirm or args.max_credits < 1:
        raise ValueError("Execution requires --tier sba, --confirm and a positive --max-credits.")
    if not re.fullmatch(r"[a-f0-9]{64}", args.plan_id) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{8,90}", args.request_id):
        raise ValueError("Invalid --plan-id or --request-id.")
    return client.run_plan(dict(body, plan_id=args.plan_id, request_id=args.request_id, max_credits=args.max_credits))
