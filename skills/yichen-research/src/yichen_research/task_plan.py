"""Explicit SocialBatchAPI planning, separate from the offline search planner."""
import re

from .core.products import SEARCH_PRODUCTS
from .providers.social_free.catalog import normalize_platform, to_sba_platform
from .providers.social_tiered.search_scope import canonical_queries

LIST_GOALS = {product: mode for mode, product in SEARCH_PRODUCTS.items() if mode != "posts"}
_ACCOUNTS = r"账号|帐号|用户|博主|达人|创作者|频道|\b(?:accounts?|users?|creators?|channels?)\b"
_POSTS = r"作品|视频(?!号)|笔记|帖子|文章|\b(?:posts?|videos?)\b"
_LIST_HINTS = {
    "search_accounts": re.compile(_ACCOUNTS + r"|公众号(?!\s*(?:的\s*)?(?:文章|图文|推文|内容|作品))", re.I),
    "collection": re.compile(r"合集|播放(?:列表|清单)|\b(?:playlists?|collections?)\b", re.I),
    "trending": re.compile(r"热榜|热搜|热点榜|热门榜|热(?:度|门|点)排行(?:榜)?|\b(?:trending|hot (?:list|chart|board)|top trends)\b", re.I),
}


def _list_request(body):
    """Make the intended purchase explicit before a legacy planner can choose post search."""
    cue = re.sub(r'https?://[^\s，。；、<>「」“”]+|「[^」]*」|“[^”]*”|‘[^’]*’|"[^"]*"|(?<![A-Za-z0-9])\x27[^\x27]*\x27(?![A-Za-z0-9])',
                 " ", body.get("intent", ""))
    declared = {body[k] for k in ("goal", "choice") if body.get(k)}
    neg = r"(?:不要|不需要|不用|无需|不搜|排除|不查|不看|不含|别搜|别查|别找|别看|\b(?:without|no|exclude|not)\s+)"
    excluded = set()
    for kind, pattern in (("search_accounts", _ACCOUNTS), ("search", _POSTS),
                          ("collection", _LIST_HINTS["collection"].pattern),
                          ("trending", _LIST_HINTS["trending"].pattern)):
        cue, found = re.subn(rf"{neg}\s*(?:搜(?:索)?|查找|查|找|看|取|抓取|返回)?\s*(?:{pattern})", " ", cue, flags=re.I)
        if found:
            excluded.add(kind)
    hints = {k for k, pattern in _LIST_HINTS.items() if pattern.search(cue)
             and not (k == "search_accounts" and body.get("targets"))}
    if excluded and (excluded & (hints | declared) or
                     (not hints and not declared and ("search" in excluded or not re.search(_POSTS, cue, re.I)))):
        raise ValueError("请用 --goal 明确选择所需产品。")
    if not hints and not declared.intersection(LIST_GOALS):
        return
    if len(hints | declared) != 1:
        raise ValueError("请选择一个 --goal search_accounts、collection 或 trending，并分开查询其他产品。")
    goal, = hints | declared
    if goal == "search_accounts" and re.search(_POSTS, cue, re.I):
        raise ValueError("搜作品和搜账号分别计费，请用 --goal 选择一种。")
    body["goal"] = goal
    mode = LIST_GOALS[goal]
    if mode == "trending":
        # A bare number can be a historical date. Only consume an explicit count or credit amount.
        cue = re.sub(r"(?:前|限|top|first|limit)\s*\d{1,3}(?![\d.])|"
                     r"(?<![\d.])\d{1,3}\s*(?:条|个|项|位|名|items?\b|results?\b)|"
                     r"(?:预算(?:不超过|上限|为|是)?|budget)\s*\d+(?![\d.])|"
                     r"(?<![\d.])\d+\s*(?:积分|credits?\b)", " ", cue, flags=re.I)
        if re.search(r"\d|地区|美区|国区|美国|日本|韩国|台湾|中国|全球|周榜|月榜|昨天|昨日|英国|上周|"
                     r"\b(?:region|country|global|US|UK|weekly|monthly|yesterday)\b", cue, re.I):
            raise ValueError("--goal trending 仅支持平台默认热榜。")
        body.setdefault("query", "hot")
    if (not body.get("platform") or not body.get("query") or body.get("targets")
            or any(k in body for k in ("sort", "title_contains", "min_followers", "max_followers",
                                       "comment_limit", "top_k"))):
        raise ValueError(f"请用 --goal {goal} --platform 平台重新选择，搜账号和合集还需 --query 关键词或合集编号。")
    canonical_queries([{"platform": body["platform"], "query": body["query"]}], mode)
    body["platform"] = to_sba_platform(body["platform"])


def _quote(client, body, check_reuse):
    result = client.plan(body, check_reuse=True) if check_reuse else client.plan(body)
    goal = body.get("goal")
    if goal in LIST_GOALS:
        mode = LIST_GOALS[goal]
        steps = result.get("steps") if isinstance(result, dict) else None
        step = steps[0] if isinstance(steps, list) and len(steps) == 1 else None
        if (not isinstance(step, dict) or result.get("goal", goal) != goal
                or result.get("platform", body["platform"]) != body["platform"]
                or result.get("search_type", mode) != mode
                or not (step.get("kind") == goal or
                        (step.get("kind") == "search" and step.get("search_type") == mode))
                or step.get("search_type", mode) != mode):
            raise ValueError(f"服务端未确认所需产品，已停止。请核对 --goal {goal} 并使用支持该产品的服务重新询价。")
    return annotate_steps(result)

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
    mode = LIST_GOALS.get(product)
    if mode:
        kind = "search"
    for row in result["results"]:
        items = []
        if isinstance(row, dict):
            action = kind if kind in ("comments", "profile") else "post"
            platform, payload = "", row
            if mode:
                action = "search"
                platform = normalize_platform(row.get("platform") or result.get("platform"))
                visible = [row] if row.get("search_type", mode) == mode else []
                payload = {"search_type": mode, "items": visible}
            elif "delivered" in row or "failed" in row:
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
    kinds = {"accounts": "search_accounts", "posts": "account_posts", "directory": "account_posts",
             "content": "post", "metrics": "post", "titles": "post"}

    def product_for(kind, data):
        if kind == "search":
            mode = data.get("search_type", "posts")
            return SEARCH_PRODUCTS.get(mode) if isinstance(mode, str) else None
        return kinds.get(kind, kind)

    stage = result.get("delivered_stage")
    product = product_for(stage, result) if isinstance(stage, str) else None
    if product in PRODUCTS and isinstance(result.get("results"), list):
        result = dict(result, stage_delivery=_stage_evidence(stage, product, result))
    if not isinstance(result.get("steps"), list):
        return result
    ids = []
    for step in result["steps"]:
        kind = step.get("kind") if isinstance(step, dict) else None
        if isinstance(kind, str):
            key = product_for(kind, step)
            if key in PRODUCTS and key not in ids:
                ids.append(key)
    return dict(result, step_products=ids) if ids else result


def execute(client, args):
    result = _execute(client, args)
    if getattr(args, "commercial", False):
        from .core.provenance import enforce, nested_limits
        enforce(nested_limits(result), True)
    return result


def _execute(client, args):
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
    _list_request(body)
    budget = body.get("budget_credits")
    if budget is not None and budget < 1:
        raise ValueError("--budget-credits must be positive.")
    if not (body.get("targets") or body.get("query")):
        raise ValueError("Supply --target or --query.")
    if args.command in ("plan", "quote"):
        return _quote(client, body, args.check_reuse)
    if args.tier != "sba" or not args.confirm or args.max_credits < 0 or (not args.max_credits and not args.check_reuse):
        raise ValueError("Execution requires --tier sba, --confirm and an approved --max-credits (zero only with --check-reuse).")
    if budget is not None and args.max_credits > budget:
        raise ValueError("--max-credits exceeds --budget-credits.")
    if not re.fullmatch(r"[a-f0-9]{64}", args.plan_id) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{8,90}", args.request_id):
        raise ValueError("Invalid --plan-id or --request-id.")
    if body.get("goal") in LIST_GOALS:
        checked = _quote(client, body, args.check_reuse)
        if checked.get("plan_id") != args.plan_id or checked.get("status") != "ready":
            raise ValueError("计划已变化或当前不可执行，请按原 --goal 重新询价并确认。")
    return annotate_steps(client.run_plan(dict(body, plan_id=args.plan_id, request_id=args.request_id, max_credits=args.max_credits)))
