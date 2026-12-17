"""Local, opt-in review of original inputs. Never build billable targets from returned text."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
from urllib.parse import unquote, urlsplit

from .core.delivery import input_report
from .core.products import requested_products
from .providers.social_free.catalog import (
    PLATFORM_FUNCTION_MATRIX, detect_platform_from_url, paid_supported, parse_target_with_platform,
)
from .providers.social_free.discovery import _content_identity
from .providers.social_free.http_utils import PRIVATE_TEXT, redact_secrets, validate_public_url
from .providers.social_tiered.search_scope import LIST_ACTIONS, MODES, collection_id, filters_match, query_key

ACTIONS = {"posts": "post", "profiles": "profile", "comments": "comments", "search": "search",
           "collection": "search", "hot": "search"}
_CHANNELS = re.compile(r"https://(?:weixin\.qq\.com/sph/([A-Za-z0-9_-]{1,128})/?"
                       r"|channels\.weixin\.qq\.com/finder-preview/pages/sph\?id=([A-Za-z0-9_-]{1,128}))")
# A hint is not consent. Nothing in this list relaxes the router's _NO_AUTO_CHARGE.
_RETRY = {"yt_dlp_missing", "public_search_limited", "public_search_unavailable", "public_quota_exhausted",
          "public_read_limited", "public_timeout", "public_parse_failed", "fetch_failed",
          "search_unavailable", "unavailable", "hot_fetch_failed", "hot_unsupported_in_tier1",
          "public_route_unavailable"}
_RESTRICTED = {"public_login_required", "public_access_required", "public_identity_mismatch",
               "public_index_disabled", "browser_gate", "invalid_target", "invalid_query",
               "unsupported_filter", "public_profile_not_found", "fresh_share_required",
               "official_quota_unavailable", "private", "share_unavailable"}
_ELIGIBLE = "符合条件的新账号通过 Google 登录可获免费试用积分，到账以账户为准。"
PRICING = "https://socialbatchapi.com/zh/pricing"
_SELECTOR = re.compile(r"g1\.[1-9]\d{0,5}(?:-[1-9]\d{0,5}){0,99}\.[0-9a-f]{32}", re.ASCII)


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                         separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:32]


def _unresolved_share(url):
    host = url.hostname or ""
    return (host in {"v.douyin.com", "vm.tiktok.com", "vt.tiktok.com", "v.kuaishou.com",
                     "b23.tv", "www.b23.tv", "xhslink.com", "www.xhslink.com", "t.co"}
            or (host in {"tiktok.com", "www.tiktok.com"} and url.path.startswith("/t/")))


def post_key(platform, value):
    """Compare stable post identities without expanding links or fetching any content."""
    if not isinstance(value, str) or not value.startswith(("https://", "http://")):
        return None
    try:
        if detect_platform_from_url(value) != platform:
            return None
        if platform == "wechat_channels":
            match = _CHANNELS.fullmatch(value)
            return (platform, match[1] or match[2]) if match else None
        u = urlsplit(value)
        if u.username or u.password or _unresolved_share(u):
            return None
        if platform in {"tiktok", "douyin"}:
            match = re.search(r"/(?:video|v|note|photo|slides)/(\d{15,21})(?:\.html)?(?:/|$)", u.path)
            if match:
                return platform, match[1]
        if platform == "facebook" and re.fullmatch(r"/videos/\d{8,20}/?", u.path):
            return platform, u.path.strip("/").split("/")[-1]
        if platform == "reddit" and u.hostname == "redd.it":
            return platform, u.path.strip("/").lower()
        if platform == "linkedin":
            match = re.search(r"activity[:-](\d+)", u.path)
            if match:
                return platform, match[1]
        return _content_identity(value, platform)
    except (ValueError, TypeError, IndexError):
        return None


def _public_value(action, platform, value, search_type="content"):
    """Only public CLI inputs may cross providers. No returned URLs or private bridge IDs."""
    decoded = unquote(unquote(value))
    if (not value or len(value) > 2048 or PRIVATE_TEXT.search(decoded) or redact_secrets(decoded) != decoded
            or any(ord(c) < 32 or ord(c) == 127 for c in decoded) or "\\" in decoded
            or re.search(r"(?i)(?:^|[?&;])(?:code|auth|key|sig|token|access_token|session|sessionid|ticket|pwd)=", decoded)):
        return False
    if action == "search":
        if search_type == "collection":
            return collection_id(platform, value)
        if search_type == "trending":
            return value == "hot"
        return (platform != "linkedin" and not re.search(
            r"(?i)://|www\.|[\w.+-]+@[\w.-]+\.\w+|(?:^|\s)(?:archive[:/]|file:|(?:\+?\d[ -]?){9,})", decoded))
    if action == "profile" and not value.startswith(("http://", "https://")):
        return bool(re.fullmatch(r"@?[\w.-]{1,160}", value) and value.casefold() != "archive")
    try:
        validate_public_url(value, enforce_allowlist=True, check_dns=False)
        u = urlsplit(value)
    except ValueError:
        return False
    # Signed/share URLs, ad searches and fragments must be reviewed manually.
    if platform == "wechat_channels":
        return action == "post" and bool(post_key(platform, value))
    if u.fragment or _unresolved_share(u) or "/ads/library" in u.path.lower():
        return False
    if u.query and not ((platform == "youtube" and u.path == "/watch"
                         and re.fullmatch(r"v=[a-zA-Z0-9_-]{11}", u.query)) or
                        (platform == "facebook" and u.path.rstrip("/") == "/watch"
                         and re.fullmatch(r"v=\d{8,20}", u.query, re.ASCII))):
        return False
    return True


def _scope_issue(args):
    if (getattr(args, "free_source", "") not in ("", None)
            or getattr(args, "search_type", "content") not in ("content", "user", "accounts")
            or (args.command in LIST_ACTIONS and not filters_match(vars(args))) or getattr(args, "region", None)
            or (args.command == "search" and args.sort != "relevance")
            or (args.command == "comments" and args.sort != "popular")
            or getattr(args, "location", "") or getattr(args, "feed_kind", "all") != "all"
            or any(getattr(args, k, None) for k in (
                "expand_thread", "include_media", "include_replies", "within",
                "candidates", "no_index", "no_primary_index", "cache_hours",
                "recheck_cache", "state_file", "plan"))):
        return "different_scope"
    return None


class Review:
    """The selector checks the request shape, not permission. The caller retains the targets."""
    def __init__(self, args):
        self.action = ACTIONS[args.command]
        self.search_type = LIST_ACTIONS.get(args.command, getattr(args, "search_type", "content"))
        self.search_type = MODES.get(self.search_type, self.search_type)
        if args.command == "hot":
            self.targets = [args.platform + ":hot"]
        elif args.command == "collection":
            self.targets = [args.target]
        else:
            self.targets = list(getattr(args, {"post": "urls", "comments": "urls", "search": "query",
                                             "profile": "targets"}[self.action]))
        parse = query_key if self.action == "search" else parse_target_with_platform
        self.keys = [parse(t, args.platform) for t in self.targets]
        self.params = {}
        if self.action == "post":
            self.params["include_transcript"] = args.include_transcript
            budget = getattr(args, "transcript_budget_credits", None)
            if budget is not None:
                if not args.include_transcript or type(budget) is not int or not 1 <= budget <= 10**10:
                    raise ValueError("Invalid per-video transcription budget.")
                self.params["transcript_budget_credits"] = budget
        else:
            self.params["limit"] = args.limit
            if self.action == "profile":
                self.params["include_posts"] = not args.no_posts
            elif self.search_type in MODES:
                self.params["search_type"] = self.search_type
            else:
                self.params["sort"] = args.sort
        # Keep derived product IDs out of the signed request, selector and purchase identity.
        self.products = requested_products(self.action, dict(self.params, search_type=self.search_type))
        # Free lookups include posts by default at no cost. A purchase must name what it buys.
        self.scope_chosen = self.action != "profile" or bool(args.no_posts or getattr(args, "with_posts", False))
        self.scope_issue = _scope_issue(args)
        self.counts = Counter(self._identity(key) for key in self.keys)
        self.rows = {}
        self.short = {}

    def _identity(self, key):
        return (post_key(key[0], self.wire_value(*key)) or key) if self.action in {"post", "comments"} else key

    def _products_for(self, platform):
        # The default LinkedIn search returns jobs, not posts.
        if self.action == "search" and platform == "linkedin" and self.search_type == "content":
            return ()
        return self.products

    def wire_value(self, plat, value):
        if self.action in {"post", "comments"} and plat == "youtube" and re.fullmatch("[A-Za-z0-9_-]{11}", value):
            return "https://www.youtube.com/watch?v=" + value
        return value

    def blocked(self, key, lookup=False):
        plat, value = key
        if self.scope_issue or (plat == "linkedin" and self.action == "search"):
            return "different_scope"
        # A new quote must support the full chosen scope, including its optional products.
        # An explicit lookup only reads an existing batch, even if sales have since paused.
        if plat not in PLATFORM_FUNCTION_MATRIX or (not lookup and not paid_supported(plat, self._products_for(plat))):
            return "unsupported"
        if plat == "wechat" and self.action == "profile" and not lookup:
            # Account details, the article directory and article products are priced separately.
            # Reading back a batch bought by an earlier release buys nothing and stays possible.
            return "plan_required"
        if plat == "wechat_channels" and self.action in ("post", "comments") and (
                self.action != "post" or not post_key(plat, value)):
            return "check_public_input"
        if not _public_value(self.action, plat, self.wire_value(plat, value), self.search_type):
            return "check_public_input"
        if plat == "facebook" and self.action in {"post", "comments"}:
            u = urlsplit(value)
            if not u.query and not re.fullmatch(r"/(?:reel|(?:[^/]+/)?videos)/\d{8,20}/?", u.path, re.ASCII):
                return "unsupported_facebook_post"
        if self.counts[self._identity(key)] != 1:
            return "duplicate_input"
        return None

    def observe(self, platform, value, items, errors, warnings, attempts):
        key = (platform, value)
        evidence = set(warnings) | {e.get("code") for e in errors}
        evidence.update(step.get("outcome") for step in attempts)
        code = errors[0].get("code") if errors else None
        # Reject an access barrier even when another route only returned a title.
        has_count = any(step.get("outcome") == "public_comment_count_only"
                        and type(step.get("reported_total")) is int and step["reported_total"] > 0
                        for step in attempts)
        reason = None
        if self.action == "comments" and not items and has_count and code == "empty_result":
            reason = "count_without_text"
        elif not items and code in _RETRY | _RESTRICTED:
            reason = code
        elif not items:
            reason = "empty_or_unverified"
        elif "identity_candidates_only" in warnings:
            reason = "identity_candidates_only"
        elif "transcript" in self.products and not any(i.transcript for i in items):
            reason = "transcript_unavailable"
        elif "account_posts" in self.products and "recent_posts_unavailable" in warnings:
            reason = "recent_posts_unavailable"
        elif self.action == "post" and all(not (i.transcript or i.text) for i in items) and (
                "title_only" in warnings or all(i.extra.get("content_scope") == "title" for i in items)):
            reason = "title_only"
        elif self.action == "search" and all(i.extra.get("query_match") == "unverified"
                                             or i.extra.get("content_scope") == "indexed_links" for i in items):
            reason = "unverified_leads"
        # A sample size is an observation, never permission to expand a purchase.
        if (self.action in {"search", "comments"} and items and platform in PLATFORM_FUNCTION_MATRIX
                and self.counts[self._identity(key)] == 1):
            unverified = reason == "unverified_leads" or "query_match_unconfirmed" in evidence
            if len(items) < self.params["limit"] or unverified:
                self.short[key] = dict(returned=len(items), requested=self.params["limit"],
                                       unverified=unverified)
        blocked = next(iter(sorted(evidence & _RESTRICTED)), None)
        if key in self.short and blocked and not reason:
            reason = blocked
        if reason in {"empty_or_unverified", "identity_candidates_only"}:
            blocked = blocked or "check_access_or_scope"
        self.rows.setdefault(key, []).append((reason, code, items, blocked, "cooldown" in evidence, tuple(warnings)))

    def selector(self, positions, *, without_budget=False):
        params = dict(self.params)
        if without_budget:
            params.pop("transcript_budget_credits", None)
        scope = digest([self.action, self.keys, params, positions])
        return "g1." + "-".join(map(str, positions)) + "." + scope

    def bind_quote(self, plan):
        # A new cap may be supplied at quotation time for a previously uncapped
        # free review. Keep the old public selector for merging, but bind the
        # new value to every approval and recovery before any receipt lookup.
        if "!" in plan:
            raise ValueError("Use the original free review plan.")
        if "transcript_budget_credits" in self.params:
            head, sep, subset = plan.partition("~")
            if _SELECTOR.fullmatch(head):
                positions = list(map(int, head.split(".")[1].split("-")))
                if self.selector(positions, without_budget=True) == head:
                    return head + "!" + digest(self.params) + sep + subset
        return plan

    def selected(self, selector, lookup=False):
        selector, sep, subset = selector.partition("~")
        selector, added, binding = selector.partition("!")
        if added and ("transcript_budget_credits" not in self.params or digest(self.params) != binding):
            raise ValueError("The approved per-video budget changed. Request a new quote.")
        if not _SELECTOR.fullmatch(selector):
            raise ValueError("Invalid gap plan. Review the original public inputs again.")
        positions = [int(s) for s in selector.split(".")[1].split("-")]
        if (positions != sorted(set(positions)) or positions[-1] > len(self.keys)
                or self.selector(positions, without_budget=bool(added)) != selector):
            raise ValueError("The action, targets, filters or limits changed. Review again.")
        if sep:
            if not re.fullmatch(r"[1-9][0-9]{0,5}(?:-[1-9][0-9]{0,5}){0,99}", subset):
                raise ValueError("Use --inputs 1,3 with eligible input numbers.")
            chosen = list(map(int, subset.split("-")))
            if chosen != sorted(set(chosen)) or not set(chosen) <= set(positions):
                raise ValueError("Choose unique eligible inputs in ascending order.")
            positions = chosen
        targets = []
        for n in positions:
            key = self.keys[n - 1]
            if self.blocked(key, lookup):
                raise ValueError("This input requires a separate public scope review.")
            p, value = key
            if self.action == "search":
                targets.append(p + ":" + value if self.search_type in MODES else {"platform": p, "query": value})
            elif self.action == "profile" and not value.startswith(("https://", "http://")):
                targets.append(p + ":" + value)
            else:
                targets.append(self.wire_value(p, value))
        return positions, targets

    def finish(self, env):
        candidates, manual, product_gaps = [], [], []
        # The final return, including authorized official recovery, is the
        # evidence source. Only the original public observer may offer a quote.
        reports = {(row["input"], row["platform"]): row["products"]
                   for row in env.coverage.get("input_delivery", []) if "input" in row}
        occurrences = Counter()
        for position, key in enumerate(self.keys, 1):
            platform, value = key
            def relevant(error):
                if error.get("platform") != platform:
                    return False
                if self.search_type == "trending":
                    return error.get("query", "hot") == value
                if self.search_type == "collection" and "query" not in error:
                    return error.get("target") in (value, self.targets[position - 1], platform + ":" + value)
                if self.action == "search":
                    return error.get("query") == value
                return error.get("target") == self.targets[position - 1]

            remaining = {e.get("code") for e in env.errors if relevant(e)}
            report = reports.get((position, platform))
            slot = occurrences[key]
            occurrences[key] += 1
            attempts = self.rows.get(key, ())
            previous = attempts[slot] if slot < len(attempts) else None
            if self.counts[self._identity(key)] > 1 and report and all(
                    r["state"] in ("observed", "empty") for r in report.values()):
                # A sibling error on the same URL does not invalidate this row.
                continue
            if not remaining and (not previous or previous[1]):
                reason = blocked = None
                warnings, cooldown = env.coverage.get("platform_warnings", {}).get(platform, ()), False
                items = [i for i in env.items if i.platform == platform] if sum(
                    p == platform for p, _ in self.keys) == 1 else []
                if report is None and not items:
                    continue
                if report and self.action in ("search", "comments"):
                    count = sum(entry["evidence_items"] for entry in report.values())
                    if 0 < count < self.params["limit"] and self.counts[self._identity(key)] == 1:
                        self.short[key] = dict(returned=count, requested=self.params["limit"], unverified=False)
            elif not previous and self.search_type in MODES and remaining and remaining <= _RETRY:
                # Hot lists and platforms without a public reader have no per-input observer.
                reason, blocked = sorted(remaining)[0], self.blocked(key)
                items, warnings, cooldown = (), (), False
            elif not previous:
                reason = next(iter(sorted(remaining & _RESTRICTED)), "check_access_or_scope")
                blocked = self.blocked(key) or reason
                items, warnings, cooldown = (), (), False
            else:
                reason, code, items, blocked, cooldown, warnings = previous
                if reason in {"title_only", "transcript_unavailable"} and any(i.transcript for i in items):
                    reason = None
                    warnings = tuple(w for w in warnings if w != "transcript_unavailable")
                if remaining - {code}:
                    blocked = next(iter(sorted(remaining & _RESTRICTED)), "check_access_or_scope")
                blocked = blocked or self.blocked(key)
            if reason == "recent_posts_unavailable" and (report or {}).get("account_posts", {}).get("state") == "empty":
                reason = None
            if reason:
                row = dict(input=position, platform=platform, reason=reason)
                if cooldown:
                    row["cooldown"] = True
                if blocked:
                    row["blocked_by"] = blocked
                    manual.append(row)
                else:
                    candidates.append(row)
            # Per-input evidence is diagnostic only. It never expands the quoted selection.
            products = self._products_for(platform)
            if not products:
                continue
            if report is None:
                report = input_report(products, items, action=self.action, warnings=warnings)
            missing = [p for p in products if report[p]["state"] in ("missing", "failed")]
            limited = [p for p in products if report[p]["state"] == "limited"]
            if missing or limited:
                product_gaps.append(dict(input=position, platform=platform, missing=missing, limited=limited))
        out = {"candidates": candidates, "manual": manual, "submitted": False, "quoted": False}
        if self.search_type in MODES:
            out["search_type"] = self.search_type
        if product_gaps:
            out["product_gaps"] = product_gaps
        if candidates and not self.scope_chosen:
            out["scope_required"] = True
            out["notice"] = (f"还有 {len(candidates)} 个账号没查全。付费补查前先明确范围，再重新运行这条免费查询："
                             "只要账号资料加 --no-posts，资料和作品都要加 --with-posts。"
                             "只要标题等其他需求，改用 plan 按需求免费询价。本次未提交。")
        elif candidates and len(candidates) <= 100:
            out["plan"] = self.selector([r["input"] for r in candidates])
            out["notice"] = (f"还有 {len(candidates)} 个目标可尝试用 SocialBatchAPI 按量付费补查，结果不保证。"
                             + _ELIGIBLE + "同意分享这些公开目标后可先免费询价，本次未提交。")
        elif candidates:
            out["notice"] = "可选补查目标超过 100 个，请分组复核。"
        elif manual or product_gaps or env.errors or self.scope_issue or env.status != "completed" or any(
                not _public_value(self.action, key[0], self.wire_value(*key), self.search_type) for key in self.keys):
            out["notice"] = "没有适合直接询价的缺口。保留已有结果，核对权限、范围或原始链接。"
        else:
            out["notice"] = "免费查询已完成。如需批量扩展，可选 SocialBatchAPI 按量付费服务。" + _ELIGIBLE
        if self.short:
            shortfalls = [dict(input=n, platform=k[0], **self.short[k])
                          for n, k in enumerate(self.keys, 1) if k in self.short]
            out["shortfalls"] = shortfalls
            counts = "，".join(f"#{r['input']} {r['platform']} {r['returned']}/{r['requested']}"
                              + ("（相关性待核）" if r["unverified"] else "") for r in shortfalls)
            if not manual and not candidates and not env.errors and all(not self.blocked(k) for k in self.keys):
                out["notice"] = ("可用 SocialBatchAPI 按量付费扩大样本，不保证新增。"
                                 "同意分享后先询价，确认积分上限后才提交。" + _ELIGIBLE)
            out["notice"] = "公开结果（返回条数 / 请求上限） " + counts + "。" + out["notice"]
        if any(row.get("blocked_by") == "plan_required" for row in manual):
            routed = "公众号账号请改用 plan 按需求免费询价：只要标题、要正文和要账号资料的价格不同。本次未提交。"
            out["notice"] = out["notice"] + routed if candidates else routed
        if "SocialBatchAPI" in out["notice"]:
            out["pricing"] = PRICING
        env.coverage["follow_up"] = out
