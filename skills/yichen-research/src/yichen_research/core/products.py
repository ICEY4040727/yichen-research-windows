"""The nine user requests. Transport actions and add-ons are an implementation detail."""
from __future__ import annotations

from typing import NamedTuple, Optional, Tuple


class Product(NamedTuple):
    label: str
    command: str
    input: str
    evidence: str
    paid_action: Optional[str]


# Order is shared by JSON, Markdown, setup and the procurement sheet.
PRODUCTS = {
    "search_accounts": Product("搜账号", "search --search-type user --query", "账号关键词", "匹配的账号及身份标识", "search"),
    "search_posts": Product("搜作品", "search --query", "作品关键词", "匹配的作品及链接或编号", "search"),
    "profile": Product("账号资料", "profiles --no-posts", "账号或主页", "账号身份和公开资料", "profile"),
    "account_posts": Product("账号作品", "profiles --with-posts", "账号或主页", "该账号的作品列表", "profile"),
    "collection": Product("合集", "collection", "指定合集链接或编号", "可确认归属的合集成员", "search"),
    "post": Product("作品详情", "posts", "作品链接或编号", "相应作品的内容或详情", "post"),
    "comments": Product("评论", "comments", "作品链接或编号", "评论内容", "comments"),
    "transcript": Product("文字稿", "posts --include-transcript", "视频或音频链接", "字幕或语音转写正文", "post"),
    "trending": Product("热榜", "hot", "平台和榜单", "榜单条目", "search"),
}
PAID_PRODUCTS = {key: spec.paid_action for key, spec in PRODUCTS.items()}

# A shared endpoint does not imply a shared tariff or an interchangeable result.
SEARCH_PRODUCTS = {"accounts": "search_accounts", "collection": "collection",
                   "trending": "trending", "posts": "search_posts"}
SEARCH_TARIFFS = {"search_accounts": "account_search", "collection": "collection", "trending": "trending"}


def requested_products(action: str, options: dict) -> Tuple[str, ...]:
    """Convert an exact request, including its options, without inferring paid consent."""
    action = action.strip().lower()
    if action == "search":
        mode = options.get("search_type") or "content"
        if mode in ("account", "user", "profile", "company"):
            return ("search_accounts",)
        if mode == "content":
            return ("search_posts",)
        if isinstance(mode, str) and mode in SEARCH_PRODUCTS:
            return (SEARCH_PRODUCTS[mode],)
        return ()  # topics, advertising and jobs are separate discovery tools
    if action in ("post", "posts", "preview", "profile", "profiles"):
        account = action in ("profile", "profiles")
        article = options.get("products")
        if article:
            fields = article.split(",") if isinstance(article, str) else article
            ids = ["account_posts"] if account else []
            if any(k.strip() in {"content", "metrics"} for k in fields):
                ids.append("post")
            if any(k.strip() == "comments" for k in fields):
                ids.append("comments")
            return tuple(ids)
        if account:
            if options.get("history_only"):
                return ("account_posts",)
            return ("profile", "account_posts") if options.get("include_posts") else ("profile",)
        return ("post", "transcript") if options.get("include_transcript") else ("post",)
    key = {"hot": "trending", "search_user": "search_accounts", "author_posts": "account_posts",
           "comment": "comments", "collections": "collection"}.get(action, action)
    return (key,) if key in PRODUCTS else ()


def _positive_int(value):
    return type(value) is int and value > 0


def tariff_field(product: str, row: dict) -> str:
    """The public price field for one product, independent of its transport."""
    if product == "comments" and row.get("comments_billing_unit") == "article":
        return "comments_credits_per_article"
    if product in SEARCH_TARIFFS:
        return SEARCH_TARIFFS[product] + "_credits_per_page"
    return {"post": "post_credits", "profile": "profile_only_credits", "transcript": "transcript_addon_credits",
            "comments": "comments_credits_per_page", "account_posts": "profile_with_posts_credits_per_page",
            "search_posts": "search_credits_per_page"}[product]


def rate_details(product: str, row: dict, per_minute=None) -> dict:
    """Project only public tariff terms. Missing prices stay unknown, never zero."""
    if not PAID_PRODUCTS[product]:
        return {}
    credits = row.get(tariff_field(product, row))
    directory = product == "account_posts" and _positive_int(row.get("history_only_credits_per_page"))
    if not _positive_int(credits) and not directory:
        return {}
    if product == "transcript":
        if not _positive_int(row.get("post_credits")):
            return {}
        terms = {"post_credits": row.get("post_credits"), "subtitle_addon_credits": credits,
                 "stt_media_credits": row.get("stt_media_credits"), "stt_per_minute_credits": per_minute}
    elif product in ("post", "profile"):
        terms = {"credits": credits, "unit": "post" if product == "post" else "account"}
        if product == "post" and "metrics_credits" in row:
            terms["metrics_credits"] = row["metrics_credits"]
    else:
        key = SEARCH_TARIFFS.get(product, PAID_PRODUCTS[product])
        if product == "comments" and row.get("comments_billing_unit") == "article":
            terms = {"credits": credits, "unit": "article", "max_items": row.get("comments_max_items")}
        else:
            terms = {"credits": credits, "unit": "block",
                     "items_per_block": row.get(key + "_unit_items"), "max_items": row.get(key + "_max_items")}
            unit, cap = terms["items_per_block"], terms["max_items"]
            if _positive_int(unit) and _positive_int(cap):
                terms["max_blocks"] = (cap + unit - 1) // unit
            if product in SEARCH_TARIFFS:
                basis = row.get(key + "_billing_basis")
                accounts = product == "search_accounts"
                bases = ("searched_units", "delivered_accounts") if accounts else ("nonempty_list",)
                if "max_blocks" not in terms or basis not in bases or (not accounts and cap != unit):
                    return {}
                terms["billing_basis"] = basis
                label = row.get(key + "_list_type")
                if not accounts and isinstance(label, str) and label.strip():
                    terms["list_type"] = label.strip()
        if product == "account_posts":
            terms["member_max_items"] = row.get("profile_member_max_items")
        if product == "comments":
            terms["question_max_items"] = row.get("comments_question_max_items")
        if product == "account_posts" and "history_only_credits_per_page" in row:
            terms.update(directory_credits=row["history_only_credits_per_page"],
                         directory_unit_items=row.get("history_only_unit_items"),
                         directory_max_items=row.get("history_only_max_items"),
                         article_min_items=row.get("product_account_min"),
                         article_max_items=row.get("product_account_max"))
    return {k: v for k, v in terms.items() if v is not None}
